"""Committee-Ready Redline Report Generator for RegMap (Phase 3).

Generates formal Governance Committee / Management Review Reports in both:
- `.docx` (via python-docx, Landscape A4, Thai-compatible font styling with w:cs/w:eastAsia)
- `.md` (GitHub-Flavored Markdown with side-by-side comparison table & Mermaid diff appendix)

Structure:
1. Executive Summary (Authority, Ref Number, Effective Date, Compliance Deadline,
   Total Obligations, Verification Status, Gap Breakdown)
2. Side-by-Side Redline Comparison Table:
   Reg Ref & Obligation | Impacted Policy/Flow | Current Text / Current SLA & Role |
   Proposed Redline / Flow Update | Gap Status | Owner & Target Date
3. Flowchart Change Appendix (Current vs. Proposed Mermaid + unified line diff
   for PARTIAL_GAP_FLOW items)
"""

from __future__ import annotations

import difflib
import io
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

from core.db import DEFAULT_DB_PATH, get_compliance_mappings

GAP_ORDER: tuple[str, ...] = (
    "COMPLIANT",
    "PARTIAL_GAP_TEXT",
    "PARTIAL_GAP_FLOW",
    "MISSING_NEW_SECTION",
    "MISSING_NEW_POLICY",
)

GAP_LABELS: dict[str, str] = {
    "COMPLIANT": "Compliant",
    "PARTIAL_GAP_TEXT": "Partial Gap (Policy Text)",
    "PARTIAL_GAP_FLOW": "Partial Gap (Flow / SLA)",
    "MISSING_NEW_SECTION": "Missing (New Section)",
    "MISSING_NEW_POLICY": "Missing (New Policy)",
}

GAP_FILL_HEX: dict[str, str] = {
    "COMPLIANT": "DCFCE7",
    "PARTIAL_GAP_TEXT": "FEF3C7",
    "PARTIAL_GAP_FLOW": "FFEDD5",
    "MISSING_NEW_SECTION": "FEE2E2",
    "MISSING_NEW_POLICY": "FECACA",
}

GAP_TEXT_RGB: dict[str, RGBColor] = {
    "COMPLIANT": RGBColor(0x16, 0x65, 0x34),
    "PARTIAL_GAP_TEXT": RGBColor(0x92, 0x40, 0x0E),
    "PARTIAL_GAP_FLOW": RGBColor(0x9A, 0x34, 0x12),
    "MISSING_NEW_SECTION": RGBColor(0x99, 0x1B, 0x1B),
    "MISSING_NEW_POLICY": RGBColor(0x7F, 0x1D, 0x1D),
}

THAI_FONT_NAME = "TH Sarabun New"
MONO_FONT_NAME = "Consolas"


def compute_mermaid_unified_diff(
    current_mermaid: str | None,
    proposed_mermaid: str | None,
) -> str:
    """Return a readable unified diff between Current and Proposed Mermaid flowcharts."""
    cur_lines = (current_mermaid or "").strip().splitlines()
    prop_lines = (proposed_mermaid or "").strip().splitlines()
    diff_lines = list(
        difflib.unified_diff(
            cur_lines,
            prop_lines,
            fromfile="Current Flowchart (ACTIVE)",
            tofile="Proposed Flowchart Update",
            lineterm="",
        )
    )
    return "\n".join(diff_lines) if diff_lines else "(No textual line differences detected)"


