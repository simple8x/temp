from __future__ import annotations

import hashlib
import inspect
import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,16}$")


class LocalArtifactStore:
    """Tách payload lớn ra khỏi ExecutionState (chỉ lưu con trỏ URI + SHA-256).

    An toàn đường dẫn: run_id/ext được kiểm allowlist và mọi đọc/ghi bị giới hạn trong
    base_dir (v1.0 cho phép `run_id="../.."` ghi ra ngoài và get_bytes đọc file:// bất kỳ).
    Ghi nguyên tử (file tạm + os.replace).
    """

    def __init__(self, base_dir: str | Path, db_store: Any | None = None) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.db_store = db_store

    def _inside_base(self, path: Path) -> Path:
        resolved = path.resolve()
        if resolved != self.base_dir and self.base_dir not in resolved.parents:
            raise ValueError("Artifact path escapes base_dir")
        return resolved

    def _write(self, run_id: str, kind: str, data: bytes, ext: str) -> dict[str, Any]:
        if not _SAFE_SEGMENT.fullmatch(run_id) or ".." in run_id:
            raise ValueError(f"Unsafe run_id for artifact path: {run_id!r}")
        if not _SAFE_EXT.fullmatch(ext):
            raise ValueError(f"Unsafe artifact extension: {ext!r}")
        artifact_id = str(uuid.uuid4())
        sha = hashlib.sha256(data).hexdigest()
        run_dir = self._inside_base(self.base_dir / run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        file_path = self._inside_base(run_dir / f"{artifact_id}{ext}")
        tmp = file_path.with_suffix(file_path.suffix + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, file_path)
        return {
            "artifact_id": artifact_id,
            "uri": file_path.as_uri(),
            "sha256": sha,
            "size_bytes": len(data),
            "kind": kind,
        }

    def put_bytes(self, run_id: str, kind: str, data: bytes, ext: str = ".bin") -> dict[str, Any]:
        meta = self._write(run_id, kind, data, ext)
        if self.db_store is not None:
            res = self.db_store.record_artifact(
                artifact_id=meta["artifact_id"], run_id=run_id, kind=kind,
                storage_uri=meta["uri"], sha256=meta["sha256"], size_bytes=meta["size_bytes"],
            )
            if inspect.isawaitable(res):
                res.close()  # type: ignore[union-attr]
                raise TypeError("Async db_store: use 'await aput_bytes(...)'")
        return meta

    async def aput_bytes(self, run_id: str, kind: str, data: bytes, ext: str = ".bin") -> dict[str, Any]:
        meta = self._write(run_id, kind, data, ext)
        if self.db_store is not None:
            res = self.db_store.record_artifact(
                artifact_id=meta["artifact_id"], run_id=run_id, kind=kind,
                storage_uri=meta["uri"], sha256=meta["sha256"], size_bytes=meta["size_bytes"],
            )
            if inspect.isawaitable(res):
                await res
        return meta

    def put_text(self, run_id: str, kind: str, text: str, ext: str = ".txt") -> dict[str, Any]:
        return self.put_bytes(run_id, kind, text.encode("utf-8"), ext=ext)

    def get_bytes(self, uri: str, expected_sha256: str | None = None) -> bytes:
        parsed = urlparse(uri)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ValueError(f"Unsupported artifact URI: {uri}")
        path = self._inside_base(Path(unquote(parsed.path)))
        data = path.read_bytes()
        if expected_sha256 is not None:
            actual = hashlib.sha256(data).hexdigest()
            if actual != expected_sha256:
                raise ValueError(f"Artifact checksum mismatch: expected {expected_sha256}, got {actual}")
        return data
