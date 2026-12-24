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

# Thai tone marks (mai ek, mai tho, mai tri, mai chattawa)
_THAI_TONE_MARKS = "\u0e48\u0e49\u0e4a\u0e4b"
_DECOMPOSED_SARA_AM_RE = re.compile(f"\u0e4d([{_THAI_TONE_MARKS}]?)\u0e32")
_TONE_BEFORE_NIKHAHIT_RE = re.compile(f"([{_THAI_TONE_MARKS}])\u0e4d\u0e32")


def normalize_thai_text(text: str | None) -> str:
    """Normalize Thai text, including sara-am decomposition and whitespace.

    Ensures decomposed sequences such as nikhahit + sara aa (ํ + า) are unified
    into sara-am (ำ) so Thai search and parsing behave consistently.
    """
    if not text:
        return ""
    normalized = unicodedata.normalize("NFC", text)
    # Remove invisible zero-width characters commonly copied from PDFs/Word docs
    normalized = normalized.replace("\u200b", "").replace("\ufeff", "")
    # Normalize tone mark + nikhahit + sara aa -> tone mark + sara am
    normalized = _TONE_BEFORE_NIKHAHIT_RE.sub("\\1\u0e33", normalized)
    # Normalize nikhahit + optional tone mark + sara aa -> optional tone mark + sara am
    normalized = _DECOMPOSED_SARA_AM_RE.sub("\\1\u0e33", normalized)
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


def supersede_and_insert_flow(
    conn: sqlite3.Connection,
    flow_data: dict[str, Any],
    actor: str = "system",
) -> str:
    """Insert a new process flow version using strict Immutable Versioning.

    Existing ACTIVE flows with the same flow_name are marked SUPERSEDED rather
    than overwritten, with an audit log recorded.
    """
    flow_name = normalize_thai_text(flow_data["flow_name"])
    new_flow_id = flow_data["flow_id"]
    new_status = flow_data.get("status", "ACTIVE")

    if new_status == "ACTIVE":
        active_rows = conn.execute(
            "SELECT flow_id, version FROM process_flows WHERE flow_name = ? AND status = 'ACTIVE'",
            (flow_name,),
        ).fetchall()
        for row in active_rows:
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
