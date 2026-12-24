"""SQLite database initialization, immutable versioning, and query helpers for RegMap.

Strictly follows schema.sql as the single source of truth and enforces local-first
storage in data/regmap.db.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "schema.sql"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "regmap.db"

# Thai Unicode character classes for normalization
_THAI_CONSONANTS = "\u0e01-\u0e2e"
_THAI_UPPER_LOWER_VOWELS = "\u0e31\u0e34-\u0e3a\u0e47"
_THAI_TONE_MARKS = "\u0e48\u0e49\u0e4a\u0e4b"
_THAI_COMBINING = "\u0e31\u0e34-\u0e3a\u0e47-\u0e4e"
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
_DECOMPOSED_SARA_AM_RE = re.compile(f"\u0e4d\\s*([{_THAI_TONE_MARKS}]?)\\s*\u0e32")
_TONE_BEFORE_NIKHAHIT_RE = re.compile(f"([{_THAI_TONE_MARKS}])\\s*\u0e4d\\s*\u0e32")
_SWAPPED_TONE_VOWEL_RE = re.compile(
    f"([{_THAI_TONE_MARKS}])([{_THAI_UPPER_LOWER_VOWELS}])"
)
_SPACE_BEFORE_COMBINING_RE = re.compile(
    f"([{_THAI_CONSONANTS}])[ \t]+([{_THAI_COMBINING}\u0e33])"
)
_DUPLICATE_COMBINING_RE = re.compile(f"([{_THAI_COMBINING}])\\1+")


def normalize_thai_text(text: str | None) -> str:
    """Normalize Thai text, including sara-am decomposition, combining marks, and whitespace.

    Ensures decomposed sequences such as nikhahit + sara aa (ํ + า) are unified
    into sara-am (ำ) so Thai search and parsing behave consistently.
    """
    if not text:
        return ""
    normalized = unicodedata.normalize("NFC", text)
    normalized = normalized.replace("\u00a0", " ")
    # Remove invisible zero-width characters commonly copied from PDFs/Word docs
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    # Normalize tone mark + nikhahit + sara aa -> tone mark + sara am
    normalized = _TONE_BEFORE_NIKHAHIT_RE.sub("\\1\u0e33", normalized)
    # Normalize nikhahit + optional tone mark + sara aa -> optional tone mark + sara am
    normalized = _DECOMPOSED_SARA_AM_RE.sub("\\1\u0e33", normalized)
    # Fix tone marks placed before upper/lower Thai vowels
    normalized = _SWAPPED_TONE_VOWEL_RE.sub("\\2\\1", normalized)
    # Remove stray spaces inserted between consonants and combining marks
    normalized = _SPACE_BEFORE_COMBINING_RE.sub("\\1\\2", normalized)
    # Collapse duplicated consecutive combining marks
    normalized = _DUPLICATE_COMBINING_RE.sub("\\1", normalized)
    # Collapse excess spaces while preserving intentional newlines
    normalized = re.sub(r"[ \t]+", " ", normalized).strip()
    return normalized


@contextmanager
def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a local SQLite connection with foreign keys enabled and Row factory."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str = DEFAULT_DB_PATH, reset: bool = False) -> Path:
    """Initialize data/regmap.db strictly from schema.sql.

    Args:
        db_path: Path to the SQLite database file.
        reset: If True, deletes any existing database file before recreating schema.

    Returns:
        Path to the initialized SQLite database.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if reset and path.exists():
        path.unlink()

    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Schema source of truth not found: {SCHEMA_PATH}")

    with get_connection(path) as conn:
        existing = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
        ).fetchone()
        if existing is None:
            schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
            conn.executescript(schema_sql)

    return path


def log_audit_event(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str,
    change_summary: str,
) -> None:
    """Insert an immutable audit trail record into audit_logs."""
    conn.execute(
        """
        INSERT INTO audit_logs (entity_type, entity_id, action, actor, change_summary)
        VALUES (?, ?, ?, ?, ?)
        """,
        (entity_type, entity_id, action, actor, change_summary),
    )


