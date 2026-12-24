"""RegMap — Local-First Regulatory-to-Policy Mapping & Impact Analyzer (Phase 1 MVP).

Streamlit 3-tab application:
  - Tab 1: Executive Dashboard (Compliance Rate %, Gap Breakdown, Upcoming Annual Reviews)
  - Tab 2: Policy & Flow Explorer (Searchable Clauses, Live Mermaid Renderer, Flow Steps)
  - Tab 3: Regulatory Mapping Matrix (Filters, Human Verification, Redline Editor, Power BI CSV Export)
"""

from __future__ import annotations

import html
import json
import re
from datetime import date, datetime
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
    update_compliance_mapping,
)
from core.seed_mock import seed_database
from export.powerbi_export import export_mappings_to_csv_bytes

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
        st.caption("Local-First Regulatory-to-Policy Mapping (Phase 1 MVP)")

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

        if summary["superseded_documents"] > 0:
            st.caption(
                f"Immutable Archive: {summary['superseded_documents']} superseded document version(s)"
            )
        if summary["last_audit_at"]:
            st.caption(f"Last Audit Activity: {summary['last_audit_at']} UTC")

        st.divider()
        actor = st.text_input(
            "Active Reviewer (Audit Actor)",
            value="Compliance Officer",
            help="Recorded in audit_logs whenever you verify a gap or edit a proposed redline.",
        )

        with st.expander("Database Maintenance"):
            st.caption(
                "Reset and re-populate `data/regmap.db` with Phase 1 synthetic Thai/English banking mock data."
            )
            if st.button("Reset & Seed Mock Data", type="secondary", width="stretch"):
                seed_database(db_path=DEFAULT_DB_PATH, reset=True)
                st.success("Database re-seeded with Phase 1 mock data.")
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

    flows = get_process_flows(status="ACTIVE")
    if not flows:
        st.info("No active process flowcharts found in the database.")
        return

    flow_map = {
        f"{f['flow_id']} — {f['flow_name']} (v{f['version']})": f for f in flows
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
            "Run `python core/seed_mock.py` or click below to populate Phase 1 mock data."
        )
        if st.button("Seed Phase 1 Mock Data Now", type="primary"):
            seed_database(db_path=DEFAULT_DB_PATH, reset=True)
            st.rerun()
        return

    tab1, tab2, tab3 = st.tabs(
        [
            "📊 Executive Dashboard",
            "📚 Policy & Flow Explorer",
            "🧭 Regulatory Mapping Matrix",
        ]
    )

    with tab1:
        render_executive_dashboard(summary)
    with tab2:
        render_policy_and_flow_explorer()
    with tab3:
        render_mapping_matrix(actor=actor)


if __name__ == "__main__":
    main()