def _resolve_rows(
    rows: list[dict[str, Any]] | None = None,
    reg_source_id: str | None = None,
    authority: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    if rows is not None:
        return list(rows)
    return get_compliance_mappings(
        db_path=db_path,
        authority=authority,
        reg_source_id=reg_source_id,
    )


def _extract_executive_metadata(
    rows: list[dict[str, Any]],
    report_title: str | None = None,
) -> dict[str, Any]:
    """Compute Executive Summary metadata and gap breakdown from mapping rows."""
    authorities = sorted({str(r.get("authority") or "-") for r in rows if r.get("authority")})
    refs = sorted({str(r.get("reg_ref_number") or "-") for r in rows if r.get("reg_ref_number")})
    titles = sorted({str(r.get("reg_title") or "") for r in rows if r.get("reg_title")})
    eff_dates = sorted(
        {str(r.get("reg_effective_date") or "") for r in rows if r.get("reg_effective_date")}
    )
    deadlines = sorted(
        {str(r.get("compliance_deadline") or "") for r in rows if r.get("compliance_deadline")}
    )

    counts = {status: 0 for status in GAP_ORDER}
    verified_count = 0
    verified_compliant = 0
    for r in rows:
        gs = str(r.get("gap_status") or "MISSING_NEW_SECTION")
        counts[gs] = counts.get(gs, 0) + 1
        if bool(r.get("human_verified")):
            verified_count += 1
            if gs == "COMPLIANT":
                verified_compliant += 1

    total = len(rows)
    compliant = counts["COMPLIANT"]
    open_gaps = total - compliant

    return {
        "report_title": report_title
        or (
            f"Regulatory Impact & Redline Review — {titles[0]}"
            if len(titles) == 1
            else "Governance Committee Regulatory Impact & Redline Review Report"
        ),
        "authority": ", ".join(authorities) if authorities else "N/A",
        "ref_number": ", ".join(refs) if refs else "N/A",
        "regulation_title": "; ".join(titles) if titles else "Multiple Regulatory Sources",
        "effective_date": ", ".join(eff_dates) if eff_dates else "N/A",
        "compliance_deadline": ", ".join(deadlines) if deadlines else "N/A",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total_obligations": total,
        "compliant_count": compliant,
        "open_gaps": open_gaps,
        "verified_count": verified_count,
        "pending_verification": total - verified_count,
        "verified_compliance_pct": (verified_compliant / total * 100.0) if total else 0.0,
        "overall_compliance_pct": (compliant / total * 100.0) if total else 0.0,
        "gap_counts": counts,
    }


def _format_reg_cell(row: dict[str, Any]) -> str:
    auth = row.get("authority") or ""
    sec = row.get("section_ref") or row.get("obligation_id") or "-"
    lvl = row.get("requirement_level") or "MANDATORY"
    sla = row.get("expected_sla") or ""
    ob_text = row.get("obligation_text") or ""
    header = f"[{auth}] {sec} ({lvl})"
    if sla:
        header += f"\nExpected SLA: {sla}"
    return f"{header}\n{ob_text}".strip()


def _format_impacted_cell(row: dict[str, Any]) -> str:
    ttype = row.get("target_type") or "NONE"
    label = row.get("target_label") or "Unmapped"
    doc_title = row.get("target_doc_title") or ""
    flow_name = row.get("target_flow_name") or ""
    if ttype == "CLAUSE":
        return f"Policy Clause\n{label}" + (f"\n({doc_title})" if doc_title else "")
    if ttype == "FLOW_STEP":
        return f"Process Flow Step\n{label}" + (f"\n({flow_name})" if flow_name else "")
    return f"No Existing Control\n({row.get('policy_domain') or row.get('domain_tag') or 'New Control'})"


def _format_current_cell(row: dict[str, Any]) -> str:
    ttype = row.get("target_type") or "NONE"
    if ttype == "CLAUSE":
        sec = row.get("clause_section") or ""
        txt = row.get("current_clause_text") or "N/A"
        return f"{sec}\n{txt}".strip()
    if ttype == "FLOW_STEP":
        role = row.get("flow_actor_role") or "-"
        sla = row.get("flow_sla_timeframe") or "-"
        action = row.get("flow_action_desc") or "-"
        cond = row.get("flow_decision_condition") or "-"
        return (
            f"Role: {role}\n"
            f"Current SLA: {sla}\n"
            f"Action: {action}\n"
            f"Decision: {cond}"
        )
    return "No existing policy text or operational procedure covers this requirement."


def _format_proposed_cell(row: dict[str, Any]) -> str:
    gs = row.get("gap_status") or ""
    redline = (row.get("proposed_redline_text") or "").strip()
    has_mermaid = bool((row.get("proposed_mermaid_code") or "").strip())
    if gs == "COMPLIANT" and not redline:
        return "No change required (Verified/Aligned with current active control)."
    parts = [redline] if redline else ["(Pending compliance officer redline draft)"]
    if has_mermaid:
        parts.append("[See Flowchart Change Appendix for Mermaid Diff]")
    return "\n".join(parts)


def _format_status_cell(row: dict[str, Any]) -> str:
    gs = str(row.get("gap_status") or "")
    label = GAP_LABELS.get(gs, gs)
    verified = "Verified" if bool(row.get("human_verified")) else "Pending Review"
    conf = row.get("ai_confidence")
    conf_str = f"{float(conf) * 100:.0f}%" if conf is not None else "-"
    return f"{label}\n({verified} | AI: {conf_str})"


def _format_owner_cell(row: dict[str, Any]) -> str:
    owner = row.get("remediation_owner") or "Unassigned"
    target = row.get("target_close_date") or row.get("compliance_deadline") or "TBD"
    rem = row.get("remediation_status") or "OPEN"
    return f"{owner}\nTarget: {target}\nStatus: {rem}"


def _md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>")


def generate_committee_report_markdown(
    rows: list[dict[str, Any]] | None = None,
    reg_source_id: str | None = None,
    authority: str | None = None,
    report_title: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> str:
    """Generate a formal Governance Committee Redline Report in Markdown (`.md`)."""
    data = _resolve_rows(
        rows=rows,
        reg_source_id=reg_source_id,
        authority=authority,
        db_path=db_path,
    )
    meta = _extract_executive_metadata(data, report_title=report_title)

    lines: list[str] = [
        f"# {meta['report_title']}",
        "",
        "> **Document Classification:** Internal Governance / Management Committee Review  ",
        f"> **Generated By:** RegMap (Local-First Regulatory Mapping Workbench) on `{meta['generated_at']}`",
        "",
        "---",
        "",
        "## 1. Executive Summary / สรุปสำหรับผู้บริหาร",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Regulatory Authority** | {meta['authority']} |",
        f"| **Reference Number** | {meta['ref_number']} |",
        f"| **Regulation Title** | {meta['regulation_title']} |",
        f"| **Effective Date** | {meta['effective_date']} |",
        f"| **Compliance Deadline** | {meta['compliance_deadline']} |",
        f"| **Total Obligations Analyzed** | {meta['total_obligations']} |",
        f"| **Overall Compliance Rate** | {meta['overall_compliance_pct']:.1f}% ({meta['compliant_count']}/{meta['total_obligations']}) |",
        f"| **Human-Verified Compliance** | {meta['verified_compliance_pct']:.1f}% ({meta['verified_count']}/{meta['total_obligations']} reviewed, {meta['pending_verification']} pending) |",
        f"| **Open Gaps Requiring Action** | {meta['open_gaps']} |",
        "",
        "### Gap Breakdown / สรุปสถานะช่องว่างความสอดคล้อง",
        "",
        "| Gap Status | Count |",
        "| :--- | ---: |",
    ]
    for status in GAP_ORDER:
        lines.append(f"| {GAP_LABELS[status]} (`{status}`) | {meta['gap_counts'].get(status, 0)} |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Side-by-Side Redline Comparison Table / ตารางเปรียบเทียบข้อเสนอปรับปรุงนโยบายและขั้นตอน",
            "",
            "| Reg Ref & Obligation | Impacted Policy/Flow | Current Text / Current SLA & Role | Proposed Redline / Flow Update | Gap Status | Owner & Target Date |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    if data:
        for row in data:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_escape(_format_reg_cell(row)),
                        _md_escape(_format_impacted_cell(row)),
                        _md_escape(_format_current_cell(row)),
                        _md_escape(_format_proposed_cell(row)),
                        _md_escape(_format_status_cell(row)),
                        _md_escape(_format_owner_cell(row)),
                    ]
                )
                + " |"
            )
    else:
        lines.append("| _No compliance mappings available_ | - | - | - | - | - |")

    # Section 3: Flowchart Change Appendix
    flow_items = [
        r
        for r in data
        if r.get("gap_status") == "PARTIAL_GAP_FLOW"
        or bool((r.get("proposed_mermaid_code") or "").strip())
    ]

    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Flowchart Change Appendix / ภาคผนวกการปรับปรุงแผนภาพขั้นตอนปฏิบัติงาน (Mermaid Diff)",
            "",
        ]
    )

    if not flow_items:
        lines.append("_No flowchart modifications (`PARTIAL_GAP_FLOW`) are required for the selected obligations._")
    else:
        for idx, item in enumerate(flow_items, start=1):
            flow_label = item.get("target_flow_name") or item.get("target_label") or item.get("obligation_id")
            cur_mmd = (item.get("current_mermaid_code") or "").strip() or "flowchart TD\n    S1[\"Current flow not available\"]"
            prop_mmd = (item.get("proposed_mermaid_code") or "").strip() or cur_mmd
            diff_str = compute_mermaid_unified_diff(cur_mmd, prop_mmd)

            lines.extend(
                [
                    f"### 3.{idx} {item.get('authority', '')} {item.get('section_ref', '')} — {flow_label}",
                    "",
                    f"- **Mapping ID:** `{item.get('mapping_id', '-')}` | **Target Step:** `{item.get('target_id', '-')}`",
                    f"- **Current Role / SLA:** `{item.get('flow_actor_role') or '-'}` / `{item.get('flow_sla_timeframe') or '-'}`",
                    f"- **Required Regulatory SLA:** `{item.get('expected_sla') or '-'}`",
                    f"- **Change Rationale:** {item.get('ai_rationale') or '-'}",
                    "",
                    "#### Current Flowchart (ACTIVE)",
                    "```mermaid",
                    cur_mmd,
                    "```",
                    "",
                    "#### Proposed Flowchart Update",
                    "```mermaid",
                    prop_mmd,
                    "```",
                    "",
                    "#### Unified Mermaid Diff",
                    "```diff",
                    diff_str,
                    "```",
                    "",
                ]
            )

    return "\n".join(lines).strip() + "\n"


