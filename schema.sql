-- 1. ทะเบียน Policy / Procedure ระดับเล่ม
CREATE TABLE documents (
    doc_id TEXT PRIMARY KEY,              -- เช่น 'POL-SEC-01-v2.0'
    doc_code TEXT NOT NULL,               -- รหัสเล่มคงที่ เช่น 'POL-SEC-01'
    title TEXT NOT NULL,
    domain TEXT NOT NULL,                 -- เช่น 'Cloud Security', 'Third-Party Risk', 'InfoSec'
    doc_type TEXT CHECK(doc_type IN ('POLICY', 'STANDARD', 'PROCEDURE', 'GUIDELINE')),
    version TEXT NOT NULL,
    status TEXT CHECK(status IN ('DRAFT', 'ACTIVE', 'SUPERSEDED')) DEFAULT 'ACTIVE',
    owner_unit TEXT,
    effective_date DATE,
    next_review_date DATE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. เนื้อหา Policy รายข้อ (Clause-level)
CREATE TABLE policy_clauses (
    clause_id TEXT PRIMARY KEY,           -- เช่น 'POL-SEC-01-v2.0-C04.02'
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    parent_section TEXT,                  -- เช่น 'หมวด 4 การควบคุมการเข้าถึง'
    clause_number TEXT NOT NULL,          -- เช่น '4.2.1'
    clause_text TEXT NOT NULL,
    page_number INTEGER,
    keywords TEXT,                        -- JSON array หรือ comma-separated สำหรับ Keyword Search
    vector_id TEXT                        -- อ้างอิง ID ใน Local Vector Store
);

-- 3. ทะเบียน Flowchart (ระดับแผนภาพ)
CREATE TABLE process_flows (
    flow_id TEXT PRIMARY KEY,             -- เช่น 'FLW-IR-01-v1.0'
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    flow_name TEXT NOT NULL,              -- เช่น 'ขั้นตอนการแจ้งเหตุภัยคุกคามไซเบอร์'
    mermaid_code TEXT NOT NULL,           -- โค้ด Mermaid สำหรับ Render และทำ Diff
    source_image_path TEXT,               -- Path รูปภาพหน้า PDF ต้นฉบับในเครื่อง
    version TEXT NOT NULL,
    status TEXT CHECK(status IN ('DRAFT', 'ACTIVE', 'SUPERSEDED')) DEFAULT 'ACTIVE'
);

-- 4. รายละเอียดแต่ละกล่องใน Flowchart (เอาไว้ตรวจ SLA และ Role)
CREATE TABLE flow_steps (
    step_id TEXT PRIMARY KEY,             -- เช่น 'FLW-IR-01-S03'
    flow_id TEXT NOT NULL REFERENCES process_flows(flow_id),
    step_order INTEGER NOT NULL,
    actor_role TEXT,                      -- เช่น 'SOC Analyst', 'CISO', 'IT Ops'
    action_desc TEXT NOT NULL,
    sla_timeframe TEXT,                   -- เช่น 'ภายใน 2 ชั่วโมง', 'ภายใน 72 ชั่วโมง'
    decision_condition TEXT,              -- เช่น 'หากกระทบระบบ CII -> แจ้ง สกมช.'
    linked_clause_id TEXT REFERENCES policy_clauses(clause_id), -- ผูกกับข้อ Policy ที่เกี่ยวข้อง
    vector_id TEXT
);

-- 5. ทะเบียนประกาศจาก Regulator
CREATE TABLE reg_sources (
    reg_source_id TEXT PRIMARY KEY,       -- เช่น 'BOT-2569-01'
    authority TEXT NOT NULL,              -- 'BoT', 'NCSA', 'PDPC', 'ISO/IEC 27001'
    ref_number TEXT,                      -- เลขที่หนังสือเวียน/ประกาศ
    title TEXT NOT NULL,
    published_date DATE,
    effective_date DATE,
    compliance_deadline DATE
);

-- 6. ข้อบังคับย่อยจากประกาศ Regulator
CREATE TABLE reg_obligations (
    obligation_id TEXT PRIMARY KEY,       -- เช่น 'BOT-2569-01-OB05'
    reg_source_id TEXT NOT NULL REFERENCES reg_sources(reg_source_id),
    section_ref TEXT,                     -- เช่น 'ข้อ 5.3 วรรคสอง'
    obligation_text TEXT NOT NULL,
    requirement_level TEXT CHECK(requirement_level IN ('MANDATORY', 'RECOMMENDED')) DEFAULT 'MANDATORY',
    expected_sla TEXT,                    -- สกัด SLA ที่กฎหมายกำหนด (ถ้ามี)
    domain_tag TEXT
);

-- 7. ตาราง Mapping กลาง + Gap Analysis + Redline (หัวใจของระบบ)
CREATE TABLE compliance_mappings (
    mapping_id TEXT PRIMARY KEY,
    obligation_id TEXT NOT NULL REFERENCES reg_obligations(obligation_id),
    target_type TEXT CHECK(target_type IN ('CLAUSE', 'FLOW_STEP', 'NONE')) NOT NULL,
    target_id TEXT,                       -- เก็บ clause_id หรือ step_id (เป็น NULL ถ้า target_type='NONE')
    gap_status TEXT CHECK(gap_status IN (
        'COMPLIANT',
        'PARTIAL_GAP_TEXT',
        'PARTIAL_GAP_FLOW',
        'MISSING_NEW_SECTION',
        'MISSING_NEW_POLICY'
    )) NOT NULL,
    ai_confidence REAL,                   -- คะแนนความมั่นใจจากระบบ (0.0 - 1.0)
    ai_rationale TEXT,                    -- เหตุผลที่ AI มองว่าตรงหรือขาดอะไร
    human_verified BOOLEAN DEFAULT 0,     -- บังคับให้คนตรวจก่อนนับเป็นตัวเลขจริง
    proposed_redline_text TEXT,           -- ข้อความที่เสนอแก้ใหม่ (สำหรับ Clause)
    proposed_mermaid_code TEXT,           -- โค้ด Flow ที่เสนอแก้ใหม่ (สำหรับ Flow)
    remediation_owner TEXT,
    remediation_status TEXT CHECK(remediation_status IN ('OPEN', 'IN_PROGRESS', 'PENDING_APPROVAL', 'CLOSED')) DEFAULT 'OPEN',
    target_close_date DATE,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 8. บันทึก Audit Trail
CREATE TABLE audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,            -- 'MAPPING', 'DOCUMENT', 'FLOW'
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,                 -- 'VERIFY_GAP', 'APPROVE_REDLINE', 'SUPERSEDE_VERSION'
    actor TEXT NOT NULL,
    change_summary TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
