"""FlowIngest Backend — Native XML (.drawio, .vsdx) & Local VLM Flowchart Parser (Phase 2).

Supports:
- Native .drawio XML parsing (both uncompressed XML and base64+deflate compressed diagrams)
- Native .vsdx (Visio OpenXML ZIP) parsing extracting shapes, swimlanes, and connectors
- High-DPI PDF flowchart page rendering + percentage image cropping
- Configurable Local VLM extraction (Ollama OpenAI-compatible API, default http://localhost:11434/v1)
  with strict local-network URL enforcement (no external cloud APIs)
- Offline Demo/Mock Local VLM toggle for end-to-end UI & workflow verification
"""

from __future__ import annotations

import base64
import html
import io
import ipaddress
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ingest.policy_parser import normalize_thai_policy_text

DEFAULT_LOCAL_VLM_BASE_URL = "http://localhost:11434/v1"
DEFAULT_LOCAL_VLM_MODEL = "qwen2.5vl:7b"

# Known banking cybersecurity roles for automatic role extraction
_KNOWN_ROLES: list[tuple[str, re.Pattern[str]]] = [
    ("SOC Analyst", re.compile(r"\bSOC\s*Analyst\b|เจ้าหน้าที่\s*SOC", re.I)),
    ("CSIRT Lead", re.compile(r"\bCSIRT(?:\s*Lead)?\b|หัวหน้าทีม\s*CSIRT", re.I)),
    ("CISO", re.compile(r"\bCISO\b|ผู้บริหารความมั่นคงปลอดภัยสารสนเทศ", re.I)),
    ("Cloud Security Architect", re.compile(r"Cloud\s*Security(?:\s*Architect)?|สถาปนิกความปลอดภัยคลาวด์", re.I)),
    ("Vendor Risk Analyst", re.compile(r"Vendor\s*Risk(?:\s*Analyst)?|Third[- ]?Party\s*Risk|ฝ่ายบริหารความเสี่ยงผู้ให้บริการ", re.I)),
    ("Procurement", re.compile(r"\bProcurement\b|ฝ่ายจัดซื้อ", re.I)),
    ("IT Ops", re.compile(r"\bIT\s*Ops\b|\bIT\s*Operations\b|ฝ่ายปฏิบัติการไอที", re.I)),
    ("Regulatory Compliance Officer", re.compile(r"(?:Regulatory\s*)?Compliance(?:\s*Officer)?|ฝ่ายกำกับดูแล", re.I)),
    ("DPO", re.compile(r"\bDPO\b|เจ้าหน้าที่คุ้มครองข้อมูลส่วนบุคคล", re.I)),
    ("Legal & Contract", re.compile(r"\bLegal\b|ฝ่ายกฎหมาย", re.I)),
    ("Executive Risk Committee", re.compile(r"Executive\s*Risk\s*Committee|คณะกรรมการความเสี่ยง", re.I)),
    ("Business Owner", re.compile(r"Business\s*Owner|หน่วยงานเจ้าของระบบ", re.I)),
]

_EXPLICIT_ROLE_RE = re.compile(
    r"^(?:Step\s*\d+\s*[:.\-]\s*)?(?:\[([^\]]+)\]|(?:Role|Actor|ผู้รับผิดชอบ)\s*[:：]\s*([^\n|]+))",
    re.I,
)
_SLA_PATTERNS = [
    re.compile(r"SLA\s*[:：\-]\s*([^\n|;]+)", re.I),
    re.compile(r"(ภายใน\s*\d+(?:\.\d+)?\s*(?:นาที|ชั่วโมง|ชม\.|วันทำการ|วัน|เดือน))"),
    re.compile(r"(within\s+\d+(?:\.\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?|business\s+days?|days?))", re.I),
    re.compile(r"((?:<=|≤)\s*\d+\s*(?:min|mins|hr|hrs|h|day|days|ชั่วโมง|นาที|วัน))", re.I),
]


@dataclass
class FlowNode:
    """Normalized flowchart vertex extracted from XML."""

    node_id: str
    label: str
    shape: str = "process"  # 'start_end' | 'decision' | 'process'
    role: str | None = None
    x: float = 0.0
    y: float = 0.0


@dataclass
class FlowEdge:
    """Normalized directed connector extracted from XML."""

    source: str
    target: str
    label: str = ""


@dataclass
class ParsedFlowStep:
    """Structured flowchart step aligned with schema.sql flow_steps."""

    step_order: int
    actor_role: str
    action_desc: str
    sla_timeframe: str = ""
    decision_condition: str = ""
    linked_clause_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlowParseResult:
    """Complete result from FlowIngest parsing (XML or VLM)."""

    source_filename: str
    source_type: str  # 'drawio' | 'vsdx' | 'pdf_vlm' | 'image_vlm' | 'mock_vlm'
    mermaid_code: str
    steps: list[ParsedFlowStep] = field(default_factory=list)
    node_count: int = 0
    edge_count: int = 0
    warnings: list[str] = field(default_factory=list)
    preview_image_bytes: bytes | None = None
    inferred_metadata: dict[str, str] = field(default_factory=dict)
    summary_markdown: str = ""


