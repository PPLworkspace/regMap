"""Automated tests for RegMap Phase 2 (Local Document & Flowchart Ingestion).

Covers:
1. Thai text normalization (sara-am decomposition, broken combining marks, whitespace)
2. .docx PolicyIngest parsing & hierarchy-aware splitting (parent_section, page_number)
3. .pdf PolicyIngest parsing, top/bottom margin cropping, and Scanned PDF detection
4. Clause Merge/Split UI helper functions
5. Native .drawio (raw + compressed XML) & .vsdx XML parsing -> Mermaid + flow_steps
6. PDF flowchart high-DPI rendering/cropping, local VLM URL guard, and Mock VLM mode
7. SQLite Immutable Versioning & Audit Logging (save_verified_policy & save_verified_flow)
"""

from __future__ import annotations

import base64
import urllib.parse
import zlib
from pathlib import Path

import pytest

from core.db import (
    get_audit_logs,
    get_clauses,
    get_documents,
    get_flow_steps,
    get_process_flows,
    init_db,
    normalize_thai_text,
    save_verified_flow,
    save_verified_policy,
)
from core.seed_mock import seed_database
from ingest.flow_parser import (
    extract_flow_via_mock_vlm,
    parse_drawio,
    parse_vsdx,
    render_pdf_flowchart_page,
    validate_local_vlm_url,
)
from ingest.policy_parser import (
    merge_clauses_at,
    normalize_thai_policy_text,
    parse_docx_policy,
    parse_pdf_policy,
    render_pdf_page_preview,
    split_clause_at,
)
from scripts.generate_mock_samples import generate_all


@pytest.fixture(scope="module")
def sample_files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    out_dir = tmp_path_factory.mktemp("mock_samples")
    return generate_all(output_dir=out_dir)


def test_thai_text_normalization_fixes_sara_am_and_combining_marks() -> None:
    # Decomposed nikhahit + sara-aa -> sara-am
    broken = "ก\u0e4dาหนดมาตรการส\u0e4dาคัญ   และค\u0e48\u0e4dาสั่ง\u200bระบบคลาวด์"
    fixed_policy = normalize_thai_policy_text(broken)
    fixed_db = normalize_thai_text(broken)

    assert "กำหนด" in fixed_policy
    assert "สำคัญ" in fixed_policy
    assert "ค่ำสั่ง" in fixed_policy
    assert "\u0e4d" not in fixed_policy
    assert "\u200b" not in fixed_policy
    assert "   " not in fixed_policy
    assert fixed_policy == fixed_db

    # Swapped tone mark before upper vowel (e.g., ่ + ี -> ี่) and stray space before combining mark
    swapped = "ท\u0e48\u0e35ส\u0e4dาคัญ และก ำหนด"
    fixed_swapped = normalize_thai_policy_text(swapped)
    assert "ที่สำคัญ" in fixed_swapped
    assert "กำหนด" in fixed_swapped


def test_docx_policy_parsing_and_hierarchy(sample_files: dict[str, Path]) -> None:
    res = parse_docx_policy(sample_files["docx"])
    assert res.file_type == "docx"
    assert res.total_pages >= 2
    assert not res.has_scanned_pages
    assert res.inferred_metadata["doc_code"] == "POL-CLD-01"
    assert res.inferred_metadata["version"] == "2.0"

    clause_nums = [c.clause_number for c in res.clauses]
    assert "1.1" in clause_nums
    assert "1.1.1" in clause_nums
    assert "2.1" in clause_nums
    assert "2.1(1)" in clause_nums
    assert "2.1(2)" in clause_nums
    assert "3.1" in clause_nums

    # Verify parent_section preservation, page_number tracking, and Thai sara-am normalization
    c_11 = next(c for c in res.clauses if c.clause_number == "1.1")
    assert "หมวด 1" in c_11.parent_section
    assert c_11.page_number == 1
    assert "กำหนด" in c_11.clause_text
    assert "\u0e4d" not in c_11.clause_text

    c_31 = next(c for c in res.clauses if c.clause_number == "3.1")
    assert "หมวด 3" in c_31.parent_section
    assert c_31.page_number == 2


