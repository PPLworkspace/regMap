"""Generate synthetic Thai/English banking mock files inside mock_samples/ (gitignored).

Creates:
1. mock_samples/POL-CLD-01_Cloud_Security_Policy_v2.0.docx
2. mock_samples/POL-SEC-01_InfoSec_Policy_v2.1.pdf (using system Thai font Loma.otf)
3. mock_samples/SCANNED_sample_ocr_needed.pdf (image-only PDF for OCR detection testing)
4. mock_samples/FLW-VND-01_Vendor_Onboarding_v1.0.drawio (with swimlanes, decisions & SLAs)
5. mock_samples/FLW-IR-01_Incident_Escalation_v2.0.vsdx (standards-compliant Visio XML ZIP)
6. mock_samples/FLW-IR-01_Incident_Chart_Sample.png (synthetic flowchart image for VLM UI)

Usage:
    python scripts/generate_mock_samples.py
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MOCK_DIR = PROJECT_ROOT / "mock_samples"

THAI_FONT_CANDIDATES = [
    Path("/usr/share/fonts/opentype/tlwg/Loma.otf"),
    Path("/usr/share/fonts/truetype/tlwg/Loma.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSerif.ttf"),
]


def find_thai_font() -> Path | None:
    """Locate an installed Thai-capable font on the local system."""
    for candidate in THAI_FONT_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def generate_mock_docx(output_path: Path) -> Path:
    """Generate a realistic Thai/English Cloud Security Policy v2.0 .docx."""
    from docx import Document

    doc = Document()
    doc.add_heading("นโยบายความมั่นคงปลอดภัยบนคลาวด์ (Cloud Security Policy) v2.0", level=0)
    doc.add_paragraph("Document Code: POL-CLD-01 | Version: 2.0 | Classification: Synthetic Mock")

    # Intentional decomposed sara-am (`ํ` + `า`) included to verify normalization during ingestion
    doc.add_heading("หมวด 1 วัตถุประสงค์และขอบเขต (Purpose & Scope)", level=1)
    doc.add_paragraph(
        "1.1 นโยบายฉบับนี้ก\u0e4dาหนดมาตรฐานความมั่นคงปลอดภัยส\u0e4dาหรับการใช้งานระบบคลาวด์สาธารณะ "
        "(Public Cloud) และคลาวด์แบบผสม (Hybrid Cloud) ให้สอดคล้องกับแนวทาง ธปท. (BoT) และ ISO/IEC 27001"
    )
    doc.add_paragraph(
        "1.1.1 ครอบคลุมระบบงานที่จัดเก็บข้อมูลลูกค้า ข้อมูลส่วนบุคคล (PDPA) และระบบโครงสร้างพื้นฐานส\u0e4dาคัญ (CII)"
    )

    doc.add_heading("ส่วนที่ 2 การควบคุมการเข้าถึงและการเข้ารหัส (IAM & Cryptography)", level=1)
    doc.add_paragraph(
        "ข้อ 2.1 ผู้ดูแลระบบคลาวด์และผู้ใช้งานสิทธิพิเศษ (Privileged Access) ต้องยืนยันตัวตนด้วย "
        "Phishing-Resistant MFA (FIDO2/WebAuthn) และใช้หลักการสิทธิ์น้อยที่สุด (Least Privilege)"
    )
    doc.add_paragraph(
        "(1) การเข้าถึง Cloud Management Console ต้องผ่าน Privileged Access Management (PAM) "
        "และบันทึก Session Recording ทุกครั้ง"
    )
    doc.add_paragraph(
        "(2) กุญแจเข้ารหัสส\u0e4dาหรับข้อมูลความลับสูงต้องบริหารจัดการแบบ BYOK/HYOK บน HSM "
        "และหมุนเวียนกุญแจอย่างน้อยทุก 12 เดือน"
    )

    doc.add_page_break()

    doc.add_heading("หมวด 3 ถิ่นที่อยู่ข้อมูลและการเฝ้าระวัง (Data Residency & Monitoring)", level=1)
    doc.add_paragraph(
        "ข้อ 3.1 ข้อมูลลูกค้าและบันทึกจราจรคอมพิวเตอร์ (Audit Logs) ของระบบงานหลักต้องจัดเก็บในภูมิภาค "
        "Data Residency ในประเทศไทย หรือพื้นที่ที่ได้รับอนุมัติจาก ธปท. เท่านั้น"
    )
    doc.add_paragraph(
        "3.2 ระบบคลาวด์ทุกสภาพแวดล้อมต้องส่ง Security Telemetry และ CloudTrail Logs เข้าสู่ศูนย์ SOC/SIEM "
        "แบบเรียลไทม์ และเก็บรักษาไม่น้อยกว่า 365 วัน"
    )
    doc.add_paragraph(
        "3.3 หากเกิดเหตุภัยคุกคามไซเบอร์บนระบบคลาวด์ที่กระทบระบบ CII ผู้ให้บริการคลาวด์ (CSP) "
        "และทีม CSIRT ต้องแจ้งเหตุเบื้องต้นภายใน 2 ชั่วโมง เพื่อให้ธนาคารรายงาน สกมช. (NCSA) และ ธปท. ได้ทัน SLA"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def generate_mock_pdf(output_path: Path) -> tuple[Path, str]:
    """Generate a 2-page Thai/English InfoSec Policy v2.1 PDF with headers & footers."""
    import pymupdf as fitz

    thai_font = find_thai_font()
    font_label = str(thai_font) if thai_font else "helv (ASCII fallback — no Thai font found)"

    pages_content = [
        [
            "นโยบายความมั่นคงปลอดภัยสารสนเทศ (Information Security Policy) v2.1",
            "Document Code: POL-SEC-01 | Version: 2.1 | Domain: InfoSec",
            "",
            "หมวด 4 การควบคุมการเข้าถึงและยืนยันตัวตน (Access Control)",
            "ข้อ 4.1 ธนาคารก\u0e4dาหนดให้ผู้ใช้งานระบบงานส\u0e4dาคัญทุกรายต้องใช้การยืนยันตัวตนหลายปัจจัย "
            "(Phishing-Resistant MFA) ตามประกาศ ธปท. และมาตรฐาน ISO/IEC 27001",
            "4.1.1 บัญชีสิทธิพิเศษ (Privileged Accounts) ต้องได้รับการทบทวนสิทธิ์ทุกไตรมาส "
            "และเพิกถอนสิทธิ์ทันทีภายใน 4 ชั่วโมงเมื่อพ้นสภาพพนักงาน",
            "(1) ห้ามใช้บัญชีร่วมกัน (Shared Generic Accounts) บนระบบ Production และ CII",
            "(2) ระบบต้องล็อกบัญชีอัตโนมัติเมื่อกรอกรหัสผ่านผิดติดต่อกัน 5 ครั้ง",
        ],
        [
            "หมวด 5 การบริหารจัดการเหตุภัยคุกคามไซเบอร์ (Cyber Incident Management)",
            "ข้อ 5.1 ทีม SOC และ CSIRT ต้องคัดกรองเหตุการณ์ความมั่นคงปลอดภัยจากระบบ SIEM/EDR "
            "ภายใน 15 นาที และกักกันความเสียหายเบื้องต้นภายใน 45 นาที",
            "5.2 กรณีเหตุภัยคุกคามไซเบอร์กระทบต่อระบบ CII หรือบริการทางการเงินหลัก "
            "CISO ต้องอนุมัติและแจ้งเหตุเบื้องต้นต่อ สกมช. (NCSA) และ ธปท. (BoT) ภายใน 2 ชั่วโมง",
            "5.3 หน่วยงานต้องจัดท\u0e4dารายงานวิเคราะห์สาเหตุรากเหง้า (RCA) เสนอต่อ Executive Risk Committee "
            "ภายใน 72 ชั่วโมงหลังปิดเหตุการณ์",
        ],
    ]

    doc = fitz.open()
    for page_idx, lines in enumerate(pages_content, start=1):
        page = doc.new_page(width=595, height=842)  # A4 portrait
        if thai_font:
            page.insert_font(fontname="thai", fontfile=str(thai_font))
            font_name = "thai"
        else:
            font_name = "helv"

        # Running Header inside top ~6% margin (y=18..42 of 842pt -> 2%..5%)
        header_rect = fitz.Rect(42, 18, 553, 44)
        page.insert_textbox(
            header_rect,
            "CONFIDENTIAL — INTERNAL BANKING POLICY | POL-SEC-01 v2.1 (RUNNING HEADER)",
            fontsize=8.5,
            fontname=font_name,
            color=(0.45, 0.45, 0.45),
        )
        page.draw_line(fitz.Point(42, 46), fitz.Point(553, 46), color=(0.75, 0.75, 0.75), width=0.6)

        # Main policy body safely inside 10%..88% vertical band (y=85..735)
        y_cursor = 88.0
        for idx, text in enumerate(lines):
            if not text:
                y_cursor += 12.0
                continue
            is_title = page_idx == 1 and idx == 0
            is_heading = text.startswith("หมวด") or text.startswith("ส่วนที่")
            fsize = 13.5 if is_title else (11.5 if is_heading else 10.5)
            box_h = 34.0 if is_title else (28.0 if is_heading else 54.0)
            rect = fitz.Rect(46, y_cursor, 549, y_cursor + box_h)
            page.insert_textbox(
                rect,
                text,
                fontsize=fsize,
                fontname=font_name,
                color=(0.08, 0.12, 0.22) if (is_title or is_heading) else (0.12, 0.12, 0.12),
                lineheight=1.35,
            )
            y_cursor += box_h + 6.0

        # Running Footer inside bottom ~6% margin (y=800..826 of 842pt -> 95%..98%)
        page.draw_line(fitz.Point(42, 796), fitz.Point(553, 796), color=(0.75, 0.75, 0.75), width=0.6)
        footer_rect = fitz.Rect(42, 802, 553, 826)
        page.insert_textbox(
            footer_rect,
            f"Page {page_idx} of {len(pages_content)} — Synthetic Mock Document Only (RUNNING FOOTER)",
            fontsize=8.5,
            fontname=font_name,
            color=(0.45, 0.45, 0.45),
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    doc.close()
    return output_path, font_label


def generate_scanned_pdf(output_path: Path) -> Path:
    """Generate a 1-page image-only PDF with zero text layer to verify Scanned PDF detection."""
    import pymupdf as fitz
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (900, 1200), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([50, 50, 850, 1150], outline=(100, 116, 139), width=3)
    draw.text((100, 120), "SYNTHETIC SCANNED POLICY IMAGE (NO TEXT LAYER)", fill=(15, 23, 42))
    draw.text((100, 180), "This page is rasterized only — PolicyIngest should flag OCR Needed.", fill=(71, 85, 105))

    buf = io.BytesIO()
    img.save(buf, format="PNG")

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    doc.close()
    return output_path


def generate_mock_drawio(output_path: Path) -> Path:
    """Generate a realistic Thai/English Third-Party Vendor Onboarding .drawio XML flowchart."""
    drawio_xml = """<?xml version="1.0" encoding="UTF-8"?>
