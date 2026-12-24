"""RegMap — Local-First Regulatory-to-Policy Mapping & Impact Analyzer (Phase 2).

Streamlit 5-tab application:
  - Tab 1: Executive Dashboard (Compliance Rate %, Gap Breakdown, Upcoming Annual Reviews)
  - Tab 2: Policy & Flow Explorer (Searchable Clauses, Live Mermaid Renderer, Flow Steps)
  - Tab 3: Regulatory Mapping Matrix (Filters, Human Verification, Redline Editor, Power BI CSV Export)
  - Tab 4: PolicyIngest (.docx/.pdf parser, PDF margin crop, Scanned PDF detection, Side-by-Side Verification)
  - Tab 5: FlowIngest (.drawio/.vsdx XML & Local VLM extractor, 3-Pane Live Offline Mermaid Verification)
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st
import streamlit.components.v1 as components

from core.db import (
    DEFAULT_DB_PATH,
    PROJECT_ROOT,
    get_audit_logs,
    get_authorities,
    get_clauses,
    get_compliance_mappings,
    get_database_summary,
    get_documents,
    get_flow_steps,
    get_process_flows,
    init_db,
    save_verified_flow,
    save_verified_policy,
    update_compliance_mapping,
)
from core.seed_mock import seed_database
from export.powerbi_export import export_mappings_to_csv_bytes
from ingest.flow_parser import (
    DEFAULT_LOCAL_VLM_BASE_URL,
    DEFAULT_LOCAL_VLM_MODEL,
    crop_image_bytes,
    extract_flow_via_local_vlm,
    extract_flow_via_mock_vlm,
    get_pdf_page_count,
    parse_drawio,
    parse_vsdx,
    render_pdf_flowchart_page,
)
from ingest.policy_parser import (
    merge_clauses_at,
    parse_policy_document,
    render_pdf_page_preview,
    split_clause_at,
)

MERMAID_BUNDLE_PATH = PROJECT_ROOT / "static" / "mermaid.min.js"

GAP_STATUS_ORDER = [
    "COMPLIANT",
    "PARTIAL_GAP_TEXT",
    "PARTIAL_GAP_FLOW",
    "MISSING_NEW_SECTION",
    "MISSING_NEW_POLICY",
]

GAP_STATUS_COLORS = {
    "COMPLIANT": "#16A34A",
    "PARTIAL_GAP_TEXT": "#F59E0B",
    "PARTIAL_GAP_FLOW": "#EA580C",
    "MISSING_NEW_SECTION": "#DC2626",
    "MISSING_NEW_POLICY": "#991B1B",
}

GAP_STATUS_LABELS = {
    "COMPLIANT": "Compliant",
    "PARTIAL_GAP_TEXT": "Partial Gap (Text)",
    "PARTIAL_GAP_FLOW": "Partial Gap (Flow/SLA)",
    "MISSING_NEW_SECTION": "Missing (New Section)",
    "MISSING_NEW_POLICY": "Missing (New Policy)",
}

GAP_LABEL_COLORS = {
    GAP_STATUS_LABELS[k]: v for k, v in GAP_STATUS_COLORS.items()
}

REMEDIATION_STATUSES = ["OPEN", "IN_PROGRESS", "PENDING_APPROVAL", "CLOSED"]


@st.cache_resource
def load_local_mermaid_js() -> str:
    """Load the local offline Mermaid 11 JS bundle once into memory."""
    if MERMAID_BUNDLE_PATH.exists():
        # Prevent closing script tags inside inline JS
        return MERMAID_BUNDLE_PATH.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
    return ""


def render_mermaid(mermaid_code: str, height: int = 580, element_id: str = "mermaid_diagram") -> None:
    """Render a Mermaid 11 diagram 100% locally offline using the cached static bundle."""
    safe_id = "mmd_" + re.sub(r"[^a-zA-Z0-9_]", "_", element_id)
    safe_code_json = json.dumps(mermaid_code)
    safe_fallback_text = html.escape(mermaid_code)
    mermaid_js = load_local_mermaid_js()
    script_block = (
        f"<script>{mermaid_js}</script>"
        if mermaid_js
        else '<script src="https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"></script>'
    )
    diagram_html = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />
      <style>
        body {{
          margin: 0;
          padding: 8px;
          background: transparent;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans Thai", "Sarabun", sans-serif;
          color: #0f172a;
        }}
        .mermaid-card {{
          border: 1px solid #e2e8f0;
          border-radius: 10px;
          padding: 18px;
          background: #f8fafc;
          overflow: auto;
          text-align: center;
        }}
        .mermaid-card svg {{
          max-width: 100%;
          height: auto;
          margin: 0 auto;
          display: block;
        }}
        .fallback-box {{
          display: none;
          text-align: left;
          background: #fff7ed;
          border: 1px solid #fdba74;
          border-radius: 8px;
          padding: 12px;
          font-size: 13px;
          color: #9a3412;
        }}
        .fallback-box pre {{
          background: #ffffff;
          padding: 10px;
          border-radius: 6px;
          overflow-x: auto;
          color: #0f172a;
          font-size: 12px;
        }}
      </style>
      {script_block}
    </head>
    <body>
      <div class="mermaid-card">
        <div id="{safe_id}">Rendering flowchart...</div>
        <div id="{safe_id}_fallback" class="fallback-box">
          <strong>Renderer Notice:</strong> <span id="{safe_id}_err">Unable to render Mermaid flowchart.</span>
          <pre>{safe_fallback_text}</pre>
        </div>
      </div>
      <script>
        (function() {{
          const container = document.getElementById("{safe_id}");
          const fallback = document.getElementById("{safe_id}_fallback");
          const errSpan = document.getElementById("{safe_id}_err");
          const code = {safe_code_json};
          let rendered = false;
          let rendering = false;

          function showFallback(msg) {{
            container.style.display = "none";
            errSpan.textContent = msg;
            fallback.style.display = "block";
          }}

          function isVisibleWithLayout() {{
            const rect = container.getBoundingClientRect();
            return (
              document.documentElement.clientWidth > 20 &&
              rect.width > 20
            );
          }}

          async function tryRender() {{
            if (rendered || rendering || !isVisibleWithLayout()) {{
              return;
            }}
            rendering = true;
            if (typeof window.mermaid === "undefined") {{
              showFallback("Mermaid bundle did not initialize.");
              return;
            }}
            try {{
              window.mermaid.initialize({{
                startOnLoad: false,
                theme: "base",
                securityLevel: "loose",
                flowchart: {{ htmlLabels: true, useMaxWidth: true, curve: "basis" }},
                themeVariables: {{
                  primaryColor: "#eff6ff",
                  primaryTextColor: "#0f172a",
                  primaryBorderColor: "#2563eb",
                  lineColor: "#475569",
                  secondaryColor: "#fef3c7",
                  tertiaryColor: "#ffffff",
                  fontSize: "14px",
                  fontFamily: "Segoe UI, Noto Sans Thai, Sarabun, sans-serif"
                }}
              }});
              const out = await window.mermaid.render("{safe_id}_svg", code);
              container.innerHTML = out.svg;
              rendered = true;
            }} catch (err) {{
              showFallback("Mermaid render error: " + (err && err.message ? err.message : String(err)));
              rendered = true;
            }} finally {{
              rendering = false;
            }}
          }}

          if (typeof ResizeObserver !== "undefined") {{
            const ro = new ResizeObserver(() => {{
              if (!rendered) {{
                requestAnimationFrame(tryRender);
              }} else {{
                ro.disconnect();
              }}
            }});
            ro.observe(document.documentElement);
            ro.observe(container);
          }}

          if (typeof IntersectionObserver !== "undefined") {{
            const io = new IntersectionObserver((entries) => {{
              if (!rendered && entries.some((e) => e.isIntersecting)) {{
                requestAnimationFrame(tryRender);
              }}
              if (rendered) {{
                io.disconnect();
              }}
            }});
            io.observe(container);
          }}

          window.addEventListener("resize", () => requestAnimationFrame(tryRender));
          requestAnimationFrame(tryRender);
        }})();
      </script>
    </body>
    </html>
    """
    if hasattr(st, "iframe"):
        st.iframe(diagram_html, width="stretch", height=height)
    else:
        components.html(diagram_html, height=height, scrolling=True)


