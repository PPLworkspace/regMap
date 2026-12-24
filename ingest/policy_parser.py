"""PolicyIngest Backend — Local .docx and .pdf Policy Parser for RegMap (Phase 2).

Supports:
- .docx parsing via python-docx (headings, paragraphs, tables, page break tracking)
- Text-based .pdf parsing via PyMuPDF (fitz) with top/bottom margin crop sliders (%)
- Scanned PDF detection ("Scanned PDF - OCR Needed")
- Thai text normalization (decomposed sara-am, broken combining marks, whitespace)
- Hierarchy-aware Thai/English regex clause splitting preserving parent_section and page_number
- Live PDF page preview rendering with visual crop-margin overlays
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# Thai Unicode character classes
_THAI_CONSONANTS = "\u0e01-\u0e2e"
_THAI_UPPER_LOWER_VOWELS = "\u0e31\u0e34-\u0e3a\u0e47"
_THAI_TONE_MARKS = "\u0e48\u0e49\u0e4a\u0e4b"
_THAI_COMBINING = "\u0e31\u0e34-\u0e3a\u0e47-\u0e4e"

# Patterns for Thai normalization
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
_TONE_BEFORE_NIKHAHIT_RE = re.compile(f"([{_THAI_TONE_MARKS}])\\s*\u0e4d\\s*\u0e32")
_DECOMPOSED_SARA_AM_RE = re.compile(f"\u0e4d\\s*([{_THAI_TONE_MARKS}]?)\\s*\u0e32")
_SWAPPED_TONE_VOWEL_RE = re.compile(
    f"([{_THAI_TONE_MARKS}])([{_THAI_UPPER_LOWER_VOWELS}])"
)
_SPACE_BEFORE_COMBINING_RE = re.compile(
    f"([{_THAI_CONSONANTS}])[ \t]+([{_THAI_COMBINING}\u0e33])"
)
_DUPLICATE_COMBINING_RE = re.compile(f"([{_THAI_COMBINING}])\\1+")

# Hierarchy-aware Thai / English heading & clause regexes
_SECTION_HEADING_RE = re.compile(
    r"^(?:"
    r"หมวด(?:\s*ที่)?\s*\d+(?:\.\d+)?(?:\s*[:.\-–—]?\s*.*)"
    r"|ส่วนที่\s*\d+(?:\.\d+)?(?:\s*[:.\-–—]?\s*.*)"
    r"|ภาคผนวก(?:\s*[ก-ฮA-Z0-9]+)?(?:\s*[:.\-–—]?\s*.*)"
    r"|(?:Section|Chapter|Part|Article)\s+\d+(?:\.\d+)?(?:\s*[:.\-–—]?\s*.*)"
    r")$",
    re.IGNORECASE,
)

# Clause patterns (checked in priority order)
_THAI_KHO_RE = re.compile(r"^ข้อ\s*(\d+(?:\.\d+)*)\s*[.)\-–—:]?\s*(.*)$")
_DOTTED_CLAUSE_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)*)\.?\s+(.*)$")
_TOP_NUM_CLAUSE_RE = re.compile(r"^(\d+)\.\s+(.*)$")
_PAREN_SUBCLAUSE_RE = re.compile(r"^\((\d+)\)\s+(.*)$")

# Domain keyword catalog (Thai + English banking cybersecurity)
_KEYWORD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("MFA", re.compile(r"\b(?:mfa|multi[- ]?factor|phishing[- ]?resistant|fido2)\b", re.I)),
    ("Cloud Security", re.compile(r"(?:\bcloud\b|คลาวด์|csp\b|shared responsibility)", re.I)),
    ("Encryption", re.compile(r"(?:\bencrypt(?:ion|ed)?\b|\bkms\b|\bbyok\b|\bhsm\b|เข้ารหัส|กุญแจเข้ารหัส)", re.I)),
    ("Access Control", re.compile(r"(?:\biam\b|\brbac\b|least privilege|privileged access|ควบคุมการเข้าถึง|สิทธิพิเศษ)", re.I)),
    ("Incident Response", re.compile(r"(?:\bcsirt\b|\bsoc\b|incident|ภัยคุกคามไซเบอร์|แจ้งเหตุ)", re.I)),
    ("CII", re.compile(r"(?:\bcii\b|โครงสร้างพื้นฐานสำคัญทางสารสนเทศ)", re.I)),
    ("BoT", re.compile(r"(?:\bbot\b|ธปท\.|ธนาคารแห่งประเทศไทย)", re.I)),
    ("NCSA", re.compile(r"(?:\bncsa\b|สกมช\.|พ\.ร\.บ\.\s*ไซเบอร์)", re.I)),
    ("ISO/IEC 27001", re.compile(r"iso(?:/iec)?\s*27001", re.I)),
    ("PDPA", re.compile(r"(?:\bpdpa\b|ข้อมูลส่วนบุคคล|คุ้มครองข้อมูล)", re.I)),
    ("Third-Party/Vendor", re.compile(r"(?:third[- ]?party|\bvendor\b|\boutsource|ผู้ให้บริการภายนอก)", re.I)),
    ("Logging/SIEM", re.compile(r"(?:\bsiem\b|\bedr\b|\blog(?:ging|s)?\b|บันทึกจราจร|เฝ้าระวัง)", re.I)),
    ("Data Residency", re.compile(r"(?:data residency|ถิ่นที่อยู่ข้อมูล|ในประเทศไทย)", re.I)),
    ("SLA", re.compile(r"(?:\bsla\b|ภายใน\s*\d+\s*(?:นาที|ชั่วโมง|วัน)|within\s+\d+\s*(?:min|hour|day))", re.I)),
    ("BCP/DRP", re.compile(r"(?:\bbcp\b|\bdrp\b|\brto\b|\brpo\b|แผนฉุกเฉิน|สำรองข้อมูล)", re.I)),
    ("Vulnerability/Patch", re.compile(r"(?:vulnerab|patch|pentest|ช่องโหว่|ทดสอบเจาะระบบ)", re.I)),
    ("Zero Trust", re.compile(r"(?:zero trust|micro[- ]?segmentation)", re.I)),
]


@dataclass
class ParsedPage:
    """Extracted page metadata and text diagnostics."""

    page_number: int
    text: str
    raw_char_count: int
    cropped_char_count: int
    image_count: int = 0
    is_scanned: bool = False
    status_note: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedClause:
    """Structured clause extracted from a policy document."""

    parent_section: str
    clause_number: str
    clause_text: str
    page_number: int
    keywords: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PolicyParseResult:
    """Complete result from PolicyIngest backend parsing."""

    source_filename: str
    file_type: str
    total_pages: int
    pages: list[ParsedPage] = field(default_factory=list)
    clauses: list[ParsedClause] = field(default_factory=list)
    scanned_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    preview_markdown: str = ""
    inferred_metadata: dict[str, str] = field(default_factory=dict)

    @property
    def has_scanned_pages(self) -> bool:
        return len(self.scanned_pages) > 0


def normalize_thai_policy_text(
    text: str | None,
    preserve_newlines: bool = True,
) -> str:
    """Normalize Thai & English policy text extracted from PDF/DOCX documents.

    Fixes:
    - Separated sara-am (nikhahit `ํ` + optional tone mark + sara-aa `า` -> `ำ`)
    - Tone mark + nikhahit + sara-aa -> tone mark + sara-am
    - Swapped combining order (tone mark before upper/lower vowel)
    - Stray spaces before Thai combining marks & duplicate combining marks
    - Zero-width invisible characters and redundant whitespace
    """
    if not text:
        return ""

    normalized = unicodedata.normalize("NFC", text)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.replace("\u00a0", " ")
    normalized = _ZERO_WIDTH_RE.sub("", normalized)

    # Fix broken sara-am sequences (both tone-before-nikhahit and nikhahit-before-tone)
    normalized = _TONE_BEFORE_NIKHAHIT_RE.sub("\\1\u0e33", normalized)
    normalized = _DECOMPOSED_SARA_AM_RE.sub("\\1\u0e33", normalized)

    # Fix tone marks placed before upper/lower Thai vowels
    normalized = _SWAPPED_TONE_VOWEL_RE.sub("\\2\\1", normalized)

    # Remove accidental spaces inserted between Thai consonants and combining marks
    normalized = _SPACE_BEFORE_COMBINING_RE.sub("\\1\\2", normalized)

    # Collapse duplicated consecutive combining marks
    normalized = _DUPLICATE_COMBINING_RE.sub("\\1", normalized)

    if preserve_newlines:
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in normalized.split("\n")]
        cleaned = "\n".join(lines)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned

    return re.sub(r"\s+", " ", normalized).strip()


def extract_keywords(text: str) -> str:
    """Extract comma-separated banking cybersecurity keywords from clause text."""
    found: list[str] = []
    for label, pattern in _KEYWORD_PATTERNS:
        if pattern.search(text):
            found.append(label)
    return ", ".join(found[:6])


def infer_document_metadata(
    filename: str,
    full_text: str,
) -> dict[str, str]:
    """Infer reasonable default policy metadata (doc_code, version, title, domain, doc_type)."""
    stem = Path(filename).stem
    combined = f"{filename}\n{full_text[:1500]}"

    # Doc code e.g. POL-CLD-01, STD-SEC-02, PRC-IR-01 (handles underscored filenames)
    code_match = re.search(
        r"(?<![A-Za-z0-9])((?:POL|STD|PRC|GDL|DOC)-[A-Z]{2,6}-\d{2,3})(?![A-Za-z0-9])",
        combined,
        re.I,
    )
    doc_code = (
        code_match.group(1).upper()
        if code_match
        else re.sub(r"[^A-Z0-9-]", "-", stem.upper())[:18].strip("-") or "POL-NEW-01"
    )

    # Version e.g. v2.0, Version 2.1, เวอร์ชัน 1.3
    ver_match = re.search(
        r"(?<![A-Za-z0-9])(?:v(?:ersion)?\s*|เวอร์ชัน\s*|ฉบับที่\s*)(\d+(?:\.\d+)+|\d+)(?![A-Za-z0-9])",
        combined,
        re.I,
    )
    version = ver_match.group(1) if ver_match else "1.0"
    if "." not in version:
        version = f"{version}.0"

    # Doc type: prioritize explicit doc_code prefix before falling back to text hints
    if doc_code.startswith("POL-"):
        doc_type = "POLICY"
    elif doc_code.startswith("STD-"):
        doc_type = "STANDARD"
    elif doc_code.startswith("PRC-"):
        doc_type = "PROCEDURE"
    elif doc_code.startswith("GDL-"):
        doc_type = "GUIDELINE"
    else:
        head_upper = f"{filename}\n{full_text[:250]}".upper()
        if "STANDARD" in head_upper or "มาตรฐาน" in full_text[:250]:
            doc_type = "STANDARD"
        elif "PROCEDURE" in head_upper or "ขั้นตอนปฏิบัติ" in full_text[:250]:
            doc_type = "PROCEDURE"
        elif "GUIDELINE" in head_upper or "แนวปฏิบัติ" in full_text[:250]:
            doc_type = "GUIDELINE"
        else:
            doc_type = "POLICY"

    # Domain guess: check filename and header lines first so body clauses don't override policy domain
    header_hint = f"{filename}\n{full_text[:300]}".lower()
    if "cloud" in header_hint or "คลาวด์" in header_hint or "-cld-" in doc_code.lower():
        domain = "Cloud Security"
    elif "vendor" in header_hint or "third-party" in header_hint or "ผู้ให้บริการภายนอก" in header_hint or "-vnd-" in doc_code.lower():
        domain = "Third-Party Risk"
    elif "infosec" in header_hint or "information security" in header_hint or "ความมั่นคงปลอดภัยสารสนเทศ" in header_hint or "-sec-" in doc_code.lower():
        domain = "InfoSec"
    elif "incident" in header_hint or "csirt" in header_hint or "-ir-" in doc_code.lower():
        domain = "Incident Response"
    elif "pdpa" in header_hint or "privacy" in header_hint or "ส่วนบุคคล" in header_hint:
        domain = "Data Privacy"
    else:
        domain = "InfoSec"

    # Title from first meaningful non-code line
    title = stem.replace("_", " ")
    for line in full_text.splitlines():
        candidate = line.strip()
        if len(candidate) >= 8 and not _SECTION_HEADING_RE.match(candidate):
            if not re.match(r"^(?:doc(?:ument)?\s*code|version|effective|classification|confidential)", candidate, re.I):
                title = candidate[:160]
                break

    return {
        "doc_code": doc_code,
        "version": version,
        "title": normalize_thai_policy_text(title, preserve_newlines=False),
        "domain": domain,
        "doc_type": doc_type,
    }


def _looks_like_numbered_section_heading(
    num_str: str,
    title_text: str,
    upcoming_lines: list[tuple[int, str, bool]],
) -> bool:
    """Return True if a top-level `1. Title` line acts as a parent section for `1.1 ...`."""
    if len(title_text) > 100 or len(title_text.split()) > 14:
        return False
    prefix = f"{num_str}."
    for _, next_line, _ in upcoming_lines[:4]:
        if not next_line:
            continue
        if next_line.startswith(prefix) and _DOTTED_CLAUSE_RE.match(next_line):
            return True
        if _THAI_KHO_RE.match(next_line):
            m = _THAI_KHO_RE.match(next_line)
            if m and m.group(1).startswith(prefix):
                return True
        break
    return False


def split_policy_clauses(
    lines_with_meta: list[tuple[int, str, bool]],
) -> list[ParsedClause]:
    """Split normalized policy lines into hierarchy-aware clauses.

    Args:
        lines_with_meta: Ordered list of (page_number, line_text, is_explicit_heading).

    Returns:
        List of ParsedClause preserving parent_section and page_number.
    """
    cleaned_stream: list[tuple[int, str, bool]] = []
    for page_num, raw_line, is_heading in lines_with_meta:
        line = normalize_thai_policy_text(raw_line, preserve_newlines=False)
        if line:
            cleaned_stream.append((page_num, line, is_heading))

    clauses: list[ParsedClause] = []
    current_section = "บทนำ / General"
    current_clause: dict[str, Any] | None = None
    last_base_clause_num: str | None = None

    def flush_clause() -> None:
        nonlocal current_clause
        if current_clause is None:
            return
        body = normalize_thai_policy_text(current_clause["text"], preserve_newlines=True)
        if body:
            clauses.append(
                ParsedClause(
                    parent_section=current_clause["parent_section"],
                    clause_number=current_clause["clause_number"],
                    clause_text=body,
                    page_number=current_clause["page_number"],
                    keywords=extract_keywords(f"{current_clause['parent_section']} {body}"),
                )
            )
        current_clause = None

    for idx, (page_num, line, is_explicit_heading) in enumerate(cleaned_stream):
        # 1. Explicit section headings (Thai/English keywords or DOCX Heading styles)
        if _SECTION_HEADING_RE.match(line) or (
            is_explicit_heading
            and not _DOTTED_CLAUSE_RE.match(line)
            and not _THAI_KHO_RE.match(line)
            and not _PAREN_SUBCLAUSE_RE.match(line)
        ):
            flush_clause()
            current_section = line
            last_base_clause_num = None
            continue

        # 2. Thai `ข้อ 4.1 ...`
        kho_match = _THAI_KHO_RE.match(line)
        if kho_match:
            flush_clause()
            num, rest = kho_match.group(1), kho_match.group(2).strip()
            last_base_clause_num = num
            current_clause = {
                "parent_section": current_section,
                "clause_number": num,
                "text": rest or line,
                "page_number": page_num,
            }
            continue

        # 3. Dotted numeric hierarchy `1.1`, `1.1.1`, `4.2.1`
        dotted_match = _DOTTED_CLAUSE_RE.match(line)
        if dotted_match:
            flush_clause()
            num, rest = dotted_match.group(1), dotted_match.group(2).strip()
            last_base_clause_num = num
            current_clause = {
                "parent_section": current_section,
                "clause_number": num,
                "text": rest,
                "page_number": page_num,
            }
            continue

        # 4. Top-level numbered `1. ...` (could be section heading if followed by `1.1`)
        top_match = _TOP_NUM_CLAUSE_RE.match(line)
        if top_match:
            num, rest = top_match.group(1), top_match.group(2).strip()
            if _looks_like_numbered_section_heading(num, rest, cleaned_stream[idx + 1 :]):
                flush_clause()
                current_section = line
                last_base_clause_num = None
                continue
            flush_clause()
            last_base_clause_num = num
            current_clause = {
                "parent_section": current_section,
                "clause_number": num,
                "text": rest,
                "page_number": page_num,
            }
            continue

        # 5. Parenthesized sub-clauses `(1) ...`
        paren_match = _PAREN_SUBCLAUSE_RE.match(line)
        if paren_match:
            flush_clause()
            sub_num, rest = paren_match.group(1), paren_match.group(2).strip()
            clause_num = f"{last_base_clause_num}({sub_num})" if last_base_clause_num else f"({sub_num})"
            current_clause = {
                "parent_section": current_section,
                "clause_number": clause_num,
                "text": rest,
                "page_number": page_num,
            }
            continue

        # 6. Continuation line for active clause
        if current_clause is not None:
            current_clause["text"] = f"{current_clause['text']} {line}"
        else:
            # Preamble text before first numbered clause — skip pure title/metadata lines if short
            if idx > 0 and len(line) >= 35:
                current_clause = {
                    "parent_section": current_section,
                    "clause_number": f"0.{len(clauses) + 1}",
                    "text": line,
                    "page_number": page_num,
                }

    flush_clause()

    # Fallback if document had text but no numbered clause patterns matched
    if not clauses and cleaned_stream:
        for i, (page_num, line, _) in enumerate(cleaned_stream, start=1):
            if len(line) < 12:
                continue
            clauses.append(
                ParsedClause(
                    parent_section=current_section,
                    clause_number=str(i),
                    clause_text=line,
                    page_number=page_num,
                    keywords=extract_keywords(line),
                )
            )

    return clauses


def parse_pdf_policy(
    source: bytes | Path | str,
    filename: str = "uploaded_policy.pdf",
    top_crop_pct: float = 0.0,
    bottom_crop_pct: float = 0.0,
    min_chars_per_page: int = 30,
) -> PolicyParseResult:
    """Parse a text-based PDF policy with margin cropping and scanned-page detection."""
    import pymupdf as fitz  # PyMuPDF

    if isinstance(source, (str, Path)):
        path = Path(source)
        filename = path.name
        pdf_bytes = path.read_bytes()
    else:
        pdf_bytes = source

    top_pct = max(0.0, min(float(top_crop_pct), 45.0))
    bottom_pct = max(0.0, min(float(bottom_crop_pct), 45.0))
    if top_pct + bottom_pct >= 90.0:
        bottom_pct = max(0.0, 85.0 - top_pct)

    pages: list[ParsedPage] = []
    scanned_pages: list[int] = []
    warnings: list[str] = []
    lines_with_meta: list[tuple[int, str, bool]] = []
    full_text_parts: list[str] = []

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        total_pages = len(doc)
        for page_idx in range(total_pages):
            page = doc[page_idx]
            page_num = page_idx + 1
            rect = page.rect

            raw_text = normalize_thai_policy_text(page.get_text("text"))
            raw_chars = len(re.sub(r"\s+", "", raw_text))
            image_count = len(page.get_images(full=True))

            y0 = rect.y0 + rect.height * (top_pct / 100.0)
            y1 = rect.y1 - rect.height * (bottom_pct / 100.0)
            clip_rect = fitz.Rect(rect.x0, y0, rect.x1, max(y0 + 1.0, y1))

            cropped_text = normalize_thai_policy_text(page.get_text("text", clip=clip_rect))
            cropped_chars = len(re.sub(r"\s+", "", cropped_text))

            # Scanned PDF detection: almost no extractable text on full page
            is_scanned = raw_chars < min_chars_per_page
            status_note = "Scanned PDF - OCR Needed" if is_scanned else "OK"
            if is_scanned:
                scanned_pages.append(page_num)

            pages.append(
                ParsedPage(
                    page_number=page_num,
                    text=cropped_text,
                    raw_char_count=raw_chars,
                    cropped_char_count=cropped_chars,
                    image_count=image_count,
                    is_scanned=is_scanned,
                    status_note=status_note,
                )
            )

            if cropped_text:
                full_text_parts.append(cropped_text)
                for line in cropped_text.splitlines():
                    lines_with_meta.append((page_num, line, False))

    if scanned_pages:
        page_list = ", ".join(str(p) for p in scanned_pages)
        warnings.append(
            f"Scanned PDF - OCR Needed: Page(s) {page_list} contain little or no extractable text "
            f"(< {min_chars_per_page} chars). Please run local OCR before ingesting these pages."
        )

    clauses = split_policy_clauses(lines_with_meta)
    full_text = "\n\n".join(full_text_parts)
    inferred = infer_document_metadata(filename, full_text)

    preview_blocks = []
    for p in pages:
        badge = "⚠️ Scanned PDF - OCR Needed" if p.is_scanned else f"{p.cropped_char_count} chars"
        preview_blocks.append(f"### Page {p.page_number} ({badge})\n\n{p.text or '_No extractable text_'}")

    return PolicyParseResult(
        source_filename=filename,
        file_type="pdf",
        total_pages=total_pages,
        pages=pages,
        clauses=clauses,
        scanned_pages=scanned_pages,
        warnings=warnings,
        preview_markdown="\n\n---\n\n".join(preview_blocks),
        inferred_metadata=inferred,
    )


def render_pdf_page_preview(
    pdf_bytes: bytes,
    page_number: int = 1,
    dpi: int = 140,
    top_crop_pct: float = 0.0,
    bottom_crop_pct: float = 0.0,
) -> bytes:
    """Render a PDF page to PNG bytes with translucent crop-margin overlay bands."""
    import pymupdf as fitz  # PyMuPDF
    from PIL import Image, ImageDraw

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        if len(doc) == 0:
            raise ValueError("PDF contains zero pages.")
        idx = max(0, min(page_number - 1, len(doc) - 1))
        page = doc[idx]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples).convert("RGBA")

    w, h = img.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    top_px = int(h * max(0.0, min(top_crop_pct, 45.0)) / 100.0)
    bottom_px = int(h * max(0.0, min(bottom_crop_pct, 45.0)) / 100.0)

    if top_px > 0:
        draw.rectangle([0, 0, w, top_px], fill=(220, 38, 38, 60))
        draw.line([(0, top_px), (w, top_px)], fill=(220, 38, 38, 220), width=3)

    if bottom_px > 0:
        y_start = max(top_px + 1, h - bottom_px)
        draw.rectangle([0, y_start, w, h], fill=(220, 38, 38, 60))
        draw.line([(0, y_start), (w, y_start)], fill=(220, 38, 38, 220), width=3)

    composited = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    composited.save(buf, format="PNG")
    return buf.getvalue()


def _paragraph_has_page_break(paragraph_elem: Any) -> bool:
    """Check whether a python-docx paragraph XML contains a hard or rendered page break."""
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for br in paragraph_elem.iter(f"{w_ns}br"):
        if br.get(f"{w_ns}type") == "page":
            return True
    for _ in paragraph_elem.iter(f"{w_ns}lastRenderedPageBreak"):
        return True
    return False


def parse_docx_policy(
    source: bytes | Path | str,
    filename: str = "uploaded_policy.docx",
) -> PolicyParseResult:
    """Parse a .docx policy preserving headings, tables, page breaks, and Thai normalization."""
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    if isinstance(source, (str, Path)):
        path = Path(source)
        filename = path.name
        doc = Document(str(path))
    else:
        doc = Document(io.BytesIO(source))

    current_page = 1
    page_texts: dict[int, list[str]] = {1: []}
    lines_with_meta: list[tuple[int, str, bool]] = []
    preview_lines: list[str] = []

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            if _paragraph_has_page_break(child) and page_texts.get(current_page):
                current_page += 1
                page_texts.setdefault(current_page, [])

            raw_text = normalize_thai_policy_text(para.text, preserve_newlines=False)
            if not raw_text:
                continue

            style_name = (para.style.name if para.style else "") or ""
            is_heading = style_name.lower().startswith("heading") or style_name.lower() == "title"
            page_texts.setdefault(current_page, []).append(raw_text)

            # Treat Heading 1/2/3 (not Title) as section headings
            is_section_heading = style_name.lower().startswith("heading")
            lines_with_meta.append((current_page, raw_text, is_section_heading))

            if style_name.lower() == "title":
                preview_lines.append(f"## {raw_text}")
            elif is_section_heading:
                preview_lines.append(f"### {raw_text}")
            else:
                preview_lines.append(raw_text)

        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            for row in table.rows:
                cells = [
                    normalize_thai_policy_text(cell.text, preserve_newlines=False)
                    for cell in row.cells
                ]
                non_empty = [c for c in cells if c]
                if not non_empty:
                    continue
                row_text = " | ".join(non_empty)
                page_texts.setdefault(current_page, []).append(row_text)
                lines_with_meta.append((current_page, row_text, False))
                preview_lines.append(f"> {row_text}")

    pages: list[ParsedPage] = []
    for p_num in sorted(page_texts.keys()):
        joined = "\n".join(page_texts[p_num])
        char_count = len(re.sub(r"\s+", "", joined))
        pages.append(
            ParsedPage(
                page_number=p_num,
                text=joined,
                raw_char_count=char_count,
                cropped_char_count=char_count,
                is_scanned=False,
                status_note="OK",
            )
        )

    clauses = split_policy_clauses(lines_with_meta)
    full_text = "\n".join(p.text for p in pages)
    inferred = infer_document_metadata(filename, full_text)

    return PolicyParseResult(
        source_filename=filename,
        file_type="docx",
        total_pages=max(1, len(pages)),
        pages=pages,
        clauses=clauses,
        scanned_pages=[],
        warnings=[],
        preview_markdown="\n\n".join(preview_lines),
        inferred_metadata=inferred,
    )


def parse_policy_document(
    source: bytes | Path | str,
    filename: str | None = None,
    top_crop_pct: float = 0.0,
    bottom_crop_pct: float = 0.0,
) -> PolicyParseResult:
    """Unified entry point dispatching .docx or .pdf policy parsing."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        resolved_name = filename or path.name
    else:
        resolved_name = filename or "policy_document"

    ext = Path(resolved_name).suffix.lower()
    if ext == ".docx":
        return parse_docx_policy(source, filename=resolved_name)
    if ext == ".pdf":
        return parse_pdf_policy(
            source,
            filename=resolved_name,
            top_crop_pct=top_crop_pct,
            bottom_crop_pct=bottom_crop_pct,
        )
    raise ValueError(f"Unsupported policy file type '{ext}'. Expected .docx or .pdf.")