<mxfile host="RegMap-Mock" modified="2026-12-24T00:00:00.000Z" version="24.0.0">
  <diagram id="vendor_onboarding_v1" name="Vendor Onboarding">
    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="1169" pageHeight="827">
      <root>
        <mxCell id="0"/>
        <mxCell id="1" parent="0"/>

        <!-- Swimlanes -->
        <mxCell id="lane_biz" value="Business Owner" style="swimlane;horizontal=1;" vertex="1" parent="1">
          <mxGeometry x="40" y="20" width="900" height="110" as="geometry"/>
        </mxCell>
        <mxCell id="lane_vrm" value="Vendor Risk Analyst" style="swimlane;horizontal=1;" vertex="1" parent="1">
          <mxGeometry x="40" y="140" width="900" height="170" as="geometry"/>
        </mxCell>
        <mxCell id="lane_ciso" value="CISO" style="swimlane;horizontal=1;" vertex="1" parent="1">
          <mxGeometry x="40" y="320" width="900" height="120" as="geometry"/>
        </mxCell>
        <mxCell id="lane_legal" value="Legal &amp; Compliance" style="swimlane;horizontal=1;" vertex="1" parent="1">
          <mxGeometry x="40" y="450" width="900" height="120" as="geometry"/>
        </mxCell>
        <mxCell id="lane_proc" value="Procurement" style="swimlane;horizontal=1;" vertex="1" parent="1">
          <mxGeometry x="40" y="580" width="900" height="110" as="geometry"/>
        </mxCell>

        <!-- Vertices -->
        <mxCell id="n1" value="ส่งคำขอคัดเลือกผู้ให้บริการภายนอก (Third-Party Request)&lt;br&gt;SLA: Day 0" style="ellipse;whiteSpace=wrap;html=1;" vertex="1" parent="lane_biz">
          <mxGeometry x="300" y="30" width="300" height="60" as="geometry"/>
        </mxCell>
        <mxCell id="n2" value="ประเมินความเสี่ยงไซเบอร์และตรวจสอบ ISO/IEC 27001&lt;br&gt;SLA: ภายใน 3 วันทำการ" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="lane_vrm">
          <mxGeometry x="290" y="25" width="320" height="55" as="geometry"/>
        </mxCell>
        <mxCell id="d1" value="เข้าถึงข้อมูลสำคัญ หรือระบบ Cloud / CII?" style="rhombus;whiteSpace=wrap;html=1;" vertex="1" parent="lane_vrm">
          <mxGeometry x="340" y="95" width="220" height="65" as="geometry"/>
        </mxCell>
        <mxCell id="n3" value="ตรวจทานสถาปัตยกรรม Zero Trust และเงื่อนไขแจ้งเหตุ CII&lt;br&gt;SLA: ภายใน 24 ชั่วโมง" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="lane_ciso">
          <mxGeometry x="120" y="35" width="320" height="60" as="geometry"/>
        </mxCell>
        <mxCell id="n4" value="บรรจุข้อตกลง SLA แจ้งเหตุภัยคุกคามภายใน 2 ชั่วโมง และ Right to Audit&lt;br&gt;SLA: ภายใน 5 วันทำการ" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="lane_legal">
          <mxGeometry x="280" y="35" width="340" height="60" as="geometry"/>
        </mxCell>
        <mxCell id="n5" value="อนุมัติสัญญาและขึ้นทะเบียน Vendor Risk Inventory&lt;br&gt;SLA: ภายใน 2 วันทำการ" style="ellipse;whiteSpace=wrap;html=1;" vertex="1" parent="lane_proc">
          <mxGeometry x="300" y="25" width="300" height="60" as="geometry"/>
        </mxCell>

        <!-- Connectors -->
        <mxCell id="e1" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="n1" target="n2">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
        <mxCell id="e2" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="n2" target="d1">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
        <mxCell id="e3" value="ใช่ - High Risk / CII" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="d1" target="n3">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
        <mxCell id="e4" value="ไม่ใช่ - Standard Risk" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="d1" target="n4">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
        <mxCell id="e5" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="n3" target="n4">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
        <mxCell id="e6" style="edgeStyle=orthogonalEdgeStyle;" edge="1" parent="1" source="n4" target="n5">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
      </root>
    </mxGraphModel>
  </diagram>
