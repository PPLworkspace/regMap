"""Regulatory Obligation Extractor for RegMap (Phase 3).

Accepts new regulatory updates via:
- Pasted bilingual Thai/English text
- Uploaded `.pdf` or `.docx` circular files (reusing ingest/policy_parser.py cleanup & Thai normalization)

Extracts atomic `reg_obligations`:
- `section_ref`, `obligation_text`, `requirement_level` (MANDATORY / RECOMMENDED),
  `expected_sla`, `domain_tag`
Supports Local LLM structured JSON extraction via `core.llm_client.LocalLLMClient`
with a deterministic Thai/English rule-based heuristic fallback when Ollama is offline.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from core.db import (
    DEFAULT_DB_PATH,
    normalize_thai_text,
    save_reg_source_and_obligations,
)
from core.llm_client import LocalLLMClient, LocalLLMConnectionError, LocalLLMJSONError
from ingest.policy_parser import (
    normalize_thai_policy_text,
    parse_policy_document,
)

# Realistic synthetic Thai/English banking cybersecurity circular for instant demo/testing
SAMPLE_REGULATORY_CIRCULAR_TEXT = """หนังสือเวียนธนาคารแห่งประเทศไทย ที่ ธปท.ฝนส.(21) ว. 88/2569
เรื่อง แนวปฏิบัติการยกระดับความมั่นคงปลอดภัยไซเบอร์สำหรับระบบสำคัญ (CII) การใช้บริการคลาวด์ และการบริหารความเสี่ยงผู้ให้บริการภายนอก (Third-Party Risk)
วันที่มีผลบังคับใช้: 2026-06-01 | กำหนดการปฏิบัติตาม: 2026-09-30

ข้อ 1.1 การแจ้งเหตุภัยคุกคามไซเบอร์ต่อระบบ CII: สถาบันการเงินต้องดำเนินการประเมินและรายงานเหตุภัยคุกคามไซเบอร์ที่มีนัยสำคัญต่อระบบโครงสร้างพื้นฐานสำคัญทางสารสนเทศ (CII) หรือบริการหลักของธนาคาร ต่อธนาคารแห่งประเทศไทย (ธปท.) และ สกมช. (NCSA) โดยให้ CISO เป็นผู้อนุมัติการแจ้งเหตุเบื้องต้นภายใน 2 ชั่วโมง นับแต่ตรวจพบเหตุการณ์

ข้อ 1.2 การติดตามและรายงานวิเคราะห์สาเหตุ (RCA): สถาบันการเงินต้องจัดส่งรายงานความคืบหน้าภายใน 24 ชั่วโมง และส่งรายงานสรุปวิเคราะห์สาเหตุรากเหง้า (Root Cause Analysis: RCA) พร้อมแผนป้องกันการเกิดซ้ำภายใน 72 ชั่วโมงหลังปิดเหตุ

ข้อ 2.1 การยืนยันตัวตนหลายปัจจัยสำหรับสิทธิพิเศษ (Privileged Access): สถาบันการเงินต้องบังคับใช้การยืนยันตัวตนหลายปัจจัยแบบป้องกันฟิชชิง (Phishing-Resistant MFA เช่น FIDO2) สำหรับผู้ดูแลระบบ (Privileged Accounts) และผู้เข้าถึงระบบคลาวด์ทุกราย

ข้อ 2.2 การควบคุมกุญแจเข้ารหัสบนคลาวด์ (Cloud Key Management): สำหรับข้อมูลลูกค้าที่มีความอ่อนไหวและระบบงานสำคัญบนคลาวด์ สถาบันการเงินต้องจัดเก็บและบริหารจัดการกุญแจเข้ารหัสด้วยตนเอง (BYOK/HSM) และกำหนดถิ่นที่อยู่ข้อมูล (Data Residency) ในประเทศไทย รวมถึงควรทบทวนสิทธิ์การเข้าถึงคลาวด์อย่างน้อยทุกไตรมาส