def merge_clauses_at(clauses: list[dict[str, Any]], index: int) -> list[dict[str, Any]]:
    """Merge clause at `index` with the immediately following clause (`index + 1`)."""
    if index < 0 or index >= len(clauses) - 1:
        return list(clauses)

    updated = [dict(c) for c in clauses]
    first = updated[index]
    second = updated[index + 1]

    merged_text = normalize_thai_policy_text(
        f"{first.get('clause_text', '').strip()}\n{second.get('clause_text', '').strip()}",
        preserve_newlines=True,
    )
    kw_set: list[str] = []
    for raw_kw in (first.get("keywords", ""), second.get("keywords", "")):
        for item in str(raw_kw or "").split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in kw_set:
                kw_set.append(cleaned)

    first["clause_text"] = merged_text
    first["keywords"] = ", ".join(kw_set[:6]) or extract_keywords(merged_text)
    updated.pop(index + 1)
    return updated


def split_clause_at(
    clauses: list[dict[str, Any]],
    index: int,
    split_delimiter: str | None = None,
) -> list[dict[str, Any]]:
    """Split clause at `index` into two consecutive clauses for human verification edits."""
    if index < 0 or index >= len(clauses):
        return list(clauses)

    updated = [dict(c) for c in clauses]
    target = updated[index]
    text = str(target.get("clause_text") or "").strip()
    if len(text) < 4:
        return updated

    part_a = ""
    part_b = ""

    if split_delimiter and split_delimiter in text:
        idx = text.find(split_delimiter)
        if idx > 0:
            part_a = text[:idx].strip()
            part_b = text[idx:].strip()
    elif "\n" in text:
        pieces = text.split("\n", 1)
        part_a, part_b = pieces[0].strip(), pieces[1].strip()

    if not part_a or not part_b:
        # Split cleanly near midpoint at a whitespace boundary
        mid = len(text) // 2
        right_space = text.find(" ", mid)
        left_space = text.rfind(" ", 0, mid)
        cut = right_space if right_space != -1 else (left_space if left_space != -1 else mid)
        part_a = text[:cut].strip()
        part_b = text[cut:].strip()

    if not part_a or not part_b:
        return updated

    orig_num = str(target.get("clause_number") or "1").strip()
    target["clause_text"] = part_a
    target["keywords"] = extract_keywords(part_a)

    new_clause = dict(target)
    new_clause["clause_number"] = f"{orig_num}.2" if "." in orig_num else f"{orig_num}b"
    new_clause["clause_text"] = part_b
    new_clause["keywords"] = extract_keywords(part_b)

    updated.insert(index + 1, new_clause)
    return updated