def _strip_html_to_text(raw: str | None) -> str:
    """Convert draw.io HTML labels to normalized Thai/English plain text."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", text, flags=re.I)
    text = re.sub(r"</\s*(?:div|p|li|tr)\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return normalize_thai_policy_text(text, preserve_newlines=True)


def _extract_sla(text: str) -> str:
    """Extract SLA timeframe expression from Thai or English node text."""
    for pat in _SLA_PATTERNS:
        m = pat.search(text)
        if m:
            return normalize_thai_policy_text(m.group(1), preserve_newlines=False)
    return ""


def _extract_role(text: str, swimlane_role: str | None = None) -> str:
    """Extract actor role from explicit prefixes, swimlane container, or role dictionary."""
    explicit = _EXPLICIT_ROLE_RE.search(text)
    if explicit:
        found = explicit.group(1) or explicit.group(2)
        if found:
            return normalize_thai_policy_text(found, preserve_newlines=False)

    if swimlane_role:
        return normalize_thai_policy_text(swimlane_role, preserve_newlines=False)

    for role_name, pattern in _KNOWN_ROLES:
        if pattern.search(text):
            return role_name

    # Check "Step N: <Role>\n..." format
    first_line = text.splitlines()[0].strip() if text.splitlines() else ""
    step_role = re.match(r"^Step\s*\d+\s*[:.\-]\s*([A-Za-zก-๙ &/]{2,45})$", first_line)
    if step_role and len(text.splitlines()) >= 2:
        return normalize_thai_policy_text(step_role.group(1), preserve_newlines=False)

    return "Process Owner"


def _clean_action_desc(text: str, role: str, sla: str) -> str:
    """Produce a crisp action description without redundant SLA or prefix clutter."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    cleaned_lines: list[str] = []
    for ln in lines:
        ln_clean = re.sub(r"^Step\s*\d+\s*[:.\-]\s*", "", ln, flags=re.I)
        ln_clean = re.sub(r"^\[[^\]]+\]\s*", "", ln_clean)
        ln_clean = re.sub(r"^(?:Role|Actor|ผู้รับผิดชอบ)\s*[:：]\s*.*$", "", ln_clean, flags=re.I)
        ln_clean = re.sub(r"^SLA\s*[:：\-]\s*.*$", "", ln_clean, flags=re.I)
        if role and ln_clean.lower() == role.lower():
            continue
        if sla and ln_clean.lower() == sla.lower():
            continue
        if ln_clean:
            cleaned_lines.append(ln_clean)

    result = " — ".join(cleaned_lines) if cleaned_lines else text.replace("\n", " ")
    return normalize_thai_policy_text(result, preserve_newlines=False)


def _mermaid_safe_label(text: str) -> str:
    """Escape text for safe Mermaid 11 quoted node labels with <br> line breaks."""
    cleaned = normalize_thai_policy_text(text, preserve_newlines=True)
    cleaned = cleaned.replace('"', "'").replace("`", "'")
    cleaned = cleaned.replace("{", "(").replace("}", ")")
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    return "<br>".join(lines) if lines else "Step"


def _mermaid_safe_edge_label(text: str) -> str:
    """Escape text for Mermaid edge labels -->|label|."""
    cleaned = normalize_thai_policy_text(text, preserve_newlines=False)
    cleaned = cleaned.replace("|", "/").replace('"', "'").replace("`", "'")
    return cleaned


def _infer_flow_metadata(filename: str, text_sample: str) -> dict[str, str]:
    """Infer flow_code, flow_name, and version from filename and diagram content."""
    stem = Path(filename).stem
    combined = f"{filename}\n{text_sample[:800]}"

    code_match = re.search(
        r"(?<![A-Za-z0-9])((?:FLW|PRC|SOP)-[A-Z]{2,6}-\d{2,3})(?![A-Za-z0-9])",
        combined,
        re.I,
    )
    flow_code = (
        code_match.group(1).upper()
        if code_match
        else re.sub(r"[^A-Z0-9-]", "-", f"FLW-{stem.upper()}")[:18].strip("-") or "FLW-NEW-01"
    )

    ver_match = re.search(
        r"(?<![A-Za-z0-9])(?:v(?:ersion)?\s*)(\d+(?:\.\d+)+|\d+)(?![A-Za-z0-9])",
        combined,
        re.I,
    )
    version = ver_match.group(1) if ver_match else "1.0"
    if "." not in version:
        version = f"{version}.0"

    clean_name = re.sub(r"^(?:FLW|PRC|SOP)-[A-Z]{2,6}-\d{2,3}[_\-\s]*", "", stem, flags=re.I)
    clean_name = re.sub(r"[_\-\s]*v\d+(?:\.\d+)*$", "", clean_name, flags=re.I)
    clean_name = clean_name.replace("_", " ").strip() or stem.replace("_", " ")

    return {
        "flow_code": flow_code,
        "flow_name": normalize_thai_policy_text(clean_name, preserve_newlines=False),
        "version": version,
    }


def _topological_order(nodes: list[FlowNode], edges: list[FlowEdge]) -> list[FlowNode]:
    """Order flowchart nodes topologically with top-to-bottom, left-to-right tie breaking."""
    node_map = {n.node_id: n for n in nodes}
    in_degree = {n.node_id: 0 for n in nodes}
    outgoing: dict[str, list[str]] = {n.node_id: [] for n in nodes}

    for edge in edges:
        if edge.source in node_map and edge.target in node_map and edge.source != edge.target:
            outgoing[edge.source].append(edge.target)
            in_degree[edge.target] += 1

    def sort_key(nid: str) -> tuple[float, float, str]:
        n = node_map[nid]
        return (round(n.y / 25.0) * 25.0, n.x, nid)

    ready = sorted([nid for nid, deg in in_degree.items() if deg == 0], key=sort_key)
    queue: deque[str] = deque(ready)
    ordered_ids: list[str] = []
    visited: set[str] = set()

    while queue:
        nid = queue.popleft()
        if nid in visited:
            continue
        visited.add(nid)
        ordered_ids.append(nid)
        next_candidates: list[str] = []
        for target in outgoing[nid]:
            in_degree[target] -= 1
            if in_degree[target] <= 0 and target not in visited:
                next_candidates.append(target)
        for nxt in sorted(next_candidates, key=sort_key):
            queue.append(nxt)

    # Append any remaining nodes (e.g., inside cycles) in spatial order
    remaining = [n.node_id for n in nodes if n.node_id not in visited]
    ordered_ids.extend(sorted(remaining, key=sort_key))

    return [node_map[nid] for nid in ordered_ids]


