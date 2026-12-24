# RegMap Project Rules (Strictly Enforced)

## Core Architecture
- Tech Stack: Python + Streamlit + SQLite (local-first).
- Storage: All data must be stored locally in `data/regmap.db`. Never integrate external cloud databases or send user documents to external APIs.
- Versioning: NEVER overwrite existing Active policies or flows. Always set the old version status to `SUPERSEDED` and insert a new `ACTIVE` record (Immutable Versioning).
- Schema Source of Truth: Strictly follow `@schema.sql`.

## Language & Domain
- UI & Mock Data: Support Thai and English seamlessly (e.g., BoT, NCSA, CII, ISO/IEC 27001).
- Thai Text Handling: Normalize Thai vowels/sara-am when parsing documents.

## Coding & Verification Standards
- Build incrementally by phase. Do not implement future phases unless requested.
- Populate realistic MOCK banking cybersecurity data (Thai + English) for testing. Never ask for real confidential bank documents.
- Write clean, modular Python code organized under `core/`, `ingest/`, `analyzer/`, and `export/`.