def supersede_and_insert_document(
    conn: sqlite3.Connection,
    doc_data: dict[str, Any],
    actor: str = "system",
) -> str:
    """Insert a new document version using strict Immutable Versioning.

    If an ACTIVE document with the same doc_code exists, it is never overwritten;
    instead its status is updated to SUPERSEDED and an audit log is written before
    inserting the new ACTIVE version.
    """
    doc_code = doc_data["doc_code"]
    new_doc_id = doc_data["doc_id"]
    new_status = doc_data.get("status", "ACTIVE")

    if new_status == "ACTIVE":
        active_rows = conn.execute(
            "SELECT doc_id, version FROM documents WHERE doc_code = ? AND status = 'ACTIVE'",
            (doc_code,),
        ).fetchall()
        for row in active_rows:
            conn.execute(
                "UPDATE documents SET status = 'SUPERSEDED' WHERE doc_id = ?",
                (row["doc_id"],),
            )
            log_audit_event(
                conn,
                entity_type="DOCUMENT",
                entity_id=row["doc_id"],
                action="SUPERSEDE_VERSION",
                actor=actor,
                change_summary=(
                    f"Superseded {row['doc_id']} (v{row['version']}) "
                    f"with {new_doc_id} (v{doc_data['version']})."
                ),
            )

    conn.execute(
        """
        INSERT INTO documents (
            doc_id, doc_code, title, domain, doc_type, version,
            status, owner_unit, effective_date, next_review_date
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_doc_id,
            doc_code,
            normalize_thai_text(doc_data["title"]),
            doc_data["domain"],
            doc_data["doc_type"],
            doc_data["version"],
            new_status,
            doc_data.get("owner_unit"),
            doc_data.get("effective_date"),
            doc_data.get("next_review_date"),
        ),
    )
    return new_doc_id


def _extract_flow_code(flow_id: str) -> str | None:
    """Extract base flow code prefix (e.g. 'FLW-IR-01' from 'FLW-IR-01-v2.0')."""
    m = re.match(r"^(.+?)-v\d+(?:\.\d+)*$", flow_id.strip(), re.I)
    return m.group(1) if m else None


def supersede_and_insert_flow(
    conn: sqlite3.Connection,
    flow_data: dict[str, Any],
    actor: str = "system",
) -> str:
    """Insert a new process flow version using strict Immutable Versioning.

    Existing ACTIVE flows with the same flow_name OR matching base flow code
    prefix (e.g., FLW-IR-01-v1.0 when inserting FLW-IR-01-v2.0) are marked
    SUPERSEDED rather than overwritten, with an audit log recorded.
    """
    flow_name = normalize_thai_text(flow_data["flow_name"])
    new_flow_id = flow_data["flow_id"]
    new_status = flow_data.get("status", "ACTIVE")
    flow_code = flow_data.get("flow_code") or _extract_flow_code(new_flow_id)

    if new_status == "ACTIVE":
        if flow_code:
            active_rows = conn.execute(
                """
                SELECT flow_id, version FROM process_flows
                WHERE status = 'ACTIVE' AND (flow_name = ? OR flow_id LIKE ?)
                """,
                (flow_name, f"{flow_code}-v%"),
            ).fetchall()
        else:
            active_rows = conn.execute(
                "SELECT flow_id, version FROM process_flows WHERE flow_name = ? AND status = 'ACTIVE'",
                (flow_name,),
            ).fetchall()

        seen_ids: set[str] = set()
        for row in active_rows:
            if row["flow_id"] in seen_ids:
                continue
            seen_ids.add(row["flow_id"])
            conn.execute(
                "UPDATE process_flows SET status = 'SUPERSEDED' WHERE flow_id = ?",
                (row["flow_id"],),
            )
            log_audit_event(
                conn,
                entity_type="FLOW",
                entity_id=row["flow_id"],
                action="SUPERSEDE_VERSION",
                actor=actor,
                change_summary=(
                    f"Superseded flow {row['flow_id']} (v{row['version']}) "
                    f"with {new_flow_id} (v{flow_data['version']})."
                ),
            )

    conn.execute(
        """
        INSERT INTO process_flows (
            flow_id, doc_id, flow_name, mermaid_code,
            source_image_path, version, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_flow_id,
            flow_data["doc_id"],
            flow_name,
            flow_data["mermaid_code"],
            flow_data.get("source_image_path"),
            flow_data["version"],
            new_status,
        ),
    )
    return new_flow_id