def build_mermaid_and_steps(
    nodes: list[FlowNode],
    edges: list[FlowEdge],
) -> tuple[str, list[ParsedFlowStep]]:
    """Convert normalized graph nodes and edges into Mermaid `flowchart TD` and flow_steps."""
    if not nodes:
        return "flowchart TD\n    S1[\"No flowchart nodes detected\"]", []

    ordered_nodes = _topological_order(nodes, edges)
    valid_ids = {n.node_id for n in ordered_nodes}
    valid_edges = [
        e for e in edges if e.source in valid_ids and e.target in valid_ids and e.source != e.target
    ]

    # Assign clean Mermaid IDs (S1..Sn for process/start_end, D1..Dm for decisions)
    mermaid_id_map: dict[str, str] = {}
    s_idx = 0
    d_idx = 0
    for node in ordered_nodes:
        if node.shape == "decision":
            d_idx += 1
            mermaid_id_map[node.node_id] = f"D{d_idx}"
        else:
            s_idx += 1
            mermaid_id_map[node.node_id] = f"S{s_idx}"

    # Emit Mermaid node declarations + edges
    mermaid_lines = ["flowchart TD"]
    for node in ordered_nodes:
        mid = mermaid_id_map[node.node_id]
        label = _mermaid_safe_label(node.label)
        if node.shape == "decision":
            mermaid_lines.append(f'    {mid}{{"{label}"}}')
        elif node.shape == "start_end":
            mermaid_lines.append(f'    {mid}(["{label}"])')
        else:
            mermaid_lines.append(f'    {mid}["{label}"]')

    if valid_edges:
        mermaid_lines.append("")
        for edge in valid_edges:
            src = mermaid_id_map[edge.source]
            dst = mermaid_id_map[edge.target]
            if edge.label.strip():
                elabel = _mermaid_safe_edge_label(edge.label)
                mermaid_lines.append(f"    {src} -->|{elabel}| {dst}")
            else:
                mermaid_lines.append(f"    {src} --> {dst}")

    # Build outgoing edge lookup for decision conditions
    node_by_id = {n.node_id: n for n in ordered_nodes}
    out_edges_by_src: dict[str, list[FlowEdge]] = {n.node_id: [] for n in ordered_nodes}
    in_edges_by_dst: dict[str, list[FlowEdge]] = {n.node_id: [] for n in ordered_nodes}
    for e in valid_edges:
        out_edges_by_src[e.source].append(e)
        in_edges_by_dst[e.target].append(e)

    steps: list[ParsedFlowStep] = []
    step_order = 0
    for node in ordered_nodes:
        if node.shape == "decision":
            # Include decision node as a structured gate step if it has conditions/branches
            branches = []
            for e in out_edges_by_src[node.node_id]:
                target_label = _clean_action_desc(
                    node_by_id[e.target].label,
                    node_by_id[e.target].role or "",
                    _extract_sla(node_by_id[e.target].label),
                )
                branch_prefix = f"{e.label}: " if e.label else ""
                branches.append(f"{branch_prefix}{target_label[:65]}")
            decision_summary = f"{node.label.replace(chr(10), ' ')} -> " + " | ".join(branches) if branches else node.label.replace("\n", " ")
            step_order += 1
            steps.append(
                ParsedFlowStep(
                    step_order=step_order,
                    actor_role=_extract_role(node.label, node.role),
                    action_desc=f"Decision Gate: {normalize_thai_policy_text(node.label, preserve_newlines=False)}",
                    sla_timeframe=_extract_sla(node.label),
                    decision_condition=normalize_thai_policy_text(decision_summary, preserve_newlines=False),
                )
            )
            continue

        role = _extract_role(node.label, node.role)
        sla = _extract_sla(node.label)
        action_desc = _clean_action_desc(node.label, role, sla)

        # Capture incoming decision condition if this step follows a decision branch
        conditions: list[str] = []
        for inc in in_edges_by_dst[node.node_id]:
            src_node = node_by_id[inc.source]
            if src_node.shape == "decision":
                q = normalize_thai_policy_text(src_node.label, preserve_newlines=False)
                branch = inc.label.strip() or "Match"
                conditions.append(f"{q} [{branch}]")

        step_order += 1
        steps.append(
            ParsedFlowStep(
                step_order=step_order,
                actor_role=role,
                action_desc=action_desc,
                sla_timeframe=sla,
                decision_condition="; ".join(conditions),
            )
        )

    return "\n".join(mermaid_lines) + "\n", steps


