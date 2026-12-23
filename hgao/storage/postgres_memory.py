from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _meta(value: Any) -> Any:
    if value is None:
        return {}
    return json.loads(value) if isinstance(value, (str, bytes)) else value


class PostgresMemoryStore:
    """LongTermMemory trên PostgreSQL (bảng `long_term_memory`, xem migrations/001).

    Async như PostgresStore: `await st.connect()`, `await st.put(...)`,
    `await st.recall(...)`, `await st.prune_expired()`. Cài đặt: pip install -e ".[postgres]".
    Trả dict cùng hình dạng với SQLiteMemoryStore (metadata đã parse, thời gian dạng ISO string).
    """

    def __init__(self, dsn: str = "", *, pool: Any = None, min_size: int = 1, max_size: int = 10) -> None:
        self.dsn = dsn
        self._pool = pool
        self.min_size = min_size
        self.max_size = max_size
        self._owns_pool = pool is None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        import asyncpg  # lazy

        if not self.dsn:
            raise ValueError("PostgresMemoryStore requires a DSN (or an existing pool)")
        self._pool = await asyncpg.create_pool(dsn=self.dsn, min_size=self.min_size, max_size=self.max_size)

    async def close(self) -> None:
        if self._owns_pool and self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _p(self) -> Any:
        if self._pool is None:
            raise RuntimeError("PostgresMemoryStore.connect() must be awaited before use (or pass pool=...)")
        return self._pool

    @staticmethod
    def _row(rec: Any) -> dict[str, Any]:
        d = dict(rec)
        d["memory_id"] = str(d["memory_id"])
        d["metadata"] = _meta(d.get("metadata"))
        for k in ("expires_at", "created_at", "updated_at"):
            if k in d:
                d[k] = _iso(d[k])
        return d

    async def put(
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
        expires_at = (ts + timedelta(seconds=ttl_sec)) if ttl_sec is not None else None
        mid = uuid.uuid4()
        async with self._p().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO long_term_memory (memory_id, scope_id, category, content, metadata, expires_at, created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8)
                """,
                mid, scope_id, category, content,
                json.dumps(metadata or {}, ensure_ascii=False), expires_at, ts, ts,
            )
        return str(mid)

    async def recall(
        self,
        scope_id: str,
        category: str | None = None,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        ts = now or datetime.now(timezone.utc)
        async with self._p().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM long_term_memory
                WHERE scope_id = $1
                  AND ($2::text IS NULL OR category = $2)
                  AND (expires_at IS NULL OR expires_at > $3)
                ORDER BY updated_at DESC
                """,
                scope_id, category, ts,
            )
        return [self._row(r) for r in rows]

    async def prune_expired(self, now: datetime | None = None) -> int:
        ts = now or datetime.now(timezone.utc)
        async with self._p().acquire() as conn:
            res = await conn.execute(
                "DELETE FROM long_term_memory WHERE expires_at IS NOT NULL AND expires_at <= $1", ts
            )
        return int(str(res).split()[-1])
