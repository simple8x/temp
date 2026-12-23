from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class JSONLSpanRecorder:
    """Ghi trace tương thích cấu trúc span OpenTelemetry cục bộ ra file JSONL."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[dict[str, Any]] = []

    def record(self, run_id: str, name: str, attributes: dict[str, Any]) -> None:
        span = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "span_name": name,
            "attributes": attributes,
        }
        self.events.append(span)
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(span, ensure_ascii=False) + "\n")
