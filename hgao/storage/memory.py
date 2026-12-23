from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hgao.core.contracts import parse_utc


class SQLiteMemoryStore:
    """Bộ nhớ dài hạn (LongTermMemory) tách khỏi ExecutionState, có TTL hết hạn.

    v1.1.0: bổ sung cột `created_at` cho khớp migration Postgres
    (v1.0.1 thiếu cột này). DB cũ tự được migrate khi mở (ALTER TABLE + backfill).
    """

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS long_term_memory (
                memory_id   TEXT PRIMARY KEY,
                scope_id    TEXT NOT NULL,
                category    TEXT NOT NULL,
                content     TEXT NOT NULL,
                metadata    TEXT NOT NULL DEFAULT '{}',
                expires_at  TEXT,
                created_at  TEXT NOT NULL DEFAULT '',
                updated_at  TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ltm_scope ON long_term_memory (scope_id, category);
            """
        )
        # Migrate DB tạo bởi v1.0.x (chưa có created_at).
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(long_term_memory)")}
        if "created_at" not in cols:
            self.conn.execute("ALTER TABLE long_term_memory ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            self.conn.execute("UPDATE long_term_memory SET created_at = updated_at WHERE created_at = ''")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def put(
        self,
        scope_id: str,
        category: str,
        content: str,
        *,
        ttl_sec: int | None = None,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> str:
        ts = now or datetime.now(timezone.utc)
        expires_at = (ts + timedelta(seconds=ttl_sec)).isoformat() if ttl_sec is not None else None
        mid = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO long_term_memory (memory_id, scope_id, category, content, metadata, expires_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (mid, scope_id, category, content, json.dumps(metadata or {}, ensure_ascii=False),
             expires_at, ts.isoformat(), ts.isoformat()),
        )
        self.conn.commit()
        return mid

    def recall(
        self,
        scope_id: str,
        category: str | None = None,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        ts = now or datetime.now(timezone.utc)
        if category:
            rows = self.conn.execute(
                "SELECT * FROM long_term_memory WHERE scope_id = ? AND category = ? ORDER BY updated_at DESC",
                (scope_id, category),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM long_term_memory WHERE scope_id = ? ORDER BY updated_at DESC",
                (scope_id,),
            ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            exp = r["expires_at"]
            if exp and ts >= parse_utc(exp):
                continue
            d = dict(r)
            d["metadata"] = json.loads(d["metadata"])
            results.append(d)
        return results

    def prune_expired(self, now: datetime | None = None) -> int:
        ts = now or datetime.now(timezone.utc)
        rows = self.conn.execute(
            "SELECT memory_id, expires_at FROM long_term_memory WHERE expires_at IS NOT NULL"
        ).fetchall()
        expired_ids = [
            r["memory_id"] for r in rows if ts >= parse_utc(r["expires_at"])
        ]
        if expired_ids:
            self.conn.executemany(
                "DELETE FROM long_term_memory WHERE memory_id = ?",
                [(i,) for i in expired_ids],
            )
            self.conn.commit()
        return len(expired_ids)
