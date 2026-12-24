# RegMap — Local-First Regulatory-to-Policy Mapping & Impact Analyzer

**RegMap** is a local-first Mini-GRC application designed to help Cybersecurity Governance & Compliance teams track internal policies and procedures at a **granular level**—mapping regulatory obligations (e.g., BoT, NCSA, CII, PDPA, ISO/IEC 27001) directly to individual **Policy Clauses** and **Process Flowchart Steps**.

Instead of tracking policies as static PDF files, RegMap breaks them down into searchable, version-controlled clauses and structured workflows (Mermaid.js + JSON steps) so compliance officers can quickly identify what needs to be updated whenever new regulations are released.

![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B.svg)
![SQLite](https://img.shields.io/badge/Database-SQLite-003B57.svg)
![Privacy](https://img.shields.io/badge/Privacy-Local--First-brightgreen.svg)

---

## Key Capabilities & Roadmap

### Phase 1: Policy, Flow & Mapping Core (MVP)
- [x] **Local-First SQLite Storage:** Structured 8-table schema with **Immutable Versioning** (`DRAFT` / `ACTIVE` / `SUPERSEDED`) for full auditability.
- [x] **Policy Clause Inventory:** Manage internal policies broken down into clause-level records with parent section hierarchy and annual review tracking.
- [x] **Flow-as-Code Explorer:** Render internal procedure flowcharts via `Mermaid.js` alongside structured step tables (`actor_role`, `sla_timeframe`, `decision_condition`).
- [x] **Traceability Matrix & Executive Dashboard:** Track compliance rate, open gaps (`Compliant`, `Partial Gap: Text`, `Partial Gap: Flow`, `Missing`), human verification status, and export clean CSV datasets for Power BI.

### Phase 2: Local Document & Flowchart Ingestion
- [x] **PolicyIngest (`.docx` / `.pdf`):** Header/footer cropping, Thai vowel/sara-am normalization, hierarchy-aware clause splitting, and side-by-side human verification UI.
- [x] **FlowIngest (`.vsdx` / `.drawio` / PDF):** Direct XML parsing for Visio/Draw.io diagrams and local Vision-Language Model (VLM) extraction with a 3-pane verification interface (Original Image / Mermaid Code / Live Preview).

### Phase 3: AI-Assisted Impact Analysis & Redline Export
- [x] **Hybrid Retrieval (FTS5 + Local Embeddings):** Match new regulatory obligations against both ACTIVE Policy Clauses and Flow Steps using SQLite FTS5 + local Ollama embeddings (with offline TF-IDF fallback) combined via Reciprocal Rank Fusion (RRF).
- [x] **Dual-Check Gap Engine:** Detect both textual policy gaps and procedural SLA/role mismatches using local-only OpenAI-compatible LLMs (Ollama) with deterministic offline fallback and `human_verified = 0` enforcement.
- [x] **Committee-Ready Redline Export:** Generate side-by-side *Current vs. Proposed* comparison tables (`.docx` / `.md`) with regulatory references and Flowchart Change Appendix (Mermaid diff).

---

## System Workflow

```mermaid
flowchart LR
    A["Internal Policies & Flows<br/>(.docx, .pdf, .vsdx, .drawio)"] --> B["Local Ingestion &<br/>Human Verification"]
    C["New Regulatory Updates<br/>(BoT, NCSA, CII, ISO)"] --> D["Obligation Extractor"]
    B --> E[("Local SQLite +<br/>Vector Store")]
    D --> E
    E --> F["Dual-Check Impact Analyzer<br/>(Clause Text + Flow SLA/Role)"]
    F --> G["Officer Review &<br/>Redline Editor"]
    G --> H["Committee Redline Docs &<br/>Power BI Export"]
```

---

## Project Structure

```text
regmap/
├── GEMINI.md                   # Agentic coding rules & local-first guardrails
├── schema.sql                  # SQLite database schema (8 tables)
├── app.py                      # Streamlit main application (6 tabs)
├── core/
│   ├── db.py                   # Database connection, immutable versioning & CRUD
│   ├── llm_client.py           # Local-only OpenAI/Ollama client & URL guard (Phase 3)
│   ├── seed_mock.py            # Realistic Thai/English mock data generator
│   └── vector_store.py         # Local hybrid search: FTS5 + Embeddings + RRF (Phase 3)
├── ingest/
│   ├── policy_parser.py        # Policy .docx/.pdf clause parser (Phase 2)
│   └── flow_parser.py          # Flowchart XML/VLM to Mermaid parser (Phase 2)
├── analyzer/
│   ├── obligation_extractor.py # Regulatory breakdown engine (Phase 3)
│   └── gap_engine.py           # Dual-Check Clause & Flow gap analyzer (Phase 3)
├── export/
│   ├── committee_report.py     # Committee Redline report generator (.docx / .md)
│   └── powerbi_export.py       # Flat CSV/Excel exporter
└── data/                       # Local-only database & raw assets (gitignored)
```

---

## Quick Start (Local Development)

1. **Clone the repository**
   ```bash
   git clone [https://github.com/](https://github.com/)<your-username>/<your-repo-name>.git
   cd <your-repo-name>
   ```

2. **Create a virtual environment & install dependencies**
   ```bash
   python -m venv .venv
   # Windows
   .venv\Scripts\activate
   # macOS / Linux
   source .venv/bin/activate

   pip install -r requirements.txt
   ```

3. **Initialize the database with mock data**
   ```bash
   python core/seed_mock.py
   ```

4. **Run the Streamlit app**
   ```bash
   streamlit run app.py
   ```

---

## Security & Privacy Notice

- **Local-First by Design:** RegMap is architected to store and process compliance data locally without sending confidential internal documents to external cloud services.
- **Mock Data Only:** This repository contains **synthetic mock data only** for demonstration and testing purposes. No real institutional policies, proprietary procedures, or confidential regulatory correspondence are included.

---

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
