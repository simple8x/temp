from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_workflow_spec(path: str | Path) -> dict[str, Any]:
    """Đọc file khai báo workflow YAML (Code-as-Source-of-Truth)."""
    import yaml  # lazy: PyYAML chỉ cần khi đọc workflow YAML

    p = Path(path)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "workflow" not in data or "nodes" not in data:
        raise ValueError(f"Invalid HGAO workflow YAML in {p}")
    return data


def export_topology_mermaid(workflow_name: str, nodes: list[str], edges: list[tuple[str, str, str]]) -> str:
    """Xuất hình chiếu Mermaid chỉ đọc từ khai báo đồ thị."""
    import re

    def _id(name: str) -> str:
        return re.sub(r"[^A-Za-z0-9_]", "_", name) or "_"

    def _label(text: str) -> str:
        return text.replace('"', "#quot;").replace("\n", " ")

    lines = ["flowchart LR", f"    %% HGAO workflow: {workflow_name}"]
    for node in nodes:
        lines.append(f'    {_id(node)}["{_label(node)}"]')
    for src, dst, label in edges:
        s, d = _id(src), _id(dst)
        if label:
            lines.append(f'    {s} -->|"{_label(label)}"| {d}')
        else:
            lines.append(f"    {s} --> {d}")
    return "\n".join(lines)


def export_topology_json(workflow_name: str, nodes: list[str], edges: list[tuple[str, str, str]]) -> str:
    payload = {
        "workflow": workflow_name,
        "nodes": nodes,
        "edges": [{"from": s, "to": d, "label": l} for s, d, l in edges],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)