def _decode_drawio_diagram_xml(diagram_elem: ET.Element) -> ET.Element:
    """Extract <mxGraphModel> from either plain or compressed base64+deflate <diagram>."""
    direct_model = diagram_elem.find("mxGraphModel")
    if direct_model is not None:
        return direct_model

    encoded = (diagram_elem.text or "").strip()
    if not encoded:
        raise ValueError("Empty <diagram> element in .drawio file.")

    raw_bytes = base64.b64decode(encoded)
    try:
        inflated = zlib.decompress(raw_bytes, -15)
    except zlib.error:
        inflated = zlib.decompress(raw_bytes)
    xml_str = urllib.parse.unquote(inflated.decode("utf-8"))
    return ET.fromstring(xml_str)


def parse_drawio(
    source: bytes | Path | str,
    filename: str = "uploaded_flow.drawio",
) -> FlowParseResult:
    """Parse native .drawio XML into Mermaid `flowchart TD` and structured flow_steps."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        filename = path.name
        xml_bytes = path.read_bytes()
    else:
        xml_bytes = source

    root = ET.fromstring(xml_bytes)
    if root.tag == "mxfile":
        diagram = root.find("diagram")
        if diagram is None:
            raise ValueError("Invalid .drawio XML: missing <diagram> element.")
        graph_model = _decode_drawio_diagram_xml(diagram)
    elif root.tag == "mxGraphModel":
        graph_model = root
    else:
        raise ValueError(f"Unsupported .drawio XML root tag: <{root.tag}>")

    cells = graph_model.findall(".//mxCell")
    # Also support <object label="..." id="..."><mxCell .../></object> wrappers
    object_cells: list[tuple[str, str, ET.Element]] = []
    for obj in graph_model.findall(".//object"):
        inner = obj.find("mxCell")
        if inner is not None:
            object_cells.append((obj.get("id", ""), obj.get("label", ""), inner))

    # Build unified cell list: (id, value, style, parent, vertex, edge, source, target, geom)
    parsed_cells: dict[str, dict[str, Any]] = {}
    wrapped_inner_set = {inner for _, _, inner in object_cells}

    def register_cell(cell_id: str, value: str, cell_elem: ET.Element) -> None:
        if not cell_id:
            return
        geom = cell_elem.find("mxGeometry")
        x = float(geom.get("x", 0.0) or 0.0) if geom is not None else 0.0
        y = float(geom.get("y", 0.0) or 0.0) if geom is not None else 0.0
        parsed_cells[cell_id] = {
            "id": cell_id,
            "value": _strip_html_to_text(value),
            "style": (cell_elem.get("style") or "").lower(),
            "parent": cell_elem.get("parent") or "",
            "vertex": cell_elem.get("vertex") == "1",
            "edge": cell_elem.get("edge") == "1",
            "source": cell_elem.get("source") or "",
            "target": cell_elem.get("target") or "",
            "x": x,
            "y": y,
        }

    for obj_id, obj_label, inner in object_cells:
        register_cell(obj_id or inner.get("id", ""), obj_label or inner.get("value", ""), inner)

    for cell in cells:
        if cell in wrapped_inner_set:
            continue
        register_cell(cell.get("id", ""), cell.get("value", ""), cell)

    # Identify swimlanes so child vertices inherit swimlane title as actor_role
    swimlanes: dict[str, dict[str, Any]] = {}
    for cid, c in parsed_cells.items():
        if c["vertex"] and ("swimlane" in c["style"] or "pool" in c["style"]):
            swimlanes[cid] = c

    # Identify edge labels attached as child cells to edges
    edge_child_labels: dict[str, list[str]] = {}
    for c in parsed_cells.values():
        if c["parent"] in parsed_cells and parsed_cells[c["parent"]]["edge"] and c["value"]:
            edge_child_labels.setdefault(c["parent"], []).append(c["value"])

    nodes: list[FlowNode] = []
    edges: list[FlowEdge] = []
    warnings: list[str] = []

    for cid, c in parsed_cells.items():
        if cid in ("0", "1"):
            continue
        if c["edge"]:
            if c["source"] and c["target"]:
                lbl = c["value"] or " ".join(edge_child_labels.get(cid, []))
                edges.append(FlowEdge(source=c["source"], target=c["target"], label=lbl))
            continue

        if not c["vertex"] or cid in swimlanes:
            continue
        if "edgelabel" in c["style"] or (c["parent"] in parsed_cells and parsed_cells[c["parent"]]["edge"]):
            continue
        if not c["value"]:
            continue

        # Determine shape type
        style = c["style"]
        if "rhombus" in style or "decision" in style:
            shape = "decision"
        elif "ellipse" in style or "terminator" in style or "stadium" in style:
            shape = "start_end"
        else:
            shape = "process"

        # Compute absolute coordinates if nested in a swimlane
        parent_lane = swimlanes.get(c["parent"])
        abs_x = c["x"] + (parent_lane["x"] if parent_lane else 0.0)
        abs_y = c["y"] + (parent_lane["y"] if parent_lane else 0.0)
        lane_role = parent_lane["value"] if parent_lane and parent_lane["value"] else None

        nodes.append(
            FlowNode(
                node_id=cid,
                label=c["value"],
                shape=shape,
                role=lane_role,
                x=abs_x,
                y=abs_y,
            )
        )

    if not nodes:
        warnings.append("No labeled flowchart vertices were detected inside the .drawio XML.")

    mermaid_code, steps = build_mermaid_and_steps(nodes, edges)
    text_sample = "\n".join(n.label for n in nodes)
    inferred = _infer_flow_metadata(filename, text_sample)

    summary_lines = [
        f"**Source Format:** Native Draw.io XML (`{filename}`)",
        f"**Detected Elements:** {len(nodes)} nodes, {len(edges)} connectors, {len(swimlanes)} swimlane(s)",
    ]
    if swimlanes:
        lane_names = ", ".join(s["value"] for s in swimlanes.values() if s["value"])
        if lane_names:
            summary_lines.append(f"**Swimlanes (Roles):** {lane_names}")
    summary_lines.append("\n**Extracted Shapes:**")
    for idx, n in enumerate(nodes, start=1):
        role_tag = f" `[{n.role}]`" if n.role else ""
        icon = "◇" if n.shape == "decision" else ("⬭" if n.shape == "start_end" else "▭")
        summary_lines.append(f"{idx}. {icon} {n.label.replace(chr(10), ' / ')}{role_tag}")

    return FlowParseResult(
        source_filename=filename,
        source_type="drawio",
        mermaid_code=mermaid_code,
        steps=steps,
        node_count=len(nodes),
        edge_count=len(edges),
        warnings=warnings,
        preview_image_bytes=None,
        inferred_metadata=inferred,
        summary_markdown="\n".join(summary_lines),
    )


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _collect_visio_shapes(parent: ET.Element, out: dict[str, dict[str, Any]]) -> None:
    """Recursively collect Visio <Shape> records from a page XML tree."""
    for child in parent:
        if _xml_local_name(child.tag) == "Shape":
            sid = child.get("ID", "")
            name_u = (child.get("NameU") or child.get("Name") or "").strip()
            text_parts: list[str] = []
            pin_x, pin_y = 0.0, 0.0
            is_connector_hint = "connector" in name_u.lower() or "line" in name_u.lower()

            for sub in child:
                local = _xml_local_name(sub.tag)
                if local == "Text":
                    raw_txt = "".join(sub.itertext())
                    cleaned = normalize_thai_policy_text(raw_txt, preserve_newlines=True)
                    if cleaned:
                        text_parts.append(cleaned)
                elif local == "Cell":
                    cname = sub.get("N", "")
                    cval = sub.get("V", "")
                    if cname == "PinX":
                        try:
                            pin_x = float(cval)
                        except ValueError:
                            pass
                    elif cname == "PinY":
                        try:
                            pin_y = float(cval)
                        except ValueError:
                            pass
                    elif cname in ("BeginX", "EndX"):
                        is_connector_hint = True
                elif local == "XForm":
                    for xf in sub:
                        xname = _xml_local_name(xf.tag)
                        if xname == "PinX" and xf.text:
                            try:
                                pin_x = float(xf.text)
                            except ValueError:
                                pass
                        elif xname == "PinY" and xf.text:
                            try:
                                pin_y = float(xf.text)
                            except ValueError:
                                pass
                elif local == "Shapes":
                    _collect_visio_shapes(sub, out)

            if sid:
                out[sid] = {
                    "id": sid,
                    "name": name_u,
                    "text": "\n".join(text_parts).strip(),
                    "x": pin_x,
                    "y": pin_y,
                    "is_connector": is_connector_hint,
                }
        elif _xml_local_name(child.tag) == "Shapes":
            _collect_visio_shapes(child, out)


def parse_vsdx(
    source: bytes | Path | str,
    filename: str = "uploaded_flow.vsdx",
    page_index: int = 0,
) -> FlowParseResult:
    """Parse native Visio .vsdx XML package into Mermaid `flowchart TD` and flow_steps."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        filename = path.name
        vsdx_bytes = path.read_bytes()
    else:
        vsdx_bytes = source

    warnings: list[str] = []
    with zipfile.ZipFile(io.BytesIO(vsdx_bytes), "r") as zf:
        page_files = sorted(
            [
                name
                for name in zf.namelist()
                if re.match(r"^visio/pages/page\d+\.xml$", name, re.I)
            ],
            key=lambda s: int(re.search(r"(\d+)", Path(s).stem).group(1)),
        )
        if not page_files:
            raise ValueError("Invalid .vsdx file: no visio/pages/page*.xml found.")

        idx = max(0, min(page_index, len(page_files) - 1))
        page_xml = zf.read(page_files[idx])

    root = ET.fromstring(page_xml)
    shapes: dict[str, dict[str, Any]] = {}
    _collect_visio_shapes(root, shapes)

    # Parse <Connects><Connect FromSheet="..." FromCell="..." ToSheet="..."/>
    connector_endpoints: dict[str, dict[str, str]] = {}
    for elem in root.iter():
        if _xml_local_name(elem.tag) == "Connect":
            from_sheet = elem.get("FromSheet", "")
            from_cell = (elem.get("FromCell") or "").lower()
            to_sheet = elem.get("ToSheet", "")
            if not from_sheet or not to_sheet:
                continue
            ep = connector_endpoints.setdefault(from_sheet, {})
            if "begin" in from_cell:
                ep["source"] = to_sheet
            elif "end" in from_cell:
                ep["target"] = to_sheet

    connector_ids = set(connector_endpoints.keys())
    edges: list[FlowEdge] = []
    for cid, ep in connector_endpoints.items():
        if ep.get("source") and ep.get("target"):
            lbl = shapes.get(cid, {}).get("text", "")
            edges.append(FlowEdge(source=ep["source"], target=ep["target"], label=lbl))

    nodes: list[FlowNode] = []
    for sid, s in shapes.items():
        if sid in connector_ids or s["is_connector"]:
            continue
        if not s["text"]:
            continue
        name_l = s["name"].lower()
        if "decision" in name_l or "diamond" in name_l or "?" in s["text"] or "หรือไม่" in s["text"]:
            shape_type = "decision"
        elif "start" in name_l or "end" in name_l or "terminator" in name_l:
            shape_type = "start_end"
        else:
            shape_type = "process"

        # Visio PinY grows upward; invert y for top-to-bottom ordering
        nodes.append(
            FlowNode(
                node_id=sid,
                label=s["text"],
                shape=shape_type,
                role=None,
                x=s["x"] * 100.0,
                y=-s["y"] * 100.0,
            )
        )

    if not nodes:
        warnings.append("No labeled flowchart shapes detected in .vsdx page.")

    mermaid_code, steps = build_mermaid_and_steps(nodes, edges)
    text_sample = "\n".join(n.label for n in nodes)
    inferred = _infer_flow_metadata(filename, text_sample)

    summary_lines = [
        f"**Source Format:** Native Visio `.vsdx` (`{filename}`, page {idx + 1}/{len(page_files)})",
        f"**Detected Elements:** {len(nodes)} shapes, {len(edges)} connectors",
        "\n**Extracted Shapes:**",
    ]
    for i, n in enumerate(nodes, start=1):
        icon = "◇" if n.shape == "decision" else ("⬭" if n.shape == "start_end" else "▭")
        summary_lines.append(f"{i}. {icon} {n.label.replace(chr(10), ' / ')}")

    return FlowParseResult(
        source_filename=filename,
        source_type="vsdx",
        mermaid_code=mermaid_code,
        steps=steps,
        node_count=len(nodes),
        edge_count=len(edges),
        warnings=warnings,
        preview_image_bytes=None,
        inferred_metadata=inferred,
        summary_markdown="\n".join(summary_lines),
    )