def test_pdf_margin_cropping_and_thai_extraction(sample_files: dict[str, Path]) -> None:
    pdf_path = sample_files["pdf"]

    # Without cropping, running header & footer are present
    uncropped = parse_pdf_policy(pdf_path, top_crop_pct=0, bottom_crop_pct=0)
    assert uncropped.total_pages == 2
    assert not uncropped.has_scanned_pages
    raw_combined = "\n".join(p.text for p in uncropped.pages)
    assert "RUNNING HEADER" in raw_combined
    assert "RUNNING FOOTER" in raw_combined

    # With 8% top and 8% bottom crop, running headers and footers are cleanly removed
    cropped = parse_pdf_policy(pdf_path, top_crop_pct=8, bottom_crop_pct=8)
    assert cropped.inferred_metadata["doc_code"] == "POL-SEC-01"
    assert cropped.inferred_metadata["version"] == "2.1"
    assert cropped.inferred_metadata["doc_type"] == "POLICY"
    assert cropped.inferred_metadata["domain"] == "InfoSec"
    cropped_combined = "\n".join(p.text for p in cropped.pages)
    assert "RUNNING HEADER" not in cropped_combined
    assert "RUNNING FOOTER" not in cropped_combined

    # Thai policy sections & clauses remain intact and normalized
    clause_nums = [c.clause_number for c in cropped.clauses]
    assert "4.1" in clause_nums
    assert "4.1.1" in clause_nums
    assert "5.1" in clause_nums
    assert "5.2" in clause_nums

    c_41 = next(c for c in cropped.clauses if c.clause_number == "4.1")
    assert "หมวด 4" in c_41.parent_section
    assert c_41.page_number == 1
    assert "กำหนด" in c_41.clause_text

    c_52 = next(c for c in cropped.clauses if c.clause_number == "5.2")
    assert "หมวด 5" in c_52.parent_section
    assert c_52.page_number == 2

    # Preview PNG renderer with crop bands produces valid PNG bytes
    png = render_pdf_page_preview(pdf_path.read_bytes(), page_number=1, top_crop_pct=8, bottom_crop_pct=8)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")


def test_scanned_pdf_detection(sample_files: dict[str, Path]) -> None:
    res = parse_pdf_policy(sample_files["scanned_pdf"])
    assert res.has_scanned_pages is True
    assert res.scanned_pages == [1]
    assert res.pages[0].is_scanned is True
    assert res.pages[0].status_note == "Scanned PDF - OCR Needed"
    assert any("Scanned PDF - OCR Needed" in w for w in res.warnings)


def test_clause_merge_and_split_helpers() -> None:
    rows = [
        {"parent_section": "หมวด 1", "clause_number": "1.1", "clause_text": "ข้อกำหนดส่วนแรก", "page_number": 1, "keywords": "MFA"},
        {"parent_section": "หมวด 1", "clause_number": "1.2", "clause_text": "ข้อกำหนดส่วนสอง", "page_number": 1, "keywords": "Cloud"},
    ]
    merged = merge_clauses_at(rows, 0)
    assert len(merged) == 1
    assert "ข้อกำหนดส่วนแรก" in merged[0]["clause_text"]
    assert "ข้อกำหนดส่วนสอง" in merged[0]["clause_text"]

    split = split_clause_at(merged, 0)
    assert len(split) == 2
    assert split[0]["clause_text"] == "ข้อกำหนดส่วนแรก"
    assert split[1]["clause_text"] == "ข้อกำหนดส่วนสอง"


