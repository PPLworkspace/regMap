"""RegMap — Local-First Regulatory-to-Policy Mapping & Impact Analyzer (Phase 3).

Streamlit 6-tab application:
  - Tab 1: Executive Dashboard (Compliance Rate %, Gap Breakdown, Upcoming Annual Reviews)
  - Tab 2: Policy & Flow Explorer (Searchable Clauses, Live Mermaid Renderer, Flow Steps)
  - Tab 3: Regulatory Mapping Matrix (Filters, Human Verification, Redline Editor, Power BI CSV & Committee Report Export)
  - Tab 4: PolicyIngest (.docx/.pdf parser, PDF margin crop, Scanned PDF detection, Side-by-Side Verification)
  - Tab 5: FlowIngest (.drawio/.vsdx XML & Local VLM extractor, 3-Pane Live Offline Mermaid Verification)
  - Tab 6: Regulatory Impact Analyzer (Obligation Extractor, Hybrid Retrieval, Dual-Check Gap Engine, Committee Redline Export)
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

from analyzer.gap_engine import (
    GapAnalysisResult,
    analyze_regulation_gaps,
    save_gap_results,
)
from analyzer.obligation_extractor import (
    SAMPLE_REGULATORY_CIRCULAR_TEXT,
    extract_obligations,
    save_extracted_regulation,
)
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
    get_reg_obligations,
    get_reg_sources,
    init_db,
    save_verified_flow,
    save_verified_policy,
    update_compliance_mapping,
)
from core.llm_client import (
    DEFAULT_CHAT_MODEL,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_LOCAL_LLM_BASE_URL,
    LocalEndpointViolationError,
    LocalLLMClient,
    validate_local_endpoint_url,
)
from core.seed_mock import seed_database
from core.vector_store import LocalHybridStore
from export.committee_report import (
    compute_mermaid_unified_diff,
    generate_committee_report_docx_bytes,
    generate_committee_report_markdown_bytes,
)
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


def render_sidebar(summary: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Render sidebar with local-first status, DB counts, Local AI Settings, and actor."""
    with st.sidebar:
        st.title("🛡️ RegMap")
        st.caption("Local-First Regulatory-to-Policy Mapping (Phase 3: AI Impact & Redline)")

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

        with st.expander("🤖 Local AI Settings", expanded=False):
            st.caption(
                "Local-only OpenAI-compatible runtime (e.g., Ollama). "
                "Public cloud LLM APIs are strictly blocked."
            )
            llm_base_url = st.text_input(
                "Ollama Base URL",
                value=st.session_state.get("local_ai_base_url", DEFAULT_LOCAL_LLM_BASE_URL),
                key="local_ai_base_url",
                help="Allowed: localhost, 127.0.0.1, private LAN IPs, or REGMAP_ALLOWED_INTERNAL_HOSTS.",
            )
            chat_model = st.text_input(
                "Chat Model",
                value=st.session_state.get("local_ai_chat_model", DEFAULT_CHAT_MODEL),
                key="local_ai_chat_model",
                help="Recommended local models: qwen2.5:7b, typhoon2, llama3.1:8b",
            )
            embedding_model = st.text_input(
                "Embedding Model",
                value=st.session_state.get("local_ai_embedding_model", DEFAULT_EMBEDDING_MODEL),
                key="local_ai_embedding_model",
                help="Recommended local models: bge-m3, nomic-embed-text (auto-falls back to local TF-IDF if offline).",
            )

            url_valid = True
            try:
                validate_local_endpoint_url(llm_base_url)
            except LocalEndpointViolationError as exc:
                url_valid = False
                st.error(f"🚫 {exc}")

            if st.button(
                "🔌 Test Connection",
                type="secondary",
                width="stretch",
                disabled=not url_valid,
                key="btn_test_local_ai",
            ):
                try:
                    client = LocalLLMClient(
                        base_url=llm_base_url,
                        chat_model=chat_model,
                        embedding_model=embedding_model,
                    )
                    st.session_state["local_ai_health"] = client.check_health(timeout_seconds=3.0)
                except Exception as exc:
                    st.error(f"Connection test failed: {exc}")

            health = st.session_state.get("local_ai_health")
            if health is not None:
                if health.reachable and health.chat_model_available:
                    st.success(
                        f"✅ Reachable ({health.latency_ms:.0f} ms) · Chat model `{health.chat_model}` ready"
                        + (
                            f" · Embed `{health.embedding_model}` ready"
                            if health.embedding_model_available
                            else f" · Embed `{health.embedding_model}` not installed (TF-IDF fallback active)"
                        )
                    )
                elif health.reachable:
                    st.warning(
                        f"⚠️ Server reachable ({health.latency_ms:.0f} ms), but `{health.chat_model}` not found. "
                        f"Installed: {', '.join(health.available_models[:5]) or 'none'}"
                    )
                else:
                    st.info(
                        f"🟡 Offline: {health.status_message}"
                    )

            if st.button(
                "🔄 Rebuild Hybrid Search Index",
                type="secondary",
                width="stretch",
                key="btn_rebuild_hybrid_idx",
            ):
                store = LocalHybridStore(db_path=DEFAULT_DB_PATH)
                stats = store.rebuild_index()
                st.success(
                    f"Indexed {stats['active_clauses_indexed']} ACTIVE clause(s) & "
                    f"{stats['active_flow_steps_indexed']} ACTIVE flow step(s) (SUPERSEDED excluded)."
                )

        with st.expander("Database Maintenance"):
            st.caption(
                "Reset and re-populate `data/regmap.db` with synthetic Thai/English banking mock data."
            )
            if st.button("Reset & Seed Mock Data", type="secondary", width="stretch"):
                seed_database(db_path=DEFAULT_DB_PATH, reset=True)
                st.success("Database re-seeded with mock data.")
                st.rerun()

    ai_config = {
        "base_url": llm_base_url,
        "chat_model": chat_model,
        "embedding_model": embedding_model,
        "url_valid": url_valid,
    }
    return (actor.strip() or "Compliance Officer"), ai_config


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
    """Tab 3: Regulatory Mapping Matrix with Filters, Verification, Redline Editor & Exports."""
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

    # Export Action Bar: Power BI CSV + Committee Redline Report (.docx & .md)
    today_stamp = datetime.now().strftime("%Y%m%d")
    export_bytes = export_mappings_to_csv_bytes(rows=filtered_mappings)
    docx_bytes = generate_committee_report_docx_bytes(rows=filtered_mappings)
    md_bytes = generate_committee_report_markdown_bytes(rows=filtered_mappings)

    ex1, ex2, ex3 = st.columns(3)
    with ex1:
        st.download_button(
            label="📥 Export CSV for Power BI",
            data=export_bytes,
            file_name=f"regmap_powerbi_export_{today_stamp}.csv",
            mime="text/csv",
            type="primary",
            width="stretch",
            key="tab3_dl_csv",
            help="Downloads filtered mappings as a flat UTF-8 BOM CSV compatible with Power BI and Thai Excel.",
        )
    with ex2:
        st.download_button(
            label="📄 Export Committee Report (.docx)",
            data=docx_bytes,
            file_name=f"regmap_committee_redline_{today_stamp}.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            type="secondary",
            width="stretch",
            key="tab3_dl_docx",
            help="Generates formal Thai-styled Governance Committee Redline Report (.docx) with Flowchart Appendix.",
        )
    with ex3:
        st.download_button(
            label="📝 Export Committee Report (.md)",
            data=md_bytes,
            file_name=f"regmap_committee_redline_{today_stamp}.md",
            mime="text/markdown",
            type="secondary",
            width="stretch",
            key="tab3_dl_md",
            help="Generates GitHub-Flavored Markdown Committee Redline Report with Mermaid diffs.",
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


def _build_local_llm_client(ai_config: dict[str, Any]) -> LocalLLMClient | None:
    """Instantiate LocalLLMClient from sidebar AI config if URL passes Local-Only Guard."""
    if not ai_config.get("url_valid", False):
        return None
    try:
        return LocalLLMClient(
            base_url=ai_config["base_url"],
            chat_model=ai_config["chat_model"],
            embedding_model=ai_config["embedding_model"],
            temperature=0.1,
        )
    except LocalEndpointViolationError:
        return None


def _working_results_to_report_rows(
    results: list[GapAnalysisResult],
    reg_source: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Convert in-memory GapAnalysisResult objects into Committee Report row dicts."""
    rs = reg_source or {}
    rows: list[dict[str, Any]] = []
    for r in results:
        hit_map = {h["item_id"]: h for h in (r.retrieved_clauses + r.retrieved_flow_steps)}
        matched = hit_map.get(r.target_id or "")
        meta = (matched or {}).get("metadata", {})
        rows.append(
            {
                "mapping_id": f"MAP-{r.obligation_id}",
                "obligation_id": r.obligation_id,
                "reg_source_id": rs.get("reg_source_id", ""),
                "authority": rs.get("authority", ""),
                "reg_ref_number": rs.get("ref_number", ""),
                "reg_title": rs.get("title", ""),
                "reg_effective_date": rs.get("effective_date", ""),
                "compliance_deadline": rs.get("compliance_deadline", r.target_close_date or ""),
                "section_ref": r.section_ref,
                "obligation_text": r.obligation_text,
                "requirement_level": r.requirement_level,
                "expected_sla": r.expected_sla,
                "domain_tag": r.domain_tag,
                "target_type": r.target_type,
                "target_id": r.target_id,
                "target_label": r.target_label,
                "target_doc_title": meta.get("doc_title", ""),
                "policy_domain": meta.get("domain", r.domain_tag),
                "clause_section": meta.get("parent_section", ""),
                "current_clause_text": meta.get("clause_text", r.current_reference_text),
                "target_flow_name": meta.get("flow_name", ""),
                "current_mermaid_code": r.current_mermaid_code or meta.get("mermaid_code", ""),
                "flow_actor_role": meta.get("actor_role", ""),
                "flow_action_desc": meta.get("action_desc", ""),
                "flow_sla_timeframe": meta.get("sla_timeframe", ""),
                "flow_decision_condition": meta.get("decision_condition", ""),
                "gap_status": r.gap_status,
                "ai_confidence": r.ai_confidence,
                "ai_rationale": r.ai_rationale,
                "human_verified": 0,
                "proposed_redline_text": r.proposed_redline_text,
                "proposed_mermaid_code": r.proposed_mermaid_code,
                "remediation_owner": r.remediation_owner,
                "remediation_status": "CLOSED" if r.gap_status == "COMPLIANT" else "OPEN",
                "target_close_date": r.target_close_date,
            }
        )
    return rows


def render_regulatory_impact_analyzer(actor: str, ai_config: dict[str, Any]) -> None:
    """Tab 6: Regulatory Impact Analyzer — 3-step Obligation -> Dual-Check Gap -> Committee Redline Export."""
    st.subheader("🔍 Regulatory Impact Analyzer / วิเคราะห์ผลกระทบประกาศและร่างแก้ไขนโยบาย")
    st.caption(
        "End-to-end local-first workflow: Extract regulatory obligations -> Hybrid Retrieval (FTS5 + Local Embeddings/TF-IDF RRF) "
        "on ACTIVE Clauses & Flows -> Dual-Check Gap Analysis (Policy Text + Flow SLA/Role) -> Committee Redline Report (.docx & .md)."
    )

    if st.session_state.get("tab6_flash"):
        st.success(st.session_state.pop("tab6_flash"))

    # =========================================================================
    # STEP 1: Input/Upload New Regulator Circular + Metadata -> Extract & Save
    # =========================================================================
    st.markdown("### Step 1: Regulatory Circular Input & Obligation Breakdown")

    src_col, mode_col = st.columns([1.4, 1.6])
    with src_col:
        input_method = st.radio(
            "Input Method",
            options=["Paste Regulatory Text", "Upload Circular (.pdf / .docx)"],
            horizontal=True,
            key="tab6_input_method",
        )
    with mode_col:
        use_local_llm = st.checkbox(
            f"Use Local LLM (`{ai_config['chat_model']}` @ `{ai_config['base_url']}`) when reachable",
            value=True,
            key="tab6_use_local_llm",
            help="Automatically falls back to the deterministic Thai/English heuristic engine when Ollama is offline.",
        )

    pasted_text = ""
    uploaded_bytes: bytes | None = None
    uploaded_name: str | None = None
    pdf_top_crop = 0.0
    pdf_bot_crop = 0.0

    if input_method == "Paste Regulatory Text":
        btn_col, hint_col = st.columns([1.2, 2.5])
        with btn_col:
            if st.button(
                "🧪 Load Sample BoT/NCSA Circular",
                type="secondary",
                width="stretch",
                key="tab6_load_sample_btn",
            ):
                st.session_state["tab6_pasted_circular"] = SAMPLE_REGULATORY_CIRCULAR_TEXT
                st.rerun()
        with hint_col:
            st.caption(
                "Synthetic Thai/English BoT & NCSA circular covering CII 2-hour notification, "
                "Phishing-Resistant MFA, Cloud BYOK, Third-Party SLA, and AI Security/SBOM."
            )

        pasted_text = st.text_area(
            "Regulatory Circular / Announcement Text (Thai or English)",
            value=st.session_state.get("tab6_pasted_circular", ""),
            height=190,
            key="tab6_pasted_circular",
            placeholder="วางข้อความประกาศ/หนังสือเวียน ธปท., สกมช., PDPC หรือ ISO/IEC 27001 ที่นี่...",
        )
    else:
        reg_file = st.file_uploader(
            "Upload Regulatory Circular (.pdf or .docx)",
            type=["pdf", "docx"],
            key="tab6_reg_file_uploader",
            help="Parsed 100% locally via PolicyIngest normalization (Thai sara-am cleanup).",
        )
        if reg_file is not None:
            uploaded_bytes = reg_file.getvalue()
            uploaded_name = reg_file.name
            if uploaded_name.lower().endswith(".pdf"):
                c_tc, c_bc = st.columns(2)
                with c_tc:
                    pdf_top_crop = float(
                        st.slider("Top Margin Crop (%)", 0, 30, 5, key="tab6_pdf_top_crop")
                    )
                with c_bc:
                    pdf_bot_crop = float(
                        st.slider("Bottom Margin Crop (%)", 0, 30, 5, key="tab6_pdf_bot_crop")
                    )

    if st.button(
        "✨ Extract Regulatory Obligations",
        type="primary",
        key="tab6_btn_extract",
    ):
        has_input = bool(pasted_text.strip()) if input_method == "Paste Regulatory Text" else (uploaded_bytes is not None)
        if not has_input:
            st.warning("Please paste regulatory text, load the sample circular, or upload a `.pdf`/`.docx` file first.")
        else:
            llm_client = _build_local_llm_client(ai_config) if use_local_llm else None
            with st.spinner("Extracting atomic regulatory obligations locally..."):
                try:
                    ext_res = extract_obligations(
                        raw_text=pasted_text if input_method == "Paste Regulatory Text" else None,
                        file_bytes=uploaded_bytes,
                        filename=uploaded_name,
                        llm_client=llm_client,
                        use_llm=use_local_llm and llm_client is not None,
                        top_crop_pct=pdf_top_crop,
                        bottom_crop_pct=pdf_bot_crop,
                    )
                    st.session_state["tab6_extract_result"] = ext_res
                    st.session_state["tab6_extract_rev"] = st.session_state.get("tab6_extract_rev", 0) + 1
                    st.session_state["tab6_obs_work"] = [o.to_dict() for o in ext_res.obligations]
                except Exception as exc:
                    st.error(f"Obligation extraction failed: {exc}")

    ext_res = st.session_state.get("tab6_extract_result")
    if ext_res is not None:
        ext_rev = st.session_state.get("tab6_extract_rev", 0)
        mode_badge = (
            "🤖 Local LLM" if ext_res.extraction_mode == "local_llm" else "⚡ Offline Thai/EN Heuristic"
        )
        st.info(
            f"**Extraction Mode:** {mode_badge} · **Extracted Obligations:** {len(ext_res.obligations)} · "
            f"**Source:** `{ext_res.source_name}`"
        )
        for w in ext_res.warnings:
            st.warning(w)

        inferred = ext_res.inferred_metadata
        m1, m2, m3, m4 = st.columns([1.2, 1.0, 1.4, 2.0])
        with m1:
            reg_id_val = st.text_input(
                "Reg Source ID *",
                value=inferred.get("reg_source_id", "BOT-2569-NEW"),
                key=f"tab6_reg_id_{ext_rev}",
            )
        with m2:
            auth_val = st.text_input(
                "Authority *",
                value=inferred.get("authority", "BoT"),
                key=f"tab6_auth_{ext_rev}",
            )
        with m3:
            ref_val = st.text_input(
                "Ref Number",
                value=inferred.get("ref_number", ""),
                key=f"tab6_ref_{ext_rev}",
            )
        with m4:
            title_val = st.text_input(
                "Regulation Title *",
                value=inferred.get("title", ""),
                key=f"tab6_title_{ext_rev}",
            )

        d1, d2, d3 = st.columns(3)
        with d1:
            pub_val = st.text_input(
                "Published Date (YYYY-MM-DD)",
                value=inferred.get("published_date", date.today().isoformat()),
                key=f"tab6_pub_{ext_rev}",
            )
        with d2:
            eff_val = st.text_input(
                "Effective Date (YYYY-MM-DD)",
                value=inferred.get("effective_date", date.today().isoformat()),
                key=f"tab6_eff_{ext_rev}",
            )
        with d3:
            dl_val = st.text_input(
                "Compliance Deadline (YYYY-MM-DD)",
                value=inferred.get("compliance_deadline", (date.today() + timedelta(days=90)).isoformat()),
                key=f"tab6_dl_{ext_rev}",
            )

        obs_work = st.session_state.get("tab6_obs_work", [])
        obs_df = pd.DataFrame(
            obs_work
            if obs_work
            else [
                {
                    "section_ref": "ข้อ 1",
                    "obligation_text": "",
                    "requirement_level": "MANDATORY",
                    "expected_sla": "",
                    "domain_tag": "InfoSec",
                }
            ]
        )
        edited_obs_df = st.data_editor(
            obs_df[
                ["section_ref", "obligation_text", "requirement_level", "expected_sla", "domain_tag"]
            ],
            num_rows="dynamic",
            width="stretch",
            key=f"tab6_obs_editor_{ext_rev}",
            column_config={
                "section_ref": st.column_config.TextColumn("Section Ref", width="small"),
                "obligation_text": st.column_config.TextColumn("Obligation Text", width="large"),
                "requirement_level": st.column_config.SelectboxColumn(
                    "Requirement Level",
                    options=["MANDATORY", "RECOMMENDED"],
                    width="small",
                ),
                "expected_sla": st.column_config.TextColumn("Expected SLA", width="medium"),
                "domain_tag": st.column_config.TextColumn("Domain Tag", width="small"),
            },
        )

        if st.button(
            "💾 Confirm & Save Regulatory Source + Obligations to DB",
            type="primary",
            key=f"tab6_save_reg_{ext_rev}",
        ):
            try:
                records = edited_obs_df.fillna("").to_dict(orient="records")
                saved_reg = save_extracted_regulation(
                    metadata={
                        "reg_source_id": reg_id_val,
                        "authority": auth_val,
                        "ref_number": ref_val,
                        "title": title_val,
                        "published_date": pub_val,
                        "effective_date": eff_val,
                        "compliance_deadline": dl_val,
                    },
                    obligations=records,
                    actor=actor,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["tab6_selected_reg_source_id"] = saved_reg["reg_source_id"]
                st.session_state["tab6_flash"] = (
                    f"Saved regulatory source `{saved_reg['reg_source_id']}` ({saved_reg['authority']}) "
                    f"with {saved_reg['obligation_count']} obligation(s) to `data/regmap.db`. "
                    "Proceed to Step 2 below to run Dual-Check Impact Analysis."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Failed to save regulatory obligations: {exc}")

    st.divider()

    # =========================================================================
    # STEP 2: Dual-Check Impact Analysis & Redline / Mermaid Review
    # =========================================================================
    st.markdown("### Step 2: Dual-Check Impact Analysis (Policy Clauses + Flow Steps)")

    reg_sources = get_reg_sources(db_path=DEFAULT_DB_PATH)
    if not reg_sources:
        st.info("No regulatory sources saved yet. Complete Step 1 above or seed mock data from the sidebar.")
        return

    reg_by_id = {rs["reg_source_id"]: rs for rs in reg_sources}
    reg_ids = list(reg_by_id.keys())
    default_reg_id = st.session_state.get("tab6_selected_reg_source_id")
    default_idx = reg_ids.index(default_reg_id) if default_reg_id in reg_ids else 0

    sel_col, run_col = st.columns([2.4, 1.2])
    with sel_col:
        selected_reg_id = st.selectbox(
            "Select Saved Regulatory Source to Analyze",
            options=reg_ids,
            index=default_idx,
            format_func=lambda rid: (
                f"{rid} | {reg_by_id[rid]['authority']} — {reg_by_id[rid]['title']} "
                f"({reg_by_id[rid]['obligation_count']} obs, {reg_by_id[rid]['mapping_count']} mapped)"
            ),
            key="tab6_reg_selector",
        )
        st.session_state["tab6_selected_reg_source_id"] = selected_reg_id
    with run_col:
        st.write("")
        run_analysis = st.button(
            "⚡ Run Dual-Check Impact Analysis",
            type="primary",
            width="stretch",
            key="tab6_btn_run_dual_check",
        )

    if run_analysis:
        llm_client = _build_local_llm_client(ai_config) if use_local_llm else None
        with st.spinner(
            "Running Hybrid Retrieval (FTS5 + Semantic RRF on ACTIVE records) & Dual-Check Gap Analysis..."
        ):
            try:
                gap_results = analyze_regulation_gaps(
                    reg_source_id=selected_reg_id,
                    db_path=DEFAULT_DB_PATH,
                    llm_client=llm_client,
                    use_llm=use_local_llm and llm_client is not None,
                    use_ollama_embeddings=use_local_llm and llm_client is not None,
                    top_k_clauses=4,
                    top_k_flow_steps=4,
                )
                st.session_state["tab6_gap_results"] = gap_results
                st.session_state["tab6_gap_reg_id"] = selected_reg_id
                st.session_state["tab6_gap_rev"] = st.session_state.get("tab6_gap_rev", 0) + 1
            except Exception as exc:
                st.error(f"Dual-Check Impact Analysis failed: {exc}")

    active_results: list[GapAnalysisResult] = (
        st.session_state.get("tab6_gap_results", [])
        if st.session_state.get("tab6_gap_reg_id") == selected_reg_id
        else []
    )

    if active_results:
        # Summary KPI row
        total_r = len(active_results)
        text_gaps = sum(1 for r in active_results if r.gap_status == "PARTIAL_GAP_TEXT")
        flow_gaps = sum(1 for r in active_results if r.gap_status == "PARTIAL_GAP_FLOW")
        missing_gaps = sum(
            1 for r in active_results if r.gap_status in ("MISSING_NEW_SECTION", "MISSING_NEW_POLICY")
        )
        compliant_r = sum(1 for r in active_results if r.gap_status == "COMPLIANT")

        g1, g2, g3, g4, g5 = st.columns(5)
        g1.metric("Obligations Analyzed", total_r)
        g2.metric("Policy Text Gaps", text_gaps)
        g3.metric("Flow SLA/Role Gaps", flow_gaps)
        g4.metric("Missing Policy/Section", missing_gaps)
        g5.metric("Compliant", compliant_r)

        backends = sorted({f"{r.analysis_mode} / {r.semantic_backend}" for r in active_results})
        st.caption(f"Engine Diagnostics: `{', '.join(backends)}` · All saved gaps enforce `human_verified = 0`.")

        # Ranked Impact Overview Table
        overview_rows = [
            {
                "Obligation ID": r.obligation_id,
                "Section": r.section_ref,
                "Domain": r.domain_tag,
                "Expected SLA": r.expected_sla or "-",
                "Gap Status": GAP_STATUS_LABELS.get(r.gap_status, r.gap_status),
                "Target Type": r.target_type,
                "Target Reference": r.target_label,
                "AI Conf.": f"{r.ai_confidence * 100:.0f}%",
                "Owner": r.remediation_owner,
            }
            for r in active_results
        ]
        st.dataframe(pd.DataFrame(overview_rows), width="stretch", hide_index=True)

        # Detailed Interactive Inspector + Redline & Mermaid Diff Editor
        st.markdown("#### 🔎 Inspect Hybrid Matches, Edit Redline & Preview Flow Diff")
        gap_rev = st.session_state.get("tab6_gap_rev", 0)
        res_by_ob = {r.obligation_id: r for r in active_results}
        chosen_ob_id = st.selectbox(
            "Select Obligation to Inspect & Edit",
            options=list(res_by_ob.keys()),
            format_func=lambda oid: (
                f"{oid} ({res_by_ob[oid].section_ref}) | "
                f"{GAP_STATUS_LABELS.get(res_by_ob[oid].gap_status, res_by_ob[oid].gap_status)} | "
                f"{res_by_ob[oid].target_label}"
            ),
            key=f"tab6_inspect_ob_{gap_rev}",
        )
        cur_item = res_by_ob[chosen_ob_id]

        insp_left, insp_right = st.columns([1.05, 1.25], gap="medium")
        with insp_left:
            st.markdown(
                f"**{cur_item.section_ref}** (`{cur_item.requirement_level}` · `{cur_item.domain_tag}`)"
            )
            st.info(cur_item.obligation_text)
            if cur_item.expected_sla:
                st.caption(f"⏱️ **Extracted Regulatory SLA:** `{cur_item.expected_sla}`")
            st.markdown(
                f"{status_badge_html(cur_item.gap_status)} &nbsp; "
                f"**AI Confidence:** `{cur_item.ai_confidence * 100:.0f}%`",
                unsafe_allow_html=True,
            )
            st.caption(f"**Dual-Check Rationale:** {cur_item.ai_rationale}")

            with st.expander(
                f"📚 Top-{len(cur_item.retrieved_clauses)} ACTIVE Policy Clauses (Hybrid RRF)",
                expanded=True,
            ):
                if cur_item.retrieved_clauses:
                    c_rows = [
                        {
                            "Clause ID": h["item_id"],
                            "Policy": f"{h['metadata'].get('doc_code', '')} §{h['metadata'].get('clause_number', '')}",
                            "RRF": h["rrf_score"],
                            "Sem": h["semantic_score"],
                            "FTS": h["fts_rank"] or "-",
                            "Excerpt": h["snippet"][:120],
                        }
                        for h in cur_item.retrieved_clauses
                    ]
                    st.dataframe(pd.DataFrame(c_rows), width="stretch", hide_index=True)
                else:
                    st.caption("No matching ACTIVE policy clauses found.")

            with st.expander(
                f"🔀 Top-{len(cur_item.retrieved_flow_steps)} ACTIVE Flow Steps (Hybrid RRF)",
                expanded=(cur_item.gap_status == "PARTIAL_GAP_FLOW"),
            ):
                if cur_item.retrieved_flow_steps:
                    f_rows = [
                        {
                            "Step ID": h["item_id"],
                            "Role": h["metadata"].get("actor_role") or "-",
                            "SLA": h["metadata"].get("sla_timeframe") or "-",
                            "RRF": h["rrf_score"],
                            "Action": str(h["metadata"].get("action_desc") or "")[:95],
                        }
                        for h in cur_item.retrieved_flow_steps
                    ]
                    st.dataframe(pd.DataFrame(f_rows), width="stretch", hide_index=True)
                else:
                    st.caption("No matching ACTIVE flow steps found.")

        with insp_right:
            st.markdown("**✏️ Edit Assessment, Proposed Redline & Proposed Flow**")
            with st.form(key=f"tab6_edit_form_{chosen_ob_id}_{gap_rev}"):
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    ed_gap_status = st.selectbox(
                        "Gap Status",
                        options=GAP_STATUS_ORDER,
                        index=GAP_STATUS_ORDER.index(cur_item.gap_status)
                        if cur_item.gap_status in GAP_STATUS_ORDER
                        else 1,
                        format_func=lambda s: GAP_STATUS_LABELS.get(s, s),
                    )
                with ec2:
                    ed_owner = st.text_input("Remediation Owner", value=cur_item.remediation_owner)
                with ec3:
                    ed_target_date = st.text_input(
                        "Target Close Date",
                        value=cur_item.target_close_date or "",
                    )

                ed_redline = st.text_area(
                    "Proposed Redline Text / ร่างข้อความแก้ไขนโยบายหรือขั้นตอน",
                    value=cur_item.proposed_redline_text or "",
                    height=130,
                )

                ed_mermaid = st.text_area(
                    "Proposed Mermaid Flowchart Code (for Flow Updates)",
                    value=cur_item.proposed_mermaid_code or "",
                    height=150,
                    placeholder="flowchart TD\n    S1[...] --> S2[...]",
                )

                if st.form_submit_button("✅ Apply Edits to This Obligation", type="secondary"):
                    cur_item.gap_status = ed_gap_status
                    cur_item.remediation_owner = ed_owner.strip() or cur_item.remediation_owner
                    cur_item.target_close_date = ed_target_date.strip() or None
                    cur_item.proposed_redline_text = ed_redline.strip()
                    cur_item.proposed_mermaid_code = ed_mermaid.strip() or None
                    st.success(f"Updated working impact assessment for `{chosen_ob_id}`.")
                    st.rerun()

        # Live Side-by-Side Offline Mermaid Diff Preview when a Flow is involved
        if cur_item.current_mermaid_code or cur_item.proposed_mermaid_code:
            st.markdown("##### 🔀 Live Side-by-Side Offline Mermaid Flow Diff")
            diff_left, diff_right = st.columns(2)
            with diff_left:
                st.caption("Current Flowchart (`ACTIVE`)")
                if cur_item.current_mermaid_code:
                    cur_hash = hashlib.md5(cur_item.current_mermaid_code.encode("utf-8")).hexdigest()[:8]
                    render_mermaid(
                        cur_item.current_mermaid_code,
                        height=460,
                        element_id=f"tab6_cur_{chosen_ob_id}_{cur_hash}",
                    )
                else:
                    st.info("No current Mermaid diagram linked.")
            with diff_right:
                st.caption("Proposed Flowchart Update")
                if cur_item.proposed_mermaid_code:
                    prop_hash = hashlib.md5(cur_item.proposed_mermaid_code.encode("utf-8")).hexdigest()[:8]
                    render_mermaid(
                        cur_item.proposed_mermaid_code,
                        height=460,
                        element_id=f"tab6_prop_{chosen_ob_id}_{prop_hash}",
                    )
                else:
                    st.info("No proposed Mermaid change for this obligation.")

            if cur_item.current_mermaid_code and cur_item.proposed_mermaid_code:
                with st.expander("View Unified Mermaid Line Diff"):
                    st.code(
                        compute_mermaid_unified_diff(
                            cur_item.current_mermaid_code,
                            cur_item.proposed_mermaid_code,
                        ),
                        language="diff",
                    )

        st.write("")
        if st.button(
            f"💾 Save All {len(active_results)} Impact Result(s) to compliance_mappings (human_verified = 0)",
            type="primary",
            width="stretch",
            key=f"tab6_save_mappings_{selected_reg_id}_{gap_rev}",
        ):
            try:
                saved_batch = save_gap_results(
                    results=active_results,
                    actor=actor,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["tab6_flash"] = (
                    f"Saved {saved_batch['saved_count']} Dual-Check gap mapping(s) to `compliance_mappings` "
                    "with `human_verified = 0` (Pending Officer Review in Tab 3) and logged `AI_GAP_ANALYSIS` audit trail."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Failed to save compliance mappings: {exc}")

    st.divider()

    # =========================================================================
    # STEP 3: One-Click Committee-Ready Redline Export (.docx & .md)
    # =========================================================================
    st.markdown("### Step 3: Committee-Ready Redline Report Export (`.docx` & `.md`)")

    saved_reg_mappings = get_compliance_mappings(
        db_path=DEFAULT_DB_PATH,
        reg_source_id=selected_reg_id,
    )
    if saved_reg_mappings:
        report_rows = saved_reg_mappings
        report_source_note = (
            f"Exporting **{len(report_rows)}** saved compliance mapping(s) from `data/regmap.db` "
            f"for `{selected_reg_id}`."
        )
    elif active_results:
        report_rows = _working_results_to_report_rows(
            active_results,
            reg_by_id.get(selected_reg_id),
        )
        report_source_note = (
            f"Previewing **{len(report_rows)}** unsaved working result(s) for `{selected_reg_id}` "
            "(click **Save All Impact Results** in Step 2 to persist to SQLite)."
        )
    else:
        report_rows = []
        report_source_note = (
            f"No saved compliance mappings found for `{selected_reg_id}` yet. "
            "Run Step 2 above to generate impact results."
        )

    st.caption(report_source_note)

    if report_rows:
        safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", selected_reg_id)
        stamp = datetime.now().strftime("%Y%m%d")
        reg_meta = reg_by_id.get(selected_reg_id, {})
        rep_title = (
            f"Governance Committee Redline Review — {reg_meta.get('authority', '')} "
            f"{reg_meta.get('ref_number') or selected_reg_id}"
        ).strip()

        docx_payload = generate_committee_report_docx_bytes(
            rows=report_rows,
            report_title=rep_title,
        )
        md_payload = generate_committee_report_markdown_bytes(
            rows=report_rows,
            report_title=rep_title,
        )

        dl1, dl2 = st.columns(2)
        with dl1:
            st.download_button(
                label="📄 Download Committee Redline Report (.docx)",
                data=docx_payload,
                file_name=f"Committee_Redline_{safe_slug}_{stamp}.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                type="primary",
                width="stretch",
                key=f"tab6_dl_docx_{safe_slug}",
            )
        with dl2:
            st.download_button(
                label="📝 Download Committee Redline Report (.md)",
                data=md_payload,
                file_name=f"Committee_Redline_{safe_slug}_{stamp}.md",
                mime="text/markdown",
                type="secondary",
                width="stretch",
                key=f"tab6_dl_md_{safe_slug}",
            )

        with st.expander("👁️ Preview Markdown Committee Report", expanded=False):
            st.markdown(md_payload.decode("utf-8"))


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
    actor, ai_config = render_sidebar(summary)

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

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
        [
            "📊 Executive Dashboard",
            "📚 Policy & Flow Explorer",
            "🧭 Regulatory Mapping Matrix",
            "📥 PolicyIngest",
            "🔀 FlowIngest",
            "🔍 Regulatory Impact Analyzer",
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
    with tab6:
        render_regulatory_impact_analyzer(actor=actor, ai_config=ai_config)


if __name__ == "__main__":
    main()