def get_pdf_page_count(pdf_bytes: bytes) -> int:
    """Return total page count of a PDF byte payload."""
    import pymupdf as fitz

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return len(doc)


def crop_image_bytes(
    image_bytes: bytes,
    left_pct: float = 0.0,
    top_pct: float = 0.0,
    right_pct: float = 0.0,
    bottom_pct: float = 0.0,
) -> bytes:
    """Crop a PNG/JPEG image using percentage margins on each side."""
    from PIL import Image

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    w, h = img.size

    l_px = int(w * max(0.0, min(left_pct, 45.0)) / 100.0)
    r_px = int(w * (1.0 - max(0.0, min(right_pct, 45.0)) / 100.0))
    t_px = int(h * max(0.0, min(top_pct, 45.0)) / 100.0)
    b_px = int(h * (1.0 - max(0.0, min(bottom_pct, 45.0)) / 100.0))

    if r_px <= l_px + 10 or b_px <= t_px + 10:
        cropped = img
    else:
        cropped = img.crop((l_px, t_px, r_px, b_px))

    out = io.BytesIO()
    cropped.save(out, format="PNG")
    return out.getvalue()


def render_pdf_flowchart_page(
    pdf_bytes: bytes,
    page_number: int = 1,
    dpi: int = 200,
    left_pct: float = 0.0,
    top_pct: float = 0.0,
    right_pct: float = 0.0,
    bottom_pct: float = 0.0,
) -> bytes:
    """Render a selected PDF page at high DPI and apply optional percentage cropping."""
    import pymupdf as fitz

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        if len(doc) == 0:
            raise ValueError("PDF contains zero pages.")
        idx = max(0, min(page_number - 1, len(doc) - 1))
        pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
        png_bytes = pix.tobytes("png")

    if any(p > 0 for p in (left_pct, top_pct, right_pct, bottom_pct)):
        return crop_image_bytes(
            png_bytes,
            left_pct=left_pct,
            top_pct=top_pct,
            right_pct=right_pct,
            bottom_pct=bottom_pct,
        )
    return png_bytes


