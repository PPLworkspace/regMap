"""Seed data/regmap.db with realistic synthetic Thai/English banking cybersecurity mock data.

Usage:
    python core/seed_mock.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running directly as `python core/seed_mock.py` from repository root
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.db import (
    DEFAULT_DB_PATH,
    get_connection,
    init_db,
    log_audit_event,
    normalize_thai_text,
    supersede_and_insert_document,
    supersede_and_insert_flow,
)

CURRENT_INCIDENT_MERMAID = """flowchart TD
    S1["Step 1: SOC Analyst<br>ตรวจพบและคัดกรองเหตุการณ์ SIEM/EDR<br>SLA: ภายใน 15 นาที"] --> S2["Step 2: CSIRT Lead<br>ประเมินความรุนแรงและควบคุมเบื้องต้น<br>SLA: ภายใน 1 ชั่วโมง"]
    S2 --> D1{"กระทบระบบ CII<br>หรือบริการหลัก?"}
    D1 -->|ใช่ - Yes| S3["Step 3: CISO<br>อนุมัติและแจ้งเหตุเบื้องต้น สกมช. และ ธปท.<br>SLA: ภายใน 4 ชั่วโมง"]
    D1 -->|ไม่ใช่ - No| S4["Step 4: Regulatory Compliance Officer<br>ติดตามและบันทึกเหตุการณ์ภายใน<br>SLA: ภายใน 24 ชั่วโมง"]
    S3 --> S4
    S4 --> S5["Step 5: Executive Risk Committee<br>รับรองรายงาน RCA และบทเรียนหลังเหตุการณ์<br>SLA: ภายใน 72 ชั่วโมงหลังปิดเหตุ"]
"""

PROPOSED_INCIDENT_MERMAID = """flowchart TD
    S1["Step 1: SOC Analyst<br>ตรวจพบและคัดกรองเหตุการณ์ SIEM/EDR<br>SLA: ภายใน 15 นาที"] --> S2["Step 2: CSIRT Lead<br>ประเมินความรุนแรงและยืนยันผลกระทบ CII<br>SLA: ภายใน 45 นาที"]
    S2 --> D1{"กระทบระบบ CII<br>หรือบริการหลัก?"}
    D1 -->|ใช่ - Yes| S3["Step 3: CISO<br>อนุมัติและแจ้งเหตุเบื้องต้น สกมช. และ ธปท.<br>SLA: ภายใน 2 ชั่วโมง - Updated"]
    D1 -->|ไม่ใช่ - No| S4["Step 4: Regulatory Compliance Officer<br>ติดตามและบันทึกเหตุการณ์ภายใน<br>SLA: ภายใน 24 ชั่วโมง"]
    S3 --> S4
    S4 --> S5["Step 5: Executive Risk Committee<br>รับรองรายงาน RCA และบทเรียนหลังเหตุการณ์<br>SLA: ภายใน 72 ชั่วโมงหลังปิดเหตุ"]