ข้อ 3.1 การแจ้งเหตุจากผู้ให้บริการภายนอก (Third-Party Incident SLA): สถาบันการเงินต้องกำหนดเงื่อนไขในสัญญาผู้ให้บริการภายนอก (Third-Party Vendor) ที่เข้าถึงระบบสำคัญให้แจ้งเหตุภัยคุกคามไซเบอร์ต่อธนาคารภายใน 4 ชั่วโมง และให้ธนาคารมีสิทธิ์เข้าตรวจสอบ (Right to Audit)

ข้อ 4.1 การบริหารจัดการช่องโหว่แบบอัตโนมัติและ SBOM สำหรับระบบ AI: สถาบันการเงินต้องจัดทำบัญชีรายการส่วนประกอบซอฟต์แวร์ (Software Bill of Materials: SBOM) และนโยบายธรรมาภิบาลความมั่นคงปลอดภัยของระบบ AI (AI Security Governance Policy) สำหรับโมเดลที่ให้บริการทางการเงิน รวมถึงดำเนินการทดสอบเจาะระบบเฉพาะทาง AI (AI Red-Teaming) อย่างน้อยปีละ 1 ครั้ง
"""

_MANDATORY_CUES = re.compile(
    r"(?:ต้อง|ห้าม|บังคับ|ให้ดำเนินการ|ให้จัดทำ|ให้รายงาน|ให้กำหนด|"
    r"\bshall\b|\bmust\b|\brequired\b|\bmandatory\b|\bprohibited\b|\bcomply\b)",
    re.I,
)
_RECOMMENDED_ONLY_CUES = re.compile(
    r"(?:ควร|พึง|แนะนำ|อาจพิจารณา|\bshould\b|\brecommended\b|\bencouraged\b|\bmay consider\b)",
    re.I,
)

_SLA_EXTRACTORS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(ภายใน\s*\d+(?:\.\d+)?\s*(?:นาที|ชั่วโมง|ชม\.|วันทำการ|วัน|เดือน|ปี)(?:\s*หลังปิดเหตุ)?)", re.I),
    re.compile(r"(within\s+\d+(?:\.\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?|business\s+days?|days?|months?))", re.I),
    re.compile(r"(อย่างน้อย\s*(?:ทุกไตรมาส|ปีละ\s*\d+\s*ครั้ง|ทุก\s*\d+\s*(?:วัน|เดือน|ปี)))", re.I),
    re.compile(r"((?:every|at\s+least)\s+(?:quarter|quarterly|annually|year|\d+\s*(?:days?|months?|hours?)))", re.I),
    re.compile(r"((?:<=|≤)\s*\d+\s*(?:min|mins|hr|hrs|h|day|days|ชั่วโมง|นาที|วัน))", re.I),
)

_DOMAIN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Incident Response", re.compile(r"(?:แจ้งเหตุ|ภัยคุกคามไซเบอร์|\bcsirt\b|\bsoc\b|\brca\b|incident|breach|สกมช\.|\bncsa\b)", re.I)),
    ("Third-Party Risk", re.compile(r"(?:ผู้ให้บริการภายนอก|third[- ]?party|\bvendor\b|\boutsource|right to audit|สัญญาผู้ให้บริการ)", re.I)),
    ("Cloud Security", re.compile(r"(?:คลาวด์|\bcloud\b|\bcsp\b|\bbyok\b|\bhsm\b|data residency|ถิ่นที่อยู่ข้อมูล)", re.I)),
    ("AI & Emerging Tech", re.compile(r"(?:\bsbom\b|ai\s*security|ai\s*red[- ]?team|ระบบ\s*ai|ธรรมาภิบาล.*ai|generative\s*ai)", re.I)),
    ("Data Privacy", re.compile(r"(?:\bpdpa\b|\bdpo\b|ข้อมูลส่วนบุคคล|คุ้มครองข้อมูล|data\s*subject)", re.I)),
    ("Access Control", re.compile(r"(?:\bmfa\b|fido2|ยืนยันตัวตน|privileged|สิทธิพิเศษ|ควบคุมการเข้าถึง|\biam\b|\brbac\b)", re.I)),
    ("Vulnerability Management", re.compile(r"(?:ช่องโหว่|ทดสอบเจาะระบบ|pentest|vulnerab|patch)", re.I)),
    ("BCP/DRP", re.compile(r"(?:\bbcp\b|\bdrp\b|\brto\b|\brpo\b|แผนฉุกเฉิน|ความต่อเนื่องทางธุรกิจ)", re.I)),
    ("InfoSec", re.compile(r"(?:สารสนเทศ|infosec|iso(?:/iec)?\s*27001|siem|log|บันทึกจราจร|เข้ารหัส)", re.I)),
)

_SECTION_SPLIT_RE = re.compile(
    r"^(?:"
    r"(ข้อ\s*\d+(?:\.\d+)*(?:\s*วรรค\s*[ก-๙0-9]+)?)"
    r"|(มาตรา\s*\d+(?:\.\d+)*)"
    r"|((?:Section|Clause|Article|Req(?:uirement)?)\s*\d+(?:\.\d+)*)"
    r"|(\d+\.\d+(?:\.\d+)*)"
    r"|(\d+\.)"
    r")\s*[:.)\-–—]?\s*(.*)$",
    re.I,
)


@dataclass
class ExtractedObligation:
    """Structured regulatory obligation aligned with schema.sql `reg_obligations`."""

    section_ref: str
    obligation_text: str
    requirement_level: str = "MANDATORY"  # 'MANDATORY' | 'RECOMMENDED'
    expected_sla: str = ""
    domain_tag: str = "InfoSec"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ObligationExtractionResult:
    """Complete output from extracting obligations from a regulatory circular."""

    source_name: str
    extraction_mode: str  # 'local_llm' | 'heuristic_fallback'
    cleaned_text: str
    inferred_metadata: dict[str, str] = field(default_factory=dict)
    obligations: list[ExtractedObligation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def detect_requirement_level(text: str) -> str:
    """Classify an obligation sentence as MANDATORY or RECOMMENDED."""
    if _MANDATORY_CUES.search(text):
        return "MANDATORY"
    if _RECOMMENDED_ONLY_CUES.search(text):
        return "RECOMMENDED"
    return "MANDATORY"


def extract_expected_sla(text: str) -> str:
    """Extract the strictest or primary SLA timeframe mentioned in Thai/English text."""
    matches: list[str] = []
    for pat in _SLA_EXTRACTORS:
        for m in pat.finditer(text):
            val = normalize_thai_text(m.group(1))
            if val and val not in matches:
                matches.append(val)
    return "; ".join(matches[:2])


def classify_domain_tag(text: str) -> str:
    """Classify the primary cybersecurity governance domain tag for an obligation."""
    for domain, pat in _DOMAIN_RULES:
        if pat.search(text):
            return domain
    return "InfoSec"


def infer_regulatory_metadata(
    text: str,
    source_name: str = "pasted_regulation.txt",
) -> dict[str, str]:
    """Infer default reg_sources metadata from circular header text and filename."""
    head = normalize_thai_policy_text(text[:1500], preserve_newlines=True)
    combined = f"{source_name}\n{head}"

    # Authority detection
    if re.search(r"(?:ธปท\.|ธนาคารแห่งประเทศไทย|\bbot\b|bank\s+of\s+thailand)", combined, re.I):
        authority = "BoT"
    elif re.search(r"(?:สกมช\.|\bncsa\b|พ\.ร\.บ\.\s*ไซเบอร์|cybersecurity\s+act)", combined, re.I):
        authority = "NCSA"
    elif re.search(r"(?:\bpdpc\b|\bpdpa\b|คุ้มครองข้อมูลส่วนบุคคล)", combined, re.I):
        authority = "PDPC"
    elif re.search(r"iso(?:/iec)?\s*27001", combined, re.I):
        authority = "ISO/IEC 27001"
    elif re.search(r"(?:ก\.ล\.ต\.|\bsec\b)", combined, re.I):
        authority = "SEC"
    else:
        authority = "BoT"

    # Reference number detection
    ref_match = re.search(
        r"(?:ที่\s*|Ref(?:\.|erence)?\s*(?:No\.?)?\s*[:：]?\s*)([^\n|]{4,60})",
        head,
        re.I,
    )
    if ref_match:
        ref_number = normalize_thai_text(ref_match.group(1)).strip(" :;-")
    else:
        ref_number = f"{authority}-{date.today().year}-CIRCULAR"

    # Title detection
    title_match = re.search(r"(?:เรื่อง|Subject|Title)\s*[:：]?\s*([^\n]{6,220})", head, re.I)
    if title_match:
        title = normalize_thai_text(title_match.group(1))
    else:
        first_meaningful = next(
            (ln.strip() for ln in head.splitlines() if len(ln.strip()) >= 10),
            Path(source_name).stem.replace("_", " "),
        )
        title = normalize_thai_text(first_meaningful[:180])

    # Dates (ISO YYYY-MM-DD)
    eff_match = re.search(
        r"(?:วันที่มีผลบังคับใช้|Effective\s*Date)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})",
        head,
        re.I,
    )
    dl_match = re.search(
        r"(?:กำหนดการปฏิบัติตาม|Compliance\s*Deadline|Deadline)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})",
        head,
        re.I,
    )

    today = date.today()
    effective_date = eff_match.group(1) if eff_match else today.isoformat()
    compliance_deadline = (
        dl_match.group(1) if dl_match else (today + timedelta(days=90)).isoformat()
    )

    # Generate clean reg_source_id
    num_match = re.search(r"(\d{1,4})[/\-](\d{4})", ref_number)
    if num_match:
        reg_source_id = f"{authority.upper().replace('/', '-').replace(' ', '-')}-{num_match.group(2)}-{int(num_match.group(1)):02d}"
    else:
        thai_yr = today.year + 543
        reg_source_id = f"{authority.upper().replace('/', '-').replace(' ', '-')}-{thai_yr}-NEW"

    return {
        "reg_source_id": re.sub(r"[^A-Za-z0-9._-]+", "-", reg_source_id).strip("-"),
        "authority": authority,
        "ref_number": ref_number,
        "title": title,
        "published_date": today.isoformat(),
        "effective_date": effective_date,
        "compliance_deadline": compliance_deadline,
    }


def extract_text_from_regulatory_input(
    raw_text: str | None = None,
    file_bytes: bytes | None = None,
    filename: str | None = None,
    top_crop_pct: float = 0.0,
    bottom_crop_pct: float = 0.0,
) -> tuple[str, str, list[str]]:
    """Normalize regulatory text from pasted input or uploaded `.pdf`/`.docx`."""
    warnings: list[str] = []

    if file_bytes is not None and filename:
        parsed = parse_policy_document(
            file_bytes,
            filename=filename,
            top_crop_pct=top_crop_pct,
            bottom_crop_pct=bottom_crop_pct,
        )
        warnings.extend(parsed.warnings)
        combined = "\n\n".join(p.text for p in parsed.pages if p.text.strip())
        cleaned = normalize_thai_policy_text(combined, preserve_newlines=True)
        return cleaned, filename, warnings

    cleaned = normalize_thai_policy_text(raw_text or "", preserve_newlines=True)
    return cleaned, filename or "pasted_regulation.txt", warnings


def extract_obligations_heuristic(cleaned_text: str) -> list[ExtractedObligation]:
    """Deterministic Thai/English rule-based obligation extractor (100% offline)."""
    if not cleaned_text or not cleaned_text.strip():
        return []

    lines = [ln.strip() for ln in cleaned_text.splitlines() if ln.strip()]
    obligations: list[ExtractedObligation] = []
    current_ref: str | None = None
    current_parts: list[str] = []

    def flush() -> None:
        nonlocal current_ref, current_parts
        if not current_parts:
            return
        body = normalize_thai_text(" ".join(current_parts))
        if len(body) >= 15:
            obligations.append(
                ExtractedObligation(
                    section_ref=current_ref or f"ข้อ {len(obligations) + 1}",
                    obligation_text=body,
                    requirement_level=detect_requirement_level(body),
                    expected_sla=extract_expected_sla(body),
                    domain_tag=classify_domain_tag(body),
                )
            )
        current_ref = None
        current_parts = []

    for line in lines:
        # Skip circular header metadata lines before numbered obligations
        if re.match(
            r"^(?:หนังสือเวียน|ประกาศ|เรื่อง|วันที่มีผลบังคับใช้|กำหนดการปฏิบัติตาม|Subject|Effective\s*Date|Compliance\s*Deadline|Ref\.?)(?:\s|[:：]|$)",
            line,
            re.I,
        ) and not _SECTION_SPLIT_RE.match(line):
            continue

        m = _SECTION_SPLIT_RE.match(line)
        if m:
            flush()
            ref_token = next((g for g in m.groups()[:-1] if g), None)
            rest = (m.group(m.lastindex or len(m.groups())) or "").strip()
            # Normalize ref_token e.g. '1.1' -> 'ข้อ 1.1'
            if ref_token and re.match(r"^\d", ref_token):
                ref_label = f"ข้อ {ref_token.rstrip('.')}"
            else:
                ref_label = normalize_thai_text(ref_token or f"ข้อ {len(obligations) + 1}")
            current_ref = ref_label
            current_parts = [rest] if rest else []
        else:
            if current_ref is not None:
                current_parts.append(line)
            elif _MANDATORY_CUES.search(line) or _RECOMMENDED_ONLY_CUES.search(line):
                current_ref = f"ข้อ {len(obligations) + 1}"
                current_parts = [line]

    flush()

    # Fallback: split by paragraphs if no section numbering matched
    if not obligations:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", cleaned_text) if len(p.strip()) >= 20]
        for idx, para in enumerate(paragraphs, start=1):
            norm = normalize_thai_text(para)
            obligations.append(
                ExtractedObligation(
                    section_ref=f"ข้อ {idx}",
                    obligation_text=norm,
                    requirement_level=detect_requirement_level(norm),
                    expected_sla=extract_expected_sla(norm),
                    domain_tag=classify_domain_tag(norm),
                )
            )

    return obligations


def _validate_llm_obligations_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the JSON returned by LocalLLMClient for obligation extraction."""
    raw_obs = payload.get("obligations")
    if not isinstance(raw_obs, list) or not raw_obs:
        raise ValueError("JSON must include a non-empty 'obligations' array.")

    cleaned_obs: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_obs, start=1):
        if not isinstance(item, dict):
            continue
        ob_text = normalize_thai_text(str(item.get("obligation_text") or ""))
        if not ob_text:
            continue
        req_level = str(item.get("requirement_level") or "").strip().upper()
        if req_level not in ("MANDATORY", "RECOMMENDED"):
            req_level = detect_requirement_level(ob_text)
        expected_sla = normalize_thai_text(str(item.get("expected_sla") or ""))
        if not expected_sla:
            expected_sla = extract_expected_sla(ob_text)
        domain_tag = normalize_thai_text(str(item.get("domain_tag") or ""))
        if not domain_tag:
            domain_tag = classify_domain_tag(ob_text)

        cleaned_obs.append(
            {
                "section_ref": normalize_thai_text(
                    str(item.get("section_ref") or f"ข้อ {idx}")
                ),
                "obligation_text": ob_text,
                "requirement_level": req_level,
                "expected_sla": expected_sla,
                "domain_tag": domain_tag,
            }
        )

    if not cleaned_obs:
        raise ValueError("No valid obligation items with non-empty obligation_text found.")

    return {"obligations": cleaned_obs}


