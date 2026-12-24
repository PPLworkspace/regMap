"""Dual-Check Gap Analysis Engine for RegMap (Phase 3).

For each regulatory obligation (`reg_obligations`):
1. Runs Hybrid Retrieval (`core.vector_store.LocalHybridStore`) to fetch:
   - Top-K ACTIVE `policy_clauses`
   - Top-K ACTIVE `flow_steps` (with `actor_role`, `sla_timeframe`, `decision_condition`, `mermaid_code`)
2. Performs Dual-Check Impact Analysis simultaneously across:
   - Dimension 1: Policy Text Coverage
   - Dimension 2: Procedure Flow Alignment (SLA, Actor Role, Decision Conditions)
3. Outputs strict schema-aligned gap assessments ready for `compliance_mappings`
   with `human_verified = 0` enforced on every AI-generated record.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.db import (
    DEFAULT_DB_PATH,
    VALID_GAP_STATUSES,
    VALID_TARGET_TYPES,
    get_reg_obligations,
    normalize_thai_text,
    save_compliance_mappings_batch,
)
from core.llm_client import LocalLLMClient, LocalLLMConnectionError, LocalLLMJSONError
from core.vector_store import LocalHybridStore, SearchHit, tokenize_thai_english

_SLA_UNIT_TO_HOURS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:นาที|min(?:ute)?s?)", re.I), 1.0 / 60.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:ชั่วโมง|ชม\.|hours?|hrs?|h\b)", re.I), 1.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:วันทำการ|business\s+days?|วัน|days?)", re.I), 24.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:เดือน|months?)", re.I), 720.0),
]

_ROLE_SIGNATURES: list[tuple[str, re.Pattern[str]]] = [
    ("CISO", re.compile(r"\bciso\b|ผู้บริหารความมั่นคงปลอดภัย", re.I)),
    ("DPO", re.compile(r"\bdpo\b|เจ้าหน้าที่คุ้มครองข้อมูล", re.I)),
    ("SOC Analyst", re.compile(r"\bsoc\b|ศูนย์เฝ้าระวัง", re.I)),
    ("CSIRT Lead", re.compile(r"\bcsirt\b|ทีมตอบสนองเหตุ", re.I)),
    ("Executive Risk Committee", re.compile(r"คณะกรรมการความเสี่ยง|risk\s*committee", re.I)),
    ("Regulatory Compliance Officer", re.compile(r"compliance|ฝ่ายกำกับดูแล", re.I)),
    ("Vendor Risk Analyst", re.compile(r"vendor\s*risk|ผู้ให้บริการภายนอก|third[- ]?party", re.I)),
]

_OWNER_BY_DOMAIN: dict[str, str] = {
    "Incident Response": "CSIRT / SOC Operations",
    "Cloud Security": "Cloud & Infrastructure Security",
    "Third-Party Risk": "Third-Party Risk Management (TPRM)",
    "Data Privacy": "Data Protection Office (DPO)",
    "Access Control": "Identity & Access Management (IAM)",
    "AI & Emerging Tech": "Information Security Governance (ISG)",
    "Vulnerability Management": "Cyber Defense & SecOps",
    "BCP/DRP": "IT Resilience & BCP Team",
    "InfoSec": "Information Security Governance (ISG)",
}

# Distinctive technical concepts checked for textual completeness
_CONCEPT_SIGNATURES: list[tuple[str, re.Pattern[str]]] = [
    ("Phishing-Resistant MFA / FIDO2", re.compile(r"(?:phishing[- ]?resistant|fido2|webauthn|ป้องกันฟิชชิง)", re.I)),
    ("BYOK / HSM Key Management", re.compile(r"(?:\bbyok\b|\bhsm\b|กุญแจเข้ารหัสด้วยตนเอง|บริหารจัดการกุญแจ)", re.I)),
    ("Data Residency (Thailand)", re.compile(r"(?:data residency|ถิ่นที่อยู่ข้อมูล|ในประเทศไทย)", re.I)),
    ("Quarterly Access Review", re.compile(r"(?:ทุกไตรมาส|quarterly|every\s+quarter)", re.I)),
    ("Right to Audit", re.compile(r"(?:right to audit|สิทธิ์เข้าตรวจสอบ|สิทธิ์ตรวจสอบ)", re.I)),
    ("SBOM", re.compile(r"(?:\bsbom\b|software bill of materials|บัญชีรายการส่วนประกอบซอฟต์แวร์)", re.I)),
    ("AI Security Governance / Red-Teaming", re.compile(r"(?:ai\s*security|ai\s*red[- ]?team|ระบบ\s*ai|ธรรมาภิบาล.*ai)", re.I)),
    ("NCSA / BoT Escalation", re.compile(r"(?:สกมช\.|\bncsa\b|ธปท\.|\bbot\b)", re.I)),
    ("Root Cause Analysis (RCA)", re.compile(r"(?:\brca\b|root cause|สาเหตุรากเหง้า)", re.I)),
    ("CII Impact Check", re.compile(r"(?:\bcii\b|โครงสร้างพื้นฐานสำคัญ)", re.I)),
]


@dataclass
class GapAnalysisResult:
    """Dual-Check Impact Analysis result aligned with `compliance_mappings` schema."""

    obligation_id: str
    section_ref: str
    obligation_text: str
    requirement_level: str
    expected_sla: str
    domain_tag: str
    target_type: str  # 'CLAUSE' | 'FLOW_STEP' | 'NONE'
    target_id: str | None
    target_label: str
    gap_status: str  # COMPLIANT | PARTIAL_GAP_TEXT | PARTIAL_GAP_FLOW | MISSING_NEW_SECTION | MISSING_NEW_POLICY
    ai_confidence: float
    ai_rationale: str
    proposed_redline_text: str
    proposed_mermaid_code: str | None
    current_reference_text: str
    current_mermaid_code: str | None
    remediation_owner: str
    target_close_date: str | None
    analysis_mode: str  # 'local_llm' | 'heuristic_fallback'
    semantic_backend: str  # 'ollama_embeddings' | 'tfidf_fallback'
    retrieved_clauses: list[dict[str, Any]] = field(default_factory=list)
    retrieved_flow_steps: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_mapping_dict(self) -> dict[str, Any]:
        """Convert to a payload ready for `save_compliance_mappings_batch`."""
        return {
            "mapping_id": f"MAP-{self.obligation_id}",
            "obligation_id": self.obligation_id,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "gap_status": self.gap_status,
            "ai_confidence": self.ai_confidence,
            "ai_rationale": self.ai_rationale,
            "human_verified": 0,
            "proposed_redline_text": self.proposed_redline_text,
            "proposed_mermaid_code": self.proposed_mermaid_code,
            "remediation_owner": self.remediation_owner,
            "remediation_status": "CLOSED" if self.gap_status == "COMPLIANT" else "OPEN",
            "target_close_date": self.target_close_date,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_sla_to_hours(sla_text: str | None) -> float | None:
    """Convert a Thai or English SLA expression into comparable hours (smallest timeframe)."""
    if not sla_text:
        return None
    norm = normalize_thai_text(sla_text)
    candidates: list[float] = []
    for pat, mult in _SLA_UNIT_TO_HOURS:
        for m in pat.finditer(norm):
            try:
                val = float(m.group(1)) * mult
                if val > 0:
                    candidates.append(val)
            except ValueError:
                continue
    return min(candidates) if candidates else None


def _extract_primary_sla_phrase(sla_text: str | None) -> str:
    """Extract the first concise SLA phrase (e.g., 'ภายใน 2 ชั่วโมง')."""
    if not sla_text:
        return ""
    first = str(sla_text).split(";")[0].strip()
    return normalize_thai_text(first)


def _extract_mentioned_roles(text: str) -> set[str]:
    found: set[str] = set()
    for role_name, pat in _ROLE_SIGNATURES:
        if pat.search(text):
            found.add(role_name)
    return found


def _extract_concepts(text: str) -> set[str]:
    found: set[str] = set()
    for label, pat in _CONCEPT_SIGNATURES:
        if pat.search(text):
            found.add(label)
    return found


def _build_proposed_mermaid_update(
    current_mermaid: str,
    old_sla: str | None,
    new_sla: str | None,
    step_order: int | None = None,
    missing_roles: set[str] | None = None,
    section_ref: str = "",
) -> str:
    """Generate a valid updated Mermaid `flowchart TD` reflecting SLA or role updates."""
    if not current_mermaid or not current_mermaid.strip():
        return (
            "flowchart TD\n"
            f'    S1["Updated Process Step ({section_ref})<br>SLA: {new_sla or "TBD"}"]\n'
        )

    updated = current_mermaid.rstrip()
    clean_old = normalize_thai_text(old_sla or "")
    clean_new = _extract_primary_sla_phrase(new_sla)

    replaced = False
    if clean_old and clean_new and clean_old in updated:
        updated = updated.replace(clean_old, f"{clean_new} (Updated)", 1)
        replaced = True

    if not replaced and clean_new and step_order is not None:
        # Try locating the line containing `Step <step_order>:`
        lines = updated.splitlines()
        for idx, line in enumerate(lines):
            if f"Step {step_order}:" in line and "SLA:" in line:
                lines[idx] = re.sub(
                    r"SLA:\s*[^\"<]+",
                    f"SLA: {clean_new} (Updated)",
                    line,
                    count=1,
                )
                replaced = True
                break
        if replaced:
            updated = "\n".join(lines)

    if missing_roles:
        role_str = ", ".join(sorted(missing_roles))
        note_id = f"U{step_order or 1}"
        if f"{note_id}[" not in updated:
            updated += (
                f'\n    {note_id}["Compliance Update ({section_ref or "Reg"})<br>'
                f'Assign/Notify: {role_str}<br>SLA: {clean_new or "Per Regulation"}"]'
            )

    if not replaced and clean_new and "Updated" not in updated:
        updated += (
            f'\n    %% Proposed SLA Alignment ({section_ref}): update target step SLA to {clean_new}'
        )

    return updated + "\n"


def _token_overlap_ratio(query_text: str, candidate_text: str) -> float:
    """Compute lexical overlap ratio on non-ngram primary Thai/English tokens."""
    q_toks = {
        t
        for t in tokenize_thai_english(query_text, include_ngrams=False)
        if len(t) >= 2
    }
    c_toks = {
        t
        for t in tokenize_thai_english(candidate_text, include_ngrams=False)
        if len(t) >= 2
    }
    if not q_toks or not c_toks:
        return 0.0
    return len(q_toks & c_toks) / len(q_toks)


def _format_target_label(hit: SearchHit) -> str:
    m = hit.metadata
    if hit.item_type == "CLAUSE":
        return f"{m.get('doc_code', '')} §{m.get('clause_number', '')}".strip()
    return f"{m.get('flow_id', '')} Step {m.get('step_order', '')}".strip()


def _format_current_reference(hit: SearchHit | None) -> str:
    if hit is None:
        return "No existing policy clause or flow step matched."
    m = hit.metadata
    if hit.item_type == "CLAUSE":
        return (
            f"[{m.get('doc_code')} §{m.get('clause_number')} — {m.get('parent_section') or ''}] "
            f"{m.get('clause_text') or ''}"
        ).strip()
    return (
        f"[{m.get('flow_id')} Step {m.get('step_order')} | Role: {m.get('actor_role') or '-'} | "
        f"SLA: {m.get('sla_timeframe') or '-'}] {m.get('action_desc') or ''}"
        + (f" (Condition: {m.get('decision_condition')})" if m.get("decision_condition") else "")
    )


def _build_llm_validator(
    valid_clause_ids: set[str],
    valid_step_ids: set[str],
) -> Any:
    """Create a strict schema & FK validator callback for LocalLLMClient.chat_json."""

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        target_type = str(data.get("target_type") or "NONE").strip().upper()
        if target_type not in VALID_TARGET_TYPES:
            raise ValueError(
                f"Invalid target_type '{target_type}'. Must be one of {sorted(VALID_TARGET_TYPES)}."
            )

        raw_tid = data.get("target_id")
        target_id = str(raw_tid).strip() if raw_tid not in (None, "", "null", "NONE") else None

        if target_type == "CLAUSE":
            if target_id not in valid_clause_ids:
                raise ValueError(
                    f"target_id '{target_id}' is not among retrieved ACTIVE clause_ids: {sorted(valid_clause_ids)}."
                )
        elif target_type == "FLOW_STEP":
            if target_id not in valid_step_ids:
                raise ValueError(
                    f"target_id '{target_id}' is not among retrieved ACTIVE step_ids: {sorted(valid_step_ids)}."
                )
        else:
            target_id = None

        gap_status = str(data.get("gap_status") or "").strip().upper()
        if gap_status not in VALID_GAP_STATUSES:
            raise ValueError(
                f"Invalid gap_status '{gap_status}'. Must be one of {sorted(VALID_GAP_STATUSES)}."
            )

        try:
            confidence = float(data.get("ai_confidence", 0.7))
        except (TypeError, ValueError) as exc:
            raise ValueError("ai_confidence must be a float between 0.0 and 1.0.") from exc
        confidence = max(0.0, min(1.0, confidence))

        rationale = normalize_thai_text(str(data.get("ai_rationale") or ""))
        if not rationale:
            raise ValueError("ai_rationale cannot be empty.")

        redline = normalize_thai_text(str(data.get("proposed_redline_text") or ""))
        raw_mmd = data.get("proposed_mermaid_code")
        proposed_mermaid = (
            str(raw_mmd).strip()
            if raw_mmd not in (None, "", "null")
            else None
        )

        return {
            "target_type": target_type,
            "target_id": target_id,
            "gap_status": gap_status,
            "ai_confidence": round(confidence, 3),
            "ai_rationale": rationale,
            "proposed_redline_text": redline,
            "proposed_mermaid_code": proposed_mermaid,
        }

    return _validate


def _analyze_heuristic_dual_check(
    obligation: dict[str, Any],
    clause_hits: list[SearchHit],
    flow_hits: list[SearchHit],
) -> dict[str, Any]:
    """Deterministic offline Dual-Check Gap Analyzer (Policy Text + Flow SLA/Role)."""
    ob_text = normalize_thai_text(str(obligation.get("obligation_text") or ""))
    expected_sla = normalize_thai_text(str(obligation.get("expected_sla") or ""))
    section_ref = normalize_thai_text(str(obligation.get("section_ref") or ""))
    domain_tag = str(obligation.get("domain_tag") or "InfoSec")

    ob_sla_hours = parse_sla_to_hours(expected_sla or ob_text)
    ob_roles = _extract_mentioned_roles(ob_text)
    ob_concepts = _extract_concepts(ob_text)

    top_clause = clause_hits[0] if clause_hits else None
    top_flow = flow_hits[0] if flow_hits else None

    # Check best flow step for SLA or role conflict (Dimension 2: Procedure Flow Alignment)
    flow_conflict_hit: SearchHit | None = None
    flow_conflict_reasons: list[str] = []
    flow_aligned_hit: SearchHit | None = None

    for fhit in flow_hits[:3]:
        meta = fhit.metadata
        step_text = (
            f"{meta.get('flow_name', '')} {meta.get('actor_role', '')} "
            f"{meta.get('action_desc', '')} {meta.get('sla_timeframe', '')} "
            f"{meta.get('decision_condition', '')}"
        )
        overlap = _token_overlap_ratio(ob_text, step_text)
        sem = fhit.semantic_score
        if sem < 0.10 and overlap < 0.14:
            continue

        step_sla_str = str(meta.get("sla_timeframe") or "")
        step_sla_hours = parse_sla_to_hours(step_sla_str)
        step_role = str(meta.get("actor_role") or "")
        step_roles = _extract_mentioned_roles(f"{step_role} {meta.get('action_desc', '')}")

        reasons: list[str] = []
        if ob_sla_hours is not None and step_sla_hours is not None:
            # Strict SLA conflict: current flow step is slower than regulatory deadline
            if step_sla_hours > ob_sla_hours + 1e-6:
                reasons.append(
                    f"SLA mismatch: flow step `{fhit.item_id}` currently specifies '{step_sla_str}' "
                    f"({step_sla_hours:g}h), which exceeds the required '{_extract_primary_sla_phrase(expected_sla or ob_text)}' ({ob_sla_hours:g}h)."
                )
        elif ob_sla_hours is not None and not step_sla_str and sem >= 0.22:
            reasons.append(
                f"Missing SLA in flow step `{fhit.item_id}` (required: '{_extract_primary_sla_phrase(expected_sla or ob_text)}')."
            )

        if ob_roles and step_roles and not (ob_roles & step_roles) and sem >= 0.24:
            reasons.append(
                f"Actor role mismatch: regulation specifies {', '.join(sorted(ob_roles))}, "
                f"whereas flow step `{fhit.item_id}` assigns '{step_role}'."
            )

        if reasons:
            flow_conflict_hit = fhit
            flow_conflict_reasons = reasons
            break

        # Track strongly aligned flow step (SLA compliant & role aligned)
        if (
            ob_sla_hours is not None
            and step_sla_hours is not None
            and step_sla_hours <= ob_sla_hours + 1e-6
            and (sem >= 0.20 or overlap >= 0.22)
        ):
            flow_aligned_hit = fhit

    # Evaluate Policy Text Coverage (Dimension 1)
    clause_sem = top_clause.semantic_score if top_clause else 0.0
    clause_overlap = (
        _token_overlap_ratio(
            ob_text,
            f"{top_clause.metadata.get('parent_section', '')} "
            f"{top_clause.metadata.get('clause_text', '')} "
            f"{top_clause.metadata.get('keywords', '')}",
        )
        if top_clause
        else 0.0
    )
    clause_concepts = (
        _extract_concepts(
            f"{top_clause.metadata.get('clause_text', '')} {top_clause.metadata.get('keywords', '')}"
        )
        if top_clause
        else set()
    )
    missing_concepts = sorted(ob_concepts - clause_concepts)

    # Check if obligation demands a completely new domain/policy absent from all active docs
    is_new_policy_domain = bool(
        re.search(r"(?:นโยบาย.*ai|ai\s*security\s*governance\s*policy|\bsbom\b|quantum|post-quantum)", ob_text, re.I)
        and clause_sem < 0.20
    )

    # Decision Synthesis across both dimensions
    if flow_conflict_hit is not None:
        meta = flow_conflict_hit.metadata
        missing_roles = ob_roles - _extract_mentioned_roles(str(meta.get("actor_role") or ""))
        proposed_mmd = _build_proposed_mermaid_update(
            current_mermaid=str(meta.get("mermaid_code") or ""),
            old_sla=meta.get("sla_timeframe"),
            new_sla=expected_sla or ob_text,
            step_order=meta.get("step_order"),
            missing_roles=missing_roles if len(flow_conflict_reasons) > 0 and any("role" in r.lower() for r in flow_conflict_reasons) else None,
            section_ref=section_ref,
        )
        clause_note = (
            f"Policy check: closest clause is {top_clause.metadata.get('doc_code')} §{top_clause.metadata.get('clause_number')} "
            f"(sim={clause_sem:.2f})."
            if top_clause
            else "Policy check: no directly matching clause."
        )
        rationale = (
            f"[Dual-Check] Flow Alignment Gap detected on {meta.get('flow_id')} Step {meta.get('step_order')}: "
            + " ".join(flow_conflict_reasons)
            + f" | {clause_note}"
        )
        primary_sla = _extract_primary_sla_phrase(expected_sla) or "ตามเกณฑ์ที่กำหนด"
        redline = (
            f"ปรับปรุงขั้นตอนปฏิบัติงาน {meta.get('flow_id')} Step {meta.get('step_order')} "
            f"(ผู้รับผิดชอบ: {meta.get('actor_role')}) โดยลดระยะเวลา SLA จาก "
            f"'{meta.get('sla_timeframe') or 'ไม่ระบุ'}' เป็น '{primary_sla}' "
            f"เพื่อให้สอดคล้องกับ {section_ref} ({domain_tag})."
        )
        return {
            "target_type": "FLOW_STEP",
            "target_id": flow_conflict_hit.item_id,
            "gap_status": "PARTIAL_GAP_FLOW",
            "ai_confidence": round(min(0.95, 0.72 + flow_conflict_hit.semantic_score * 0.4), 3),
            "ai_rationale": rationale,
            "proposed_redline_text": redline,
            "proposed_mermaid_code": proposed_mmd,
            "matched_hit": flow_conflict_hit,
        }

    # Check strong missing coverage -> MISSING_NEW_POLICY or MISSING_NEW_SECTION
    if is_new_policy_domain or (clause_sem < 0.11 and clause_overlap < 0.14 and flow_aligned_hit is None):
        gap_status = (
            "MISSING_NEW_POLICY"
            if (is_new_policy_domain or domain_tag == "AI & Emerging Tech" or clause_sem < 0.08)
            else "MISSING_NEW_SECTION"
        )
        rationale = (
            f"[Dual-Check] Policy Text Check: no ACTIVE policy clause covers '{domain_tag}' requirements "
            f"(best semantic similarity={clause_sem:.2f}, missing concepts: {', '.join(missing_concepts) or 'N/A'}). "
            f"Flow Check: no active flowchart step implements this control."
        )
        redline = (
            f"[Draft New {'Policy' if gap_status == 'MISSING_NEW_POLICY' else 'Section'} — {section_ref}] "
            f"จัดทำข้อกำหนดใหม่ด้าน {domain_tag}: {ob_text}"
        )
        return {
            "target_type": "NONE",
            "target_id": None,
            "gap_status": gap_status,
            "ai_confidence": round(max(0.70, 0.88 - clause_sem), 3),
            "ai_rationale": rationale,
            "proposed_redline_text": redline,
            "proposed_mermaid_code": None,
            "matched_hit": None,
        }

    # If a flow step explicitly satisfies SLA & action strongly and beats clause relevance
    if flow_aligned_hit is not None and flow_aligned_hit.semantic_score >= clause_sem:
        meta = flow_aligned_hit.metadata
        rationale = (
            f"[Dual-Check] Flow Alignment Verified: {meta.get('flow_id')} Step {meta.get('step_order')} "
            f"(Role: {meta.get('actor_role')}, SLA: {meta.get('sla_timeframe')}) satisfies {section_ref} "
            f"(expected SLA: {expected_sla or 'N/A'}). Policy Text Check: aligned with active framework."
        )
        return {
            "target_type": "FLOW_STEP",
            "target_id": flow_aligned_hit.item_id,
            "gap_status": "COMPLIANT",
            "ai_confidence": round(min(0.93, 0.72 + flow_aligned_hit.semantic_score * 0.45), 3),
            "ai_rationale": rationale,
            "proposed_redline_text": "",
            "proposed_mermaid_code": None,
            "matched_hit": flow_aligned_hit,
        }

    # Policy Clause matched: check whether clause text is fully COMPLIANT or PARTIAL_GAP_TEXT
    assert top_clause is not None
    c_meta = top_clause.metadata
    clause_text = str(c_meta.get("clause_text") or "")
    clause_sla_hours = parse_sla_to_hours(clause_text)

    text_gap_reasons: list[str] = []
    if missing_concepts:
        text_gap_reasons.append(f"missing explicit requirement(s): {', '.join(missing_concepts)}")
    if ob_sla_hours is not None:
        if clause_sla_hours is None:
            text_gap_reasons.append(
                f"clause does not state required SLA/cadence ('{_extract_primary_sla_phrase(expected_sla or ob_text)}')"
            )
        elif clause_sla_hours > ob_sla_hours + 1e-6:
            text_gap_reasons.append(
                f"clause SLA ({clause_sla_hours:g}h) is looser than required ({ob_sla_hours:g}h)"
            )

    if text_gap_reasons or (clause_sem < 0.24 and clause_overlap < 0.28):
        gap_status = "PARTIAL_GAP_TEXT"
        detail = "; ".join(text_gap_reasons) if text_gap_reasons else "clause wording only partially addresses the obligation scope"
        rationale = (
            f"[Dual-Check] Policy Text Gap on {c_meta.get('doc_code')} §{c_meta.get('clause_number')}: "
            f"{detail} (sim={clause_sem:.2f}). "
            f"Flow Check: {'no conflicting SLA/role found in active flows.' if not top_flow else f'closest flow step {top_flow.item_id} has no conflicting SLA.'}"
        )
        redline = (
            f"เสนอแก้ไขเพิ่มเติม {c_meta.get('doc_code')} ข้อ {c_meta.get('clause_number')}: "
            f"\"{clause_text}\" โดยเพิ่มเติมข้อกำหนดตาม {section_ref}: {ob_text}"
        )
        return {
            "target_type": "CLAUSE",
            "target_id": top_clause.item_id,
            "gap_status": gap_status,
            "ai_confidence": round(min(0.92, 0.65 + clause_sem * 0.5), 3),
            "ai_rationale": rationale,
            "proposed_redline_text": redline,
            "proposed_mermaid_code": None,
            "matched_hit": top_clause,
        }

    # Fully COMPLIANT clause
    rationale = (
        f"[Dual-Check] Policy Text Coverage Verified: {c_meta.get('doc_code')} §{c_meta.get('clause_number')} "
        f"explicitly satisfies {section_ref} (sim={clause_sem:.2f}, overlap={clause_overlap:.2f}). "
        f"Flow Check: no SLA or actor role conflicts detected across active process flows."
    )
    return {
        "target_type": "CLAUSE",
        "target_id": top_clause.item_id,
        "gap_status": "COMPLIANT",
        "ai_confidence": round(min(0.95, 0.75 + clause_sem * 0.4), 3),
        "ai_rationale": rationale,
        "proposed_redline_text": "",
        "proposed_mermaid_code": None,
        "matched_hit": top_clause,
    }


def analyze_obligation_dual_check(
    obligation: dict[str, Any],
    hybrid_store: LocalHybridStore,
    llm_client: LocalLLMClient | None = None,
    use_llm: bool = True,
    use_ollama_embeddings: bool = True,
    top_k_clauses: int = 4,
    top_k_flow_steps: int = 4,
) -> GapAnalysisResult:
    """Run Hybrid Retrieval + Dual-Check Gap Analysis for a single regulatory obligation."""
    ob_id = str(obligation.get("obligation_id") or "OB-TEMP")
    section_ref = normalize_thai_text(str(obligation.get("section_ref") or ""))
    ob_text = normalize_thai_text(str(obligation.get("obligation_text") or ""))
    req_level = str(obligation.get("requirement_level") or "MANDATORY")
    expected_sla = normalize_thai_text(str(obligation.get("expected_sla") or ""))
    domain_tag = normalize_thai_text(str(obligation.get("domain_tag") or "InfoSec"))
    deadline = obligation.get("compliance_deadline")

    search_query = " ".join(p for p in (section_ref, ob_text, expected_sla, domain_tag) if p)
    dual_hits = hybrid_store.search_dual(
        search_query,
        top_k_clauses=top_k_clauses,
        top_k_flow_steps=top_k_flow_steps,
        use_ollama_embeddings=use_ollama_embeddings,
    )
    clause_hits = dual_hits["clauses"]
    flow_hits = dual_hits["flow_steps"]
    sem_backend = (
        clause_hits[0].semantic_backend
        if clause_hits
        else (flow_hits[0].semantic_backend if flow_hits else "tfidf_fallback")
    )

    hit_by_id: dict[str, SearchHit] = {
        h.item_id: h for h in (clause_hits + flow_hits)
    }
    valid_clause_ids = {h.item_id for h in clause_hits}
    valid_step_ids = {h.item_id for h in flow_hits}
    warnings: list[str] = []

    llm_output: dict[str, Any] | None = None
    analysis_mode = "heuristic_fallback"

    if use_llm and llm_client is not None:
        clauses_context = [
            {
                "clause_id": h.item_id,
                "doc_code": h.metadata.get("doc_code"),
                "domain": h.metadata.get("domain"),
                "parent_section": h.metadata.get("parent_section"),
                "clause_number": h.metadata.get("clause_number"),
                "clause_text": h.metadata.get("clause_text"),
                "rrf_score": h.rrf_score,
            }
            for h in clause_hits
        ]
        flows_context = [
            {
                "step_id": h.item_id,
                "flow_id": h.metadata.get("flow_id"),
                "flow_name": h.metadata.get("flow_name"),
                "step_order": h.metadata.get("step_order"),
                "actor_role": h.metadata.get("actor_role"),
                "action_desc": h.metadata.get("action_desc"),
                "sla_timeframe": h.metadata.get("sla_timeframe"),
                "decision_condition": h.metadata.get("decision_condition"),
                "rrf_score": h.rrf_score,
            }
            for h in flow_hits
        ]
        top_flow_mermaid = (
            str(flow_hits[0].metadata.get("mermaid_code") or "")
            if flow_hits
            else ""
        )

        system_prompt = (
            "You are a banking cybersecurity GRC Dual-Check Gap Analyzer (Thai & English). "
            "Evaluate the regulatory obligation against BOTH:\n"
            "1) Policy Text Coverage (Top-K ACTIVE policy_clauses)\n"
            "2) Procedure Flow Alignment (Top-K ACTIVE flow_steps: actor_role, sla_timeframe, decision_condition)\n\n"
            "Return STRICT JSON ONLY with exact keys:\n"
            '{\n'
            '  "target_type": "CLAUSE" | "FLOW_STEP" | "NONE",\n'
            '  "target_id": "<exact clause_id or step_id from candidates, or null if target_type is NONE>",\n'
            '  "gap_status": "COMPLIANT" | "PARTIAL_GAP_TEXT" | "PARTIAL_GAP_FLOW" | "MISSING_NEW_SECTION" | "MISSING_NEW_POLICY",\n'
            '  "ai_confidence": 0.0 to 1.0,\n'
            '  "ai_rationale": "Concise rationale covering BOTH Policy Text check and Flow SLA/Role check",\n'
            '  "proposed_redline_text": "Concrete Thai/English policy redline or procedural update (empty string if COMPLIANT)",\n'
            '  "proposed_mermaid_code": "Complete updated Mermaid flowchart TD code if gap_status is PARTIAL_GAP_FLOW, else null"\n'
            '}\n'
            "Rules:\n"
            "- If a flow step's SLA timeframe is slower than expected_sla, or actor_role / decision_condition conflicts, choose target_type='FLOW_STEP' and gap_status='PARTIAL_GAP_FLOW' and provide updated proposed_mermaid_code.\n"
            "- Never invent a clause_id or step_id that is not present in the provided candidates."
        )
        user_prompt = json.dumps(
            {
                "obligation": {
                    "obligation_id": ob_id,
                    "section_ref": section_ref,
                    "obligation_text": ob_text,
                    "requirement_level": req_level,
                    "expected_sla": expected_sla,
                    "domain_tag": domain_tag,
                },
                "active_policy_clause_candidates": clauses_context,
                "active_flow_step_candidates": flows_context,
                "top_flow_current_mermaid": top_flow_mermaid,
            },
            ensure_ascii=False,
            indent=2,
        )

        try:
            llm_output = llm_client.chat_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                required_keys=[
                    "target_type",
                    "gap_status",
                    "ai_confidence",
                    "ai_rationale",
                ],
                validator=_build_llm_validator(valid_clause_ids, valid_step_ids),
            )
            analysis_mode = "local_llm"
        except (LocalLLMConnectionError, LocalLLMJSONError, ValueError) as exc:
            warnings.append(
                f"Local LLM Dual-Check fallback triggered for {ob_id} ({exc}). "
                "Used deterministic Dual-Check heuristic."
            )

    if llm_output is not None:
        target_type = llm_output["target_type"]
        target_id = llm_output["target_id"]
        gap_status = llm_output["gap_status"]
        ai_confidence = llm_output["ai_confidence"]
        ai_rationale = llm_output["ai_rationale"]
        proposed_redline = llm_output["proposed_redline_text"]
        proposed_mermaid = llm_output["proposed_mermaid_code"]
        matched_hit = hit_by_id.get(target_id) if target_id else None
    else:
        heur = _analyze_heuristic_dual_check(obligation, clause_hits, flow_hits)
        target_type = heur["target_type"]
        target_id = heur["target_id"]
        gap_status = heur["gap_status"]
        ai_confidence = heur["ai_confidence"]
        ai_rationale = heur["ai_rationale"]
        proposed_redline = heur["proposed_redline_text"]
        proposed_mermaid = heur["proposed_mermaid_code"]
        matched_hit = heur["matched_hit"]

    target_label = (
        _format_target_label(matched_hit)
        if matched_hit is not None
        else "Unmapped (New Section/Policy Needed)"
    )
    current_ref = _format_current_reference(matched_hit)
    current_mermaid = (
        str(matched_hit.metadata.get("mermaid_code") or "")
        if matched_hit is not None and matched_hit.item_type == "FLOW_STEP"
        else None
    )

    if matched_hit is not None and matched_hit.metadata.get("owner_unit"):
        owner = str(matched_hit.metadata["owner_unit"])
    else:
        owner = _OWNER_BY_DOMAIN.get(domain_tag, "Information Security Governance (ISG)")

    return GapAnalysisResult(
        obligation_id=ob_id,
        section_ref=section_ref,
        obligation_text=ob_text,
        requirement_level=req_level,
        expected_sla=expected_sla,
        domain_tag=domain_tag,
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        gap_status=gap_status,
        ai_confidence=ai_confidence,
        ai_rationale=ai_rationale,
        proposed_redline_text=proposed_redline,
        proposed_mermaid_code=proposed_mermaid,
        current_reference_text=current_ref,
        current_mermaid_code=current_mermaid,
        remediation_owner=owner,
        target_close_date=str(deadline) if deadline else None,
        analysis_mode=analysis_mode,
        semantic_backend=sem_backend,
        retrieved_clauses=[h.to_dict() for h in clause_hits],
        retrieved_flow_steps=[h.to_dict() for h in flow_hits],
        warnings=warnings,
    )


def analyze_regulation_gaps(
    reg_source_id: str,
    db_path: Path | str = DEFAULT_DB_PATH,
    llm_client: LocalLLMClient | None = None,
    use_llm: bool = True,
    use_ollama_embeddings: bool = True,
    top_k_clauses: int = 4,
    top_k_flow_steps: int = 4,
) -> list[GapAnalysisResult]:
    """Run Dual-Check Gap Analysis across all obligations for a saved `reg_source_id`."""
    obligations = get_reg_obligations(db_path=db_path, reg_source_id=reg_source_id)
    if not obligations:
        raise ValueError(f"No obligations found for reg_source_id '{reg_source_id}'.")

    store = LocalHybridStore(db_path=db_path, llm_client=llm_client)
    store.ensure_index()

    results: list[GapAnalysisResult] = []
    for ob in obligations:
        res = analyze_obligation_dual_check(
            obligation=ob,
            hybrid_store=store,
            llm_client=llm_client,
            use_llm=use_llm,
            use_ollama_embeddings=use_ollama_embeddings,
            top_k_clauses=top_k_clauses,
            top_k_flow_steps=top_k_flow_steps,
        )
        results.append(res)

    # Rank critical gaps first (MISSING -> PARTIAL_GAP_FLOW -> PARTIAL_GAP_TEXT -> COMPLIANT)
    severity_rank = {
        "MISSING_NEW_POLICY": 0,
        "MISSING_NEW_SECTION": 1,
        "PARTIAL_GAP_FLOW": 2,
        "PARTIAL_GAP_TEXT": 3,
        "COMPLIANT": 4,
    }
    results.sort(key=lambda r: (severity_rank.get(r.gap_status, 9), r.obligation_id))
    return results


def save_gap_results(
    results: list[GapAnalysisResult | dict[str, Any]],
    actor: str = "Compliance Officer",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Save Dual-Check Gap Analysis results to `compliance_mappings` with `human_verified = 0`."""
    payloads = [
        r.to_mapping_dict() if isinstance(r, GapAnalysisResult) else dict(r)
        for r in results
    ]
    return save_compliance_mappings_batch(
        mappings=payloads,
        actor=actor,
        db_path=db_path,
    )