"""


def seed_database(
    db_path: Path | str = DEFAULT_DB_PATH,
    reset: bool = True,
) -> dict[str, int]:
    """Initialize schema.sql and populate synthetic Thai/English banking GRC mock data."""
    init_db(db_path=db_path, reset=reset)

    with get_connection(db_path) as conn:
        # 1. Documents (3 Active Policies + 1 historical SUPERSEDED version to demonstrate Immutable Versioning)
        # First insert POL-SEC-01 v1.0, then supersede with v2.0 via immutable versioning helper
        supersede_and_insert_document(
            conn,
            {
                "doc_id": "POL-SEC-01-v1.0",
                "doc_code": "POL-SEC-01",
                "title": "นโยบายความมั่นคงปลอดภัยสารสนเทศ (Information Security Policy)",
                "domain": "InfoSec",
                "doc_type": "POLICY",
                "version": "1.0",
                "status": "ACTIVE",
                "owner_unit": "Information Security Governance (ISG)",
                "effective_date": "2024-02-01",
                "next_review_date": "2025-02-01",
            },
            actor="ISG Policy Admin",
        )

        # Historical clause on v1.0 (preserved immutably)
        conn.execute(
            """
            INSERT INTO policy_clauses (
                clause_id, doc_id, parent_section, clause_number, clause_text, page_number, keywords
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "POL-SEC-01-v1.0-C04.01",
                "POL-SEC-01-v1.0",
                "หมวด 4 การควบคุมการเข้าถึง (Access Control)",
                "4.1",
                normalize_thai_text(
                    "ผู้ใช้งานระบบธนาคารต้องใช้รหัสผ่านที่มีความซับซ้อนและเปลี่ยนรหัสผ่านทุก 90 วัน "
                    "(Legacy password-only control prior to Phishing-Resistant MFA mandate)."
                ),
                8,
                "access control, password, legacy, infosec",
            ),
        )

        # Insert 3 ACTIVE policies (POL-SEC-01 v2.0 supersedes v1.0 automatically)
        active_documents = [
            {
                "doc_id": "POL-SEC-01-v2.0",
                "doc_code": "POL-SEC-01",
                "title": "นโยบายความมั่นคงปลอดภัยสารสนเทศ (Information Security Policy)",
                "domain": "InfoSec",
                "doc_type": "POLICY",
                "version": "2.0",
                "status": "ACTIVE",
                "owner_unit": "Information Security Governance (ISG)",
                "effective_date": "2026-02-01",
                "next_review_date": "2027-01-31",
            },
            {
                "doc_id": "POL-CLD-01-v1.2",
                "doc_code": "POL-CLD-01",
                "title": "นโยบายความมั่นคงปลอดภัยบนคลาวด์ (Cloud Security Policy)",
                "domain": "Cloud Security",
                "doc_type": "POLICY",
                "version": "1.2",
                "status": "ACTIVE",
                "owner_unit": "Cloud & Infrastructure Security",
                "effective_date": "2026-03-15",
                "next_review_date": "2027-03-15",
            },
            {
                "doc_id": "POL-TPR-01-v1.1",
                "doc_code": "POL-TPR-01",
                "title": "นโยบายการบริหารความเสี่ยงด้านไอทีจากผู้ให้บริการภายนอก (Third-Party Risk Policy)",
                "domain": "Third-Party Risk",
                "doc_type": "POLICY",
                "version": "1.1",
                "status": "ACTIVE",
                "owner_unit": "IT Risk & Vendor Governance",
                "effective_date": "2026-06-30",
                "next_review_date": "2027-06-30",
            },
        ]

        for doc in active_documents:
            supersede_and_insert_document(conn, doc, actor="ISG Policy Admin")

        # 2. Policy Clauses (12 Active Clauses across the 3 Active Policies)
        clauses = [
            # Information Security Policy (4 clauses)
            (
                "POL-SEC-01-v2.0-C04.01",
                "POL-SEC-01-v2.0",
                "หมวด 4 การควบคุมการเข้าถึง (Access Control)",
                "4.1",
                "บัญชีผู้ดูแลระบบที่มีสิทธิพิเศษ (Privileged Accounts) และผู้เข้าถึงระบบ Core Banking "
                "ต้องยืนยันตัวตนหลายปัจจัยแบบป้องกันฟิชชิ่ง (Phishing-Resistant MFA / FIDO2) "
                "และต้องทบทวนสิทธิการเข้าถึงทุกไตรมาส (Quarterly Access Recertification).",
                10,
                "MFA, privileged access, FIDO2, core banking, recertification, ISO 27001 A.8.5",
            ),
            (
                "POL-SEC-01-v2.0-C06.01",
                "POL-SEC-01-v2.0",
                "หมวด 6 การบริหารจัดการเหตุการณ์ภัยคุกคามไซเบอร์ (Cyber Incident Management)",
                "6.1",
                "เมื่อตรวจพบเหตุการณ์ภัยคุกคามทางไซเบอร์ระดับวิกฤต ทีม SOC และ CSIRT ต้องคัดกรอง ควบคุมผลกระทบ "
                "และยกระดับรายงานต่อ CISO เพื่อแจ้งหน่วยงานกำกับดูแล (ธปท. และ สกมช.) "
                "ตามขั้นตอนมาตรฐานการแจ้งเหตุภัยคุกคามไซเบอร์ (FLW-IR-01).",
                16,
                "cyber incident, SOC, CSIRT, CISO, BoT, NCSA, CII, notification",
            ),
            (
                "POL-SEC-01-v2.0-C07.02",
                "POL-SEC-01-v2.0",
                "หมวด 7 การเก็บบันทึกข้อมูลจราจรและเฝ้าระวัง (Logging & Monitoring)",
                "7.2",
                "ระบบงานสำคัญของธนาคารต้องส่งบันทึกเหตุการณ์ความปลอดภัย (Security & Audit Logs) "
                "ไปยังระบบ SIEM ส่วนกลางที่มีการป้องกันการแก้ไข (Tamper-Evident) "
                "และเก็บรักษาข้อมูลย้อนหลังแบบออนไลน์ไม่น้อยกว่า 90 วัน.",
                21,
                "SIEM, audit log, retention, 90 days, tamper-evident, monitoring",
            ),
            (
                "POL-SEC-01-v2.0-C08.01",
                "POL-SEC-01-v2.0",
                "หมวด 8 การจัดการช่องโหว่และแพตช์ (Vulnerability & Patch Management)",
                "8.1",
                "ช่องโหว่ระดับวิกฤต (CVSS >= 9.0) บนระบบที่เชื่อมต่ออินเทอร์เน็ตและระบบ CII "
                "ต้องได้รับการแก้ไขหรือใช้มาตรการชดเชย (Compensating Controls) ภายใน 72 ชั่วโมงหลังรับทราบ.",
                24,
                "vulnerability, CVE, CVSS, patch management, CII, 72 hours",
            ),
            # Cloud Security Policy (4 clauses)
            (
                "POL-CLD-01-v1.2-C02.01",
                "POL-CLD-01-v1.2",
                "หมวด 2 ธรรมาภิบาลและความรับผิดชอบร่วมบนคลาวด์ (Cloud Governance)",
                "2.1",
                "ทุกโครงการที่ใช้งานบริการคลาวด์ (IaaS/PaaS/SaaS) ต้องจัดทำตารางแบ่งความรับผิดชอบร่วม "
                "(Shared Responsibility Matrix) และผ่านการทบทวนสถาปัตยกรรมความมั่นคงปลอดภัยก่อนขึ้นระบบจริง.",
                6,
                "cloud governance, shared responsibility, CSP, architecture review",
            ),
            (
                "POL-CLD-01-v1.2-C03.02",
                "POL-CLD-01-v1.2",
                "หมวด 3 การเข้ารหัสและการจัดการกุญแจ (Cryptography & Key Management)",
                "3.2",
                "ข้อมูลลูกค้าและข้อมูลปฏิบัติการ CII บนคลาวด์ต้องเข้ารหัสขณะจัดเก็บด้วย AES-256 "
                "และขณะรับส่งด้วย TLS 1.3 โดยใช้กุญแจที่ธนาคารควบคุมเอง (Customer-Managed Keys / BYOK) "
                "ภายใต้โมดูลฮาร์ดแวร์นิรภัยมาตรฐาน FIPS 140-3 Level 3.",
                11,
                "encryption, AES-256, TLS 1.3, CMK, BYOK, HSM, FIPS 140-3, cloud",
            ),
            (
                "POL-CLD-01-v1.2-C04.01",
                "POL-CLD-01-v1.2",
                "หมวด 4 การแยกส่วนเครือข่ายและระบบงาน (Cloud Network & Workload Isolation)",
                "4.1",
                "ระบบงานทางการเงินบนคลาวด์ต้องใช้การแบ่งแยกเครือข่ายระดับย่อย (Micro-segmentation) "
                "การเชื่อมต่อแบบ Private Endpoint และห้ามเปิดสิทธิเข้าถึงแบบสาธารณะ (Public Bucket) "
                "สำหรับที่จัดเก็บข้อมูลลับของธนาคารโดยเด็ดขาด.",
                14,
                "zero trust, micro-segmentation, private endpoint, public bucket, isolation",
            ),
            (
                "POL-CLD-01-v1.2-C05.01",
                "POL-CLD-01-v1.2",
                "หมวด 5 ถิ่นที่อยู่ของข้อมูลและการโอนย้ายข้ามแดน (Data Residency)",
                "5.1",
                "การจัดเก็บและประมวลผลข้อมูลธุรกรรมลูกค้าบนคลาวด์ต้องอยู่ในภูมิภาคที่ได้รับอนุมัติ "
                "และต้องผ่านการประเมินผลกระทบการโอนข้อมูลข้ามแดนตาม พ.ร.บ. คุ้มครองข้อมูลส่วนบุคคล (PDPA) "
                "และเกณฑ์ ธปท.",
                18,
                "data residency, cross-border, PDPA, BoT, cloud region",
            ),
            # Third-Party Risk Policy (4 clauses)
            (
                "POL-TPR-01-v1.1-C02.01",
                "POL-TPR-01-v1.1",
                "หมวด 2 การประเมินความเสี่ยงก่อนว่าจ้าง (Third-Party Due Diligence)",
                "2.1",
                "ผู้ให้บริการภายนอกระดับสำคัญ (Tier-1 Critical Vendors) ต้องมีใบรับรองมาตรฐาน ISO/IEC 27001 "
                "หรือรายงาน SOC 2 Type II ที่เป็นปัจจุบัน และส่งสรุปผลทดสอบเจาะระบบ (Penetration Test) ประจำปี.",
                7,
                "third-party, due diligence, ISO 27001, SOC 2, penetration test, vendor",
            ),
            (
                "POL-TPR-01-v1.1-C04.02",
                "POL-TPR-01-v1.1",
                "หมวด 4 ข้อกำหนดความมั่นคงปลอดภัยในสัญญา (Contractual Security Clauses)",
                "4.2",
                "สัญญาว่าจ้างผู้ให้บริการด้านไอทีและคลาวด์ระดับสำคัญต้องระบุข้อผูกพันให้ผู้ให้บริการ "
                "แจ้งเหตุละเมิดความมั่นคงปลอดภัยไซเบอร์ต่อธนาคารภายใน 48 ชั่วโมงนับแต่ยืนยันเหตุการณ์.",
                13,
                "vendor contract, breach notification, SLA, 48 hours, third-party incident",
            ),
            (
                "POL-TPR-01-v1.1-C05.01",
                "POL-TPR-01-v1.1",
                "หมวด 5 สิทธิในการตรวจสอบ (Right to Audit)",
                "5.1",
                "สัญญาผู้ให้บริการสำคัญต้องกำหนดสิทธิในการตรวจสอบ (Right to Audit) ให้แก่ธนาคาร "
                "ผู้ตรวจสอบภายใน และผู้ตรวจการของธนาคารแห่งประเทศไทยในการเข้าตรวจสอบระบบและบันทึกข้อมูลที่เกี่ยวข้อง.",
                16,
                "right to audit, BoT examiner, outsourcing, inspection, compliance",
            ),
            (
                "POL-TPR-01-v1.1-C06.01",
                "POL-TPR-01-v1.1",
                "หมวด 6 แผนการยุติสัญญาและความต่อเนื่องทางธุรกิจ (Exit Strategy & Continuity)",
                "6.1",
                "หน่วยงานเจ้าของบริการต้องจัดทำแผนการยุติสัญญาและย้ายระบบ (Exit Plan) "
                "พร้อมซักซ้อมแผนรองรับกรณีผู้ให้บริการหยุดชะงักอย่างน้อยปีละ 1 ครั้ง.",
                20,
                "exit strategy, BCP, continuity, outsourcing, annual drill",
            ),
        ]

        conn.executemany(
            """
            INSERT INTO policy_clauses (
                clause_id, doc_id, parent_section, clause_number, clause_text, page_number, keywords
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    cid,
                    did,
                    normalize_thai_text(sec),
                    cnum,
                    normalize_thai_text(ctext),
                    page,
                    kw,
                )
                for cid, did, sec, cnum, ctext, page, kw in clauses
            ],
        )

        # 3. Process Flow (1 Active Flowchart: Cyber Incident Notification Flow)
        supersede_and_insert_flow(
            conn,
            {
                "flow_id": "FLW-IR-01-v1.0",
                "doc_id": "POL-SEC-01-v2.0",
                "flow_name": "ขั้นตอนการแจ้งเหตุภัยคุกคามไซเบอร์ (Cyber Incident Notification Flow)",
                "mermaid_code": CURRENT_INCIDENT_MERMAID.strip(),
                "source_image_path": "data/mock_flows/flw_ir_01_v1.png",
                "version": "1.0",
                "status": "ACTIVE",
            },
            actor="ISG Policy Admin",
        )

        # 4. Flow Steps (5 Steps with actor_role & sla_timeframe)
        flow_steps = [
            (
                "FLW-IR-01-S01",
                "FLW-IR-01-v1.0",
                1,
                "SOC Analyst",
                "ตรวจพบ คัดกรอง และยืนยันการแจ้งเตือนเหตุการณ์ผิดปกติจากระบบ SIEM / EDR (Alert Triage & Initial Validation)",
                "ภายใน 15 นาที (Within 15 mins)",
                "หากยืนยันเป็นเหตุการณ์ความปลอดภัยจริง -> เปิด Incident Ticket และแจ้ง CSIRT",
                "POL-SEC-01-v2.0-C06.01",
            ),
            (
                "FLW-IR-01-S02",
                "FLW-IR-01-v1.0",
                2,
                "CSIRT Lead",
                "ประเมินระดับความรุนแรง ควบคุมขอบเขตความเสียหายเบื้องต้น และตรวจสอบผลกระทบต่อระบบ CII (Severity Assessment & Containment)",
                "ภายใน 1 ชั่วโมง (Within 1 hour)",
                "หากระดับความรุนแรง Critical/High และกระทบระบบ CII หรือบริการหลัก -> ส่งต่อ CISO ทันที",
                "POL-SEC-01-v2.0-C06.01",
            ),
            (
                "FLW-IR-01-S03",
                "FLW-IR-01-v1.0",
                3,
                "CISO",
                "อนุมัติการยกระดับเหตุการณ์และจัดส่งรายงานแจ้งเหตุเบื้องต้นไปยัง สกมช. (NCSA) และ ธปท. (BoT) (Initial Regulatory Notification)",
                "ภายใน 4 ชั่วโมง (Within 4 hours)",
                "หากกระทบระบบ CII -> แจ้ง สกมช. (ThaiCERT) และ ธปท. ตามแบบฟอร์มเหตุการณ์ไซเบอร์",
                "POL-SEC-01-v2.0-C06.01",
            ),
            (
                "FLW-IR-01-S04",
                "FLW-IR-01-v1.0",
                4,
                "Regulatory Compliance Officer",
                "จัดส่งรายงานความคืบหน้า ประสานงานข้อมูลผลกระทบลูกค้า และติดตามข้อซักถามจากหน่วยงานกำกับดูแล (Progress Reporting & Liaison)",
                "ภายใน 24 ชั่วโมง (Within 24 hours)",
                "อัปเดตสถานะการแก้ไขทุก 24 ชั่วโมงจนกว่าระบบกลับสู่ภาวะปกติ",
                "POL-SEC-01-v2.0-C06.01",
            ),
            (
                "FLW-IR-01-S05",
                "FLW-IR-01-v1.0",
                5,
                "Executive Risk Committee",
                "พิจารณารับรองรายงานวิเคราะห์สาเหตุรากเหง้า (RCA) และแผนป้องกันระยะยาวเพื่อส่งสรุปปิดเหตุ (RCA Sign-off & Final Report)",
                "ภายใน 72 ชั่วโมงหลังปิดเหตุ (Within 72 hours post-recovery)",
                "ปิด Incident อย่างเป็นทางการเมื่อมาตรการแก้ไขผ่านการตรวจรับ",
                "POL-SEC-01-v2.0-C06.01",
            ),
        ]

        conn.executemany(
            """
            INSERT INTO flow_steps (
                step_id, flow_id, step_order, actor_role, action_desc,
                sla_timeframe, decision_condition, linked_clause_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    sid,
                    fid,
                    order,
                    role,
                    normalize_thai_text(desc),
                    normalize_thai_text(sla),
                    normalize_thai_text(cond),
                    lcid,
                )
                for sid, fid, order, role, desc, sla, cond, lcid in flow_steps
            ],
        )

        # 5. Regulatory Sources (2 Mock Sources: BoT & NCSA)
        reg_sources = [
            (
                "BOT-2569-01",
                "BoT",
                "ธปท.ฝนส.(01) ว.128/2569 (Mock)",
                "หลักเกณฑ์การกำกับดูแลความเสี่ยงด้านเทคโนโลยีสารสนเทศและความยืดหยุ่นทางไซเบอร์ (BoT IT Risk & Cyber Resilience Notification — Mock)",
                "2026-09-15",
                "2026-11-01",
                "2027-03-31",
            ),
            (
                "NCSA-2569-01",
                "NCSA",
                "ประกาศ กมช. มฐ-CII-02/2569 (Mock)",
                "มาตรฐานการรักษาความมั่นคงปลอดภัยไซเบอร์และกรอบเวลาการแจ้งเหตุสำหรับหน่วยงาน CII (NCSA CII Cyber Incident Standard — Mock)",
                "2026-10-01",
                "2026-12-01",
                "2027-04-30",
            ),
        ]

        conn.executemany(
            """
            INSERT INTO reg_sources (
                reg_source_id, authority, ref_number, title,
                published_date, effective_date, compliance_deadline
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (rid, auth, ref, normalize_thai_text(title), pub, eff, dl)
                for rid, auth, ref, title, pub, eff, dl in reg_sources
            ],
        )

        # 6. Regulatory Obligations (6 Obligations: 3 BoT + 3 NCSA)
        obligations = [
            (
                "BOT-2569-01-OB01",
                "BOT-2569-01",
                "ข้อ 4.1",
                "สถาบันการเงินต้องกำหนดให้ผู้ใช้งานสิทธิพิเศษ (Privileged Users) และผู้ดูแลระบบหลักใช้การยืนยันตัวตนหลายปัจจัยแบบป้องกันฟิชชิ่ง (Phishing-Resistant MFA) พร้อมทบทวนสิทธิอย่างสม่ำเสมออย่างน้อยทุกไตรมาส.",
                "MANDATORY",
                "ทบทวนสิทธิทุกไตรมาส (Quarterly)",
                "InfoSec",
            ),
            (
                "BOT-2569-01-OB02",
                "BOT-2569-01",
                "ข้อ 6.4",
                "สถาบันการเงินต้องจัดเก็บบันทึกข้อมูลจราจรและเหตุการณ์ความปลอดภัย (Security & Audit Logs) ของระบบงานสำคัญแบบป้องกันการแก้ไขย้อนหลังไม่น้อยกว่า 1 ปี (365 วัน) เพื่อรองรับการตรวจพิสูจน์หลักฐานทางดิจิทัล.",
                "MANDATORY",
                "เก็บรักษาไม่น้อยกว่า 365 วัน (1 Year)",
                "InfoSec",
            ),
            (
                "BOT-2569-01-OB03",
                "BOT-2569-01",
                "ข้อ 9.2",
                "สถาบันการเงินต้องจัดทำบัญชีส่วนประกอบซอฟต์แวร์ (Software Bill of Materials: SBOM) สำหรับระบบงานวิกฤต และประเมินความเสี่ยงการกระจุกตัวของผู้ให้บริการช่วงต่อ (Fourth-Party Concentration Risk) อย่างน้อยปีละ 1 ครั้ง.",
                "MANDATORY",
                "ทบทวนอย่างน้อยปีละ 1 ครั้ง (Annual)",
                "Third-Party Risk",
            ),
            (
                "NCSA-2569-01-OB01",
                "NCSA-2569-01",
                "ข้อ 5.2 วรรคหนึ่ง",
                "หน่วยงานโครงสร้างพื้นฐานสำคัญทางสารสนเทศ (CII) ต้องแจ้งเหตุภัยคุกคามทางไซเบอร์ระดับร้ายแรงเบื้องต้นต่อ สกมช. (ThaiCERT) ภายใน 2 ชั่วโมงนับแต่ยืนยันว่ากระทบต่อบริการสำคัญ.",
                "MANDATORY",
                "ภายใน 2 ชั่วโมง (Within 2 hours)",
                "InfoSec",
            ),
            (
                "NCSA-2569-01-OB02",
                "NCSA-2569-01",
                "ข้อ 7.1",
                "หน่วยงาน CII ที่ประมวลผลข้อมูลสำคัญบนคลาวด์ต้องเข้ารหัสข้อมูลทั้งขณะจัดเก็บและรับส่งด้วยมาตรฐานที่แข็งแกร่ง โดยองค์กรต้องคงอำนาจควบคุมกุญแจเข้ารหัส (Customer-Managed Keys / HSM).",
                "MANDATORY",
                None,
                "Cloud Security",
            ),
            (
                "NCSA-2569-01-OB03",
                "NCSA-2569-01",
                "ข้อ 8.3",
                "หน่วยงาน CII ต้องกำหนดข้อผูกพันในสัญญาผู้ให้บริการเทคโนโลยีสารสนเทศและคลาวด์ระดับสำคัญ ให้แจ้งเหตุภัยคุกคามทางไซเบอร์ที่กระทบต่อบริการของหน่วยงานภายใน 24 ชั่วโมง.",
                "MANDATORY",
                "ภายใน 24 ชั่วโมง (Within 24 hours)",
                "Third-Party Risk",
            ),
        ]

        conn.executemany(
            """
            INSERT INTO reg_obligations (
                obligation_id, reg_source_id, section_ref, obligation_text,
                requirement_level, expected_sla, domain_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    oid,
                    rsid,
                    normalize_thai_text(sref),
                    normalize_thai_text(otext),
                    rlevel,
                    normalize_thai_text(esla) if esla else None,
                    dtag,
                )
                for oid, rsid, sref, otext, rlevel, esla, dtag in obligations
            ],
        )

        # 7. Compliance Mappings (6 Mappings covering COMPLIANT, PARTIAL_GAP_TEXT, PARTIAL_GAP_FLOW, MISSING_NEW_SECTION)
        mappings = [
            (
                "MAP-001",
                "BOT-2569-01-OB01",
                "CLAUSE",
                "POL-SEC-01-v2.0-C04.01",
                "COMPLIANT",
                0.96,
                "POL-SEC-01 ข้อ 4.1 กำหนดการใช้ Phishing-Resistant MFA (FIDO2) สำหรับ Privileged Accounts "
                "และการทบทวนสิทธิทุกไตรมาสครบถ้วนตรงตามเกณฑ์ ธปท. ข้อ 4.1.",
                1,
                None,
                None,
                "Identity & Access Governance Lead",
                "CLOSED",
                "2026-12-15",
            ),
            (
                "MAP-002",
                "BOT-2569-01-OB02",
                "CLAUSE",
                "POL-SEC-01-v2.0-C07.02",
                "PARTIAL_GAP_TEXT",
                0.91,
                "POL-SEC-01 ข้อ 7.2 มีข้อกำหนด Tamper-Evident SIEM แล้ว แต่ระยะเวลาเก็บรักษาปัจจุบันระบุเพียง 90 วัน "
                "ซึ่งต่ำกว่าเกณฑ์ ธปท. ที่กำหนดไม่น้อยกว่า 1 ปี (365 วัน) สำหรับระบบงานสำคัญ.",
                0,
                "ระบบงานสำคัญของธนาคารต้องส่งบันทึกเหตุการณ์ความปลอดภัย (Security & Audit Logs) "
                "ไปยังระบบ SIEM ส่วนกลางที่มีการป้องกันการแก้ไข (Tamper-Evident) "
                "และเก็บรักษาข้อมูลย้อนหลังแบบออนไลน์ไม่น้อยกว่า 365 วัน (1 ปี) เพื่อรองรับการตรวจพิสูจน์หลักฐานทางดิจิทัล.",
                None,
                "SOC & SIEM Operations Manager",
                "IN_PROGRESS",
                "2027-02-28",
            ),
            (
                "MAP-003",
                "BOT-2569-01-OB03",
                "NONE",
                None,
                "MISSING_NEW_SECTION",
                0.88,
                "ยังไม่พบข้อกำหนดเรื่อง Software Bill of Materials (SBOM) และการประเมิน Fourth-Party Concentration Risk "
                "ในนโยบาย POL-TPR-01 หรือ POL-SEC-01 ฉบับปัจจุบัน จำเป็นต้องเพิ่มหมวดใหม่ใน POL-TPR-01.",
                0,
                "[เสนอเพิ่มหมวด 7 การบริหารความเสี่ยงห่วงโซ่อุปทานซอฟต์แวร์และผู้ให้บริการช่วงต่อ (Supply Chain & Fourth-Party Risk)]\n"
                "7.1 ผู้ให้บริการซอฟต์แวร์และระบบงานวิกฤตต้องจัดส่งบัญชีส่วนประกอบซอฟต์แวร์ (SBOM) รูปแบบมาตรฐาน (CycloneDX/SPDX) "
                "เมื่อมีการติดตั้งหรืออัปเดตเวอร์ชันสำคัญ และธนาคารต้องประเมินความเสี่ยงการกระจุกตัวของผู้ให้บริการช่วงต่อ "
                "(Fourth-Party Concentration Risk) อย่างน้อยปีละ 1 ครั้ง.",
                None,
                "IT Risk & Vendor Governance",
                "OPEN",
                "2027-03-15",
            ),
            (
                "MAP-004",
                "NCSA-2569-01-OB01",
                "FLOW_STEP",
                "FLW-IR-01-S03",
                "PARTIAL_GAP_FLOW",
                0.94,
                "ขั้นตอน FLW-IR-01-S03 (CISO แจ้งเหตุเบื้องต้น สกมช./ธปท.) ปัจจุบันกำหนด SLA ไว้ 'ภายใน 4 ชั่วโมง' "
                "ซึ่งเกินกรอบเวลาบังคับของ สกมช. ข้อ 5.2 ที่กำหนดให้แจ้งเหตุเบื้องต้นสำหรับระบบ CII 'ภายใน 2 ชั่วโมง'.",
                0,
                "ปรับแก้ขั้นตอน FLW-IR-01-S02 เป็น 45 นาที และปรับ SLA ของขั้นตอน FLW-IR-01-S03 (CISO อนุมัติและแจ้งเหตุเบื้องต้น สกมช.) "
                "จาก 'ภายใน 4 ชั่วโมง' เป็น 'ภายใน 2 ชั่วโมง' พร้อมกำหนดสิทธิให้ Deputy CISO อนุมัติแทนได้กรณีฉุกเฉิน.",
                PROPOSED_INCIDENT_MERMAID.strip(),
                "CISO Office & CSIRT Lead",
                "OPEN",
                "2027-02-15",
            ),
            (
                "MAP-005",
                "NCSA-2569-01-OB02",
                "CLAUSE",
                "POL-CLD-01-v1.2-C03.02",
                "COMPLIANT",
                0.93,
                "POL-CLD-01 ข้อ 3.2 กำหนดการเข้ารหัส AES-256 / TLS 1.3 และบังคับใช้ Customer-Managed Keys (CMK/BYOK) "
                "บน FIPS 140-3 Level 3 HSM ครบถ้วนตามมาตรฐาน สกมช. ข้อ 7.1 (รอเจ้าหน้าที่ยืนยันผล).",
                0,
                None,
                None,
                "Cloud & Infrastructure Security",
                "PENDING_APPROVAL",
                "2027-01-31",
            ),
            (
                "MAP-006",
                "NCSA-2569-01-OB03",
                "CLAUSE",
                "POL-TPR-01-v1.1-C04.02",
                "PARTIAL_GAP_TEXT",
                0.90,
                "POL-TPR-01 ข้อ 4.2 กำหนดให้ผู้ให้บริการแจ้งเหตุละเมิดไซเบอร์ภายใน 48 ชั่วโมง "
                "ซึ่งไม่สอดคล้องกับเกณฑ์ สกมช. ข้อ 8.3 ที่กำหนด SLA การแจ้งเหตุจากผู้ให้บริการสำคัญภายใน 24 ชั่วโมง.",
                1,
                "สัญญาว่าจ้างผู้ให้บริการด้านไอทีและคลาวด์ระดับสำคัญต้องระบุข้อผูกพันให้ผู้ให้บริการ "
                "แจ้งเหตุละเมิดความมั่นคงปลอดภัยไซเบอร์ที่กระทบต่อบริการหรือข้อมูลของธนาคารภายใน 24 ชั่วโมงนับแต่ตรวจพบหรือยืนยันเหตุการณ์ "
                "พร้อมส่งข้อมูลสนับสนุนการแจ้งเหตุต่อ สกมช. และ ธปท.",
                None,
                "Legal & Vendor Risk Manager",
                "IN_PROGRESS",
                "2027-03-31",
            ),
        ]

        conn.executemany(
            """
            INSERT INTO compliance_mappings (
                mapping_id, obligation_id, target_type, target_id, gap_status,
                ai_confidence, ai_rationale, human_verified, proposed_redline_text,
                proposed_mermaid_code, remediation_owner, remediation_status, target_close_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    mid,
                    oid,
                    ttype,
                    tid,
                    gstat,
                    conf,
                    normalize_thai_text(rat),
                    hver,
                    normalize_thai_text(pred) if pred else None,
                    pmerm,
                    owner,
                    rstat,
                    tclose,
                )
                for (
                    mid,
                    oid,
                    ttype,
                    tid,
                    gstat,
                    conf,
                    rat,
                    hver,
                    pred,
                    pmerm,
                    owner,
                    rstat,
                    tclose,
                ) in mappings
            ],
        )

        # 8. Seed initial audit trail entries for pre-verified mappings
        log_audit_event(
            conn,
            entity_type="MAPPING",
            entity_id="MAP-001",
            action="VERIFY_GAP",
            actor="Senior Compliance Officer",
            change_summary="Verified COMPLIANT mapping between BOT-2569-01-OB01 and POL-SEC-01-v2.0-C04.01.",
        )
        log_audit_event(
            conn,
            entity_type="MAPPING",
            entity_id="MAP-006",
            action="VERIFY_GAP",
            actor="Senior Compliance Officer",
            change_summary="Verified PARTIAL_GAP_TEXT (48h -> 24h vendor SLA) and drafted contract redline.",
        )

        counts = {
            "documents_active": conn.execute(
                "SELECT COUNT(*) FROM documents WHERE status = 'ACTIVE'"
            ).fetchone()[0],
            "documents_superseded": conn.execute(
                "SELECT COUNT(*) FROM documents WHERE status = 'SUPERSEDED'"
            ).fetchone()[0],
            "policy_clauses_active": conn.execute(
                """
                SELECT COUNT(*) FROM policy_clauses c
                JOIN documents d ON c.doc_id = d.doc_id
                WHERE d.status = 'ACTIVE'
                """
            ).fetchone()[0],
            "process_flows_active": conn.execute(
                "SELECT COUNT(*) FROM process_flows WHERE status = 'ACTIVE'"
            ).fetchone()[0],
            "flow_steps": conn.execute("SELECT COUNT(*) FROM flow_steps").fetchone()[0],
            "reg_sources": conn.execute("SELECT COUNT(*) FROM reg_sources").fetchone()[0],
            "reg_obligations": conn.execute("SELECT COUNT(*) FROM reg_obligations").fetchone()[0],
            "compliance_mappings": conn.execute(
                "SELECT COUNT(*) FROM compliance_mappings"
            ).fetchone()[0],
            "audit_logs": conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
        }

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Initialize data/regmap.db and seed Phase 1 Thai/English mock data."
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to SQLite database (default: {DEFAULT_DB_PATH})",
    )
    args = parser.parse_args()

    counts = seed_database(db_path=args.db_path, reset=True)
    print(f"Seeded RegMap database at: {args.db_path}")
    for key, value in counts.items():
        print(f"  - {key}: {value}")


if __name__ == "__main__":
    main()