def generate_committee_report_markdown_bytes(
    rows: list[dict[str, Any]] | None = None,
    reg_source_id: str | None = None,
    authority: str | None = None,
    report_title: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bytes:
    """Return UTF-8 Markdown bytes for Streamlit download buttons."""
    md = generate_committee_report_markdown(
        rows=rows,
        reg_source_id=reg_source_id,
        authority=authority,
        report_title=report_title,
        db_path=db_path,
    )
    return md.encode("utf-8")


def _set_run_thai_font(
    run: Any,
    font_name: str = THAI_FONT_NAME,
    size_pt: float = 12.0,
    bold: bool = False,
    color_rgb: RGBColor | None = None,
) -> None:
    """Apply Thai-compatible font across ascii, hAnsi, eastAsia, and cs XML attributes."""
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color_rgb is not None:
        run.font.color.rgb = color_rgb
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), font_name)
    r_fonts.set(qn("w:hAnsi"), font_name)
    r_fonts.set(qn("w:eastAsia"), font_name)
    r_fonts.set(qn("w:cs"), font_name)


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shading)


def _set_cell_margins(cell: Any, top: int = 80, bottom: int = 80, left: int = 110, right: int = 110) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table: Any, color_hex: str = "CBD5E1") -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _mark_row_header(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))


