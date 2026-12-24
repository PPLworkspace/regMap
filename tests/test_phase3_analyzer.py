"""Comprehensive unit tests for RegMap Phase 3.

Covers:
1. Local-Only URL Guard (allows localhost/127.0.0.1/private LAN/configured internal host; blocks cloud LLM APIs)
2. LocalLLMClient health check, strict JSON extraction, validation & retry, and local embeddings (mocking HTTP transport only)
3. LocalHybridStore (SQLite FTS5 + local Ollama embeddings + TF-IDF fallback + RRF, strictly excluding SUPERSEDED clauses/flows)
4. Regulatory Obligation Extractor (pasted Thai/EN text, .docx, .pdf, Thai sara-am normalization, mocked LLM & heuristic fallback, DB save)
5. Dual-Check Gap Engine (Policy Text vs. Flow SLA/Role gaps, Mermaid update generation, mocked LLM & offline fallback, human_verified=0)
6. Committee-Ready Redline Report Generator (.docx & .md Executive Summary, 6-column Redline Table, Flowchart Change Appendix)
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
import requests
from docx import Document

from analyzer.gap_engine import (
    analyze_obligation_dual_check,
    analyze_regulation_gaps,
    parse_sla_to_hours,
    save_gap_results,
)
from analyzer.obligation_extractor import (
    SAMPLE_REGULATORY_CIRCULAR_TEXT,
    extract_obligations,
    save_extracted_regulation,
)
from core.db import (
    get_audit_logs,
    get_compliance_mappings,
    get_connection,
    get_reg_obligations,
    save_verified_flow,
)
from core.llm_client import (
    LocalEndpointViolationError,
    LocalLLMClient,
    LocalLLMJSONError,
    validate_local_endpoint_url,
)
from core.seed_mock import seed_database
from core.vector_store import LocalHybridStore
from export.committee_report import (
    generate_committee_report_docx_bytes,
    generate_committee_report_markdown,
)


class _MockHTTPResponse:
    """Minimal HTTP response stub for mocking requests.get / requests.post transport."""

    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.ok = 200 <= status_code < 300

    def raise_for_status(self) -> None:
        if not self.ok:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture()
def seeded_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "regmap_phase3.db"
    seed_database(db_path=db_path, reset=True)
    return db_path


# ---------------------------------------------------------------------------
# 1. Local-Only URL Guard Tests
# ---------------------------------------------------------------------------


def test_local_only_url_guard_allows_local_and_blocks_public_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    # Allowed local & private endpoints
    assert validate_local_endpoint_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"
    assert validate_local_endpoint_url("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
    assert validate_local_endpoint_url("http://192.168.10.25:11434/v1") == "http://192.168.10.25:11434/v1"
    assert validate_local_endpoint_url("http://10.10.1.5:8000/v1") == "http://10.10.1.5:8000/v1"
    assert validate_local_endpoint_url("http://ollama:11434/v1") == "http://ollama:11434/v1"

    # Explicitly configured private internal host allowed via param or env var
    assert (
        validate_local_endpoint_url(
            "http://llm.internal.bank:11434/v1",
            extra_allowed_hosts=("llm.internal.bank",),
        )
        == "http://llm.internal.bank:11434/v1"
    )
    monkeypatch.setenv("REGMAP_ALLOWED_INTERNAL_HOSTS", "gpu-node.corp.local")
    assert (
        validate_local_endpoint_url("https://gpu-node.corp.local/v1")
        == "https://gpu-node.corp.local/v1"
    )

    # Blocked public cloud LLM endpoints and arbitrary external hosts
    blocked_urls = [
        "https://api.openai.com/v1",
        "https://api.anthropic.com/v1",
        "https://generativelanguage.googleapis.com/v1",
        "https://8.8.8.8/v1",
        "https://example.com/v1",
        "ftp://localhost:11434/v1",
        "",
    ]
    for bad_url in blocked_urls:
        with pytest.raises(LocalEndpointViolationError):
            validate_local_endpoint_url(bad_url)

    # Even if mistakenly listed in extra_allowed_hosts, known public cloud APIs stay blocked
    with pytest.raises(LocalEndpointViolationError):
        validate_local_endpoint_url(
            "https://api.openai.com/v1",
            extra_allowed_hosts=("api.openai.com",),
        )

    # Client constructor enforces URL guard immediately
    with pytest.raises(LocalEndpointViolationError):
        LocalLLMClient(base_url="https://api.openai.com/v1")


# ---------------------------------------------------------------------------
# 2. LocalLLMClient Health Check, Strict JSON Retry & Embeddings Tests
# ---------------------------------------------------------------------------


def test_local_llm_client_health_check_json_retry_and_embeddings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = LocalLLMClient(
        base_url="http://localhost:11434/v1",
        chat_model="qwen2.5:7b",
        embedding_model="bge-m3",
        temperature=0.1,
        max_retries=2,
    )

    # Mock /api/tags health check
    def mock_get(url: str, **kwargs: Any) -> _MockHTTPResponse:
        assert url == "http://localhost:11434/api/tags"
        return _MockHTTPResponse(
            200,
            {
                "models": [
                    {"name": "qwen2.5:7b"},
                    {"name": "bge-m3:latest"},
                ]
            },
        )

    monkeypatch.setattr(requests, "get", mock_get)
    health = client.check_health()
    assert health.reachable is True
    assert health.chat_model_available is True
    assert health.embedding_model_available is True
    assert "qwen2.5:7b" in health.available_models

    # Mock /v1/chat/completions: first response malformed, second response valid fenced JSON
    call_log: list[dict[str, Any]] = []

    def mock_post(url: str, **kwargs: Any) -> _MockHTTPResponse:
        payload = kwargs.get("json", {})
        call_log.append({"url": url, "payload": payload})
        if url.endswith("/api/embeddings"):
            prompt = payload["prompt"]
            # Deterministic simple 3D embedding
            vec = [1.0, 0.2, 0.0] if "CII" in prompt else [0.1, 0.9, 0.2]
            return _MockHTTPResponse(200, {"embedding": vec})

        assert url == "http://localhost:11434/v1/chat/completions"
        assert payload["temperature"] == 0.1
        if len(call_log) == 1:
            return _MockHTTPResponse(
                200,
                {"choices": [{"message": {"content": "NOT VALID JSON AT ALL"}}]},
            )
        return _MockHTTPResponse(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": '```json\n{"status": "OK", "score": 0.92}\n```'
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(requests, "post", mock_post)
    result = client.chat_json(
        system_prompt="Return JSON.",
        user_prompt="Check compliance.",
        required_keys=["status", "score"],
    )
    assert result == {"status": "OK", "score": 0.92}
    assert len(call_log) == 2  # Retried once after malformed response

    # Test local embeddings
    vecs = client.embed_texts(["ระบบ CII แจ้งเหตุ", "Cloud BYOK"])
    assert len(vecs) == 2
    assert vecs[0] == [1.0, 0.2, 0.0]
    assert vecs[1] == [0.1, 0.9, 0.2]

    # Test unreachable health check
    def mock_get_fail(url: str, **kwargs: Any) -> _MockHTTPResponse:
        raise requests.ConnectionError("Connection refused")

    monkeypatch.setattr(requests, "get", mock_get_fail)
    offline_health = client.check_health()
    assert offline_health.reachable is False
    assert offline_health.chat_model_available is False


# ---------------------------------------------------------------------------
# 3. Hybrid Retrieval (FTS5 + Semantic + RRF) & Strict SUPERSEDED Exclusion
# ---------------------------------------------------------------------------


def test_hybrid_search_fts5_rrf_and_excludes_superseded(
    seeded_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seeded DB already has POL-SEC-01-v1.0 (SUPERSEDED) containing 'Legacy password-only control'
    # Add a new flow version so FLW-IR-01-v1.0 becomes SUPERSEDED and v2.0 becomes ACTIVE
    save_verified_flow(
        flow_code="FLW-IR-01",
        doc_id="POL-SEC-01-v2.0",
        flow_name="ขั้นตอนการแจ้งเหตุภัยคุกคามไซเบอร์ (Incident Escalation & Regulatory Reporting)",
        version="2.0",
        mermaid_code=(
            "flowchart TD\n"
            '    S1["Step 1: SOC Analyst<br>ตรวจจับเหตุ SIEM<br>SLA: ภายใน 15 นาที"] --> '
            'S2["Step 2: CISO<br>แจ้งเหตุเบื้องต้น สกมช. และ ธปท. สำหรับระบบ CII<br>SLA: ภายใน 2 ชั่วโมง"]\n'
        ),
        steps=[
            {
                "step_order": 1,
                "actor_role": "SOC Analyst",
                "action_desc": "ตรวจจับเหตุการณ์ SIEM/EDR",
                "sla_timeframe": "ภายใน 15 นาที",
                "decision_condition": "",
            },
            {
                "step_order": 2,
                "actor_role": "CISO",
                "action_desc": "อนุมัติและแจ้งเหตุเบื้องต้นต่อ สกมช. (NCSA) และ ธปท. (BoT) สำหรับระบบ CII",
                "sla_timeframe": "ภายใน 2 ชั่วโมง",
                "decision_condition": "หากกระทบระบบ CII -> แจ้ง สกมช. และ ธปท.",
            },
        ],
        actor="Test Admin",
        db_path=seeded_db,
    )

    store = LocalHybridStore(db_path=seeded_db, llm_client=None)
    stats = store.rebuild_index()
    assert stats["active_clauses_indexed"] > 0
    assert stats["active_flow_steps_indexed"] == 2

    # Verify SUPERSEDED policy clause ('POL-SEC-01-v1.0-C04.01') is NEVER returned
    legacy_hits = store.search(
        "Legacy password-only control prior to Phishing-Resistant MFA",
        top_k=10,
        item_type="CLAUSE",
        use_ollama_embeddings=False,
    )
    assert all(h.item_id != "POL-SEC-01-v1.0-C04.01" for h in legacy_hits)
    assert all("v1.0" not in h.item_id for h in legacy_hits if h.item_id.startswith("POL-SEC-01"))

    # Verify SUPERSEDED flow steps ('FLW-IR-01-v1.0-*') are NEVER returned
    flow_hits = store.search(
        "แจ้งเหตุเบื้องต้น สกมช. และ ธปท. CII 4 ชั่วโมง 72 ชั่วโมง",
        top_k=10,
        item_type="FLOW_STEP",
        use_ollama_embeddings=False,
    )
    assert len(flow_hits) > 0
    assert all(h.metadata["flow_id"] == "FLW-IR-01-v2.0" for h in flow_hits)
    assert all("v1.0" not in h.item_id for h in flow_hits)
    assert flow_hits[0].semantic_backend == "tfidf_fallback"
    assert flow_hits[0].rrf_score > 0

    # Verify bilingual Thai/English search matches Third-Party & Cloud clauses accurately
    tp_hits = store.search(
        "Third-Party Vendor ผู้ให้บริการภายนอก สัญญา Right to Audit",
        top_k=4,
        item_type="CLAUSE",
        use_ollama_embeddings=False,
    )
    assert len(tp_hits) > 0
    assert any(h.metadata["doc_code"] == "POL-TPR-01" for h in tp_hits[:2])

    # Verify Ollama embeddings path with mocked HTTP transport + SQLite caching
    def mock_embed_post(url: str, **kwargs: Any) -> _MockHTTPResponse:
        assert url.endswith("/api/embeddings")
        prompt = kwargs["json"]["prompt"].lower()
        vec = [
            1.0 if ("cloud" in prompt or "คลาวด์" in prompt or "byok" in prompt) else 0.1,
            1.0 if ("third" in prompt or "vendor" in prompt or "ผู้ให้บริการ" in prompt) else 0.1,
            1.0 if ("cii" in prompt or "ncsa" in prompt or "แจ้งเหตุ" in prompt) else 0.1,
        ]
        return _MockHTTPResponse(200, {"embedding": vec})

    monkeypatch.setattr(requests, "post", mock_embed_post)
    emb_client = LocalLLMClient(base_url="http://localhost:11434/v1", embedding_model="bge-m3")
    emb_store = LocalHybridStore(db_path=seeded_db, llm_client=emb_client)
    cloud_hits = emb_store.search(
        "Cloud BYOK encryption คลาวด์ Data Residency",
        top_k=3,
        item_type="CLAUSE",
        use_ollama_embeddings=True,
    )
    assert len(cloud_hits) > 0
    assert cloud_hits[0].semantic_backend == "ollama_embeddings"
    assert cloud_hits[0].metadata["doc_code"] == "POL-CLD-01"

    # Confirm embeddings were cached locally in data/regmap.db
    with get_connection(seeded_db) as conn:
        cached_cnt = conn.execute("SELECT COUNT(*) FROM regmap_vector_cache").fetchone()[0]
    assert cached_cnt >= stats["active_clauses_indexed"]


# ---------------------------------------------------------------------------
# 4. Regulatory Obligation Extractor Tests
# ---------------------------------------------------------------------------


def test_obligation_extractor_text_docx_pdf_and_mocked_llm(
    seeded_db: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 4a. Pasted Thai/English text with broken sara-am (\u0e4d + า)
    broken_sara_am_text = (
        SAMPLE_REGULATORY_CIRCULAR_TEXT.replace("กำหนด", "ก\u0e4dาหนด")
        + "\nข้อ 5.1 แนวทางแนะนำเพิ่มเติม: สถาบันการเงินควรจัดให้มีการซ้อมรับมือภัยคุกคามไซเบอร์ร่วมกับหน่วยงานภายนอกอย่างน้อยปีละ 1 ครั้ง\n"
    )
    res_heur = extract_obligations(raw_text=broken_sara_am_text, use_llm=False)
    assert res_heur.extraction_mode == "heuristic_fallback"
    assert res_heur.inferred_metadata["authority"] == "BoT"
    assert len(res_heur.obligations) >= 7
    assert "\u0e4d" not in res_heur.cleaned_text

    ob_11 = next(o for o in res_heur.obligations if "1.1" in o.section_ref)
    assert ob_11.requirement_level == "MANDATORY"
    assert "2 ชั่วโมง" in ob_11.expected_sla
    assert ob_11.domain_tag == "Incident Response"

    ob_51 = next(o for o in res_heur.obligations if "5.1" in o.section_ref)
    assert ob_51.requirement_level == "RECOMMENDED"

    # 4b. Uploaded .docx circular
    docx_doc = Document()
    docx_doc.add_heading("ประกาศ สกมช. เรื่อง มาตรฐานการแจ้งเหตุ CII", level=1)
    docx_doc.add_paragraph(
        "ข้อ 1.1 หน่วยงาน CII ต้องแจ้งเหตุภัยคุกคามไซเบอร์ร้ายแรงต่อ สกมช. ภายใน 2 ชั่วโมง"
    )
    docx_doc.add_paragraph(
        "ข้อ 1.2 หน่วยงานควรทบทวนแผนตอบสนองเหตุการณ์อย่างน้อยปีละ 1 ครั้ง"
    )
    docx_buf = io.BytesIO()
    docx_doc.save(docx_buf)
    res_docx = extract_obligations(
        file_bytes=docx_buf.getvalue(),
        filename="ncsa_cii_circular.docx",
        use_llm=False,
    )
    assert res_docx.inferred_metadata["authority"] == "NCSA"
    assert len(res_docx.obligations) == 2

    # 4c. Uploaded .pdf circular
    import pymupdf as fitz

    pdf_doc = fitz.open()
    page = pdf_doc.new_page()
    page.insert_text(
        (72, 72),
        "BoT Circular Ref. BOT-2026-99\n"
        "Section 1.1 Institutions shall enforce Phishing-Resistant MFA for privileged cloud access.\n"
        "Section 1.2 Institutions must report critical CII incidents within 2 hours.\n",
    )
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    res_pdf = extract_obligations(
        file_bytes=pdf_bytes,
        filename="bot_circular_2026.pdf",
        use_llm=False,
    )
    assert len(res_pdf.obligations) == 2
    assert any("within 2 hours" in o.expected_sla.lower() for o in res_pdf.obligations)

    # 4d. Mocked Local LLM extraction
    def mock_llm_post(url: str, **kwargs: Any) -> _MockHTTPResponse:
        return _MockHTTPResponse(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "obligations": [
                                        {
                                            "section_ref": "ข้อ 1.1",
                                            "obligation_text": "ต้องแจ้งเหตุ CII ต่อ ธปท. และ สกมช. ภายใน 2 ชั่วโมง",
                                            "requirement_level": "MANDATORY",
                                            "expected_sla": "ภายใน 2 ชั่วโมง",
                                            "domain_tag": "Incident Response",
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(requests, "post", mock_llm_post)
    llm_client = LocalLLMClient(base_url="http://localhost:11434/v1")
    res_llm = extract_obligations(
        raw_text=SAMPLE_REGULATORY_CIRCULAR_TEXT,
        llm_client=llm_client,
        use_llm=True,
    )
    assert res_llm.extraction_mode == "local_llm"
    assert len(res_llm.obligations) == 1
    assert res_llm.obligations[0].expected_sla == "ภายใน 2 ชั่วโมง"

    # 4e. Persist verified regulatory source + obligations to SQLite
    saved = save_extracted_regulation(
        metadata=res_heur.inferred_metadata,
        obligations=[o.to_dict() for o in res_heur.obligations],
        actor="Compliance Officer",
        db_path=seeded_db,
    )
    assert saved["obligation_count"] == len(res_heur.obligations)
    db_obs = get_reg_obligations(db_path=seeded_db, reg_source_id=saved["reg_source_id"])
    assert len(db_obs) == len(res_heur.obligations)


# ---------------------------------------------------------------------------
# 5. Dual-Check Gap Engine Tests (Offline Heuristic + Mocked LLM + human_verified=0)
# ---------------------------------------------------------------------------


def test_dual_check_gap_engine_and_human_verified_zero(
    seeded_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert parse_sla_to_hours("ภายใน 30 นาที") == pytest.approx(0.5)
    assert parse_sla_to_hours("ภายใน 2 ชั่วโมง") == pytest.approx(2.0)
    assert parse_sla_to_hours("within 3 business days") == pytest.approx(72.0)

    # Extract & save sample circular into seeded DB
    ext = extract_obligations(raw_text=SAMPLE_REGULATORY_CIRCULAR_TEXT, use_llm=False)
    saved_reg = save_extracted_regulation(
        metadata=ext.inferred_metadata,
        obligations=[o.to_dict() for o in ext.obligations],
        actor="Compliance Officer",
        db_path=seeded_db,
    )
    reg_source_id = saved_reg["reg_source_id"]

    # Run Dual-Check Gap Engine (offline heuristic fallback)
    results = analyze_regulation_gaps(
        reg_source_id=reg_source_id,
        db_path=seeded_db,
        llm_client=None,
        use_llm=False,
        use_ollama_embeddings=False,
    )
    assert len(results) == len(ext.obligations)

    # Obligation 1.1 (2-hour CII notification vs seeded 4-hour flow step FLW-IR-01-S03) -> PARTIAL_GAP_FLOW
    res_11 = next(r for r in results if "1.1" in r.section_ref)
    assert res_11.gap_status == "PARTIAL_GAP_FLOW"
    assert res_11.target_type == "FLOW_STEP"
    assert res_11.target_id == "FLW-IR-01-S03"
    assert res_11.proposed_mermaid_code is not None
    assert "flowchart TD" in res_11.proposed_mermaid_code
    assert "2 ชั่วโมง" in res_11.proposed_mermaid_code

    # Obligation 4.1 (SBOM & AI Security Governance Policy) -> MISSING_NEW_POLICY
    res_41 = next(r for r in results if "4.1" in r.section_ref)
    assert res_41.gap_status == "MISSING_NEW_POLICY"
    assert res_41.target_type == "NONE"
    assert res_41.target_id is None

    # Save batch and verify human_verified = 0 strictly enforced in SQLite
    batch_res = save_gap_results(results=results, actor="AI Reviewer", db_path=seeded_db)
    assert batch_res["saved_count"] == len(results)

    db_mappings = get_compliance_mappings(db_path=seeded_db, reg_source_id=reg_source_id)
    assert len(db_mappings) == len(results)
    assert all(int(m["human_verified"]) == 0 for m in db_mappings)

    logs = get_audit_logs(db_path=seeded_db, limit=20)
    assert any(lg["action"] == "AI_GAP_ANALYSIS" for lg in logs)

    # Test mocked Local LLM Dual-Check mode with FK validation retry (hallucinated ID -> valid ID)
    store = LocalHybridStore(db_path=seeded_db)
    ob_sample = get_reg_obligations(db_path=seeded_db, reg_source_id=reg_source_id)[0]
    dual_preview = store.search_dual(ob_sample["obligation_text"], use_ollama_embeddings=False)
    valid_step_id = dual_preview["flow_steps"][0].item_id

    attempts = {"n": 0}

    def mock_dual_llm_post(url: str, **kwargs: Any) -> _MockHTTPResponse:
        attempts["n"] += 1
        if attempts["n"] == 1:
            # First attempt hallucinates a non-existent step_id -> validator must reject and retry
            bad = {
                "target_type": "FLOW_STEP",
                "target_id": "FLW-HALLUCINATED-S99",
                "gap_status": "PARTIAL_GAP_FLOW",
                "ai_confidence": 0.9,
                "ai_rationale": "Bad ID test",
                "proposed_redline_text": "Update SLA",
                "proposed_mermaid_code": "flowchart TD\n    S1[\"Updated\"]",
            }
            return _MockHTTPResponse(200, {"choices": [{"message": {"content": json.dumps(bad)}}]})

        good = {
            "target_type": "FLOW_STEP",
            "target_id": valid_step_id,
            "gap_status": "PARTIAL_GAP_FLOW",
            "ai_confidence": 0.94,
            "ai_rationale": "Policy text mentions incident reporting, but flow step SLA is 4 hours instead of 2 hours.",
            "proposed_redline_text": "Update CISO notification SLA to 2 hours.",
            "proposed_mermaid_code": "flowchart TD\n    S3[\"Step 3: CISO<br>SLA: ภายใน 2 ชั่วโมง\"]\n",
        }
        return _MockHTTPResponse(200, {"choices": [{"message": {"content": json.dumps(good)}}]})

    monkeypatch.setattr(requests, "post", mock_dual_llm_post)
    llm_client = LocalLLMClient(base_url="http://localhost:11434/v1", max_retries=2)
    llm_res = analyze_obligation_dual_check(
        obligation=ob_sample,
        hybrid_store=store,
        llm_client=llm_client,
        use_llm=True,
        use_ollama_embeddings=False,
    )
    assert attempts["n"] == 2
    assert llm_res.analysis_mode == "local_llm"
    assert llm_res.target_type == "FLOW_STEP"
    assert llm_res.target_id == valid_step_id
    assert llm_res.gap_status == "PARTIAL_GAP_FLOW"
    assert llm_res.ai_confidence == pytest.approx(0.94)


# ---------------------------------------------------------------------------
# 6. Committee-Ready Redline Report (.docx & .md) Generator Tests
# ---------------------------------------------------------------------------


def test_committee_redline_report_docx_and_markdown(seeded_db: Path) -> None:
    ext = extract_obligations(raw_text=SAMPLE_REGULATORY_CIRCULAR_TEXT, use_llm=False)
    saved_reg = save_extracted_regulation(
        metadata=ext.inferred_metadata,
        obligations=[o.to_dict() for o in ext.obligations],
        actor="Compliance Officer",
        db_path=seeded_db,
    )
    results = analyze_regulation_gaps(
        reg_source_id=saved_reg["reg_source_id"],
        db_path=seeded_db,
        use_llm=False,
        use_ollama_embeddings=False,
    )
    save_gap_results(results=results, actor="Compliance Officer", db_path=seeded_db)

    # 6a. Markdown Report verification
    md_text = generate_committee_report_markdown(
        reg_source_id=saved_reg["reg_source_id"],
        db_path=seeded_db,
    )
    assert "1. Executive Summary" in md_text
    assert "Regulatory Authority" in md_text
    assert "BoT" in md_text
    assert "Compliance Deadline" in md_text
    assert "Reg Ref & Obligation | Impacted Policy/Flow | Current Text / Current SLA & Role | Proposed Redline / Flow Update | Gap Status | Owner & Target Date" in md_text
    assert "3. Flowchart Change Appendix" in md_text
    assert "```mermaid" in md_text
    assert "```diff" in md_text

    # 6b. DOCX Report verification (round-trip parse via python-docx)
    docx_bytes = generate_committee_report_docx_bytes(
        reg_source_id=saved_reg["reg_source_id"],
        db_path=seeded_db,
    )
    assert docx_bytes.startswith(b"PK\x03\x04")  # Valid OOXML zip archive

    parsed_doc = Document(io.BytesIO(docx_bytes))
    full_para_text = "\n".join(p.text for p in parsed_doc.paragraphs)
    assert "1. Executive Summary" in full_para_text
    assert "2. Side-by-Side Redline Comparison Table" in full_para_text
    assert "3. Flowchart Change Appendix" in full_para_text

    # Verify Executive Summary table, Gap Breakdown table, 6-col Redline Table, and Mermaid Appendix table
    assert len(parsed_doc.tables) >= 4
    redline_table = parsed_doc.tables[2]
    header_cells = [c.text.strip() for c in redline_table.rows[0].cells]
    assert header_cells == [
        "Reg Ref & Obligation",
        "Impacted Policy/Flow",
        "Current Text / Current SLA & Role",
        "Proposed Redline / Flow Update",
        "Gap Status",
        "Owner & Target Date",
    ]
    assert len(redline_table.rows) == 1 + len(results)

    # Verify Flowchart Appendix Mermaid table exists and includes Thai text & updated SLA
    appendix_table = parsed_doc.tables[3]
    appendix_text = "\n".join(
        cell.text for row in appendix_table.rows for cell in row.cells
    )
    assert "Current Flowchart" in appendix_text
    assert "Proposed Flowchart Update" in appendix_text
    assert "2 ชั่วโมง" in appendix_text