def test_drawio_native_xml_and_compressed_diagram(sample_files: dict[str, Path]) -> None:
    drawio_path = sample_files["drawio"]
    res = parse_drawio(drawio_path)

    assert res.source_type == "drawio"
    assert res.inferred_metadata["flow_code"] == "FLW-VND-01"
    assert res.inferred_metadata["version"] == "1.0"
    assert res.node_count == 6
    assert res.edge_count == 6
    assert res.mermaid_code.startswith("flowchart TD")
    assert "-->|ใช่ - High Risk / CII|" in res.mermaid_code
    assert "-->|ไม่ใช่ - Standard Risk|" in res.mermaid_code

    roles = {s.actor_role for s in res.steps}
    assert "Business Owner" in roles
    assert "Vendor Risk Analyst" in roles
    assert "CISO" in roles
    assert "Procurement" in roles

    slas = [s.sla_timeframe for s in res.steps if s.sla_timeframe]
    assert any("3 วันทำการ" in sla for sla in slas)
    assert any("24 ชั่วโมง" in sla for sla in slas)

    # Also test draw.io base64 + raw deflate compressed format
    inner_model = (
        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="a" value="[SOC Analyst] Detect SIEM Alert&lt;br&gt;SLA: within 15 min" style="rounded=1;" vertex="1" parent="1"><mxGeometry x="10" y="10" width="120" height="50" as="geometry"/></mxCell>'
        '<mxCell id="b" value="[CISO] Notify NCSA&lt;br&gt;SLA: within 2 hours" style="rounded=1;" vertex="1" parent="1"><mxGeometry x="10" y="100" width="120" height="50" as="geometry"/></mxCell>'
        '<mxCell id="e" value="CII" edge="1" parent="1" source="a" target="b"><mxGeometry relative="1" as="geometry"/></mxCell>'
        "</root></mxGraphModel>"
    )
    quoted = urllib.parse.quote(inner_model, safe="")
    compressor = zlib.compressobj(level=9, wbits=-15)
    compressed = compressor.compress(quoted.encode("utf-8")) + compressor.flush()
    b64_payload = base64.b64encode(compressed).decode("ascii")
    compressed_xml = f'<mxfile><diagram id="d1" name="Page-1">{b64_payload}</diagram></mxfile>'.encode("utf-8")

    res_comp = parse_drawio(compressed_xml, filename="FLW-CMP-01_Compressed_v1.0.drawio")
    assert res_comp.node_count == 2
    assert res_comp.edge_count == 1
    assert "-->|CII|" in res_comp.mermaid_code
    assert res_comp.steps[0].actor_role == "SOC Analyst"
    assert res_comp.steps[1].sla_timeframe == "within 2 hours"


def test_vsdx_native_xml_parsing(sample_files: dict[str, Path]) -> None:
    res = parse_vsdx(sample_files["vsdx"])
    assert res.source_type == "vsdx"
    assert res.node_count == 5
    assert res.edge_count == 5
    assert res.mermaid_code.startswith("flowchart TD")
    assert "-->|ใช่ - CII Impact|" in res.mermaid_code

    roles = {s.actor_role for s in res.steps}
    assert "SOC Analyst" in roles
    assert "CSIRT Lead" in roles
    assert "CISO" in roles
    slas = [s.sla_timeframe for s in res.steps if s.sla_timeframe]
    assert any("2 ชั่วโมง" in s for s in slas)


def test_pdf_flowchart_render_mock_vlm_and_local_url_guard(sample_files: dict[str, Path]) -> None:
    png_bytes = render_pdf_flowchart_page(
        sample_files["pdf"].read_bytes(),
        page_number=1,
        dpi=150,
        top_pct=10,
        bottom_pct=10,
    )
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    mock_res = extract_flow_via_mock_vlm(
        image_bytes=png_bytes,
        filename="FLW-VND-01_Vendor_Flow.png",
    )
    assert mock_res.source_type == "mock_vlm"
    assert mock_res.mermaid_code.startswith("flowchart TD")
    assert len(mock_res.steps) >= 5
    assert mock_res.preview_image_bytes == png_bytes

    # Local VLM URL guard allows localhost/LAN and blocks external cloud APIs
    assert validate_local_vlm_url("http://localhost:11434/v1") == "http://localhost:11434/v1"
    assert validate_local_vlm_url("http://127.0.0.1:11434/v1/") == "http://127.0.0.1:11434/v1"
    assert validate_local_vlm_url("http://192.168.1.50:11434/v1") == "http://192.168.1.50:11434/v1"
    with pytest.raises(ValueError, match="local-first"):
        validate_local_vlm_url("https://api.openai.com/v1")