def _prevent_row_split(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _write_cell_text(
    cell: Any,
    text: str,
    font_name: str = THAI_FONT_NAME,
    size_pt: float = 11.0,
    bold: bool = False,
    color_rgb: RGBColor | None = None,
) -> None:
    cell.text = ""
    lines = (text or "-").splitlines() or ["-"]
    for idx, line in enumerate(lines):
        para = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        para.paragraph_format.space_before = Pt(1)
        para.paragraph_format.space_after = Pt(2)
        run = para.add_run(line)
        _set_run_thai_font(
            run,
            font_name=font_name,
            size_pt=size_pt,
            bold=bold,
            color_rgb=color_rgb,
        )


def generate_committee_report_docx_bytes(
    rows: list[dict[str, Any]] | None = None,
    reg_source_id: str | None = None,
    authority: str | None = None,
    report_title: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bytes:
    """Generate a formal Governance Committee Redline Report in `.docx` format."""
    data = _resolve_rows(
        rows=rows,
        reg_source_id=reg_source_id,
        authority=authority,
        db_path=db_path,
    )
    meta = _extract_executive_metadata(data, report_title=report_title)

    doc = Document()

    # Configure Landscape A4 page for readable side-by-side Redline Comparison Table
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Inches(11.69)
    section.page_height = Inches(8.27)
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)
    section.left_margin = Inches(0.55)
    section.right_margin = Inches(0.55)

    # Set Normal style to Thai-compatible font
    normal_style = doc.styles["Normal"]
    normal_style.font.name = THAI_FONT_NAME
    normal_style.font.size = Pt(12)

    # Title Banner
    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_after = Pt(2)
    t_run = title_p.add_run(meta["report_title"])
    _set_run_thai_font(t_run, size_pt=20, bold=True, color_rgb=RGBColor(0x0F, 0x17, 0x2A))

    sub_p = doc.add_paragraph()
    sub_p.paragraph_format.space_after = Pt(10)
    s_run = sub_p.add_run(
        f"Governance Committee / Management Review Report  |  Generated: {meta['generated_at']}  |  Local-First RegMap"
    )
    _set_run_thai_font(s_run, size_pt=11, bold=False, color_rgb=RGBColor(0x47, 0x55, 0x69))

    # Section 1: Executive Summary
    h1 = doc.add_paragraph()
    h1.paragraph_format.space_before = Pt(4)
    h1.paragraph_format.space_after = Pt(4)
    _set_run_thai_font(
        h1.add_run("1. Executive Summary / สรุปสำหรับคณะกรรมการและผู้บริหาร"),
        size_pt=15,
        bold=True,
        color_rgb=RGBColor(0x1E, 0x3A, 0x8A),
    )

    summary_rows = [
        ("Regulatory Authority", meta["authority"], "Compliance Deadline", meta["compliance_deadline"]),
        ("Reference Number", meta["ref_number"], "Effective Date", meta["effective_date"]),
        ("Regulation Title", meta["regulation_title"], "Total Obligations", str(meta["total_obligations"])),
        (
            "Overall Compliance",
            f"{meta['overall_compliance_pct']:.1f}% ({meta['compliant_count']}/{meta['total_obligations']})",
            "Open Gaps",
            str(meta["open_gaps"]),
        ),
        (
            "Human Verification",
            f"{meta['verified_count']} Verified / {meta['pending_verification']} Pending Review",
            "Verified Compliance Rate",
            f"{meta['verified_compliance_pct']:.1f}%",
        ),
    ]
    sum_table = doc.add_table(rows=len(summary_rows), cols=4)
    sum_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(sum_table)
    sum_widths = [Inches(1.8), Inches(4.0), Inches(1.8), Inches(2.9)]
    for r_idx, (k1, v1, k2, v2) in enumerate(summary_rows):
        row = sum_table.rows[r_idx]
        _prevent_row_split(row)
        vals = [(k1, True, "EFF6FF"), (v1, False, "FFFFFF"), (k2, True, "EFF6FF"), (v2, False, "FFFFFF")]
        for c_idx, (txt, is_b, bg) in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = sum_widths[c_idx]
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell, top=55, bottom=55, left=90, right=90)
            _write_cell_text(cell, txt, size_pt=11.5, bold=is_b, color_rgb=RGBColor(0x0F, 0x17, 0x2A))

    # Gap Breakdown mini-table
    gb_p = doc.add_paragraph()
    gb_p.paragraph_format.space_before = Pt(8)
    gb_p.paragraph_format.space_after = Pt(3)
    _set_run_thai_font(
        gb_p.add_run("Gap Status Breakdown / สรุปจำนวนช่องว่างความสอดคล้อง"),
        size_pt=12.5,
        bold=True,
        color_rgb=RGBColor(0x0F, 0x17, 0x2A),
    )

    gb_table = doc.add_table(rows=2, cols=len(GAP_ORDER))
    gb_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(gb_table)
    for c_idx, status in enumerate(GAP_ORDER):
        hdr_cell = gb_table.rows[0].cells[c_idx]
        val_cell = gb_table.rows[1].cells[c_idx]
        _set_cell_shading(hdr_cell, GAP_FILL_HEX[status])
        _set_cell_margins(hdr_cell, top=50, bottom=50, left=80, right=80)
        _write_cell_text(
            hdr_cell,
            GAP_LABELS[status],
            size_pt=10.5,
            bold=True,
            color_rgb=GAP_TEXT_RGB[status],
        )
        _set_cell_margins(val_cell, top=50, bottom=50, left=80, right=80)
        _write_cell_text(
            val_cell,
            str(meta["gap_counts"].get(status, 0)),
            size_pt=13,
            bold=True,
            color_rgb=RGBColor(0x0F, 0x17, 0x2A),
        )

    # Section 2: Side-by-Side Redline Comparison Table
    h2 = doc.add_paragraph()
    h2.paragraph_format.space_before = Pt(12)
    h2.paragraph_format.space_after = Pt(4)
    _set_run_thai_font(
        h2.add_run("2. Side-by-Side Redline Comparison Table / ตารางเปรียบเทียบข้อเสนอปรับปรุงนโยบายและขั้นตอน"),
        size_pt=15,
        bold=True,
        color_rgb=RGBColor(0x1E, 0x3A, 0x8A),
    )

    headers = [
        "Reg Ref & Obligation",
        "Impacted Policy/Flow",
        "Current Text / Current SLA & Role",
        "Proposed Redline / Flow Update",
        "Gap Status",
        "Owner & Target Date",
    ]
    col_widths = [
        Inches(2.15),
        Inches(1.30),
        Inches(2.35),
        Inches(2.45),
        Inches(1.15),
        Inches(1.15),
    ]

    red_table = doc.add_table(rows=1 + max(1, len(data)), cols=len(headers))
    red_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(red_table)
    _mark_row_header(red_table.rows[0])
    _prevent_row_split(red_table.rows[0])

    for c_idx, h_text in enumerate(headers):
        cell = red_table.rows[0].cells[c_idx]
        cell.width = col_widths[c_idx]
        _set_cell_shading(cell, "0F172A")
        _set_cell_margins(cell, top=70, bottom=70, left=80, right=80)
        _write_cell_text(cell, h_text, size_pt=11, bold=True, color_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if not data:
        empty_row = red_table.rows[1]
        _write_cell_text(empty_row.cells[0], "No compliance mappings available for this selection.", size_pt=11)
    else:
        for r_idx, item in enumerate(data, start=1):
            row = red_table.rows[r_idx]
            _prevent_row_split(row)
            zebra_bg = "F8FAFC" if r_idx % 2 == 0 else "FFFFFF"
            gs = str(item.get("gap_status") or "")
            cell_texts = [
                _format_reg_cell(item),
                _format_impacted_cell(item),
                _format_current_cell(item),
                _format_proposed_cell(item),
                _format_status_cell(item),
                _format_owner_cell(item),
            ]
            for c_idx, txt in enumerate(cell_texts):
                cell = row.cells[c_idx]
                cell.width = col_widths[c_idx]
                _set_cell_margins(cell, top=60, bottom=60, left=75, right=75)
                if c_idx == 4 and gs in GAP_FILL_HEX:
                    _set_cell_shading(cell, GAP_FILL_HEX[gs])
                    _write_cell_text(cell, txt, size_pt=10.5, bold=True, color_rgb=GAP_TEXT_RGB[gs])
                else:
                    _set_cell_shading(cell, zebra_bg)
                    _write_cell_text(cell, txt, size_pt=10.5, bold=(c_idx == 1))

    # Section 3: Flowchart Change Appendix
    flow_items = [
        r
        for r in data
        if r.get("gap_status") == "PARTIAL_GAP_FLOW"
        or bool((r.get("proposed_mermaid_code") or "").strip())
    ]

    h3 = doc.add_paragraph()
    h3.paragraph_format.space_before = Pt(14)
    h3.paragraph_format.space_after = Pt(4)
    _set_run_thai_font(
        h3.add_run("3. Flowchart Change Appendix / ภาคผนวกการปรับปรุงแผนภาพขั้นตอนปฏิบัติงาน (Mermaid Diff)"),
        size_pt=15,
        bold=True,
        color_rgb=RGBColor(0x1E, 0x3A, 0x8A),
    )

    if not flow_items:
        p_none = doc.add_paragraph()
        _set_run_thai_font(
            p_none.add_run("No flowchart changes (PARTIAL_GAP_FLOW) required for the selected regulatory obligations."),
            size_pt=11.5,
            color_rgb=RGBColor(0x47, 0x55, 0x69),
        )
    else:
        for idx, item in enumerate(flow_items, start=1):
            flow_title = item.get("target_flow_name") or item.get("target_label") or item.get("obligation_id")
            sub_h = doc.add_paragraph()
            sub_h.paragraph_format.space_before = Pt(8)
            sub_h.paragraph_format.space_after = Pt(3)
            _set_run_thai_font(
                sub_h.add_run(
                    f"3.{idx} [{item.get('authority', '')}] {item.get('section_ref', '')} — {flow_title}"
                ),
                size_pt=13,
                bold=True,
                color_rgb=RGBColor(0x9A, 0x34, 0x12),
            )

            info_p = doc.add_paragraph()
            info_p.paragraph_format.space_after = Pt(4)
            _set_run_thai_font(
                info_p.add_run(
                    f"Target Step: {item.get('target_id') or '-'} | "
                    f"Current Role/SLA: {item.get('flow_actor_role') or '-'} ({item.get('flow_sla_timeframe') or '-'}) | "
                    f"Required SLA: {item.get('expected_sla') or '-'}\n"
                    f"Rationale: {item.get('ai_rationale') or '-'}"
                ),
                size_pt=11,
                color_rgb=RGBColor(0x33, 0x41, 0x55),
            )

            cur_mmd = (item.get("current_mermaid_code") or "").strip() or 'flowchart TD\n    S1["Current flow unavailable"]'
            prop_mmd = (item.get("proposed_mermaid_code") or "").strip() or cur_mmd
            diff_str = compute_mermaid_unified_diff(cur_mmd, prop_mmd)

            mmd_table = doc.add_table(rows=2, cols=2)
            mmd_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            _set_table_borders(mmd_table)
            _mark_row_header(mmd_table.rows[0])
            _prevent_row_split(mmd_table.rows[1])

            for c_idx, (title_txt, fill_hex) in enumerate(
                [("Current Flowchart (ACTIVE Mermaid)", "334155"), ("Proposed Flowchart Update (Mermaid)", "166534")]
            ):
                hc = mmd_table.rows[0].cells[c_idx]
                hc.width = Inches(5.25)
                _set_cell_shading(hc, fill_hex)
                _set_cell_margins(hc, top=55, bottom=55, left=80, right=80)
                _write_cell_text(hc, title_txt, size_pt=10.5, bold=True, color_rgb=RGBColor(0xFF, 0xFF, 0xFF))

            c_left = mmd_table.rows[1].cells[0]
            c_right = mmd_table.rows[1].cells[1]
            c_left.width = Inches(5.25)
            c_right.width = Inches(5.25)
            _set_cell_shading(c_left, "F8FAFC")
            _set_cell_shading(c_right, "F0FDF4")
            _set_cell_margins(c_left, top=60, bottom=60, left=80, right=80)
            _set_cell_margins(c_right, top=60, bottom=60, left=80, right=80)
            _write_cell_text(c_left, cur_mmd, font_name=MONO_FONT_NAME, size_pt=8.5)
            _write_cell_text(c_right, prop_mmd, font_name=MONO_FONT_NAME, size_pt=8.5)

            diff_p = doc.add_paragraph()
            diff_p.paragraph_format.space_before = Pt(4)
            diff_p.paragraph_format.space_after = Pt(8)
            _set_run_thai_font(diff_p.add_run("Unified Diff:\n"), size_pt=10.5, bold=True)
            _set_run_thai_font(
                diff_p.add_run(diff_str),
                font_name=MONO_FONT_NAME,
                size_pt=8.5,
                color_rgb=RGBColor(0x1E, 0x29, 0x3B),
            )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