def save_verified_policy(
    doc_code: str,
    title: str,
    domain: str,
    doc_type: str,
    version: str,
    clauses: list[dict[str, Any]],
    owner_unit: str | None = None,
    effective_date: str | None = None,
    next_review_date: str | None = None,
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Persist a human-verified policy document and its clauses using Immutable Versioning.

    Marks any existing ACTIVE document sharing `doc_code` as SUPERSEDED (logging
    SUPERSEDE_VERSION), inserts the new ACTIVE document + clauses, and writes an
    INGEST_POLICY audit log entry.
    """
    clean_code = doc_code.strip().upper()
    clean_version = version.strip().lstrip("vV")
    clean_title = normalize_thai_text(title)
    clean_domain = domain.strip()
    clean_doc_type = doc_type.strip().upper()

    if not clean_code:
        raise ValueError("doc_code is required.")
    if not clean_title:
        raise ValueError("Policy title is required.")
    if not clean_version:
        raise ValueError("Policy version is required.")
    if clean_doc_type not in ("POLICY", "STANDARD", "PROCEDURE", "GUIDELINE"):
        raise ValueError(f"Invalid doc_type: {clean_doc_type}")

    valid_clauses = [
        c for c in clauses if normalize_thai_text(str(c.get("clause_text") or ""))
    ]
    if not valid_clauses:
        raise ValueError("At least one non-empty policy clause is required.")

    new_doc_id = f"{clean_code}-v{clean_version}"

    with get_connection(db_path) as conn:
        exists = conn.execute(
            "SELECT doc_id, status FROM documents WHERE doc_id = ?",
            (new_doc_id,),
        ).fetchone()
        if exists is not None:
            raise ValueError(
                f"Document version '{new_doc_id}' already exists (status={exists['status']}). "
                "Immutable Versioning forbids overwriting existing versions — please increment the version."
            )

        prev_active = [
            row["doc_id"]
            for row in conn.execute(
                "SELECT doc_id FROM documents WHERE doc_code = ? AND status = 'ACTIVE'",
                (clean_code,),
            ).fetchall()
        ]

        supersede_and_insert_document(
            conn,
            {
                "doc_id": new_doc_id,
                "doc_code": clean_code,
                "title": clean_title,
                "domain": clean_domain or "InfoSec",
                "doc_type": clean_doc_type,
                "version": clean_version,
                "status": "ACTIVE",
                "owner_unit": (owner_unit or "").strip() or None,
                "effective_date": (effective_date or "").strip() or None,
                "next_review_date": (next_review_date or "").strip() or None,
            },
            actor=actor,
        )

        used_clause_ids: set[str] = set()
        for idx, clause in enumerate(valid_clauses, start=1):
            c_num = normalize_thai_text(str(clause.get("clause_number") or str(idx)))
            safe_num = re.sub(r"[^A-Za-z0-9.]+", "_", c_num).strip("_") or f"{idx:02d}"
            candidate_id = f"{new_doc_id}-C{safe_num}"
            if candidate_id in used_clause_ids:
                candidate_id = f"{new_doc_id}-C{safe_num}-{idx:02d}"
            used_clause_ids.add(candidate_id)

            raw_page = clause.get("page_number")
            try:
                page_num = int(raw_page) if raw_page not in (None, "") else 1
            except (TypeError, ValueError):
                page_num = 1

            conn.execute(
                """
                INSERT INTO policy_clauses (
                    clause_id, doc_id, parent_section, clause_number,
                    clause_text, page_number, keywords
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate_id,
                    new_doc_id,
                    normalize_thai_text(str(clause.get("parent_section") or "")) or None,
                    c_num,
                    normalize_thai_text(str(clause.get("clause_text") or "")),
                    page_num,
                    normalize_thai_text(str(clause.get("keywords") or "")) or None,
                ),
            )

        superseded_note = (
            f" (superseded {', '.join(prev_active)})" if prev_active else " (initial version)"
        )
        log_audit_event(
            conn,
            entity_type="DOCUMENT",
            entity_id=new_doc_id,
            action="INGEST_POLICY",
            actor=actor,
            change_summary=(
                f"Ingested verified policy {new_doc_id} ({clean_domain}) with "
                f"{len(valid_clauses)} clause(s){superseded_note}."
            ),
        )

    return {
        "doc_id": new_doc_id,
        "doc_code": clean_code,
        "version": clean_version,
        "clause_count": len(valid_clauses),
        "superseded_doc_ids": prev_active,
    }