def extract_obligations(
    raw_text: str | None = None,
    file_bytes: bytes | None = None,
    filename: str | None = None,
    llm_client: LocalLLMClient | None = None,
    use_llm: bool = True,
    top_crop_pct: float = 0.0,
    bottom_crop_pct: float = 0.0,
) -> ObligationExtractionResult:
    """Extract structured regulatory obligations from text or `.pdf`/`.docx`.

    Attempts local LLM JSON extraction first when `use_llm=True` and `llm_client`
    is provided, seamlessly falling back to the deterministic Thai/English
    heuristic extractor if Ollama is offline or fails validation.
    """
    cleaned_text, source_name, warnings = extract_text_from_regulatory_input(
        raw_text=raw_text,
        file_bytes=file_bytes,
        filename=filename,
        top_crop_pct=top_crop_pct,
        bottom_crop_pct=bottom_crop_pct,
    )
    if not cleaned_text:
        raise ValueError("No extractable regulatory text was provided.")

    inferred = infer_regulatory_metadata(cleaned_text, source_name=source_name)

    if use_llm and llm_client is not None:
        system_prompt = (
            "You are a senior Thai/English banking cybersecurity regulatory analyst (BoT, NCSA, CII, PDPA, ISO 27001). "
            "Extract every distinct regulatory obligation from the provided text into STRICT JSON.\n"
            'Return ONLY a JSON object with shape: {"obligations": [{"section_ref": str, '
            '"obligation_text": str, "requirement_level": "MANDATORY"|"RECOMMENDED", '
            '"expected_sla": str, "domain_tag": str}]}.\n'
            "Rules:\n"
            "- Preserve original Thai/English technical terms, regulatory citations, actor roles, and exact SLA timeframes.\n"
            "- Use requirement_level='MANDATORY' for 'ต้อง/ห้าม/shall/must', and 'RECOMMENDED' for 'ควร/should/recommended'.\n"
            "- Leave expected_sla as empty string '' if no timeframe is specified."
        )
        user_prompt = (
            f"Source Document: {source_name}\n"
            "Extract all atomic regulatory obligations from this circular:\n\n"
            f"{cleaned_text[:12000]}"
        )
        try:
            parsed = llm_client.chat_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                required_keys=["obligations"],
                validator=_validate_llm_obligations_payload,
            )
            obs = [ExtractedObligation(**item) for item in parsed["obligations"]]
            return ObligationExtractionResult(
                source_name=source_name,
                extraction_mode="local_llm",
                cleaned_text=cleaned_text,
                inferred_metadata=inferred,
                obligations=obs,
                warnings=warnings,
            )
        except (LocalLLMConnectionError, LocalLLMJSONError, ValueError) as exc:
            warnings.append(
                f"Local LLM unavailable or returned invalid JSON ({exc}). "
                "Used deterministic Thai/English heuristic extractor fallback."
            )

    obs = extract_obligations_heuristic(cleaned_text)
    return ObligationExtractionResult(
        source_name=source_name,
        extraction_mode="heuristic_fallback",
        cleaned_text=cleaned_text,
        inferred_metadata=inferred,
        obligations=obs,
        warnings=warnings,
    )


def save_extracted_regulation(
    metadata: dict[str, Any],
    obligations: list[dict[str, Any]],
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Persist verified regulatory source metadata and extracted obligations to SQLite."""
    return save_reg_source_and_obligations(
        reg_source_id=str(metadata.get("reg_source_id") or ""),
        authority=str(metadata.get("authority") or ""),
        ref_number=str(metadata.get("ref_number") or ""),
        title=str(metadata.get("title") or ""),
        published_date=str(metadata.get("published_date") or ""),
        effective_date=str(metadata.get("effective_date") or ""),
        compliance_deadline=str(metadata.get("compliance_deadline") or ""),
        obligations=obligations,
        actor=actor,
        db_path=db_path,
    )