def status_badge_html(gap_status: str) -> str:
    """Return a compact colored HTML pill badge for a gap_status value."""
    color = GAP_STATUS_COLORS.get(gap_status, "#475569")
    label = GAP_STATUS_LABELS.get(gap_status, gap_status)
    return (
        f'<span style="display:inline-block;padding:3px 10px;border-radius:999px;'
        f'background:{color}1a;color:{color};border:1px solid {color}55;'
        f'font-weight:600;font-size:0.82rem;">{html.escape(label)}</span>'
    )


def compute_review_urgency(next_review_str: str | None) -> tuple[int | None, str]:
    """Calculate days until next annual policy review and return an urgency badge."""
    if not next_review_str:
        return None, "Not Scheduled"
    try:
        review_dt = date.fromisoformat(str(next_review_str)[:10])
    except ValueError:
        return None, "Invalid Date"

    days_left = (review_dt - date.today()).days
    if days_left < 0:
        return days_left, "🔴 Overdue"
    if days_left <= 60:
        return days_left, "🟠 Due Soon (≤60d)"
    if days_left <= 120:
        return days_left, "🟡 Upcoming (≤120d)"
    return days_left, "🟢 On Track"


def render_sidebar(summary: dict[str, Any]) -> str:
    """Render sidebar with local-first status, DB counts, actor setting, and reset control."""
    with st.sidebar:
        st.title("🛡️ RegMap")
        st.caption("Local-First Regulatory-to-Policy Mapping (Phase 2: Local Ingestion)")

        st.markdown(
            """
            <div style="padding:10px 12px;border-radius:8px;background:#ecfdf5;border:1px solid #a7f3d0;color:#065f46;font-size:0.85rem;margin-bottom:12px;">
              <strong>🔒 Local-First Storage Active</strong><br/>
              SQLite: <code>data/regmap.db</code>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.subheader("Repository Snapshot")
        c1, c2 = st.columns(2)
        c1.metric("Active Policies", summary["active_documents"])
        c2.metric("Active Clauses", summary["active_clauses"])
        c3, c4 = st.columns(2)
        c3.metric("Active Flows", summary["active_flows"])
        c4.metric("Flow Steps", summary["flow_steps"])
        c5, c6 = st.columns(2)
        c5.metric("Obligations", summary["obligations"])
        c6.metric("Verified", f"{summary['verified_mappings']}/{summary['mappings']}")

        sup_docs = summary.get("superseded_documents", 0)
        sup_flows = summary.get("superseded_flows", 0)
        if sup_docs > 0 or sup_flows > 0:
            st.caption(
                f"Immutable Archive: {sup_docs} superseded policy(ies), {sup_flows} superseded flow(s)"
            )
        if summary["last_audit_at"]:
            st.caption(f"Last Audit Activity: {summary['last_audit_at']} UTC")

        st.divider()
        actor = st.text_input(
            "Active Reviewer (Audit Actor)",
            value="Compliance Officer",
            help="Recorded in audit_logs whenever you verify a gap, edit a redline, or ingest a new policy/flow.",
        )

        with st.expander("Database Maintenance"):
            st.caption(
                "Reset and re-populate `data/regmap.db` with synthetic Thai/English banking mock data."
            )
            if st.button("Reset & Seed Mock Data", type="secondary", width="stretch"):
                seed_database(db_path=DEFAULT_DB_PATH, reset=True)
                st.success("Database re-seeded with mock data.")
                st.rerun()

    return actor.strip() or "Compliance Officer"


def render_executive_dashboard(summary: dict[str, Any]) -> None:
    """Tab 1: Executive Dashboard with Compliance Rate %, Gap Breakdown, and Upcoming Reviews."""
    st.subheader("Executive Compliance Overview / ภาพรวมความสอดคล้องตามเกณฑ์กำกับดูแล")

    mappings = get_compliance_mappings()
    total_mappings = len(mappings)
    compliant_count = sum(1 for m in mappings if m["gap_status"] == "COMPLIANT")
    verified_compliant_count = sum(
        1 for m in mappings if m["gap_status"] == "COMPLIANT" and bool(m["human_verified"])
    )
    open_gaps = total_mappings - compliant_count
    verified_total = sum(1 for m in mappings if bool(m["human_verified"]))

    overall_rate = (compliant_count / total_mappings * 100.0) if total_mappings else 0.0
    verified_rate = (verified_compliant_count / total_mappings * 100.0) if total_mappings else 0.0

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric(
        "Overall Compliance Rate",
        f"{overall_rate:.1f}%",
        delta=f"{compliant_count}/{total_mappings} Compliant",
    )
    k2.metric(
        "Verified Compliance",
        f"{verified_rate:.1f}%",
        delta=f"{verified_total}/{total_mappings} Human Verified",
        help="Counts only COMPLIANT mappings that have been explicitly verified by a compliance officer (human_verified = 1).",
    )
    k3.metric(
        "Open Compliance Gaps",
        open_gaps,
        delta="Action Required" if open_gaps > 0 else "All Clear",
        delta_color="inverse" if open_gaps > 0 else "normal",
    )
    k4.metric(
        "Active Policies / Clauses",
        f"{summary['active_documents']} / {summary['active_clauses']}",
    )
    k5.metric(
        "Active Flows / Steps",
        f"{summary['active_flows']} / {summary['flow_steps']}",
    )

    st.divider()

    # Charts Section
    chart_col1, chart_col2 = st.columns(2)

    if mappings:
        df_map = pd.DataFrame(mappings)

        with chart_col1:
            st.markdown("#### Gap Status Breakdown / สรุปสถานะช่องว่างความสอดคล้อง")
            counts = (
                df_map.groupby("gap_status", as_index=False)
                .size()
                .rename(columns={"size": "Count"})
            )
            counts["Status Label"] = counts["gap_status"].map(
                lambda s: GAP_STATUS_LABELS.get(s, s)
            )
            counts["SortOrder"] = counts["gap_status"].map(
                lambda s: GAP_STATUS_ORDER.index(s) if s in GAP_STATUS_ORDER else 99
            )
            counts = counts.sort_values("SortOrder")

            fig_gap = px.bar(
                counts,
                x="Count",
                y="Status Label",
                orientation="h",
                color="gap_status",
                color_discrete_map=GAP_STATUS_COLORS,
                text="Count",
            )
            fig_gap.update_layout(
                showlegend=False,
                height=340,
                margin=dict(l=10, r=24, t=20, b=20),
                xaxis=dict(dtick=1, title="Obligations"),
                yaxis=dict(title="", categoryorder="array", categoryarray=list(counts["Status Label"])[::-1]),
            )
            fig_gap.update_traces(textposition="outside")
            st.plotly_chart(fig_gap, width="stretch")

        with chart_col2:
            st.markdown("#### Gaps by Regulatory Authority / แยกตามหน่วยงานกำกับดูแล")
            auth_df = (
                df_map.groupby(["authority", "gap_status"], as_index=False)
                .size()
                .rename(columns={"size": "Count"})
            )
            auth_df["Status Label"] = auth_df["gap_status"].map(
                lambda s: GAP_STATUS_LABELS.get(s, s)
            )
            fig_auth = px.bar(
                auth_df,
                x="authority",
                y="Count",
                color="Status Label",
                color_discrete_map=GAP_LABEL_COLORS,
                barmode="stack",
                text="Count",
            )
            fig_auth.update_layout(
                height=340,
                margin=dict(l=10, r=20, t=55, b=35),
                xaxis=dict(title="Authority"),
                yaxis=dict(dtick=1, title="Obligations"),
                legend=dict(
                    title="",
                    orientation="h",
                    yanchor="bottom",
                    y=1.04,
                    xanchor="left",
                    x=0,
                ),
            )
            st.plotly_chart(fig_auth, width="stretch")
    else:
        st.info("No compliance mappings found. Seed mock data from the sidebar to view charts.")

    st.divider()

    # Upcoming Annual Reviews Table
    st.markdown("#### 📅 Upcoming Annual Policy Reviews / กำหนดการทบทวนนโยบายประจำปี")
    active_docs = get_documents(status="ACTIVE")
    if active_docs:
        review_rows = []
        for doc in active_docs:
            days_left, urgency = compute_review_urgency(doc.get("next_review_date"))
            review_rows.append(
                {
                    "Doc Code": doc["doc_code"],
                    "Policy Title": doc["title"],
                    "Domain": doc["domain"],
                    "Version": f"v{doc['version']}",
                    "Owner Unit": doc["owner_unit"],
                    "Clauses": doc["clause_count"],
                    "Effective Date": doc["effective_date"],
                    "Next Review Date": doc["next_review_date"],
                    "Days Left": days_left,
                    "Review Status": urgency,
                }
            )
        st.dataframe(
            pd.DataFrame(review_rows),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No active documents scheduled for review.")

    # Recent Audit Trail
    with st.expander("🧾 Recent Audit Trail / ประวัติการตรวจสอบและเปลี่ยนแปลงเวอร์ชัน"):
        logs = get_audit_logs(limit=20)
        if logs:
            st.dataframe(
                pd.DataFrame(logs).rename(
                    columns={
                        "log_id": "ID",
                        "entity_type": "Entity",
                        "entity_id": "Entity ID",
                        "action": "Action",
                        "actor": "Actor",
                        "change_summary": "Summary",
                        "created_at": "Timestamp (UTC)",
                    }
                ),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No audit records logged yet.")


def render_policy_and_flow_explorer() -> None:
    """Tab 2: Searchable Policy Clauses + Live Mermaid Flowchart Renderer + Flow Steps Table."""
    st.subheader("📄 Policy Clause Explorer / คลังข้อกำหนดนโยบายรายข้อ")

    all_docs = get_documents()
    active_docs = [d for d in all_docs if d["status"] == "ACTIVE"]

    f1, f2, f3, f4 = st.columns([2.2, 1.4, 1.1, 1.0])
    with f1:
        search_query = st.text_input(
            "Search Clauses (Thai / English)",
            placeholder="ค้นหา เช่น MFA, SIEM, 48 ชั่วโมง, คลาวด์, CII...",
        )
    with f2:
        include_superseded = st.checkbox(
            "Include Superseded Versions",
            value=False,
            help="Show historical SUPERSEDED policy versions alongside ACTIVE policies.",
        )
        doc_pool = all_docs if include_superseded else active_docs
        doc_options = {"All Policies": None}
        for d in doc_pool:
            label = f"{d['doc_code']} v{d['version']} ({d['status']}) — {d['domain']}"
            doc_options[label] = d["doc_id"]
        selected_doc_label = st.selectbox("Filter by Policy", list(doc_options.keys()))
        selected_doc_id = doc_options[selected_doc_label]
    with f3:
        domains = sorted({d["domain"] for d in doc_pool})
        selected_domain = st.selectbox("Filter by Domain", ["All"] + domains)
    with f4:
        status_filter = None if include_superseded else "ACTIVE"
        st.caption("Version Filter")
        st.markdown(
            "**All Versions**" if include_superseded else "**ACTIVE Only**"
        )

    clauses = get_clauses(
        doc_id=selected_doc_id,
        domain=None if selected_domain == "All" else selected_domain,
        status=status_filter,
        search_query=search_query,
    )

    st.caption(f"Showing **{len(clauses)}** matching clause(s)")

    if clauses:
        df_clauses = pd.DataFrame(clauses)[
            [
                "clause_id",
                "doc_code",
                "doc_version",
                "doc_status",
                "domain",
                "parent_section",
                "clause_number",
                "clause_text",
                "page_number",
                "keywords",
            ]
        ].rename(
            columns={
                "clause_id": "Clause ID",
                "doc_code": "Policy",
                "doc_version": "Ver",
                "doc_status": "Status",
                "domain": "Domain",
                "parent_section": "Parent Section",
                "clause_number": "Clause #",
                "clause_text": "Clause Text",
                "page_number": "Page",
                "keywords": "Keywords",
            }
        )
        st.dataframe(
            df_clauses,
            width="stretch",
            hide_index=True,
            column_config={
                "Clause Text": st.column_config.TextColumn("Clause Text", width="large"),
                "Parent Section": st.column_config.TextColumn("Parent Section", width="medium"),
            },
        )
    else:
        st.warning("No clauses matched your search or filter criteria.")

    st.divider()

    # Section B: Live Mermaid Flowchart & Steps Explorer
    st.subheader("🔀 Process Flowchart Explorer / แผนภาพขั้นตอนปฏิบัติงาน (Flow-as-Code)")

    include_superseded_flows = st.checkbox(
        "Include Superseded Flow Versions",
        value=False,
        help="Show archived SUPERSEDED flowchart versions alongside ACTIVE flows.",
    )
    flows = get_process_flows(status=None if include_superseded_flows else "ACTIVE")
    if not flows:
        st.info("No process flowcharts found in the database.")
        return

    flow_map = {
        f"{f['flow_id']} ({f['status']}) — {f['flow_name']} (v{f['version']})": f for f in flows
    }
    selected_flow_label = st.selectbox("Select Process Flowchart", list(flow_map.keys()))
    selected_flow = flow_map[selected_flow_label]

    m1, m2, m3, m4 = st.columns(4)
    m1.caption(f"**Flow ID:** `{selected_flow['flow_id']}`")
    m2.caption(f"**Parent Policy:** `{selected_flow['doc_code']}` ({selected_flow['domain']})")
    m3.caption(f"**Owner:** {selected_flow['owner_unit']}")
    m4.caption(f"**Status:** `{selected_flow['status']}` (v{selected_flow['version']})")

    render_mermaid(
        selected_flow["mermaid_code"],
        height=620,
        element_id=f"flow_{selected_flow['flow_id']}",
    )

    with st.expander("View Mermaid Source Code"):
        st.code(selected_flow["mermaid_code"], language="mermaid")

    # Flow Steps Table
    st.markdown("#### ⏱️ Structured Flow Steps (Roles, SLAs & Decision Conditions)")
    steps = get_flow_steps(flow_id=selected_flow["flow_id"])
    if steps:
        df_steps = pd.DataFrame(steps)[
            [
                "step_order",
                "step_id",
                "actor_role",
                "action_desc",
                "sla_timeframe",
                "decision_condition",
                "linked_clause_id",
            ]
        ].rename(
            columns={
                "step_order": "Step #",
                "step_id": "Step ID",
                "actor_role": "Actor Role",
                "action_desc": "Action Description",
                "sla_timeframe": "SLA Timeframe",
                "decision_condition": "Decision Condition",
                "linked_clause_id": "Linked Clause ID",
            }
        )
        st.dataframe(
            df_steps,
            width="stretch",
            hide_index=True,
            column_config={
                "Action Description": st.column_config.TextColumn("Action Description", width="large"),
                "Decision Condition": st.column_config.TextColumn("Decision Condition", width="medium"),
            },
        )
    else:
        st.info("No flow steps recorded for this flowchart.")


def render_mapping_matrix(actor: str) -> None:
    """Tab 3: Regulatory Mapping Matrix with Filters, Verification, Redline Editor & CSV Export."""
    header_col, export_col = st.columns([3, 1.3])
    with header_col:
        st.subheader("🧭 Regulatory Mapping Matrix / ตารางเทียบข้อบังคับและวิเคราะห์ช่องว่าง")

    authorities = get_authorities()

    f1, f2, f3 = st.columns(3)
    with f1:
        selected_authority = st.selectbox("Authority", ["All"] + authorities)
    with f2:
        verified_filter = st.selectbox(
            "Verification Status",
            ["All", "Verified", "Pending Review"],
        )
    with f3:
        target_type_filter = st.selectbox(
            "Target Type",
            ["All", "CLAUSE", "FLOW_STEP", "NONE"],
        )

    selected_gaps = st.multiselect(
        "Gap Status",
        options=GAP_STATUS_ORDER,
        default=GAP_STATUS_ORDER,
        format_func=lambda s: GAP_STATUS_LABELS.get(s, s),
    )

    filtered_mappings = get_compliance_mappings(
        authority=selected_authority,
        gap_statuses=selected_gaps if selected_gaps else None,
        verified_filter=verified_filter,
        target_type=target_type_filter,
    )

    # Power BI Export button in top-right header
    export_bytes = export_mappings_to_csv_bytes(rows=filtered_mappings)
    export_filename = f"regmap_powerbi_export_{datetime.now().strftime('%Y%m%d')}.csv"
    with export_col:
        st.write("")
        st.download_button(
            label="📥 Export CSV for Power BI",
            data=export_bytes,
            file_name=export_filename,
            mime="text/csv",
            type="primary",
            width="stretch",
            help="Downloads filtered mappings as a flat UTF-8 BOM CSV compatible with Power BI and Thai Excel.",
        )

    st.caption(f"Showing **{len(filtered_mappings)}** regulatory mapping(s)")

    if not filtered_mappings:
        st.warning("No compliance mappings match the selected filters.")
        return

    # Matrix Table
    table_rows = []
    for m in filtered_mappings:
        table_rows.append(
            {
                "Mapping ID": m["mapping_id"],
                "Authority": m["authority"],
                "Obligation ID": m["obligation_id"],
                "Section": m["section_ref"],
                "Target Type": m["target_type"],
                "Target Reference": m["target_label"],
                "Gap Status": GAP_STATUS_LABELS.get(m["gap_status"], m["gap_status"]),
                "AI Conf.": f"{(m['ai_confidence'] or 0) * 100:.0f}%",
                "Verified": "✅ Verified" if m["human_verified"] else "⏳ Pending",
                "Remediation": m["remediation_status"],
                "Owner": m["remediation_owner"],
                "Target Close": m["target_close_date"],
            }
        )

    st.dataframe(
        pd.DataFrame(table_rows),
        width="stretch",
        hide_index=True,
    )

    st.divider()

    # Interactive Human Verification & Redline Editor
    st.markdown("#### ✏️ Human Verification & Proposed Redline Editor / ตรวจสอบและแก้ไขข้อเสนอปรับปรุง")

    mapping_by_id = {m["mapping_id"]: m for m in filtered_mappings}
    selected_id = st.selectbox(
        "Select Mapping to Review & Edit",
        options=list(mapping_by_id.keys()),
        format_func=lambda mid: (
            f"{mid} | {mapping_by_id[mid]['authority']} {mapping_by_id[mid]['section_ref']} | "
            f"{GAP_STATUS_LABELS.get(mapping_by_id[mid]['gap_status'], mapping_by_id[mid]['gap_status'])}"
        ),
        key="selected_mapping_id",
    )
    selected = mapping_by_id[selected_id]

    left_col, right_col = st.columns(2)
    with left_col:
        st.markdown("**📜 Regulatory Obligation**")
        st.markdown(
            f"**{selected['authority']}** — `{selected['reg_ref_number']}` ({selected['section_ref']})  \n"
            f"*{selected['reg_title']}*"
        )
        st.info(selected["obligation_text"])
        meta_parts = [f"Requirement: **{selected['requirement_level']}**"]
        if selected.get("expected_sla"):
            meta_parts.append(f"Expected SLA: **{selected['expected_sla']}**")
        if selected.get("compliance_deadline"):
            meta_parts.append(f"Deadline: **{selected['compliance_deadline']}**")
        st.caption(" · ".join(meta_parts))

    with right_col:
        st.markdown("**🏛️ Internal Control Target & Gap Assessment**")
        st.markdown(
            f"{status_badge_html(selected['gap_status'])} &nbsp; "
            f"**AI Confidence:** `{(selected['ai_confidence'] or 0) * 100:.0f}%` &nbsp; "
            f"**Target:** `{selected['target_type']}`",
            unsafe_allow_html=True,
        )
        if selected["target_type"] == "CLAUSE":
            st.markdown(
                f"**{selected['target_doc_code']}** — {selected['clause_section']} (ข้อ {selected['clause_number']})"
            )
            st.success(selected["current_clause_text"] or "Clause text unavailable")
        elif selected["target_type"] == "FLOW_STEP":
            st.markdown(
                f"**{selected['target_flow_name']}** (`{selected['target_id']}` — Step {selected['flow_step_order']})"
            )
            st.warning(
                f"**Actor Role:** {selected['flow_actor_role']}  \n"
                f"**Current SLA:** {selected['flow_sla_timeframe']}  \n"
                f"**Action:** {selected['flow_action_desc']}  \n"
                f"**Condition:** {selected['flow_decision_condition'] or '-'}"
            )
        else:
            st.error("No existing Policy Clause or Flow Step covers this obligation (New Section Required).")

        st.caption(f"**AI Rationale:** {selected['ai_rationale'] or '-'}")

    # Editable Form
    with st.form(key=f"edit_mapping_{selected['mapping_id']}"):
        c_toggle, c_rem, c_info = st.columns([1.3, 1.2, 1.5])
        with c_toggle:
            new_verified = st.toggle(
                "Human Verified (ยืนยันผลโดยเจ้าหน้าที่)",
                value=bool(selected["human_verified"]),
            )
        with c_rem:
            current_rem_idx = (
                REMEDIATION_STATUSES.index(selected["remediation_status"])
                if selected["remediation_status"] in REMEDIATION_STATUSES
                else 0
            )
            new_rem_status = st.selectbox(
                "Remediation Status",
                options=REMEDIATION_STATUSES,
                index=current_rem_idx,
            )
        with c_info:
            st.caption(f"Owner: **{selected['remediation_owner'] or '-'}**")
            st.caption(f"Last Updated: `{selected['updated_at']}`")

        new_redline = st.text_area(
            "Proposed Redline Text / ข้อความนโยบายหรือแนวทางแก้ไขที่เสนอ",
            value=selected["proposed_redline_text"] or "",
            height=140,
            placeholder="ระบุข้อความร่างแก้ไข Policy Clause หรือรายละเอียดปรับปรุงขั้นตอน...",
        )

        new_mermaid = selected["proposed_mermaid_code"]
        if selected["target_type"] == "FLOW_STEP" or selected["proposed_mermaid_code"]:
            new_mermaid = st.text_area(
                "Proposed Mermaid Flowchart Code / โค้ดแผนภาพที่เสนอปรับปรุง",
                value=selected["proposed_mermaid_code"] or "",
                height=160,
            )

        submitted = st.form_submit_button(
            "💾 Save Verification & Redline",
            type="primary",
        )
        if submitted:
            update_compliance_mapping(
                mapping_id=selected["mapping_id"],
                human_verified=new_verified,
                proposed_redline_text=new_redline,
                proposed_mermaid_code=new_mermaid,
                remediation_status=new_rem_status,
                actor=actor,
            )
            st.success(f"Saved changes for {selected['mapping_id']} and recorded audit log.")
            st.rerun()

    # Live Preview of Proposed Flowchart when applicable
    if selected.get("proposed_mermaid_code"):
        with st.expander("🔀 Preview Proposed Flowchart Update (Mermaid)", expanded=False):
            render_mermaid(
                selected["proposed_mermaid_code"],
                height=620,
                element_id=f"proposed_{selected['mapping_id']}",
            )


DOC_TYPES = ["POLICY", "STANDARD", "PROCEDURE", "GUIDELINE"]
COMMON_DOMAINS = [
    "InfoSec",
    "Cloud Security",
    "Third-Party Risk",
    "Incident Response",
    "Data Privacy",
    "Network Security",
    "Application Security",
]


def _render_pill_chips(items: list[str], bg: str, fg: str, border: str, empty_label: str) -> str:
    """Render compact HTML pill badges for actor roles or SLA timeframes."""
    unique = []
    for item in items:
        val = str(item or "").strip()
        if val and val not in unique:
            unique.append(val)
    if not unique:
        return f'<span style="color:#64748b;font-size:0.82rem;">{html.escape(empty_label)}</span>'
    pills = [
        f'<span style="display:inline-block;margin:2px 4px 2px 0;padding:2px 9px;'
        f'border-radius:999px;background:{bg};color:{fg};border:1px solid {border};'
        f'font-size:0.78rem;font-weight:600;">{html.escape(val)}</span>'
        for val in unique
    ]
    return "".join(pills)


MOCK_SAMPLES_DIR = PROJECT_ROOT / "mock_samples"


def _list_local_mock_samples(extensions: tuple[str, ...]) -> list[Path]:
    """Return available synthetic test files in gitignored mock_samples/ if present."""
    if not MOCK_SAMPLES_DIR.exists():
        return []
    return sorted(
        p for p in MOCK_SAMPLES_DIR.iterdir() if p.is_file() and p.suffix.lower() in extensions
    )


def render_policy_ingest(actor: str) -> None:
    """Tab 4: PolicyIngest — Local .docx/.pdf parser with Side-by-Side Verification UI."""
    st.subheader("📥 PolicyIngest — Local Policy Parser & Verification / นำเข้านโยบายรายข้อ")
    st.caption(
        "Parse internal `.docx` or text-based `.pdf` policies 100% locally with Thai sara-am normalization, "
        "PDF header/footer margin cropping, scanned-page detection, and immutable SQLite versioning."
    )

    if st.session_state.get("policy_ingest_flash"):
        st.success(st.session_state.pop("policy_ingest_flash"))

    up_col, sample_col = st.columns([1.6, 1.0])
    with up_col:
        uploaded = st.file_uploader(
            "Upload Policy Document (.docx or .pdf)",
            type=["docx", "pdf"],
            key="policy_ingest_uploader",
            help="Files are parsed locally in memory — never uploaded to external APIs.",
        )

    mock_policy_files = _list_local_mock_samples((".docx", ".pdf"))
    selected_mock_path: Path | None = None
    with sample_col:
        if mock_policy_files:
            mock_labels = {"— None (Use Uploaded File) —": None}
            for p in mock_policy_files:
                mock_labels[p.name] = p
            chosen_mock = st.selectbox(
                "🧪 Or Load Local Mock Sample",
                options=list(mock_labels.keys()),
                key="policy_mock_sample_select",
                help="Synthetic Thai/English test files generated in gitignored mock_samples/.",
            )
            selected_mock_path = mock_labels[chosen_mock]

    if uploaded is not None:
        source_name = uploaded.name
        file_bytes = uploaded.getvalue()
    elif selected_mock_path is not None:
        source_name = selected_mock_path.name
        file_bytes = selected_mock_path.read_bytes()
    else:
        st.info(
            "Upload a `.docx` or `.pdf` policy file above (or pick a synthetic mock sample) to start "
            "side-by-side clause verification. Generate mock samples via `python scripts/generate_mock_samples.py`."
        )
        return

    file_ext = Path(source_name).suffix.lower()
    file_hash = hashlib.sha256(file_bytes).hexdigest()[:12]

    top_crop_pct = 0.0
    bottom_crop_pct = 0.0
    preview_page = 1

    if file_ext == ".pdf":
        c_top, c_bot, c_pg = st.columns([1.2, 1.2, 0.9])
        with c_top:
            top_crop_pct = float(
                st.slider(
                    "Top Margin Crop (%) — Remove Running Header",
                    min_value=0,
                    max_value=35,
                    value=8,
                    step=1,
                    key="policy_pdf_top_crop",
                )
            )
        with c_bot:
            bottom_crop_pct = float(
                st.slider(
                    "Bottom Margin Crop (%) — Remove Footer / Page #",
                    min_value=0,
                    max_value=35,
                    value=8,
                    step=1,
                    key="policy_pdf_bottom_crop",
                )
            )
        total_pdf_pages = max(1, get_pdf_page_count(file_bytes))
        with c_pg:
            preview_page = int(
                st.number_input(
                    f"Preview Page (1–{total_pdf_pages})",
                    min_value=1,
                    max_value=total_pdf_pages,
                    value=1,
                    step=1,
                    key="policy_pdf_preview_page",
                )
            )

    parse_sig = (source_name, file_hash, top_crop_pct, bottom_crop_pct)
    if st.session_state.get("policy_parse_sig") != parse_sig:
        with st.spinner("Parsing document locally with Thai text normalization..."):
            result = parse_policy_document(
                file_bytes,
                filename=source_name,
                top_crop_pct=top_crop_pct,
                bottom_crop_pct=bottom_crop_pct,
            )
        st.session_state["policy_parse_sig"] = parse_sig
        st.session_state["policy_parse_result"] = result
        st.session_state["policy_clauses_work"] = [c.to_dict() for c in result.clauses]
        st.session_state["policy_editor_rev"] = st.session_state.get("policy_editor_rev", 0) + 1
        st.session_state["policy_meta_sig"] = (source_name, file_hash)

    result = st.session_state["policy_parse_result"]
    clauses_work: list[dict[str, Any]] = st.session_state.get("policy_clauses_work", [])

    # Scanned PDF detection alert
    if result.has_scanned_pages:
        for warn in result.warnings:
            st.error(f"⚠️ {warn}")

    # Quick parse metrics
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("File Type", result.file_type.upper())
    s2.metric("Total Pages", result.total_pages)
    s3.metric("Extracted Clauses", len(clauses_work))
    s4.metric(
        "Scanned Pages",
        len(result.scanned_pages),
        delta="OCR Needed" if result.scanned_pages else "Text OK",
        delta_color="inverse" if result.scanned_pages else "normal",
    )

    st.divider()

    # Side-by-Side Verification Layout
    left_col, right_col = st.columns([0.95, 1.35], gap="large")

    with left_col:
        st.markdown("#### 📄 Original Document Preview / ตัวอย่างเอกสารต้นฉบับ")
        if result.file_type == "pdf":
            page_diag = next(
                (p for p in result.pages if p.page_number == preview_page),
                result.pages[0] if result.pages else None,
            )
            if page_diag and page_diag.is_scanned:
                st.warning(f"Page {preview_page}: **Scanned PDF - OCR Needed** ({page_diag.raw_char_count} chars detected)")
            elif page_diag:
                st.caption(
                    f"Page {preview_page}/{result.total_pages} — "
                    f"Extracted **{page_diag.cropped_char_count}** chars after {int(top_crop_pct)}% top / "
                    f"{int(bottom_crop_pct)}% bottom crop. Red shaded zones are excluded."
                )

            preview_png = render_pdf_page_preview(
                file_bytes,
                page_number=preview_page,
                dpi=140,
                top_crop_pct=top_crop_pct,
                bottom_crop_pct=bottom_crop_pct,
            )
            st.image(preview_png, width="stretch")

            if page_diag:
                with st.expander(f"Extracted Text — Page {preview_page} (Thai Normalized)"):
                    st.text(page_diag.text or "(No extractable text on this page)")
        else:
            st.caption(f"DOCX Section Preview — `{source_name}` ({result.total_pages} page(s))")
            with st.container(height=640, border=True):
                st.markdown(result.preview_markdown or "_No text extracted from DOCX._")

    with right_col:
        st.markdown("#### ✅ Metadata & Editable Clause Table / ตรวจสอบข้อมูลและแก้ไขรายข้อ")

        inferred = result.inferred_metadata
        meta_key_prefix = f"polmeta_{file_hash}"

        # Load existing active documents to warn when Immutable Versioning will supersede
        all_docs = get_documents()
        active_by_code = {d["doc_code"]: d for d in all_docs if d["status"] == "ACTIVE"}
        existing_doc_ids = {d["doc_id"] for d in all_docs}

        m1, m2, m3 = st.columns([1.2, 0.8, 1.0])
        with m1:
            doc_code = st.text_input(
                "Doc Code *",
                value=inferred.get("doc_code", "POL-NEW-01"),
                key=f"{meta_key_prefix}_code",
                help="Stable policy code (e.g., POL-CLD-01). Re-using an active code triggers Immutable Versioning.",
            ).strip().upper()
        with m2:
            version = st.text_input(
                "Version *",
                value=inferred.get("version", "1.0"),
                key=f"{meta_key_prefix}_ver",
                help="Semantic version without 'v' prefix (e.g., 2.0).",
            ).strip().lstrip("vV")
        with m3:
            inferred_type = inferred.get("doc_type", "POLICY")
            doc_type = st.selectbox(
                "Document Type",
                options=DOC_TYPES,
                index=DOC_TYPES.index(inferred_type) if inferred_type in DOC_TYPES else 0,
                key=f"{meta_key_prefix}_type",
            )

        candidate_doc_id = f"{doc_code}-v{version}" if doc_code and version else ""
        if candidate_doc_id in existing_doc_ids:
            st.error(
                f"🚫 `{candidate_doc_id}` already exists in SQLite. "
                "Immutable Versioning forbids overwriting — increment `Version` to create a new version."
            )
        elif doc_code in active_by_code:
            prev_doc = active_by_code[doc_code]
            st.warning(
                f"♻️ **Immutable Versioning Active:** Saving `{candidate_doc_id}` will mark existing "
                f"`{prev_doc['doc_id']}` (v{prev_doc['version']}) as `SUPERSEDED` and log `SUPERSEDE_VERSION`."
            )

        title = st.text_input(
            "Policy Title (Thai / English) *",
            value=inferred.get("title", ""),
            key=f"{meta_key_prefix}_title",
        )

        m4, m5, m6 = st.columns([1.1, 1.1, 1.0])
        with m4:
            inferred_domain = inferred.get("domain", "InfoSec")
            domain_options = list(COMMON_DOMAINS)
            if inferred_domain and inferred_domain not in domain_options:
                domain_options.insert(0, inferred_domain)
            domain = st.selectbox(
                "Domain *",
                options=domain_options,
                index=domain_options.index(inferred_domain) if inferred_domain in domain_options else 0,
                key=f"{meta_key_prefix}_domain",
            )
        with m5:
            owner_unit = st.text_input(
                "Owner Unit",
                value="Information Security Governance (ISG)",
                key=f"{meta_key_prefix}_owner",
            )
        with m6:
            next_review_dt = st.date_input(
                "Next Review Date",
                value=date.today() + timedelta(days=365),
                key=f"{meta_key_prefix}_review",
            )

        effective_dt = st.date_input(
            "Effective Date",
            value=date.today(),
            key=f"{meta_key_prefix}_effective",
        )

        # Editable clauses table
        editor_df = pd.DataFrame(
            clauses_work
            if clauses_work
            else [
                {
                    "parent_section": "บทนำ / General",
                    "clause_number": "1.1",
                    "clause_text": "",
                    "page_number": 1,
                    "keywords": "",
                }
            ]
        )
        for col_name, default_val in [
            ("parent_section", ""),
            ("clause_number", ""),
            ("clause_text", ""),
            ("page_number", 1),
            ("keywords", ""),
        ]:
            if col_name not in editor_df.columns:
                editor_df[col_name] = default_val
        editor_df = editor_df[
            ["parent_section", "clause_number", "clause_text", "page_number", "keywords"]
        ]

        rev = st.session_state.get("policy_editor_rev", 0)
        edited_df = st.data_editor(
            editor_df,
            key=f"policy_clause_editor_{file_hash}_{rev}",
            num_rows="dynamic",
            width="stretch",
            height=340,
            column_config={
                "parent_section": st.column_config.TextColumn("Parent Section", width="medium"),
                "clause_number": st.column_config.TextColumn("Clause #", width="small"),
                "clause_text": st.column_config.TextColumn("Clause Text (Editable)", width="large"),
                "page_number": st.column_config.NumberColumn("Page", min_value=1, step=1, width="small"),
                "keywords": st.column_config.TextColumn("Keywords", width="medium"),
            },
        )
        edited_records = edited_df.fillna("").to_dict(orient="records")

        # Merge / Split row tools
        if len(edited_records) >= 1:
            st.markdown("##### 🔧 Clause Merge / Split Tools")
            t1, t2, t3, t4 = st.columns([0.9, 1.3, 1.1, 1.1])
            with t1:
                row_choice = int(
                    st.number_input(
                        "Row # (1-based)",
                        min_value=1,
                        max_value=max(1, len(edited_records)),
                        value=1,
                        step=1,
                        key=f"policy_row_idx_{file_hash}",
                    )
                )
            with t2:
                split_delim = st.text_input(
                    "Split at Text (optional)",
                    value="",
                    placeholder="เว้นว่างเพื่อแบ่งกึ่งกลางหรือบรรทัดใหม่",
                    key=f"policy_split_delim_{file_hash}",
                )
            with t3:
                st.write("")
                st.write("")
                if st.button(
                    "🔗 Merge with Next",
                    disabled=row_choice >= len(edited_records),
                    width="stretch",
                    key=f"btn_merge_clause_{file_hash}",
                ):
                    st.session_state["policy_clauses_work"] = merge_clauses_at(
                        edited_records, row_choice - 1
                    )
                    st.session_state["policy_editor_rev"] = rev + 1
                    st.rerun()
            with t4:
                st.write("")
                st.write("")
                if st.button(
                    "✂️ Split Row",
                    width="stretch",
                    key=f"btn_split_clause_{file_hash}",
                ):
                    st.session_state["policy_clauses_work"] = split_clause_at(
                        edited_records,
                        row_choice - 1,
                        split_delimiter=split_delim or None,
                    )
                    st.session_state["policy_editor_rev"] = rev + 1
                    st.rerun()

        st.divider()
        if st.button(
            "💾 Approve & Save Policy to DB",
            type="primary",
            width="stretch",
            disabled=candidate_doc_id in existing_doc_ids,
            key=f"btn_save_policy_{file_hash}",
        ):
            try:
                saved = save_verified_policy(
                    doc_code=doc_code,
                    title=title,
                    domain=domain,
                    doc_type=doc_type,
                    version=version,
                    clauses=edited_records,
                    owner_unit=owner_unit,
                    effective_date=effective_dt.isoformat(),
                    next_review_date=next_review_dt.isoformat(),
                    actor=actor,
                    db_path=DEFAULT_DB_PATH,
                )
                sup_msg = (
                    f" Superseded previous active version(s): {', '.join(saved['superseded_doc_ids'])}."
                    if saved["superseded_doc_ids"]
                    else " Recorded as initial ACTIVE version."
                )
                st.session_state["policy_ingest_flash"] = (
                    f"Saved `{saved['doc_id']}` with {saved['clause_count']} verified clause(s) to "
                    f"`data/regmap.db`.{sup_msg}"
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Failed to save policy: {exc}")


def render_flow_ingest(actor: str) -> None:
    """Tab 5: FlowIngest — Native XML (.drawio/.vsdx) & Local VLM with 3-Pane Verification UI."""
    st.subheader("🔀 FlowIngest — Flowchart Parser & 3-Pane Verification / นำเข้าแผนภาพขั้นตอนงาน")
    st.caption(
        "Convert `.drawio` / `.vsdx` diagrams directly via local XML parsing, or extract `.pdf` / image "
        "flowcharts using a Local VLM (Ollama) or offline Demo/Mock VLM mode — verified with live offline Mermaid.js."
    )

    if st.session_state.get("flow_ingest_flash"):
        st.success(st.session_state.pop("flow_ingest_flash"))

    up_col, sample_col = st.columns([1.6, 1.0])
    with up_col:
        uploaded = st.file_uploader(
            "Upload Flowchart (.drawio, .vsdx, .pdf, .png, .jpg)",
            type=["drawio", "vsdx", "pdf", "png", "jpg", "jpeg"],
            key="flow_ingest_uploader",
            help="All diagram parsing stays 100% local.",
        )

    mock_flow_files = _list_local_mock_samples((".drawio", ".vsdx", ".pdf", ".png", ".jpg", ".jpeg"))
    selected_mock_path: Path | None = None
    with sample_col:
        if mock_flow_files:
            mock_labels = {"— None (Use Uploaded File) —": None}
            for p in mock_flow_files:
                mock_labels[p.name] = p
            chosen_mock = st.selectbox(
                "🧪 Or Load Local Mock Sample",
                options=list(mock_labels.keys()),
                key="flow_mock_sample_select",
                help="Synthetic Thai/English flowcharts generated in gitignored mock_samples/.",
            )
            selected_mock_path = mock_labels[chosen_mock]

    if uploaded is not None:
        source_name = uploaded.name
        file_bytes = uploaded.getvalue()
    elif selected_mock_path is not None:
        source_name = selected_mock_path.name
        file_bytes = selected_mock_path.read_bytes()
    else:
        st.info(
            "Upload a `.drawio`, `.vsdx`, `.pdf`, or `.png`/`.jpg` flowchart above (or pick a local mock sample) "
            "to launch the 3-pane verification workbench (Original Preview | Mermaid & Steps | Live Offline Diagram)."
        )
        return

    file_ext = Path(source_name).suffix.lower()
    file_hash = hashlib.sha256(file_bytes).hexdigest()[:12]

    # Source-specific extraction pipeline
    if file_ext in (".drawio", ".vsdx"):
        sig = (source_name, file_hash, file_ext)
        if st.session_state.get("flow_parse_sig") != sig:
            try:
                with st.spinner(f"Parsing native {file_ext} XML locally..."):
                    res = (
                        parse_drawio(file_bytes, filename=source_name)
                        if file_ext == ".drawio"
                        else parse_vsdx(file_bytes, filename=source_name)
                    )
                st.session_state["flow_parse_sig"] = sig
                st.session_state["flow_parse_result"] = res
                st.session_state["flow_mermaid_work"] = res.mermaid_code
                st.session_state["flow_steps_work"] = [s.to_dict() for s in res.steps]
                st.session_state["flow_editor_rev"] = st.session_state.get("flow_editor_rev", 0) + 1
            except Exception as exc:
                st.error(f"Could not parse `{source_name}`: {exc}")
                return
    else:
        # PDF or Image Flowchart: high-DPI render + crop + Local VLM / Mock VLM controls
        vlm_col1, vlm_col2 = st.columns([1.2, 1.4])
        with vlm_col1:
            use_mock_vlm = st.toggle(
                "🧪 Demo/Mock Local VLM (Offline Mode)",
                value=True,
                key=f"flow_mock_vlm_{file_hash}",
                help="Enable to test the full 3-pane verification & DB save workflow offline without a running Ollama server.",
            )
            if not use_mock_vlm:
                vlm_base_url = st.text_input(
                    "Local VLM Endpoint (Ollama OpenAI-compatible)",
                    value=DEFAULT_LOCAL_VLM_BASE_URL,
                    key=f"flow_vlm_url_{file_hash}",
                    help="Local/LAN endpoints only (e.g., http://localhost:11434/v1).",
                )
                vlm_model = st.text_input(
                    "Local VLM Model",
                    value=DEFAULT_LOCAL_VLM_MODEL,
                    key=f"flow_vlm_model_{file_hash}",
                )
            else:
                vlm_base_url = DEFAULT_LOCAL_VLM_BASE_URL
                vlm_model = DEFAULT_LOCAL_VLM_MODEL

        with vlm_col2:
            if file_ext == ".pdf":
                total_pages = max(1, get_pdf_page_count(file_bytes))
                p_col, d_col = st.columns(2)
                with p_col:
                    pdf_page = int(
                        st.number_input(
                            f"PDF Page (1–{total_pages})",
                            min_value=1,
                            max_value=total_pages,
                            value=1,
                            step=1,
                            key=f"flow_pdf_page_{file_hash}",
                        )
                    )
                with d_col:
                    pdf_dpi = int(
                        st.select_slider(
                            "Render DPI",
                            options=[150, 200, 250, 300],
                            value=200,
                            key=f"flow_pdf_dpi_{file_hash}",
                        )
                    )
            else:
                pdf_page = 1
                pdf_dpi = 200

            with st.expander("✂️ Crop Flowchart Area (%)", expanded=False):
                cr1, cr2, cr3, cr4 = st.columns(4)
                crop_top = float(cr1.slider("Top %", 0, 40, 0, 1, key=f"f_ct_{file_hash}"))
                crop_bot = float(cr2.slider("Bottom %", 0, 40, 0, 1, key=f"f_cb_{file_hash}"))
                crop_left = float(cr3.slider("Left %", 0, 40, 0, 1, key=f"f_cl_{file_hash}"))
                crop_right = float(cr4.slider("Right %", 0, 40, 0, 1, key=f"f_cr_{file_hash}"))

        # Render / crop preview image live
        if file_ext == ".pdf":
            working_img_bytes = render_pdf_flowchart_page(
                file_bytes,
                page_number=pdf_page,
                dpi=pdf_dpi,
                left_pct=crop_left,
                top_pct=crop_top,
                right_pct=crop_right,
                bottom_pct=crop_bot,
            )
        else:
            working_img_bytes = crop_image_bytes(
                file_bytes,
                left_pct=crop_left,
                top_pct=crop_top,
                right_pct=crop_right,
                bottom_pct=crop_bot,
            )

        extract_clicked = st.button(
            "🔍 Extract Flowchart to Mermaid & Steps"
            + (" (Demo/Mock VLM)" if use_mock_vlm else f" ({vlm_model})"),
            type="primary",
            key=f"btn_extract_flow_{file_hash}",
        )

        img_sig = (source_name, file_hash, pdf_page, pdf_dpi, crop_top, crop_bot, crop_left, crop_right)
        need_initial_mock = use_mock_vlm and st.session_state.get("flow_parse_sig_base") != (source_name, file_hash)

        if extract_clicked or need_initial_mock:
            try:
                with st.spinner("Extracting flowchart into Mermaid.js and structured steps..."):
                    if use_mock_vlm:
                        res = extract_flow_via_mock_vlm(
                            image_bytes=working_img_bytes,
                            filename=source_name,
                        )
                    else:
                        res = extract_flow_via_local_vlm(
                            image_bytes=working_img_bytes,
                            filename=source_name,
                            base_url=vlm_base_url,
                            model=vlm_model,
                        )
                st.session_state["flow_parse_sig"] = img_sig
                st.session_state["flow_parse_sig_base"] = (source_name, file_hash)
                st.session_state["flow_parse_result"] = res
                st.session_state["flow_mermaid_work"] = res.mermaid_code
                st.session_state["flow_steps_work"] = [s.to_dict() for s in res.steps]
                st.session_state["flow_editor_rev"] = st.session_state.get("flow_editor_rev", 0) + 1
            except Exception as exc:
                st.error(
                    f"Local VLM extraction failed: {exc}\n\n"
                    "Tip: Verify Ollama is running locally (e.g., `ollama serve`), or enable the "
                    "**Demo/Mock Local VLM** toggle to test offline."
                )
                st.image(working_img_bytes, caption="Cropped Flowchart Image Preview", width="stretch")
                return
        elif st.session_state.get("flow_parse_result") is not None:
            # Keep latest cropped preview image attached even before re-extracting
            st.session_state["flow_parse_result"].preview_image_bytes = working_img_bytes
        else:
            st.image(working_img_bytes, caption="Cropped Flowchart Preview — click Extract above", width="stretch")
            return

    res = st.session_state.get("flow_parse_result")
    if res is None:
        return

    for warn in res.warnings:
        st.info(f"ℹ️ {warn}")

    # Flow Metadata Bar
    active_docs = get_documents(status="ACTIVE")
    if not active_docs:
        st.warning("Please seed or ingest at least one ACTIVE parent Policy before saving a Flowchart.")
        return

    doc_choice_map = {
        f"{d['doc_code']} v{d['version']} — {d['domain']} ({d['doc_id']})": d["doc_id"]
        for d in active_docs
    }
    all_flows = get_process_flows(status=None)
    existing_flow_ids = {f["flow_id"] for f in all_flows}
    active_flows = [f for f in all_flows if f["status"] == "ACTIVE"]

    inferred = res.inferred_metadata
    fmeta_prefix = f"flwmeta_{file_hash}"

    fm1, fm2, fm3, fm4 = st.columns([1.0, 0.7, 1.6, 1.4])
    with fm1:
        flow_code = st.text_input(
            "Flow Code *",
            value=inferred.get("flow_code", "FLW-NEW-01"),
            key=f"{fmeta_prefix}_code",
            help="Stable flowchart code (e.g., FLW-VND-01 or FLW-IR-01).",
        ).strip().upper()
    with fm2:
        flow_version = st.text_input(
            "Version *",
            value=inferred.get("version", "1.0"),
            key=f"{fmeta_prefix}_ver",
        ).strip().lstrip("vV")
    with fm3:
        flow_name = st.text_input(
            "Flow Name (Thai / English) *",
            value=inferred.get("flow_name", ""),
            key=f"{fmeta_prefix}_name",
        )
    with fm4:
        selected_parent_label = st.selectbox(
            "Parent Policy Document *",
            options=list(doc_choice_map.keys()),
            key=f"{fmeta_prefix}_doc",
        )
        parent_doc_id = doc_choice_map[selected_parent_label]

    candidate_flow_id = f"{flow_code}-v{flow_version}" if flow_code and flow_version else ""
    matching_active_flows = [
        f["flow_id"]
        for f in active_flows
        if f["flow_id"].startswith(f"{flow_code}-v") or f["flow_name"] == flow_name.strip()
    ]
    if candidate_flow_id in existing_flow_ids:
        st.error(
            f"🚫 `{candidate_flow_id}` already exists. "
            "Immutable Versioning forbids overwriting — increment `Version` to save a new version."
        )
    elif matching_active_flows:
        st.warning(
            f"♻️ **Immutable Versioning Active:** Saving `{candidate_flow_id}` will mark "
            f"`{', '.join(matching_active_flows)}` as `SUPERSEDED` and log `SUPERSEDE_VERSION`."
        )

    st.divider()

    # 3-Pane Verification UI
    pane_left, pane_mid, pane_right = st.columns([0.9, 1.35, 1.15], gap="medium")

    with pane_left:
        st.markdown("#### 🖼️ 1. Original Flowchart Preview")
        if res.preview_image_bytes:
            st.image(
                res.preview_image_bytes,
                caption=f"{res.source_filename} ({res.source_type})",
                width="stretch",
            )
            with st.expander("Extraction Details"):
                st.markdown(res.summary_markdown)
        else:
            with st.container(height=580, border=True):
                st.markdown(res.summary_markdown)

    with pane_mid:
        st.markdown("#### ✏️ 2. Editable Mermaid & Flow Steps")
        rev = st.session_state.get("flow_editor_rev", 0)
        edited_mermaid = st.text_area(
            "Mermaid.js Source (`flowchart TD`)",
            value=st.session_state.get("flow_mermaid_work", res.mermaid_code),
            height=220,
            key=f"flow_mermaid_area_{file_hash}_{rev}",
            help="Edit Mermaid code directly — changes render live in Pane 3.",
        )

        # Build active Policy Clause ID options for linking
        active_clauses = get_clauses(status="ACTIVE")
        clause_id_options = [""] + [c["clause_id"] for c in active_clauses]

        steps_work = st.session_state.get("flow_steps_work", [])
        steps_df = pd.DataFrame(
            steps_work
            if steps_work
            else [
                {
                    "step_order": 1,
                    "actor_role": "SOC Analyst",
                    "action_desc": "",
                    "sla_timeframe": "",
                    "decision_condition": "",
                    "linked_clause_id": "",
                }
            ]
        )
        for col_name, default_val in [
            ("step_order", 1),
            ("actor_role", ""),
            ("action_desc", ""),
            ("sla_timeframe", ""),
            ("decision_condition", ""),
            ("linked_clause_id", ""),
        ]:
            if col_name not in steps_df.columns:
                steps_df[col_name] = default_val
        steps_df = steps_df[
            [
                "step_order",
                "actor_role",
                "action_desc",
                "sla_timeframe",
                "decision_condition",
                "linked_clause_id",
            ]
        ]

        # Highlight extracted Actor Roles and SLA Timeframes
        roles_html = _render_pill_chips(
            list(steps_df["actor_role"]),
            bg="#eff6ff",
            fg="#1d4ed8",
            border="#bfdbfe",
            empty_label="No roles detected",
        )
        slas_html = _render_pill_chips(
            list(steps_df["sla_timeframe"]),
            bg="#fef3c7",
            fg="#b45309",
            border="#fde68a",
            empty_label="No SLA timeframes detected",
        )
        st.markdown(
            f"<div style='margin-bottom:8px;line-height:1.8;'>"
            f"<strong style='font-size:0.8rem;'>👤 Actor Roles:</strong> {roles_html}<br/>"
            f"<strong style='font-size:0.8rem;'>⏱️ SLA Timeframes:</strong> {slas_html}"
            f"</div>",
            unsafe_allow_html=True,
        )

        edited_steps_df = st.data_editor(
            steps_df,
            key=f"flow_steps_editor_{file_hash}_{rev}",
            num_rows="dynamic",
            width="stretch",
            height=290,
            column_config={
                "step_order": st.column_config.NumberColumn("#", min_value=1, step=1, width="small"),
                "actor_role": st.column_config.TextColumn("Actor Role", width="medium"),
                "action_desc": st.column_config.TextColumn("Action Description", width="large"),
                "sla_timeframe": st.column_config.TextColumn("SLA Timeframe", width="medium"),
                "decision_condition": st.column_config.TextColumn("Decision Condition", width="medium"),
                "linked_clause_id": st.column_config.SelectboxColumn(
                    "Linked Policy Clause ID",
                    options=clause_id_options,
                    width="medium",
                ),
            },
        )
        edited_step_records = edited_steps_df.fillna("").to_dict(orient="records")

    with pane_right:
        st.markdown("#### 🔀 3. Live Offline Mermaid Diagram")
        mermaid_digest = hashlib.md5(edited_mermaid.encode("utf-8")).hexdigest()[:8]
        render_mermaid(
            edited_mermaid,
            height=580,
            element_id=f"ingest_flow_{file_hash}_{mermaid_digest}",
        )

    st.divider()
    if st.button(
        "💾 Approve & Save Flowchart to DB",
        type="primary",
        width="stretch",
        disabled=candidate_flow_id in existing_flow_ids,
        key=f"btn_save_flow_{file_hash}",
    ):
        try:
            saved = save_verified_flow(
                flow_code=flow_code,
                doc_id=parent_doc_id,
                flow_name=flow_name,
                version=flow_version,
                mermaid_code=edited_mermaid,
                steps=edited_step_records,
                source_image_bytes=res.preview_image_bytes,
                actor=actor,
                db_path=DEFAULT_DB_PATH,
            )
            sup_msg = (
                f" Superseded previous active flow(s): {', '.join(saved['superseded_flow_ids'])}."
                if saved["superseded_flow_ids"]
                else " Recorded as initial ACTIVE flow version."
            )
            st.session_state["flow_ingest_flash"] = (
                f"Saved `{saved['flow_id']}` with {saved['step_count']} verified step(s) to "
                f"`data/regmap.db`.{sup_msg}"
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Failed to save flowchart: {exc}")


def main() -> None:
    st.set_page_config(
        page_title="RegMap — Regulatory-to-Policy Mapping",
        page_icon="🛡️",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    # Ensure database schema exists on startup
    init_db(db_path=DEFAULT_DB_PATH, reset=False)
    summary = get_database_summary(db_path=DEFAULT_DB_PATH)
    actor = render_sidebar(summary)

    st.title("🛡️ RegMap — Regulatory-to-Policy Mapping & Impact Analyzer")
    st.caption(
        "Local-first Mini-GRC workbench mapping BoT / NCSA obligations to Policy Clauses & Process Flowchart Steps."
    )

    if summary["active_documents"] == 0 and summary["mappings"] == 0:
        st.warning(
            "Database `data/regmap.db` is initialized but currently empty. "
            "Run `python core/seed_mock.py`, click below to seed mock data, or ingest a policy in Tab 4."
        )
        if st.button("Seed Phase 1 Mock Data Now", type="primary"):
            seed_database(db_path=DEFAULT_DB_PATH, reset=True)
            st.rerun()

    tab1, tab2, tab3, tab4, tab5 = st.tabs(
        [
            "📊 Executive Dashboard",
            "📚 Policy & Flow Explorer",
            "🧭 Regulatory Mapping Matrix",
            "📥 PolicyIngest",
            "🔀 FlowIngest",
        ]
    )

    with tab1:
        render_executive_dashboard(summary)
    with tab2:
        render_policy_and_flow_explorer()
    with tab3:
        render_mapping_matrix(actor=actor)
    with tab4:
        render_policy_ingest(actor=actor)
    with tab5:
        render_flow_ingest(actor=actor)


if __name__ == "__main__":
    main()
