"""Local Hybrid Search Engine for RegMap (Phase 3).

Indexes strictly ACTIVE records from both `policy_clauses` and `flow_steps`
(excluding all SUPERSEDED and DRAFT versions) inside local `data/regmap.db`:
- Keyword Search: SQLite FTS5 with Thai + English tokenization (preserving
  acronyms/SLA numbers like BoT, NCSA, CII, 72 ชั่วโมง, Third-Party)
- Semantic Search: Local Ollama `/api/embeddings` (e.g., bge-m3 / nomic-embed-text)
  with persistent local vector caching and automatic lightweight TF-IDF
  (word + char n-gram) cosine similarity fallback when offline
- Rank Fusion: Reciprocal Rank Fusion (RRF) combining keyword & semantic rankings
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.db import DEFAULT_DB_PATH, get_connection, normalize_thai_text
from core.llm_client import LocalLLMClient, LocalLLMConnectionError

# Domain-aware Thai regulatory & cybersecurity phrases for FTS5 sub-tokenization
_THAI_DOMAIN_TERMS: tuple[str, ...] = (
    "ธนาคารแห่งประเทศไทย",
    "ธปท",
    "สกมช",
    "โครงสร้างพื้นฐานสำคัญทางสารสนเทศ",
    "โครงสร้างพื้นฐานสำคัญ",
    "ภัยคุกคามไซเบอร์",
    "แจ้งเหตุ",
    "รายงานเหตุ",
    "ผู้ให้บริการภายนอก",
    "ผู้ให้บริการคลาวด์",
    "คลาวด์",
    "ข้อมูลส่วนบุคคล",
    "คุ้มครองข้อมูล",
    "ควบคุมการเข้าถึง",
    "ยืนยันตัวตน",
    "หลายปัจจัย",
    "สองปัจจัย",
    "สิทธิพิเศษ",
    "เข้ารหัส",
    "กุญแจเข้ารหัส",
    "ถิ่นที่อยู่ข้อมูล",
    "ในประเทศไทย",
    "ทดสอบเจาะระบบ",
    "ช่องโหว่",
    "บันทึกจราจร",
    "เฝ้าระวัง",
    "สำรองข้อมูล",
    "แผนฉุกเฉิน",
    "ความต่อเนื่องทางธุรกิจ",
    "คณะกรรมการความเสี่ยง",
    "คณะกรรมการ",
    "ผู้บริหาร",
    "ฝ่ายกำกับดูแล",
    "ฝ่ายกฎหมาย",
    "ฝ่ายจัดซื้อ",
    "ชั่วโมง",
    "วันทำการ",
    "นาที",
    "ไตรมาส",
    "ประจำปี",
    "สัญญา",
    "ตรวจสอบ",
    "ทบทวน",
    "อนุมัติ",
    "กักกัน",
    "ความรุนแรง",
    "สาเหตุรากเหง้า",
    "ความเสี่ยง",
    "นโยบาย",
    "มาตรฐาน",
    "ขั้นตอนปฏิบัติ",
    "ต้อง",
    "ห้าม",
    "ควร",
)

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", re.I)
_THAI_RUN_RE = re.compile(r"[\u0e00-\u0e7f]+")
_MIXED_BOUNDARY_RE = re.compile(
    r"(?<=[\u0e00-\u0e7f])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])(?=[\u0e00-\u0e7f])"
)
_SAFE_FTS_TOKEN_RE = re.compile(r"^[a-z0-9_\u0e00-\u0e7f]+$")

_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "all",
        "any",
        "can",
        "its",
        "into",
        "over",
        "per",
        "via",
    }
)


@dataclass
class IndexedItem:
    """Active policy clause or process flow step stored in the hybrid search index."""

    vector_id: str
    item_type: str  # 'CLAUSE' | 'FLOW_STEP'
    item_id: str  # clause_id or step_id
    content_hash: str
    raw_text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SearchHit:
    """Single hybrid retrieval hit with RRF, FTS5, and semantic diagnostics."""

    vector_id: str
    item_type: str  # 'CLAUSE' | 'FLOW_STEP'
    item_id: str
    rrf_score: float
    fts_rank: int | None
    fts_score: float
    semantic_rank: int | None
    semantic_score: float
    semantic_backend: str  # 'ollama_embeddings' | 'tfidf_fallback'
    snippet: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def tokenize_thai_english(text: str, include_ngrams: bool = True) -> list[str]:
    """Tokenize bilingual Thai/English text cleanly for SQLite FTS5 and TF-IDF.

    - Preserves English acronyms & compound terms (e.g., BoT, NCSA, CII, Third-Party -> third, party, thirdparty)
    - Separates Thai/English/digit boundaries (e.g., '72ชั่วโมง' -> '72', 'ชั่วโมง')
    - Extracts Thai cybersecurity/regulatory lexicon terms
    - Generates overlapping Thai character 3-grams and 4-grams so SQLite FTS5
      `unicode61` matches continuous Thai text without needing external C tokenizers
    """
    normalized = normalize_thai_text(text).lower()
    if not normalized:
        return []

    spaced = _MIXED_BOUNDARY_RE.sub(" ", normalized)
    tokens: list[str] = []

    # 1. English words, acronyms, hyphenated terms, and numbers
    for m in _ASCII_WORD_RE.finditer(spaced):
        raw_tok = m.group(0).lower()
        parts = [p for p in re.split(r"[-_/.]+", raw_tok) if p]
        for part in parts:
            if len(part) >= 2 or part.isdigit():
                if part not in _EN_STOPWORDS:
                    tokens.append(part)
        if len(parts) > 1:
            joined = "".join(parts)
            if len(joined) >= 3:
                tokens.append(joined)

    # 2. Domain Thai lexicon terms present anywhere in normalized string
    for term in _THAI_DOMAIN_TERMS:
        if term in normalized:
            tokens.append(term)

    # 3. Thai runs + character n-grams for arbitrary Thai substring recall
    for run in _THAI_RUN_RE.findall(spaced):
        if len(run) >= 2:
            tokens.append(run)
        if include_ngrams and len(run) >= 3:
            # Cap extremely long continuous runs slightly to keep index lean
            trimmed = run[:120]
            for n in (3, 4):
                if len(trimmed) >= n:
                    for i in range(0, len(trimmed) - n + 1):
                        tokens.append(f"t{n}_{trimmed[i : i + n]}")

    return tokens


def build_fts_index_text(text: str) -> str:
    """Build space-delimited FTS5 token stream from raw Thai/English text."""
    tokens = tokenize_thai_english(text, include_ngrams=True)
    return " ".join(tokens)


def build_fts_match_query(query: str, max_tokens: int = 45) -> str:
    """Build a safe SQLite FTS5 OR-match expression from a bilingual query."""
    raw_tokens = tokenize_thai_english(query, include_ngrams=True)
    if not raw_tokens:
        return ""

    # Prioritize exact words, numbers, and Thai lexicon terms over character n-grams
    primary: list[str] = []
    ngrams: list[str] = []
    seen: set[str] = set()

    for tok in raw_tokens:
        if tok in seen or not _SAFE_FTS_TOKEN_RE.match(tok):
            continue
        seen.add(tok)
        if tok.startswith(("t3_", "t4_")):
            ngrams.append(tok)
        else:
            primary.append(tok)

    selected = primary[:max_tokens]
    remaining_slots = max(0, max_tokens - len(selected))
    if remaining_slots > 0:
        selected.extend(ngrams[:remaining_slots])

    if not selected:
        return ""
    return " OR ".join(f'"{tok}"' for tok in selected)


def _cosine_similarity_dense(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity between two dense float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return float(dot / (norm_a * norm_b))


def _tfidf_feature_counter(text: str) -> Counter[str]:
    """Build word + char n-gram feature counts for local offline TF-IDF cosine fallback."""
    tokens = tokenize_thai_english(text, include_ngrams=True)
    counts = Counter(tokens)
    # Also add ASCII char 4-grams for fuzzy English spelling / morphology matches
    ascii_clean = re.sub(r"[^a-z0-9 ]+", " ", normalize_thai_text(text).lower())
    for word in ascii_clean.split():
        if len(word) >= 4:
            for i in range(len(word) - 3):
                counts[f"c4_{word[i : i + 4]}"] += 1
    return counts


def _compute_tfidf_similarities(
    query: str,
    items: list[IndexedItem],
) -> dict[str, float]:
    """Compute deterministic local TF-IDF cosine similarity for all indexed items."""
    if not items or not query.strip():
        return {}

    q_counts = _tfidf_feature_counter(query)
    if not q_counts:
        return {}

    doc_counts: list[tuple[str, Counter[str]]] = []
    df: Counter[str] = Counter()
    for item in items:
        c = _tfidf_feature_counter(item.raw_text)
        doc_counts.append((item.vector_id, c))
        for term in c:
            df[term] += 1

    n_docs = len(items)
    idf: dict[str, float] = {
        term: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0 for term, freq in df.items()
    }

    # Query TF-IDF vector
    q_vec: dict[str, float] = {}
    q_norm_sq = 0.0
    for term, tf in q_counts.items():
        if term in idf:
            w = (1.0 + math.log(tf)) * idf[term]
            q_vec[term] = w
            q_norm_sq += w * w

    if q_norm_sq <= 1e-12:
        return {item.vector_id: 0.0 for item in items}
    q_norm = math.sqrt(q_norm_sq)

    scores: dict[str, float] = {}
    for vid, c in doc_counts:
        dot = 0.0
        d_norm_sq = 0.0
        for term, tf in c.items():
            w = (1.0 + math.log(tf)) * idf[term]
            d_norm_sq += w * w
            if term in q_vec:
                dot += w * q_vec[term]
        if d_norm_sq <= 1e-12 or dot <= 0.0:
            scores[vid] = 0.0
        else:
            scores[vid] = dot / (math.sqrt(d_norm_sq) * q_norm)

    return scores


class LocalHybridStore:
    """Local-first FTS5 + Semantic Embedding + RRF Hybrid Search Engine in SQLite."""

    def __init__(
        self,
        db_path: Path | str = DEFAULT_DB_PATH,
        llm_client: LocalLLMClient | None = None,
        rrf_k: int = 60,
    ) -> None:
        self.db_path = Path(db_path)
        self.llm_client = llm_client
        self.rrf_k = max(1, int(rrf_k))

    def _ensure_index_tables(self, conn: sqlite3.Connection) -> None:
        """Create auxiliary FTS5 and embedding cache tables inside data/regmap.db."""
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS regmap_search_fts USING fts5(
                vector_id UNINDEXED,
                item_type UNINDEXED,
                item_id UNINDEXED,
                fts_tokens,
                tokenize = 'unicode61'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS regmap_vector_cache (
                vector_id TEXT NOT NULL,
                model_name TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (vector_id, model_name)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS regmap_index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

    def _load_active_items(self, conn: sqlite3.Connection) -> list[IndexedItem]:
        """Load strictly ACTIVE policy_clauses and ACTIVE flow_steps from SQLite."""
        items: list[IndexedItem] = []

        # 1. ACTIVE policy clauses (exclude SUPERSEDED and DRAFT documents)
        clause_rows = conn.execute(
            """
            SELECT
                c.clause_id,
                c.doc_id,
                c.parent_section,
                c.clause_number,
                c.clause_text,
                c.page_number,
                c.keywords,
                d.doc_code,
                d.title AS doc_title,
                d.domain,
                d.doc_type,
                d.version AS doc_version,
                d.owner_unit
            FROM policy_clauses c
            JOIN documents d ON c.doc_id = d.doc_id
            WHERE d.status = 'ACTIVE'
            ORDER BY d.doc_code ASC, c.clause_number ASC
            """
        ).fetchall()

        for row in clause_rows:
            r = dict(row)
            vid = f"CLAUSE::{r['clause_id']}"
            raw_text = normalize_thai_text(
                " ".join(
                    str(part or "")
                    for part in (
                        r["doc_code"],
                        r["doc_title"],
                        r["domain"],
                        r["parent_section"],
                        f"ข้อ {r['clause_number']}",
                        r["clause_text"],
                        r["keywords"],
                    )
                )
            )
            chash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]
            items.append(
                IndexedItem(
                    vector_id=vid,
                    item_type="CLAUSE",
                    item_id=r["clause_id"],
                    content_hash=chash,
                    raw_text=raw_text,
                    metadata=r,
                )
            )

        # 2. ACTIVE flow steps (exclude SUPERSEDED and DRAFT flows and documents)
        step_rows = conn.execute(
            """
            SELECT
                s.step_id,
                s.flow_id,
                s.step_order,
                s.actor_role,
                s.action_desc,
                s.sla_timeframe,
                s.decision_condition,
                s.linked_clause_id,
                f.flow_name,
                f.mermaid_code,
                f.version AS flow_version,
                f.doc_id,
                d.doc_code,
                d.title AS doc_title,
                d.domain,
                d.owner_unit
            FROM flow_steps s
            JOIN process_flows f ON s.flow_id = f.flow_id
            JOIN documents d ON f.doc_id = d.doc_id
            WHERE f.status = 'ACTIVE' AND d.status = 'ACTIVE'
            ORDER BY f.flow_id ASC, s.step_order ASC
            """
        ).fetchall()

        for row in step_rows:
            r = dict(row)
            vid = f"FLOW_STEP::{r['step_id']}"
            raw_text = normalize_thai_text(
                " ".join(
                    str(part or "")
                    for part in (
                        r["flow_id"],
                        r["flow_name"],
                        r["doc_code"],
                        r["domain"],
                        f"Role: {r['actor_role'] or ''}",
                        r["action_desc"],
                        f"SLA: {r['sla_timeframe'] or ''}",
                        f"Decision: {r['decision_condition'] or ''}",
                        r["linked_clause_id"] or "",
                    )
                )
            )
            chash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]
            items.append(
                IndexedItem(
                    vector_id=vid,
                    item_type="FLOW_STEP",
                    item_id=r["step_id"],
                    content_hash=chash,
                    raw_text=raw_text,
                    metadata=r,
                )
            )

        return items

    @staticmethod
    def _corpus_fingerprint(items: list[IndexedItem]) -> str:
        digest = hashlib.sha256()
        for item in items:
            digest.update(f"{item.vector_id}:{item.content_hash}\n".encode("utf-8"))
        return digest.hexdigest()[:24]

    def rebuild_index(self) -> dict[str, Any]:
        """Rebuild the SQLite FTS5 index exclusively from ACTIVE clauses and flow steps."""
        with get_connection(self.db_path) as conn:
            self._ensure_index_tables(conn)
            items = self._load_active_items(conn)
            fingerprint = self._corpus_fingerprint(items)

            # Clear old FTS5 rows so no SUPERSEDED items can ever leak
            conn.execute("DELETE FROM regmap_search_fts")

            # Reset vector_id on inactive rows, populate on active rows
            conn.execute(
                """
                UPDATE policy_clauses
                SET vector_id = NULL
                WHERE doc_id IN (SELECT doc_id FROM documents WHERE status != 'ACTIVE')
                """
            )
            conn.execute(
                """
                UPDATE flow_steps
                SET vector_id = NULL
                WHERE flow_id IN (
                    SELECT f.flow_id
                    FROM process_flows f
                    JOIN documents d ON f.doc_id = d.doc_id
                    WHERE f.status != 'ACTIVE' OR d.status != 'ACTIVE'
                )
                """
            )

            clause_count = 0
            flow_step_count = 0
            active_vids: set[str] = set()

            for item in items:
                active_vids.add(item.vector_id)
                fts_tokens = build_fts_index_text(item.raw_text)
                conn.execute(
                    """
                    INSERT INTO regmap_search_fts (vector_id, item_type, item_id, fts_tokens)
                    VALUES (?, ?, ?, ?)
                    """,
                    (item.vector_id, item.item_type, item.item_id, fts_tokens),
                )
                if item.item_type == "CLAUSE":
                    clause_count += 1
                    conn.execute(
                        "UPDATE policy_clauses SET vector_id = ? WHERE clause_id = ?",
                        (item.vector_id, item.item_id),
                    )
                else:
                    flow_step_count += 1
                    conn.execute(
                        "UPDATE flow_steps SET vector_id = ? WHERE step_id = ?",
                        (item.vector_id, item.item_id),
                    )

            # Prune stale cached vectors for superseded/removed records
            if active_vids:
                placeholders = ",".join("?" for _ in active_vids)
                conn.execute(
                    f"DELETE FROM regmap_vector_cache WHERE vector_id NOT IN ({placeholders})",
                    tuple(active_vids),
                )
            else:
                conn.execute("DELETE FROM regmap_vector_cache")

            conn.execute(
                """
                INSERT INTO regmap_index_meta (key, value) VALUES ('corpus_fingerprint', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (fingerprint,),
            )

        return {
            "active_clauses_indexed": clause_count,
            "active_flow_steps_indexed": flow_step_count,
            "total_indexed": clause_count + flow_step_count,
            "corpus_fingerprint": fingerprint,
        }

    def ensure_index(self) -> list[IndexedItem]:
        """Ensure the FTS5 index is synchronized with current ACTIVE DB records."""
        with get_connection(self.db_path) as conn:
            self._ensure_index_tables(conn)
            items = self._load_active_items(conn)
            fingerprint = self._corpus_fingerprint(items)
            row = conn.execute(
                "SELECT value FROM regmap_index_meta WHERE key = 'corpus_fingerprint'"
            ).fetchone()
            fts_count = conn.execute("SELECT COUNT(*) FROM regmap_search_fts").fetchone()[0]
            needs_rebuild = (
                row is None
                or row["value"] != fingerprint
                or fts_count != len(items)
            )

        if needs_rebuild:
            self.rebuild_index()

        return items

    def get_index_stats(self) -> dict[str, Any]:
        """Return counts of currently indexed ACTIVE clauses, flow steps, and cached embeddings."""
        items = self.ensure_index()
        with get_connection(self.db_path) as conn:
            cached_vectors = conn.execute(
                "SELECT COUNT(*) FROM regmap_vector_cache"
            ).fetchone()[0]
        return {
            "active_clauses_indexed": sum(1 for i in items if i.item_type == "CLAUSE"),
            "active_flow_steps_indexed": sum(1 for i in items if i.item_type == "FLOW_STEP"),
            "total_indexed": len(items),
            "cached_embeddings": cached_vectors,
        }

    def _fts_search(
        self,
        query: str,
        item_type: str | None = None,
        limit: int = 30,
    ) -> list[tuple[str, float]]:
        """Run SQLite FTS5 keyword search returning [(vector_id, positive_bm25_relevance)]."""
        match_expr = build_fts_match_query(query)
        if not match_expr:
            return []

        sql = """
            SELECT vector_id, bm25(regmap_search_fts) AS bm25_rank
            FROM regmap_search_fts
            WHERE regmap_search_fts MATCH ?
        """
        params: list[Any] = [match_expr]
        if item_type:
            sql += " AND item_type = ?"
            params.append(item_type)
        sql += " ORDER BY bm25_rank ASC LIMIT ?"
        params.append(limit)

        with get_connection(self.db_path) as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []

        # SQLite bm25() returns more negative values for better matches; invert to positive score
        return [(row["vector_id"], float(-row["bm25_rank"])) for row in rows]

    def _semantic_search(
        self,
        query: str,
        items: list[IndexedItem],
        use_ollama_embeddings: bool = True,
    ) -> tuple[dict[str, float], str]:
        """Compute semantic similarity using local Ollama embeddings with TF-IDF fallback."""
        if not items or not query.strip():
            return {}, "tfidf_fallback"

        if use_ollama_embeddings and self.llm_client is not None:
            model_name = self.llm_client.embedding_model
            try:
                cached: dict[str, tuple[str, list[float]]] = {}
                with get_connection(self.db_path) as conn:
                    self._ensure_index_tables(conn)
                    rows = conn.execute(
                        """
                        SELECT vector_id, content_hash, embedding_json
                        FROM regmap_vector_cache
                        WHERE model_name = ?
                        """,
                        (model_name,),
                    ).fetchall()
                    for r in rows:
                        cached[r["vector_id"]] = (
                            r["content_hash"],
                            json.loads(r["embedding_json"]),
                        )

                missing_items = [
                    item
                    for item in items
                    if item.vector_id not in cached
                    or cached[item.vector_id][0] != item.content_hash
                ]

                # Embed query + any missing/updated active items
                texts_to_embed = [normalize_thai_text(query)] + [
                    item.raw_text for item in missing_items
                ]
                embedded = self.llm_client.embed_texts(texts_to_embed, model=model_name)
                query_vec = embedded[0]
                new_vecs = embedded[1:]

                if missing_items:
                    with get_connection(self.db_path) as conn:
                        for item, vec in zip(missing_items, new_vecs):
                            cached[item.vector_id] = (item.content_hash, vec)
                            conn.execute(
                                """
                                INSERT INTO regmap_vector_cache (
                                    vector_id, model_name, content_hash, embedding_json
                                ) VALUES (?, ?, ?, ?)
                                ON CONFLICT(vector_id, model_name) DO UPDATE SET
                                    content_hash = excluded.content_hash,
                                    embedding_json = excluded.embedding_json,
                                    updated_at = CURRENT_TIMESTAMP
                                """,
                                (
                                    item.vector_id,
                                    model_name,
                                    item.content_hash,
                                    json.dumps(vec),
                                ),
                            )

                scores: dict[str, float] = {}
                for item in items:
                    vec = cached[item.vector_id][1]
                    sim = _cosine_similarity_dense(query_vec, vec)
                    scores[item.vector_id] = max(0.0, sim)
                return scores, "ollama_embeddings"
            except LocalLLMConnectionError:
                pass

        return _compute_tfidf_similarities(query, items), "tfidf_fallback"

    def search(
        self,
        query: str,
        top_k: int = 5,
        item_type: str | None = None,
        use_ollama_embeddings: bool = True,
    ) -> list[SearchHit]:
        """Run Hybrid Retrieval (FTS5 + Semantic Embeddings/TF-IDF combined via RRF).

        Args:
            query: Regulatory obligation text or bilingual search query.
            top_k: Maximum number of ranked hits to return.
            item_type: Optional filter: 'CLAUSE', 'FLOW_STEP', or None for both.
            use_ollama_embeddings: Attempt local Ollama embeddings before TF-IDF fallback.

        Returns:
            Ranked list of SearchHit objects strictly from ACTIVE records.
        """
        all_items = self.ensure_index()
        filtered_items = (
            [i for i in all_items if i.item_type == item_type]
            if item_type
            else all_items
        )
        if not filtered_items or not query.strip():
            return []

        item_map = {item.vector_id: item for item in filtered_items}

        # 1. Keyword FTS5 ranking
        fts_results = self._fts_search(
            query,
            item_type=item_type,
            limit=max(25, top_k * 5),
        )
        fts_rank_map: dict[str, int] = {}
        fts_score_map: dict[str, float] = {}
        for rank, (vid, score) in enumerate(fts_results, start=1):
            if vid in item_map:
                fts_rank_map[vid] = rank
                fts_score_map[vid] = score

        # 2. Semantic ranking (Ollama embeddings or local TF-IDF fallback)
        sem_scores, sem_backend = self._semantic_search(
            query,
            filtered_items,
            use_ollama_embeddings=use_ollama_embeddings,
        )
        sem_sorted = sorted(
            [(vid, sc) for vid, sc in sem_scores.items() if sc > 0.0],
            key=lambda x: x[1],
            reverse=True,
        )
        sem_rank_map: dict[str, int] = {
            vid: rank for rank, (vid, _) in enumerate(sem_sorted, start=1)
        }

        # 3. Reciprocal Rank Fusion (RRF)
        candidate_vids = set(fts_rank_map.keys()) | set(sem_rank_map.keys())
        hits: list[SearchHit] = []
        for vid in candidate_vids:
            item = item_map[vid]
            f_rank = fts_rank_map.get(vid)
            s_rank = sem_rank_map.get(vid)

            rrf = 0.0
            if f_rank is not None:
                rrf += 1.0 / (self.rrf_k + f_rank)
            if s_rank is not None:
                rrf += 1.0 / (self.rrf_k + s_rank)

            if item.item_type == "CLAUSE":
                snippet = str(item.metadata.get("clause_text") or "")[:260]
            else:
                role = item.metadata.get("actor_role") or "-"
                sla = item.metadata.get("sla_timeframe") or "-"
                action = item.metadata.get("action_desc") or ""
                cond = item.metadata.get("decision_condition") or ""
                snippet = f"[{role}] {action} (SLA: {sla})" + (
                    f" | Condition: {cond}" if cond else ""
                )

            hits.append(
                SearchHit(
                    vector_id=vid,
                    item_type=item.item_type,
                    item_id=item.item_id,
                    rrf_score=round(rrf, 6),
                    fts_rank=f_rank,
                    fts_score=round(fts_score_map.get(vid, 0.0), 4),
                    semantic_rank=s_rank,
                    semantic_score=round(sem_scores.get(vid, 0.0), 4),
                    semantic_backend=sem_backend,
                    snippet=snippet[:300],
                    metadata=item.metadata,
                )
            )

        hits.sort(
            key=lambda h: (h.rrf_score, h.semantic_score, h.fts_score),
            reverse=True,
        )
        return hits[: max(1, int(top_k))]

    def search_dual(
        self,
        query: str,
        top_k_clauses: int = 4,
        top_k_flow_steps: int = 4,
        use_ollama_embeddings: bool = True,
    ) -> dict[str, list[SearchHit]]:
        """Retrieve Top-K ACTIVE Policy Clauses and Top-K ACTIVE Flow Steps simultaneously."""
        return {
            "clauses": self.search(
                query,
                top_k=top_k_clauses,
                item_type="CLAUSE",
                use_ollama_embeddings=use_ollama_embeddings,
            ),
            "flow_steps": self.search(
                query,
                top_k=top_k_flow_steps,
                item_type="FLOW_STEP",
                use_ollama_embeddings=use_ollama_embeddings,
            ),
        }