def save_verified_flow(
    flow_code: str,
    doc_id: str,
    flow_name: str,
    version: str,
    mermaid_code: str,
    steps: list[dict[str, Any]],
    source_image_bytes: bytes | None = None,
    source_image_path: str | None = None,
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Persist a human-verified process flowchart and its steps using Immutable Versioning.

    Marks any existing ACTIVE flow with the same `flow_code` prefix or `flow_name`
    as SUPERSEDED (logging SUPERSEDE_VERSION), inserts the new ACTIVE flow + steps,
    and writes an INGEST_FLOW audit log entry.
    """
    clean_code = flow_code.strip().upper()
    clean_version = version.strip().lstrip("vV")
    clean_name = normalize_thai_text(flow_name)
    clean_mermaid = mermaid_code.strip()

    if not clean_code:
        raise ValueError("flow_code is required.")
    if not clean_name:
        raise ValueError("flow_name is required.")
    if not clean_version:
        raise ValueError("Flow version is required.")
    if not clean_mermaid:
        raise ValueError("Mermaid diagram code is required.")

    new_flow_id = f"{clean_code}-v{clean_version}"

    saved_image_rel_path = source_image_path
    if source_image_bytes and not saved_image_rel_path:
        db_dir = Path(db_path).resolve().parent
        assets_dir = db_dir / "flow_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        safe_fname = re.sub(r"[^A-Za-z0-9._-]", "_", new_flow_id) + ".png"
        asset_file = assets_dir / safe_fname
        asset_file.write_bytes(source_image_bytes)
        try:
            saved_image_rel_path = str(asset_file.relative_to(PROJECT_ROOT))
        except ValueError:
            saved_image_rel_path = str(asset_file)

    valid_steps = [
        s for s in steps if normalize_thai_text(str(s.get("action_desc") or ""))
    ]

    with get_connection(db_path) as conn:
        parent_doc = conn.execute(
            "SELECT doc_id FROM documents WHERE doc_id = ?",
            (doc_id,),
        ).fetchone()
        if parent_doc is None:
            raise ValueError(f"Parent document '{doc_id}' not found in documents table.")

        exists = conn.execute(
            "SELECT flow_id, status FROM process_flows WHERE flow_id = ?",
            (new_flow_id,),
        ).fetchone()
        if exists is not None:
            raise ValueError(
                f"Flow version '{new_flow_id}' already exists (status={exists['status']}). "
                "Immutable Versioning forbids overwriting existing versions — please increment the version."
            )

        prev_active = [
            row["flow_id"]
            for row in conn.execute(
                """
                SELECT flow_id FROM process_flows
                WHERE status = 'ACTIVE' AND (flow_name = ? OR flow_id LIKE ?)
                """,
                (clean_name, f"{clean_code}-v%"),
            ).fetchall()
        ]

        supersede_and_insert_flow(
            conn,
            {
                "flow_id": new_flow_id,
                "flow_code": clean_code,
                "doc_id": doc_id,
                "flow_name": clean_name,
                "mermaid_code": clean_mermaid,
                "source_image_path": saved_image_rel_path,
                "version": clean_version,
                "status": "ACTIVE",
            },
            actor=actor,
        )

        # Fetch valid clause_ids for FK safety on linked_clause_id
        known_clauses = {
            row["clause_id"]
            for row in conn.execute("SELECT clause_id FROM policy_clauses").fetchall()
        }

        for idx, step in enumerate(valid_steps, start=1):
            try:
                order_val = int(step.get("step_order") or idx)
            except (TypeError, ValueError):
                order_val = idx

            step_id = f"{new_flow_id}-S{idx:02d}"
            raw_linked = str(step.get("linked_clause_id") or "").strip()
            linked_clause = raw_linked if raw_linked in known_clauses else None

            conn.execute(
                """
                INSERT INTO flow_steps (
                    step_id, flow_id, step_order, actor_role, action_desc,
                    sla_timeframe, decision_condition, linked_clause_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    step_id,
                    new_flow_id,
                    order_val,
                    normalize_thai_text(str(step.get("actor_role") or "")) or None,
                    normalize_thai_text(str(step.get("action_desc") or "")),
                    normalize_thai_text(str(step.get("sla_timeframe") or "")) or None,
                    normalize_thai_text(str(step.get("decision_condition") or "")) or None,
                    linked_clause,
                ),
            )

        superseded_note = (
            f" (superseded {', '.join(prev_active)})" if prev_active else " (initial version)"
        )
        log_audit_event(
            conn,
            entity_type="FLOW",
            entity_id=new_flow_id,
            action="INGEST_FLOW",
            actor=actor,
            change_summary=(
                f"Ingested verified flowchart {new_flow_id} linked to {doc_id} "
                f"with {len(valid_steps)} step(s){superseded_note}."
            ),
        )

    return {
        "flow_id": new_flow_id,
        "flow_code": clean_code,
        "version": clean_version,
        "step_count": len(valid_steps),
        "superseded_flow_ids": prev_active,
        "source_image_path": saved_image_rel_path,
    }