</mxfile>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(drawio_xml, encoding="utf-8")
    return output_path


def generate_mock_vsdx(output_path: Path) -> Path:
    """Generate a standards-compliant synthetic Visio .vsdx XML package for testing."""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/visio/pages/page1.xml" ContentType="application/vnd.ms-visio.page+xml"/>
</Types>"""

    page1_xml = """<?xml version="1.0" encoding="UTF-8"?>
<PageContents xmlns="http://schemas.microsoft.com/office/visio/2012/main">
  <Shapes>
    <Shape ID="1" NameU="Start/End.1">
      <Cell N="PinX" V="4.0"/>
      <Cell N="PinY" V="10.0"/>
      <Text>[SOC Analyst] ตรวจจับและคัดกรองเหตุภัยคุกคาม SIEM/EDR
SLA: ภายใน 15 นาที</Text>
    </Shape>
    <Shape ID="2" NameU="Process.2">
      <Cell N="PinX" V="4.0"/>
      <Cell N="PinY" V="8.0"/>
      <Text>[CSIRT Lead] ประเมินความรุนแรงและกักกันความเสียหาย
SLA: ภายใน 45 นาที</Text>
    </Shape>
    <Shape ID="3" NameU="Decision.3">
      <Cell N="PinX" V="4.0"/>
      <Cell N="PinY" V="6.0"/>
      <Text>กระทบระบบ CII หรือบริการหลักของธนาคารหรือไม่?</Text>
    </Shape>
    <Shape ID="4" NameU="Process.4">
      <Cell N="PinX" V="2.0"/>
      <Cell N="PinY" V="4.0"/>
      <Text>[CISO] อนุมัติและแจ้งเหตุเบื้องต้นต่อ สกมช. และ ธปท.