def validate_local_vlm_url(base_url: str) -> str:
    """Enforce local-first policy: only allow localhost or private LAN VLM endpoints."""
    parsed = urllib.parse.urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Local VLM endpoint must use http:// or https://.")
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1", "host.docker.internal", "ollama"):
        return base_url.strip().rstrip("/")

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private:
            return base_url.strip().rstrip("/")
    except ValueError:
        pass

    raise ValueError(
        f"Blocked external VLM endpoint '{base_url}'. RegMap enforces local-first privacy: "
        "only localhost or private LAN endpoints (e.g., http://localhost:11434/v1) are permitted."
    )


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Parse JSON from a VLM completion response, stripping markdown code fences if present."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.S | re.I)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def extract_flow_via_local_vlm(
    image_bytes: bytes,
    filename: str = "flowchart.png",
    base_url: str = DEFAULT_LOCAL_VLM_BASE_URL,
    model: str = DEFAULT_LOCAL_VLM_MODEL,
    timeout_seconds: int = 90,
) -> FlowParseResult:
    """Extract Mermaid `flowchart TD` and structured steps using a local Ollama VLM endpoint."""
    import requests

    safe_base = validate_local_vlm_url(base_url)
    endpoint = (
        safe_base
        if safe_base.endswith("/chat/completions")
        else f"{safe_base}/chat/completions"
    )

    b64_img = base64.b64encode(image_bytes).decode("ascii")
    prompt = (
        "You are a cybersecurity compliance flowchart extractor. Analyze this flowchart image "
        "(which may contain Thai and English text) and return STRICT JSON only with keys:\n"
        '1. "flow_name": string\n'
        '2. "mermaid_code": valid Mermaid.js flowchart TD code with quoted labels and <br> line breaks\n'
        '3. "steps": array of objects with keys: "step_order" (int), "actor_role" (string), '
        '"action_desc" (string), "sla_timeframe" (string), "decision_condition" (string).\n'
        "Preserve all SLA timeframes, regulatory escalation conditions (BoT/NCSA/CII), and actor roles accurately."
    )

    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_img}"},
                    },
                ],
            }
        ],
    }

    resp = requests.post(endpoint, json=payload, timeout=timeout_seconds)
    resp.raise_for_status()
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    parsed = _extract_json_payload(content)

    mermaid_code = normalize_thai_policy_text(
        parsed.get("mermaid_code", "flowchart TD\n    S1[\"Extracted Flow\"]"),
        preserve_newlines=True,
    )
    raw_steps = parsed.get("steps") or []
    steps: list[ParsedFlowStep] = []
    for idx, item in enumerate(raw_steps, start=1):
        steps.append(
            ParsedFlowStep(
                step_order=int(item.get("step_order") or idx),
                actor_role=normalize_thai_policy_text(item.get("actor_role") or "Process Owner", preserve_newlines=False),
                action_desc=normalize_thai_policy_text(item.get("action_desc") or "", preserve_newlines=False),
                sla_timeframe=normalize_thai_policy_text(item.get("sla_timeframe") or "", preserve_newlines=False),
                decision_condition=normalize_thai_policy_text(item.get("decision_condition") or "", preserve_newlines=False),
            )
        )

    inferred = _infer_flow_metadata(filename, parsed.get("flow_name") or mermaid_code)
    if parsed.get("flow_name"):
        inferred["flow_name"] = normalize_thai_policy_text(parsed["flow_name"], preserve_newlines=False)

    return FlowParseResult(
        source_filename=filename,
        source_type="pdf_vlm" if filename.lower().endswith(".pdf") else "image_vlm",
        mermaid_code=mermaid_code,
        steps=steps,
        node_count=len(steps),
        edge_count=mermaid_code.count("-->"),
        warnings=[],
        preview_image_bytes=image_bytes,
        inferred_metadata=inferred,
        summary_markdown=(
            f"**Extraction Mode:** Local VLM (`{model}` @ `{safe_base}`)\n"
            f"**Extracted Steps:** {len(steps)}"
        ),
    )