def test_immutable_versioning_for_policy_and_flow(
    tmp_path: Path,
    sample_files: dict[str, Path],
) -> None:
    db_path = tmp_path / "test_regmap.db"
    seed_database(db_path=db_path, reset=True)

    # 1. Ingest POL-CLD-01 v2.0 -> must supersede seeded POL-CLD-01-v1.2
    parsed_pol = parse_docx_policy(sample_files["docx"])
    saved_pol = save_verified_policy(
        doc_code="POL-CLD-01",
        title=parsed_pol.inferred_metadata["title"],
        domain="Cloud Security",
        doc_type="POLICY",
        version="2.0",
        clauses=[c.to_dict() for c in parsed_pol.clauses],
        owner_unit="Cloud & Infrastructure Security",
        effective_date="2026-12-24",
        next_review_date="2027-12-24",
        actor="Test Auditor",
        db_path=db_path,
    )
    assert saved_pol["doc_id"] == "POL-CLD-01-v2.0"
    assert saved_pol["superseded_doc_ids"] == ["POL-CLD-01-v1.2"]

    docs_by_id = {d["doc_id"]: d for d in get_documents(db_path=db_path)}
    assert docs_by_id["POL-CLD-01-v1.2"]["status"] == "SUPERSEDED"
    assert docs_by_id["POL-CLD-01-v2.0"]["status"] == "ACTIVE"

    # Re-saving identical version must be rejected (Immutable Versioning)
    with pytest.raises(ValueError, match="already exists"):
        save_verified_policy(
            doc_code="POL-CLD-01",
            title="Duplicate Test",
            domain="Cloud Security",
            doc_type="POLICY",
            version="2.0",
            clauses=[c.to_dict() for c in parsed_pol.clauses],
            actor="Test Auditor",
            db_path=db_path,
        )

    # 2. Ingest FLW-IR-01 v2.0 -> must supersede seeded FLW-IR-01-v1.0
    parsed_flow = parse_vsdx(sample_files["vsdx"])
    active_clauses = get_clauses(db_path=db_path, status="ACTIVE")
    linked_id = active_clauses[0]["clause_id"]
    step_dicts = [s.to_dict() for s in parsed_flow.steps]
    step_dicts[0]["linked_clause_id"] = linked_id

    saved_flow = save_verified_flow(
        flow_code="FLW-IR-01",
        doc_id="POL-SEC-01-v2.0",
        flow_name="ขั้นตอนการแจ้งเหตุภัยคุกคามไซเบอร์ (Updated v2.0)",
        version="2.0",
        mermaid_code=parsed_flow.mermaid_code,
        steps=step_dicts,
        source_image_bytes=sample_files["png"].read_bytes(),
        actor="Test Auditor",
        db_path=db_path,
    )
    assert saved_flow["flow_id"] == "FLW-IR-01-v2.0"
    assert "FLW-IR-01-v1.0" in saved_flow["superseded_flow_ids"]
    assert saved_flow["source_image_path"] is not None

    flows_by_id = {f["flow_id"]: f for f in get_process_flows(db_path=db_path, status=None)}
    assert flows_by_id["FLW-IR-01-v1.0"]["status"] == "SUPERSEDED"
    assert flows_by_id["FLW-IR-01-v2.0"]["status"] == "ACTIVE"

    saved_steps = get_flow_steps(db_path=db_path, flow_id="FLW-IR-01-v2.0")
    assert len(saved_steps) == len(step_dicts)
    assert saved_steps[0]["linked_clause_id"] == linked_id

    # Verify audit trail recorded SUPERSEDE_VERSION, INGEST_POLICY, and INGEST_FLOW
    logs = get_audit_logs(db_path=db_path, limit=25)
    actions = {(lg["entity_type"], lg["entity_id"], lg["action"]) for lg in logs}
    assert ("DOCUMENT", "POL-CLD-01-v1.2", "SUPERSEDE_VERSION") in actions
    assert ("DOCUMENT", "POL-CLD-01-v2.0", "INGEST_POLICY") in actions
    assert ("FLOW", "FLW-IR-01-v1.0", "SUPERSEDE_VERSION") in actions
    assert ("FLOW", "FLW-IR-01-v2.0", "INGEST_FLOW") in actions