SLA: ภายใน 2 ชั่วโมง</Text>
    </Shape>
    <Shape ID="5" NameU="Process.5">
      <Cell N="PinX" V="6.0"/>
      <Cell N="PinY" V="4.0"/>
      <Text>[Regulatory Compliance Officer] บันทึกเหตุการณ์และจัดทำรายงาน RCA
SLA: ภายใน 24 ชั่วโมง</Text>
    </Shape>
    <Shape ID="10" NameU="Dynamic connector.10"><Cell N="BeginX" V="4.0"/><Cell N="EndX" V="4.0"/></Shape>
    <Shape ID="11" NameU="Dynamic connector.11"><Cell N="BeginX" V="4.0"/><Cell N="EndX" V="4.0"/></Shape>
    <Shape ID="12" NameU="Dynamic connector.12"><Cell N="BeginX" V="4.0"/><Cell N="EndX" V="2.0"/><Text>ใช่ - CII Impact</Text></Shape>
    <Shape ID="13" NameU="Dynamic connector.13"><Cell N="BeginX" V="4.0"/><Cell N="EndX" V="6.0"/><Text>ไม่ใช่ - Internal</Text></Shape>
    <Shape ID="14" NameU="Dynamic connector.14"><Cell N="BeginX" V="2.0"/><Cell N="EndX" V="6.0"/></Shape>
  </Shapes>
  <Connects>
    <Connect FromSheet="10" FromCell="BeginX" ToSheet="1"/>
    <Connect FromSheet="10" FromCell="EndX" ToSheet="2"/>
    <Connect FromSheet="11" FromCell="BeginX" ToSheet="2"/>
    <Connect FromSheet="11" FromCell="EndX" ToSheet="3"/>
    <Connect FromSheet="12" FromCell="BeginX" ToSheet="3"/>
    <Connect FromSheet="12" FromCell="EndX" ToSheet="4"/>
    <Connect FromSheet="13" FromCell="BeginX" ToSheet="3"/>
    <Connect FromSheet="13" FromCell="EndX" ToSheet="5"/>
    <Connect FromSheet="14" FromCell="BeginX" ToSheet="4"/>
    <Connect FromSheet="14" FromCell="EndX" ToSheet="5"/>
  </Connects>
