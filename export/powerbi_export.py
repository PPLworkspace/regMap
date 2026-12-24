"""Flat denormalized CSV exporter tailored for Power BI and Microsoft Excel.

Exports UTF-8 with BOM (utf-8-sig) so Thai characters render cleanly without
encoding corruption when opened in Power BI Desktop or Excel.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pandas as pd

from core.db import DEFAULT_DB_PATH, get_compliance_mappings

POWERBI_COLUMNS: list[tuple[str, str]] = [
    ("mapping_id", "Mapping_ID"),
    ("authority", "Authority"),
    ("reg_source_id", "Reg_Source_ID"),
    ("reg_ref_number", "Reg_Ref_Number"),
    ("reg_title", "Regulation_Title"),
    ("compliance_deadline", "Compliance_Deadline"),
    ("obligation_id", "Obligation_ID"),
    ("section_ref", "Section_Ref"),
    ("requirement_level", "Requirement_Level"),
    ("expected_sla", "Expected_SLA"),
    ("obligation_text", "Obligation_Text"),
    ("policy_domain", "Domain"),
    ("target_type", "Target_Type"),
    ("target_id", "Target_ID"),
    ("target_label", "Target_Reference"),
    ("target_doc_code", "Policy_Code"),
    ("target_doc_title", "Policy_Title"),
    ("clause_number", "Clause_Number"),
    ("current_clause_text", "Current_Clause_Text"),
    ("target_flow_name", "Flow_Name"),
    ("flow_step_order", "Flow_Step_Order"),
    ("flow_actor_role", "Flow_Actor_Role"),
    ("flow_sla_timeframe", "Current_Flow_SLA"),
    ("gap_status", "Gap_Status"),
    ("ai_confidence", "AI_Confidence"),
    ("ai_rationale", "AI_Rationale"),
    ("human_verified", "Human_Verified"),
    ("proposed_redline_text", "Proposed_Redline_Text"),
    ("remediation_owner", "Remediation_Owner"),
    ("remediation_status", "Remediation_Status"),
    ("target_close_date", "Target_Close_Date"),
    ("updated_at", "Last_Updated_At"),
]


def build_powerbi_dataframe(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert joined compliance mapping records into a Power BI-friendly flat DataFrame."""
    if not rows:
        return pd.DataFrame(columns=[export_col for _, export_col in POWERBI_COLUMNS])

    df = pd.DataFrame(rows)
    selected = pd.DataFrame()
    for src_col, export_col in POWERBI_COLUMNS:
        if src_col in df.columns:
            selected[export_col] = df[src_col]
        else:
            selected[export_col] = None

    selected["Human_Verified"] = selected["Human_Verified"].apply(
        lambda v: "YES" if bool(v) else "NO"
    )
    selected["Is_Compliant"] = selected["Gap_Status"].apply(
        lambda s: 1 if s == "COMPLIANT" else 0
    )
    selected["Is_Verified_Compliant"] = selected.apply(
        lambda r: 1 if (r["Gap_Status"] == "COMPLIANT" and r["Human_Verified"] == "YES") else 0,
        axis=1,
    )
    return selected


def export_mappings_to_csv_bytes(
    rows: list[dict[str, Any]] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bytes:
    """Return UTF-8 BOM encoded CSV bytes ready for Streamlit download_button & Power BI."""
    data = rows if rows is not None else get_compliance_mappings(db_path=db_path)
    df = build_powerbi_dataframe(data)
    buffer = io.StringIO()
    df.to_csv(buffer, index=False)
    return buffer.getvalue().encode("utf-8-sig")