def extract_flow_via_mock_vlm(
    image_bytes: bytes | None = None,
    filename: str = "mock_flowchart.png",
) -> FlowParseResult:
    """Offline Demo/Mock Local VLM returning realistic Thai/English banking flowchart output."""
    lower_name = filename.lower()
    if "vendor" in lower_name or "third" in lower_name or "vnd" in lower_name:
        mermaid_code = """flowchart TD
    S1(["Step 1: Business Owner<br>ส่งคำขอคัดเลือกผู้ให้บริการภายนอก (Third-Party Request)<br>SLA: Day 0"])
    S2["Step 2: Vendor Risk Analyst<br>ประเมินความเสี่ยงไซเบอร์และตรวจสอบ ISO 27001 / SOC 2<br>SLA: ภายใน 3 วันทำการ"]
    D1{"เข้าถึงข้อมูลสำคัญ<br>หรือระบบ Cloud / CII?"}
    S3["Step 3: CISO & Cloud Security Architect<br>ตรวจทานสถาปัตยกรรม Zero Trust และข้อกำหนด Data Residency<br>SLA: ภายใน 48 ชั่วโมง"]
    S4["Step 4: Legal & Compliance<br>บรรจุข้อตกลง SLA แจ้งเหตุภัยคุกคามและสิทธิ์ตรวจสอบ (Right to Audit)<br>SLA: ภายใน 5 วันทำการ"]
    S5(["Step 5: Procurement<br>อนุมัติสัญญาและขึ้นทะเบียน Vendor Inventory<br>SLA: ภายใน 2 วันทำการ"])

    S1 --> S2
    S2 --> D1
    D1 -->|ใช่ - High Risk / CII| S3
    D1 -->|ไม่ใช่ - Standard Risk| S4
    S3 --> S4
    S4 --> S5
"""
        steps = [
            ParsedFlowStep(
                step_order=1,
                actor_role="Business Owner",
                action_desc="ส่งคำขอคัดเลือกผู้ให้บริการภายนอก (Third-Party Onboarding Request) พร้อมขอบเขตข้อมูล",
                sla_timeframe="Day 0",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=2,
                actor_role="Vendor Risk Analyst",
                action_desc="ประเมินความเสี่ยงไซเบอร์และตรวจสอบใบรับรอง ISO/IEC 27001 หรือ SOC 2 Type II",
                sla_timeframe="ภายใน 3 วันทำการ",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=3,
                actor_role="Vendor Risk Analyst",
                action_desc="Decision Gate: ตรวจสอบว่าผู้ให้บริการเข้าถึงข้อมูลสำคัญหรือระบบ Cloud / CII หรือไม่",
                sla_timeframe="ภายใน 24 ชั่วโมง",
                decision_condition="เข้าถึงข้อมูลสำคัญ/Cloud/CII -> ใช่: ส่ง CISO ตรวจทาน | ไม่ใช่: ส่ง Legal & Compliance",
            ),
            ParsedFlowStep(
                step_order=4,
                actor_role="CISO & Cloud Security Architect",
                action_desc="ตรวจทานสถาปัตยกรรม Zero Trust, การเข้ารหัส BYOK และข้อกำหนด Data Residency ในประเทศไทย",
                sla_timeframe="ภายใน 48 ชั่วโมง",
                decision_condition="เข้าถึงข้อมูลสำคัญ/Cloud/CII [ใช่ - High Risk]",
            ),
            ParsedFlowStep(
                step_order=5,
                actor_role="Legal & Compliance",
                action_desc="บรรจุเงื่อนไข SLA การแจ้งเหตุภัยคุกคามไซเบอร์และสิทธิ์ตรวจสอบตามเกณฑ์ ธปท. (Right to Audit)",
                sla_timeframe="ภายใน 5 วันทำการ",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=6,
                actor_role="Procurement",
                action_desc="อนุมัติสัญญาและขึ้นทะเบียนผู้ให้บริการใน Third-Party Risk Inventory",
                sla_timeframe="ภายใน 2 วันทำการ",
                decision_condition="",
            ),
        ]
        inferred = {
            "flow_code": "FLW-VND-01",
            "flow_name": "ขั้นตอนการประเมินและรับผู้ให้บริการภายนอก (Third-Party Vendor Onboarding)",
            "version": "1.0",
        }
    else:
        mermaid_code = """flowchart TD
    S1(["Step 1: SOC Analyst<br>ตรวจจับและคัดกรองเหตุภัยคุกคามไซเบอร์ผ่าน SIEM/EDR<br>SLA: ภายใน 15 นาที"])
    S2["Step 2: CSIRT Lead<br>ยืนยันระดับความรุนแรงและจำกัดวงความเสียหายเบื้องต้น<br>SLA: ภายใน 45 นาที"]
    D1{"กระทบระบบ CII<br>หรือบริการหลักของธนาคาร?"}
    S3["Step 3: CISO<br>อนุมัติและแจ้งเหตุเบื้องต้นต่อ สกมช. (NCSA) และ ธปท. (BoT)<br>SLA: ภายใน 2 ชั่วโมง"]
    S4["Step 4: Regulatory Compliance Officer<br>บันทึกเหตุการณ์และติดตามรายงานความคืบหน้า<br>SLA: ภายใน 24 ชั่วโมง"]
    S5(["Step 5: Executive Risk Committee<br>ทบทวน RCA และอนุมัติแผนป้องกันการเกิดซ้ำ<br>SLA: ภายใน 72 ชั่วโมงหลังปิดเหตุ"])

    S1 --> S2
    S2 --> D1
    D1 -->|ใช่ - กระทบ CII| S3
    D1 -->|ไม่ใช่ - Internal Only| S4
    S3 --> S4
    S4 --> S5
"""
        steps = [
            ParsedFlowStep(
                step_order=1,
                actor_role="SOC Analyst",
                action_desc="ตรวจจับและคัดกรองเหตุภัยคุกคามไซเบอร์ผ่าน SIEM/EDR และเปิด Incident Ticket",
                sla_timeframe="ภายใน 15 นาที",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=2,
                actor_role="CSIRT Lead",
                action_desc="ประเมินระดับความรุนแรงและดำเนินมาตรการกักกันเบื้องต้น (Containment)",
                sla_timeframe="ภายใน 45 นาที",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=3,
                actor_role="CSIRT Lead",
                action_desc="Decision Gate: ตรวจสอบผลกระทบต่อระบบ CII หรือบริการหลักของธนาคาร",
                sla_timeframe="ภายใน 1 ชั่วโมง",
                decision_condition="กระทบระบบ CII หรือบริการหลัก? -> ใช่: แจ้ง สกมช./ธปท. | ไม่ใช่: บันทึกภายใน",
            ),
            ParsedFlowStep(
                step_order=4,
                actor_role="CISO",
                action_desc="อนุมัติและรายงานเหตุภัยคุกคามไซเบอร์เบื้องต้นต่อ สกมช. (NCSA) และ ธปท. (BoT)",
                sla_timeframe="ภายใน 2 ชั่วโมง",
                decision_condition="กระทบระบบ CII หรือบริการหลัก? [ใช่ - กระทบ CII]",
            ),
            ParsedFlowStep(
                step_order=5,
                actor_role="Regulatory Compliance Officer",
                action_desc="จัดทำทะเบียนเหตุการณ์และติดตามรายงานความคืบหน้าส่งหน่วยงานกำกับดูแล",
                sla_timeframe="ภายใน 24 ชั่วโมง",
                decision_condition="",
            ),
            ParsedFlowStep(
                step_order=6,
                actor_role="Executive Risk Committee",
                action_desc="รับรองรายงานวิเคราะห์สาเหตุรากเหง้า (RCA) และบทเรียนหลังเหตุการณ์",
                sla_timeframe="ภายใน 72 ชั่วโมงหลังปิดเหตุ",
                decision_condition="",
            ),
        ]
        inferred = {
            "flow_code": "FLW-IR-01",
            "flow_name": "ขั้นตอนการแจ้งเหตุและตอบสนองภัยคุกคามไซเบอร์ (Cyber Incident Escalation)",
            "version": "2.0",
        }

    return FlowParseResult(
        source_filename=filename,
        source_type="mock_vlm",
        mermaid_code=mermaid_code,
        steps=steps,
        node_count=len(steps),
        edge_count=mermaid_code.count("-->"),
        warnings=[
            "Demo/Mock Local VLM mode active — synthetic banking flowchart returned offline without calling Ollama."
        ],
        preview_image_bytes=image_bytes,
        inferred_metadata=inferred,
        summary_markdown=(
            "**Extraction Mode:** Demo/Mock Local VLM (Offline Simulation)\n"
            f"**Source File:** `{filename}`\n"
            f"**Extracted Steps:** {len(steps)}"
        ),
    )