</PageContents>"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("visio/pages/page1.xml", page1_xml)
    return output_path


def generate_mock_flowchart_png(output_path: Path) -> Path:
    """Generate a crisp synthetic banking flowchart PNG for VLM / Mock VLM UI testing."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (820, 680), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)

    thai_font_path = find_thai_font()
    if thai_font_path:
        font_title = ImageFont.truetype(str(thai_font_path), 18)
        font_body = ImageFont.truetype(str(thai_font_path), 14)
    else:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()

    draw.text((40, 20), "FLW-IR-01 v2.0 — Cyber Incident Escalation (Synthetic Mock Diagram)", fill=(15, 23, 42), font=font_title)

    boxes = [
        ((180, 75, 640, 145), "Step 1: SOC Analyst\nตรวจจับ SIEM/EDR (SLA: ภายใน 15 นาที)", (239, 246, 255), (37, 99, 235)),
        ((180, 185, 640, 255), "Step 2: CSIRT Lead\nคัดกรองและกักกันเหตุ (SLA: ภายใน 45 นาที)", (239, 246, 255), (37, 99, 235)),
        ((210, 295, 610, 365), "Decision: กระทบระบบ CII หรือไม่?", (254, 243, 199), (217, 119, 6)),
        ((70, 420, 390, 500), "Step 3: CISO\nแจ้ง สกมช. / ธปท. (SLA: ภายใน 2 ชม.)", (254, 226, 226), (220, 38, 38)),
        ((430, 420, 750, 500), "Step 4: Compliance Officer\nบันทึกและติดตาม (SLA: ภายใน 24 ชม.)", (220, 252, 231), (22, 163, 74)),
        ((180, 555, 640, 625), "Step 5: Executive Risk Committee\nทบทวน RCA (SLA: ภายใน 72 ชม.)", (241, 245, 249), (71, 85, 105)),
    ]

    for coords, label, fill_c, border_c in boxes:
        draw.rounded_rectangle(coords, radius=10, fill=fill_c, outline=border_c, width=2)
        draw.multiline_text((coords[0] + 16, coords[1] + 14), label, fill=(15, 23, 42), font=font_body, spacing=4)

    # Connector lines
    for p1, p2 in [
        ((410, 145), (410, 185)),
        ((410, 255), (410, 295)),
        ((330, 365), (230, 420)),
        ((490, 365), (590, 420)),
        ((230, 500), (350, 555)),
        ((590, 500), (470, 555)),
    ]:
        draw.line([p1, p2], fill=(71, 85, 105), width=2)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")
    return output_path


def generate_all(output_dir: Path = MOCK_DIR) -> dict[str, Path]:
    """Generate all synthetic Phase 2 mock samples inside mock_samples/."""
    output_dir.mkdir(parents=True, exist_ok=True)
    docx_path = generate_mock_docx(output_dir / "POL-CLD-01_Cloud_Security_Policy_v2.0.docx")
    pdf_path, font_used = generate_mock_pdf(output_dir / "POL-SEC-01_InfoSec_Policy_v2.1.pdf")
    scanned_path = generate_scanned_pdf(output_dir / "SCANNED_sample_ocr_needed.pdf")
    drawio_path = generate_mock_drawio(output_dir / "FLW-VND-01_Vendor_Onboarding_v1.0.drawio")
    vsdx_path = generate_mock_vsdx(output_dir / "FLW-IR-01_Incident_Escalation_v2.0.vsdx")
    png_path = generate_mock_flowchart_png(output_dir / "FLW-IR-01_Incident_Chart_Sample.png")

    print(f"Generated mock samples in {output_dir} (Thai font: {font_used}):")
    for p in (docx_path, pdf_path, scanned_path, drawio_path, vsdx_path, png_path):
        print(f"  - {p.name} ({p.stat().st_size:,} bytes)")

    return {
        "docx": docx_path,
        "pdf": pdf_path,
        "scanned_pdf": scanned_path,
        "drawio": drawio_path,
        "vsdx": vsdx_path,
        "png": png_path,
    }


if __name__ == "__main__":
    generate_all()