def get_database_summary(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Return high-level counts and metadata for the sidebar and dashboard."""
    with get_connection(db_path) as conn:
        active_docs = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE status = 'ACTIVE'"
        ).fetchone()[0]
        superseded_docs = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE status = 'SUPERSEDED'"
        ).fetchone()[0]
        active_clauses = conn.execute(
            """
            SELECT COUNT(*)
            FROM policy_clauses c
            JOIN documents d ON c.doc_id = d.doc_id
            WHERE d.status = 'ACTIVE'
            """
        ).fetchone()[0]
        active_flows = conn.execute(
            "SELECT COUNT(*) FROM process_flows WHERE status = 'ACTIVE'"
        ).fetchone()[0]
        superseded_flows = conn.execute(
            "SELECT COUNT(*) FROM process_flows WHERE status = 'SUPERSEDED'"
        ).fetchone()[0]
        flow_steps = conn.execute(
            """
            SELECT COUNT(*)
            FROM flow_steps s
            JOIN process_flows f ON s.flow_id = f.flow_id
            WHERE f.status = 'ACTIVE'
            """
        ).fetchone()[0]
        reg_sources = conn.execute("SELECT COUNT(*) FROM reg_sources").fetchone()[0]
        obligations = conn.execute("SELECT COUNT(*) FROM reg_obligations").fetchone()[0]
        mappings = conn.execute("SELECT COUNT(*) FROM compliance_mappings").fetchone()[0]
        verified_mappings = conn.execute(
            "SELECT COUNT(*) FROM compliance_mappings WHERE human_verified = 1"
        ).fetchone()[0]
        last_audit = conn.execute(
            "SELECT MAX(created_at) FROM audit_logs"
        ).fetchone()[0]

    return {
        "active_documents": active_docs,
        "superseded_documents": superseded_docs,
        "active_clauses": active_clauses,
        "active_flows": active_flows,
        "superseded_flows": superseded_flows,
        "flow_steps": flow_steps,
        "reg_sources": reg_sources,
        "obligations": obligations,
        "mappings": mappings,
        "verified_mappings": verified_mappings,
        "last_audit_at": last_audit,
    }


def get_documents(
    db_path: Path | str = DEFAULT_DB_PATH,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch documents optionally filtered by status, ordered by next review date."""
    query = """
        SELECT
            d.*,
            (SELECT COUNT(*) FROM policy_clauses c WHERE c.doc_id = d.doc_id) AS clause_count
        FROM documents d
    """
    params: list[Any] = []
    if status:
        query += " WHERE d.status = ?"
        params.append(status)
    query += " ORDER BY d.next_review_date ASC, d.doc_code ASC, d.version DESC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_clauses(
    db_path: Path | str = DEFAULT_DB_PATH,
    doc_id: str | None = None,
    domain: str | None = None,
    status: str | None = "ACTIVE",
    search_query: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch policy clauses joined with document metadata and optional Thai-normalized search."""
    query = """
        SELECT
            c.clause_id,
            c.doc_id,
            d.doc_code,
            d.title AS doc_title,
            d.domain,
            d.version AS doc_version,
            d.status AS doc_status,
            d.owner_unit,
            c.parent_section,
            c.clause_number,
            c.clause_text,
            c.page_number,
            c.keywords
        FROM policy_clauses c
        JOIN documents d ON c.doc_id = d.doc_id
        WHERE 1 = 1
    """
    params: list[Any] = []
    if status:
        query += " AND d.status = ?"
        params.append(status)
    if doc_id:
        query += " AND c.doc_id = ?"
        params.append(doc_id)
    if domain:
        query += " AND d.domain = ?"
        params.append(domain)

    query += " ORDER BY d.doc_code ASC, c.clause_number ASC"

    with get_connection(db_path) as conn:
        rows = [dict(row) for row in conn.execute(query, params).fetchall()]

    if search_query and search_query.strip():
        needle = normalize_thai_text(search_query).lower()
        filtered: list[dict[str, Any]] = []
        for row in rows:
            haystack = " ".join(
                str(row.get(field) or "")
                for field in (
                    "clause_id",
                    "doc_code",
                    "doc_title",
                    "domain",
                    "parent_section",
                    "clause_number",
                    "clause_text",
                    "keywords",
                )
            )
            if needle in normalize_thai_text(haystack).lower():
                filtered.append(row)
        return filtered

    return rows


def get_process_flows(
    db_path: Path | str = DEFAULT_DB_PATH,
    status: str | None = "ACTIVE",
) -> list[dict[str, Any]]:
    """Fetch process flows joined with their parent document metadata."""
    query = """
        SELECT
            f.*,
            d.doc_code,
            d.title AS doc_title,
            d.domain,
            d.owner_unit
        FROM process_flows f
        JOIN documents d ON f.doc_id = d.doc_id
    """
    params: list[Any] = []
    if status:
        query += " WHERE f.status = ?"
        params.append(status)
    query += " ORDER BY f.flow_id ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_flow_steps(
    db_path: Path | str = DEFAULT_DB_PATH,
    flow_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch ordered flow steps for a flowchart with linked clause context."""
    query = """
        SELECT
            s.step_id,
            s.flow_id,
            s.step_order,
            s.actor_role,
            s.action_desc,
            s.sla_timeframe,
            s.decision_condition,
            s.linked_clause_id,
            c.clause_number AS linked_clause_number,
            c.parent_section AS linked_clause_section,
            c.clause_text AS linked_clause_text
        FROM flow_steps s
        LEFT JOIN policy_clauses c ON s.linked_clause_id = c.clause_id
    """
    params: list[Any] = []
    if flow_id:
        query += " WHERE s.flow_id = ?"
        params.append(flow_id)
    query += " ORDER BY s.flow_id ASC, s.step_order ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_authorities(db_path: Path | str = DEFAULT_DB_PATH) -> list[str]:
    """Return distinct regulatory authorities present in reg_sources."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT authority FROM reg_sources ORDER BY authority ASC"
        ).fetchall()
    return [row["authority"] for row in rows]


def get_compliance_mappings(
    db_path: Path | str = DEFAULT_DB_PATH,
    authority: str | None = None,
    gap_statuses: list[str] | None = None,
    verified_filter: str | None = None,
    target_type: str | None = None,
    reg_source_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch denormalized compliance mappings joined with regulations, clauses, and flow steps."""
    query = """
        SELECT
            m.mapping_id,
            m.obligation_id,
            rs.reg_source_id,
            rs.authority,
            rs.ref_number AS reg_ref_number,
            rs.title AS reg_title,
            rs.published_date AS reg_published_date,
            rs.effective_date AS reg_effective_date,
            rs.compliance_deadline,
            ro.section_ref,
            ro.obligation_text,
            ro.requirement_level,
            ro.expected_sla,
            ro.domain_tag,
            m.target_type,
            m.target_id,
            CASE
                WHEN m.target_type = 'CLAUSE' THEN cd.doc_code || ' §' || pc.clause_number
                WHEN m.target_type = 'FLOW_STEP' THEN pf.flow_id || ' Step ' || fs.step_order
                ELSE 'Unmapped (New Section Needed)'
            END AS target_label,
            COALESCE(cd.doc_id, fd.doc_id) AS target_doc_id,
            COALESCE(cd.doc_code, fd.doc_code) AS target_doc_code,
            COALESCE(cd.title, fd.title) AS target_doc_title,
            COALESCE(cd.domain, fd.domain, ro.domain_tag) AS policy_domain,
            pc.parent_section AS clause_section,
            pc.clause_number,
            pc.clause_text AS current_clause_text,
            pf.flow_id AS target_flow_id,
            pf.flow_name AS target_flow_name,
            pf.mermaid_code AS current_mermaid_code,
            fs.step_order AS flow_step_order,
            fs.actor_role AS flow_actor_role,
            fs.action_desc AS flow_action_desc,
            fs.sla_timeframe AS flow_sla_timeframe,
            fs.decision_condition AS flow_decision_condition,
            m.gap_status,
            m.ai_confidence,
            m.ai_rationale,
            m.human_verified,
            m.proposed_redline_text,
            m.proposed_mermaid_code,
            m.remediation_owner,
            m.remediation_status,
            m.target_close_date,
            m.updated_at
        FROM compliance_mappings m
        JOIN reg_obligations ro ON m.obligation_id = ro.obligation_id
        JOIN reg_sources rs ON ro.reg_source_id = rs.reg_source_id
        LEFT JOIN policy_clauses pc
            ON m.target_type = 'CLAUSE' AND m.target_id = pc.clause_id
        LEFT JOIN documents cd
            ON pc.doc_id = cd.doc_id
        LEFT JOIN flow_steps fs
            ON m.target_type = 'FLOW_STEP' AND m.target_id = fs.step_id
        LEFT JOIN process_flows pf
            ON fs.flow_id = pf.flow_id
        LEFT JOIN documents fd
            ON pf.doc_id = fd.doc_id
        WHERE 1 = 1
    """
    params: list[Any] = []

    if authority and authority != "All":
        query += " AND rs.authority = ?"
        params.append(authority)

    if reg_source_id and reg_source_id != "All":
        query += " AND rs.reg_source_id = ?"
        params.append(reg_source_id)

    if gap_statuses:
        placeholders = ",".join("?" for _ in gap_statuses)
        query += f" AND m.gap_status IN ({placeholders})"
        params.extend(gap_statuses)

    if verified_filter == "Verified":
        query += " AND m.human_verified = 1"
    elif verified_filter == "Pending Review":
        query += " AND m.human_verified = 0"

    if target_type and target_type != "All":
        query += " AND m.target_type = ?"
        params.append(target_type)

    query += " ORDER BY rs.authority ASC, m.obligation_id ASC, m.mapping_id ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def update_compliance_mapping(
    mapping_id: str,
    human_verified: bool,
    proposed_redline_text: str | None,
    remediation_status: str | None = None,
    proposed_mermaid_code: str | None = None,
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Update human verification status and proposed redline for a compliance mapping.

    Records an audit log entry capturing verification changes and redline edits.
    """
    clean_redline = (
        normalize_thai_text(proposed_redline_text)
        if proposed_redline_text is not None and proposed_redline_text.strip()
        else None
    )
    clean_mermaid = (
        proposed_mermaid_code.strip()
        if proposed_mermaid_code is not None and proposed_mermaid_code.strip()
        else None
    )
    verified_int = 1 if human_verified else 0

    with get_connection(db_path) as conn:
        before = conn.execute(
            """
            SELECT human_verified, proposed_redline_text, proposed_mermaid_code, remediation_status
            FROM compliance_mappings
            WHERE mapping_id = ?
            """,
            (mapping_id,),
        ).fetchone()
        if before is None:
            raise ValueError(f"Compliance mapping not found: {mapping_id}")

        next_rem_status = remediation_status or before["remediation_status"]

        conn.execute(
            """
            UPDATE compliance_mappings
            SET human_verified = ?,
                proposed_redline_text = ?,
                proposed_mermaid_code = ?,
                remediation_status = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE mapping_id = ?
            """,
            (verified_int, clean_redline, clean_mermaid, next_rem_status, mapping_id),
        )

        changes: list[str] = []
        action = "UPDATE_REDLINE"
        if int(before["human_verified"] or 0) != verified_int:
            action = "VERIFY_GAP" if verified_int == 1 else "UNVERIFY_GAP"
            changes.append(
                f"human_verified: {bool(before['human_verified'])} -> {bool(verified_int)}"
            )
        if (before["proposed_redline_text"] or "") != (clean_redline or ""):
            changes.append("updated proposed_redline_text")
        if (before["proposed_mermaid_code"] or "") != (clean_mermaid or ""):
            changes.append("updated proposed_mermaid_code")
        if before["remediation_status"] != next_rem_status:
            changes.append(
                f"remediation_status: {before['remediation_status']} -> {next_rem_status}"
            )

        summary = "; ".join(changes) if changes else "Saved review without field changes"
        log_audit_event(
            conn,
            entity_type="MAPPING",
            entity_id=mapping_id,
            action=action,
            actor=actor,
            change_summary=summary,
        )

        updated = conn.execute(
            "SELECT * FROM compliance_mappings WHERE mapping_id = ?",
            (mapping_id,),
        ).fetchone()
    return dict(updated)


def get_audit_logs(
    db_path: Path | str = DEFAULT_DB_PATH,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Fetch recent audit trail entries."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT log_id, entity_type, entity_id, action, actor, change_summary, created_at
            FROM audit_logs
            ORDER BY created_at DESC, log_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_reg_sources(db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Fetch all regulatory sources with obligation and mapping counts."""
    query = """
        SELECT
            rs.*,
            (SELECT COUNT(*) FROM reg_obligations ro WHERE ro.reg_source_id = rs.reg_source_id) AS obligation_count,
            (
                SELECT COUNT(*)
                FROM compliance_mappings m
                JOIN reg_obligations ro ON m.obligation_id = ro.obligation_id
                WHERE ro.reg_source_id = rs.reg_source_id
            ) AS mapping_count
        FROM reg_sources rs
        ORDER BY rs.compliance_deadline ASC, rs.reg_source_id DESC
    """
    with get_connection(db_path) as conn:
        rows = conn.execute(query).fetchall()
    return [dict(row) for row in rows]


def get_reg_obligations(
    db_path: Path | str = DEFAULT_DB_PATH,
    reg_source_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch regulatory obligations optionally filtered by reg_source_id."""
    query = """
        SELECT
            ro.*,
            rs.authority,
            rs.ref_number AS reg_ref_number,
            rs.title AS reg_title,
            rs.published_date AS reg_published_date,
            rs.effective_date AS reg_effective_date,
            rs.compliance_deadline
        FROM reg_obligations ro
        JOIN reg_sources rs ON ro.reg_source_id = rs.reg_source_id
    """
    params: list[Any] = []
    if reg_source_id:
        query += " WHERE ro.reg_source_id = ?"
        params.append(reg_source_id)
    query += " ORDER BY ro.obligation_id ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def save_reg_source_and_obligations(
    reg_source_id: str,
    authority: str,
    title: str,
    obligations: list[dict[str, Any]],
    ref_number: str | None = None,
    published_date: str | None = None,
    effective_date: str | None = None,
    compliance_deadline: str | None = None,
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Save a verified regulatory source and its structured obligations into SQLite.

    Strictly follows schema.sql `reg_sources` and `reg_obligations` constraints.
    """
    clean_id = re.sub(r"[^A-Za-z0-9._-]+", "-", (reg_source_id or "").strip().upper()).strip("-")
    clean_authority = normalize_thai_text(authority)
    clean_title = normalize_thai_text(title)

    if not clean_id:
        raise ValueError("reg_source_id is required.")
    if not clean_authority:
        raise ValueError("Regulatory authority is required.")
    if not clean_title:
        raise ValueError("Regulatory title is required.")

    valid_obs = [
        o for o in obligations if normalize_thai_text(str(o.get("obligation_text") or ""))
    ]
    if not valid_obs:
        raise ValueError("At least one non-empty regulatory obligation is required.")

    saved_ob_ids: list[str] = []
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO reg_sources (
                reg_source_id, authority, ref_number, title,
                published_date, effective_date, compliance_deadline
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reg_source_id) DO UPDATE SET
                authority = excluded.authority,
                ref_number = excluded.ref_number,
                title = excluded.title,
                published_date = excluded.published_date,
                effective_date = excluded.effective_date,
                compliance_deadline = excluded.compliance_deadline
            """,
            (
                clean_id,
                clean_authority,
                normalize_thai_text(ref_number) or None,
                clean_title,
                (published_date or "").strip() or None,
                (effective_date or "").strip() or None,
                (compliance_deadline or "").strip() or None,
            ),
        )

        used_ids: set[str] = set()
        for idx, ob in enumerate(valid_obs, start=1):
            raw_ob_id = str(ob.get("obligation_id") or "").strip().upper()
            ob_id = raw_ob_id or f"{clean_id}-OB{idx:02d}"
            if ob_id in used_ids:
                ob_id = f"{clean_id}-OB{idx:02d}-{len(used_ids) + 1}"
            used_ids.add(ob_id)

            req_level = str(ob.get("requirement_level") or "MANDATORY").strip().upper()
            if req_level not in ("MANDATORY", "RECOMMENDED"):
                req_level = "MANDATORY"

            conn.execute(
                """
                INSERT INTO reg_obligations (
                    obligation_id, reg_source_id, section_ref, obligation_text,
                    requirement_level, expected_sla, domain_tag
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(obligation_id) DO UPDATE SET
                    section_ref = excluded.section_ref,
                    obligation_text = excluded.obligation_text,
                    requirement_level = excluded.requirement_level,
                    expected_sla = excluded.expected_sla,
                    domain_tag = excluded.domain_tag
                """,
                (
                    ob_id,
                    clean_id,
                    normalize_thai_text(str(ob.get("section_ref") or f"ข้อ {idx}")) or None,
                    normalize_thai_text(str(ob.get("obligation_text") or "")),
                    req_level,
                    normalize_thai_text(str(ob.get("expected_sla") or "")) or None,
                    normalize_thai_text(str(ob.get("domain_tag") or "")) or None,
                ),
            )
            saved_ob_ids.append(ob_id)

        log_audit_event(
            conn,
            entity_type="REG_SOURCE",
            entity_id=clean_id,
            action="INGEST_REGULATION",
            actor=actor,
            change_summary=(
                f"Saved regulatory source {clean_id} ({clean_authority}) "
                f"with {len(saved_ob_ids)} obligation(s)."
            ),
        )

    return {
        "reg_source_id": clean_id,
        "authority": clean_authority,
        "obligation_count": len(saved_ob_ids),
        "obligation_ids": saved_ob_ids,
    }


VALID_TARGET_TYPES = frozenset({"CLAUSE", "FLOW_STEP", "NONE"})
VALID_GAP_STATUSES = frozenset(
    {
        "COMPLIANT",
        "PARTIAL_GAP_TEXT",
        "PARTIAL_GAP_FLOW",
        "MISSING_NEW_SECTION",
        "MISSING_NEW_POLICY",
    }
)


def save_compliance_mappings_batch(
    mappings: list[dict[str, Any]],
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Persist AI-generated or edited Dual-Check gap analysis mappings into SQLite.

    Enforces `human_verified = 0` on every saved mapping so all AI-generated gaps
    require explicit officer verification before counting toward Verified Compliance.
    """
    if not mappings:
        raise ValueError("At least one compliance mapping record is required.")

    saved_ids: list[str] = []
    with get_connection(db_path) as conn:
        known_clauses = {
            r["clause_id"]
            for r in conn.execute("SELECT clause_id FROM policy_clauses").fetchall()
        }
        known_steps = {
            r["step_id"]
            for r in conn.execute("SELECT step_id FROM flow_steps").fetchall()
        }
        known_obs = {
            r["obligation_id"]
            for r in conn.execute("SELECT obligation_id FROM reg_obligations").fetchall()
        }

        for idx, item in enumerate(mappings, start=1):
            ob_id = str(item.get("obligation_id") or "").strip()
            if ob_id not in known_obs:
                raise ValueError(f"Unknown obligation_id '{ob_id}' in compliance mapping batch.")

            target_type = str(item.get("target_type") or "NONE").strip().upper()
            if target_type not in VALID_TARGET_TYPES:
                target_type = "NONE"

            raw_target_id = str(item.get("target_id") or "").strip() or None
            if target_type == "CLAUSE" and raw_target_id not in known_clauses:
                target_type = "NONE"
                raw_target_id = None
            elif target_type == "FLOW_STEP" and raw_target_id not in known_steps:
                target_type = "NONE"
                raw_target_id = None
            elif target_type == "NONE":
                raw_target_id = None

            gap_status = str(item.get("gap_status") or "MISSING_NEW_SECTION").strip().upper()
            if gap_status not in VALID_GAP_STATUSES:
                gap_status = "MISSING_NEW_SECTION"

            try:
                confidence = max(0.0, min(1.0, float(item.get("ai_confidence", 0.5))))
            except (TypeError, ValueError):
                confidence = 0.5

            mapping_id = str(item.get("mapping_id") or "").strip() or f"MAP-{ob_id}"
            rem_status = str(item.get("remediation_status") or "OPEN").strip().upper()
            if rem_status not in ("OPEN", "IN_PROGRESS", "PENDING_APPROVAL", "CLOSED"):
                rem_status = "OPEN"

            proposed_redline = normalize_thai_text(str(item.get("proposed_redline_text") or "")) or None
            raw_mermaid = str(item.get("proposed_mermaid_code") or "").strip()
            proposed_mermaid = raw_mermaid if raw_mermaid else None

            conn.execute(
                """
                INSERT INTO compliance_mappings (
                    mapping_id, obligation_id, target_type, target_id, gap_status,
                    ai_confidence, ai_rationale, human_verified,
                    proposed_redline_text, proposed_mermaid_code,
                    remediation_owner, remediation_status, target_close_date, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(mapping_id) DO UPDATE SET
                    target_type = excluded.target_type,
                    target_id = excluded.target_id,
                    gap_status = excluded.gap_status,
                    ai_confidence = excluded.ai_confidence,
                    ai_rationale = excluded.ai_rationale,
                    human_verified = 0,
                    proposed_redline_text = excluded.proposed_redline_text,
                    proposed_mermaid_code = excluded.proposed_mermaid_code,
                    remediation_owner = excluded.remediation_owner,
                    remediation_status = excluded.remediation_status,
                    target_close_date = excluded.target_close_date,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    mapping_id,
                    ob_id,
                    target_type,
                    raw_target_id,
                    gap_status,
                    round(confidence, 3),
                    normalize_thai_text(str(item.get("ai_rationale") or "")) or None,
                    proposed_redline,
                    proposed_mermaid,
                    normalize_thai_text(str(item.get("remediation_owner") or "")) or None,
                    rem_status,
                    (str(item.get("target_close_date") or "")).strip() or None,
                ),
            )
            saved_ids.append(mapping_id)

            log_audit_event(
                conn,
                entity_type="MAPPING",
                entity_id=mapping_id,
                action="AI_GAP_ANALYSIS",
                actor=actor,
                change_summary=(
                    f"Saved Dual-Check gap analysis for {ob_id}: "
                    f"status={gap_status}, target={target_type}:{raw_target_id or 'NONE'}, "
                    "human_verified=0."
                ),
            )

    return {
        "saved_count": len(saved_ids),
        "mapping_ids": saved_ids,
    }

