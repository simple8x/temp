from __future__ import annotations

import json
import uuid
from typing import Any

from hgao.core.contracts import GateStatus, RunStatus, parse_utc

_RUN_FIELDS = {"status", "step_count", "tokens_used", "current_node", "resume_ttl_at", "error_detail", "updated_at", "lease_owner", "lease_expires_at", "heartbeat_at"}


def _json_load(value: Any) -> Any:
    if value is None:
        return None
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _uuid(value: str) -> uuid.UUID:
    """Schema dùng UUID: run_id/gate_id không phải UUID sẽ bị từ chối rõ ràng."""
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError as exc:
        raise ValueError(f"PostgresStore requires UUID ids, got {value!r}") from exc


def _row(rec: Any) -> dict[str, Any] | None:
    if rec is None:
        return None
    d = dict(rec)
    for key in ("run_id", "gate_id", "artifact_id"):
        if key in d and d[key] is not None:
            d[key] = str(d[key])
    for key in ("error_detail", "state_patch", "suspend_payload", "resume_payload"):
        if key in d:
            d[key] = _json_load(d[key])
    return d


class PostgresStore:
    """Adapter production dùng asyncpg (khớp migrations/001_init_postgres.sql).

    Giao diện giống SQLiteStore nhưng mọi method là coroutine; GraphRuntime và
    WatchdogSweeper.asweep() tự await. Cài đặt: pip install -e ".[postgres]".
    Đã kiểm thử tích hợp với PostgreSQL 16 (tests/test_postgres_integration.py, bật bằng HGAO_TEST_PG_DSN).
    """

    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self._pool: Any = None

    async def connect(self) -> None:
        import asyncpg  # type: ignore[import-not-found]  # lazy: chỉ cần khi dùng Postgres

        self._pool = await asyncpg.create_pool(dsn=self.dsn, min_size=self.min_size, max_size=self.max_size)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _p(self) -> Any:
        if self._pool is None:
            raise RuntimeError("PostgresStore.connect() must be awaited before use")
        return self._pool

    async def apply_migrations(self, sql_path: str) -> None:
        from pathlib import Path

        async with self._p().acquire() as conn:
            await conn.execute(Path(sql_path).read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ runs
    async def create_run(
        self,
        run_id: str,
        workflow_name: str,
        budget_steps: int,
        budget_tokens: int,
        current_node: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        async with self._p().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, workflow_name, status, budget_steps, budget_tokens,
                    current_node, idempotency_key
                ) VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                _uuid(run_id), workflow_name, RunStatus.PENDING.value,
                budget_steps, budget_tokens, current_node, idempotency_key,
            )

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        async with self._p().acquire() as conn:
            return _row(await conn.fetchrow("SELECT * FROM workflow_runs WHERE run_id = $1", _uuid(run_id)))

    async def get_run_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        async with self._p().acquire() as conn:
            return _row(await conn.fetchrow("SELECT * FROM workflow_runs WHERE idempotency_key = $1", key))

    async def list_runs_by_status(self, status: RunStatus) -> list[dict[str, Any]]:
        async with self._p().acquire() as conn:
            rows = await conn.fetch("SELECT * FROM workflow_runs WHERE status = $1", RunStatus(status).value)
        return [_row(r) for r in rows]  # type: ignore[misc]

    @staticmethod
    def _set_clause(run_fields: dict[str, Any], start: int) -> tuple[list[str], list[Any]]:
        unknown = set(run_fields) - _RUN_FIELDS
        if unknown:
            raise ValueError(f"Unknown run fields: {sorted(unknown)}")
        upd = run_fields.get("updated_at")
        fields = ["updated_at = $%d" % start]
        values: list[Any] = [parse_utc(upd) if upd else None]
        if upd is None:
            fields = ["updated_at = now()"]
            values = []
        idx = start + len(values)
        for key, val in run_fields.items():
            if key == "updated_at":
                continue
            if key == "status":
                val = RunStatus(val).value
            elif key == "error_detail":
                val = None if val is None else json.dumps(val, ensure_ascii=False)
                fields.append(f"{key} = ${idx}::jsonb")
                values.append(val)
                idx += 1
                continue
            elif key in ("resume_ttl_at", "lease_expires_at", "heartbeat_at") and val is not None:
                val = parse_utc(val)
            fields.append(f"{key} = ${idx}")  # key thuộc allowlist
            values.append(val)
            idx += 1
        return fields, values

    async def _update_run_conn(self, conn: Any, run_id: str, run_fields: dict[str, Any],
                               expect_status: RunStatus | None = None,
                               expect_lease_owner: str | None = None) -> int:
        fields, values = self._set_clause(run_fields, 2)
        sql = f"UPDATE workflow_runs SET {', '.join(fields)} WHERE run_id = $1"
        params: list[Any] = [_uuid(run_id), *values]
        if expect_status is not None:
            params.append(RunStatus(expect_status).value)
            sql += f" AND status = ${len(params)}"
        if expect_lease_owner is not None:
            params.append(expect_lease_owner)
            sql += f" AND lease_owner = ${len(params)} AND lease_expires_at > now()"
        res = await conn.execute(sql, *params)
        return int(res.split()[-1])

    async def _update_run_compat(self, conn: Any, run_id: str, run_fields: dict[str, Any],
                                 expect_lease_owner: str | None = None) -> int:
        # Tương thích ngược: test cũ monkeypatch _update_run_conn với chữ ký 3 tham số.
        if expect_lease_owner is None:
            return await self._update_run_conn(conn, run_id, run_fields)
        try:
            return await self._update_run_conn(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
        except TypeError as exc:
            if "expect_lease_owner" not in str(exc):
                raise
            return await self._update_run_conn(conn, run_id, run_fields)

    async def update_run(self, run_id: str, **run_fields: Any) -> None:
        expect_lease_owner = run_fields.pop("expect_lease_owner", None)
        for _k in ("current_node", "resume_ttl_at", "lease_owner", "lease_expires_at", "heartbeat_at"):
            if run_fields.get(_k, None) is ...:
                run_fields.pop(_k)
        async with self._p().acquire() as conn:
            n = await self._update_run_compat(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} on update_run")

    # ------------------------------------------------------------------ checkpoints
    async def _insert_checkpoint_conn(self, conn: Any, run_id: str, node_name: str,
                                      state_patch: dict[str, Any], is_snapshot: bool,
                                      seq: int | None = None) -> int:
        rid = _uuid(run_id)
        # Khóa dòng run để tính seq tuần tự, tránh va chạm UNIQUE(run_id, seq).
        await conn.execute("SELECT 1 FROM workflow_runs WHERE run_id = $1 FOR UPDATE", rid)
        if seq is None:
            seq = int(await conn.fetchval(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM run_checkpoints WHERE run_id = $1", rid
            ))
        await conn.execute(
            """
            INSERT INTO run_checkpoints (run_id, seq, node_name, state_patch, is_snapshot)
            VALUES ($1, $2, $3, $4::jsonb, $5)
            """,
            rid, seq, node_name, json.dumps(state_patch, ensure_ascii=False), is_snapshot,
        )
        return seq

    async def save_checkpoint(self, run_id: str, seq: int, node_name: str,
                              state_patch: dict[str, Any], is_snapshot: bool = False) -> None:
        async with self._p().acquire() as conn, conn.transaction():
            await self._insert_checkpoint_conn(conn, run_id, node_name, state_patch, is_snapshot, seq=seq)

    async def commit_checkpoint(self, run_id: str, *, node_name: str, state_patch: dict[str, Any],
                                is_snapshot: bool, run_fields: dict[str, Any],
                                expect_lease_owner: str | None = None,
                                outbox: dict[str, Any] | None = None) -> int:
        """Checkpoint + cập nhật run (+ outbox) trong một giao dịch; kiểm lease nếu được truyền."""
        async with self._p().acquire() as conn, conn.transaction():
            seq = await self._insert_checkpoint_conn(conn, run_id, node_name, state_patch, is_snapshot)
            n = await self._update_run_compat(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id}: owner={expect_lease_owner!r} no longer holds it")
            if outbox is not None:
                await self._insert_outbox_conn(conn, run_id, outbox["node_name"], outbox["idempotency_key"], outbox.get("payload") or {})
        return seq

    async def list_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        async with self._p().acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM run_checkpoints WHERE run_id = $1 ORDER BY seq ASC", _uuid(run_id)
            )
        return [_row(r) for r in rows]  # type: ignore[misc]

    async def reconstruct_state(self, run_id: str) -> dict[str, Any]:
        rid = _uuid(run_id)
        async with self._p().acquire() as conn:
            snap = await conn.fetchrow(
                """
                SELECT seq, state_patch FROM run_checkpoints
                WHERE run_id = $1 AND is_snapshot = TRUE
                ORDER BY seq DESC LIMIT 1
                """,
                rid,
            )
            state: dict[str, Any] = dict(_json_load(snap["state_patch"])) if snap else {}
            start_seq = int(snap["seq"]) if snap else -1
            rows = await conn.fetch(
                "SELECT state_patch FROM run_checkpoints WHERE run_id = $1 AND seq > $2 ORDER BY seq ASC",
                rid, start_seq,
            )
        for row in rows:
            state.update(_json_load(row["state_patch"]))
        return state

    # ------------------------------------------------------------------ gates
    async def _insert_gate_conn(self, conn: Any, gate_id: str, run_id: str, node_name: str,
                                suspend_payload: dict[str, Any], expires_at: Any) -> None:
        await conn.execute(
            """
            INSERT INTO action_gates (gate_id, run_id, node_name, status, suspend_payload, expires_at)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6)
            """,
            _uuid(gate_id), _uuid(run_id), node_name, GateStatus.WAITING.value,
            json.dumps(suspend_payload, ensure_ascii=False), parse_utc(expires_at),
        )

    async def create_gate(self, gate_id: str, run_id: str, node_name: str,
                          suspend_payload: dict[str, Any], expires_at: Any) -> None:
        async with self._p().acquire() as conn:
            await self._insert_gate_conn(conn, gate_id, run_id, node_name, suspend_payload, expires_at)

    async def suspend_at_gate(self, run_id: str, *, gate_id: str, node_name: str,
                              suspend_payload: dict[str, Any], expires_at: Any,
                              run_fields: dict[str, Any],
                              expect_lease_owner: str | None = None) -> None:
        async with self._p().acquire() as conn, conn.transaction():
            await self._insert_gate_conn(conn, gate_id, run_id, node_name, suspend_payload, expires_at)
            n = await self._update_run_compat(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} at suspend")

    async def get_gate(self, gate_id: str) -> dict[str, Any] | None:
        try:
            gid = _uuid(gate_id)
        except ValueError:
            return None
        async with self._p().acquire() as conn:
            return _row(await conn.fetchrow("SELECT * FROM action_gates WHERE gate_id = $1", gid))

    async def list_waiting_gates(self) -> list[dict[str, Any]]:
        async with self._p().acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM action_gates WHERE status = $1 ORDER BY created_at ASC", GateStatus.WAITING.value
            )
        return [_row(r) for r in rows]  # type: ignore[misc]

    async def _resolve_gate_conn(self, conn: Any, gate_id: str, status: GateStatus,
                                 resume_payload: dict[str, Any]) -> bool:
        res = await conn.execute(
            """
            UPDATE action_gates
            SET status = $1, resume_payload = $2::jsonb, resolved_at = now()
            WHERE gate_id = $3 AND status = $4
            """,
            GateStatus(status).value, json.dumps(resume_payload, ensure_ascii=False),
            _uuid(gate_id), GateStatus.WAITING.value,
        )
        return res.split()[-1] == "1"

    async def resolve_gate(self, gate_id: str, status: GateStatus, resume_payload: dict[str, Any]) -> bool:
        async with self._p().acquire() as conn:
            return await self._resolve_gate_conn(conn, gate_id, status, resume_payload)

    async def resolve_gate_atomic(self, gate_id: str, status: GateStatus, resume_payload: dict[str, Any], *,
                                  run_id: str, run_fields: dict[str, Any],
                                  checkpoint: dict[str, Any] | None = None,
                                  expect_run_status: RunStatus | None = None,
                                  expect_lease_owner: str | None = None) -> bool:
        async with self._p().acquire() as conn, conn.transaction():
            if not await self._resolve_gate_conn(conn, gate_id, status, resume_payload):
                return False
            if checkpoint is not None:
                await self._insert_checkpoint_conn(conn, run_id, checkpoint["node_name"],
                                                   checkpoint["state_patch"], bool(checkpoint.get("is_snapshot")))
            n = await self._update_run_compat(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} while resolving gate")
        return True

    # ------------------------------------------------------------------ artifacts
    async def record_artifact(self, artifact_id: str, run_id: str, kind: str, storage_uri: str,
                              sha256: str, size_bytes: int) -> None:
        async with self._p().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO run_artifacts (artifact_id, run_id, kind, storage_uri, sha256, size_bytes)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                _uuid(artifact_id), _uuid(run_id), kind, storage_uri, sha256, size_bytes,
            )


    # ------------------------------------------------------------------ lease / heartbeat (v1.1.0)
    async def acquire_lease(self, run_id: str, owner: str, ttl_sec: int = 30,
                            now: Any = None) -> bool:
        """Nhận lease nếu chưa có chủ hoặc đã hết hạn (CAS theo lease_expires_at)."""
        from datetime import datetime, timedelta, timezone

        ts = now or datetime.now(timezone.utc)
        async with self._p().acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT lease_owner, lease_expires_at FROM workflow_runs WHERE run_id = $1 FOR UPDATE", _uuid(run_id)
            )
            if row is None:
                return False
            cur_owner, cur_exp = row["lease_owner"], row["lease_expires_at"]
            if cur_owner is not None and (cur_exp is None or parse_utc(cur_exp) > ts):
                return False
            await conn.execute(
                "UPDATE workflow_runs SET lease_owner = $1, lease_expires_at = $2, heartbeat_at = $3, updated_at = now() WHERE run_id = $4",
                owner, ts + timedelta(seconds=ttl_sec), ts, _uuid(run_id),
            )
            return True

    async def renew_lease(self, run_id: str, owner: str, ttl_sec: int = 30, now: Any = None) -> bool:
        from datetime import datetime, timedelta, timezone

        ts = now or datetime.now(timezone.utc)
        async with self._p().acquire() as conn:
            res = await conn.execute(
                "UPDATE workflow_runs SET lease_expires_at = $1, heartbeat_at = $2, updated_at = now() WHERE run_id = $3 AND lease_owner = $4 AND lease_expires_at > $5",
                ts + timedelta(seconds=ttl_sec), ts, _uuid(run_id), owner, ts,
            )
        return res.split()[-1] == "1"

    async def release_lease(self, run_id: str, owner: str) -> bool:
        async with self._p().acquire() as conn:
            res = await conn.execute(
                "UPDATE workflow_runs SET lease_owner = NULL, lease_expires_at = NULL WHERE run_id = $1 AND lease_owner = $2",
                _uuid(run_id), owner,
            )
        return res.split()[-1] == "1"

    async def lease_expired(self, run_id: str, now: Any = None) -> bool:
        from datetime import datetime, timezone

        ts = now or datetime.now(timezone.utc)
        async with self._p().acquire() as conn:
            val = await conn.fetchval("SELECT lease_expires_at FROM workflow_runs WHERE run_id = $1", _uuid(run_id))
        return val is None or parse_utc(val) <= ts

    # ------------------------------------------------------------------ transactional outbox (v1.1.0)
    async def _insert_outbox_conn(self, conn: Any, run_id: str, node_name: str,
                                  idempotency_key: str, payload: dict[str, Any]) -> str:
        oid = uuid.uuid4()
        await conn.execute(
            """
            INSERT INTO run_outbox (outbox_id, run_id, node_name, idempotency_key, payload)
            VALUES ($1, $2, $3, $4, $5::jsonb) ON CONFLICT (run_id, idempotency_key) DO NOTHING
            """,
            oid, _uuid(run_id), node_name, idempotency_key, json.dumps(payload, ensure_ascii=False),
        )
        return str(oid)

    async def enqueue_outbox(self, run_id: str, node_name: str, idempotency_key: str,
                             payload: dict[str, Any]) -> str:
        async with self._p().acquire() as conn:
            return await self._insert_outbox_conn(conn, run_id, node_name, idempotency_key, payload)

    async def claim_outbox(self, limit: int = 100, lease_sec: int = 60) -> list[dict[str, Any]]:
        """Claim PENDING hoặc reclaim IN_FLIGHT hết hạn; claim_token fence worker cũ."""
        if limit < 1 or lease_sec < 1:
            raise ValueError("limit and lease_sec must be >= 1")
        token = str(uuid.uuid4())
        async with self._p().acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """
                UPDATE run_outbox
                SET status = 'IN_FLIGHT', attempts = attempts + 1,
                    claim_token = $2, updated_at = now()
                WHERE outbox_id IN (
                    SELECT outbox_id FROM run_outbox
                    WHERE status = 'PENDING'
                       OR (status = 'IN_FLIGHT'
                           AND updated_at <= now() - ($3 * interval '1 second'))
                    ORDER BY created_at ASC LIMIT $1 FOR UPDATE SKIP LOCKED
                )
                RETURNING *
                """,
                limit, token, lease_sec,
            )
        return [_row(r) for r in rows]  # type: ignore[misc]

    async def mark_outbox_done(self, outbox_id: str, claim_token: str) -> bool:
        async with self._p().acquire() as conn:
            res = await conn.execute(
                """UPDATE run_outbox SET status = 'DONE', claim_token = NULL, updated_at = now()
                   WHERE outbox_id = $1 AND status = 'IN_FLIGHT' AND claim_token = $2""",
                _uuid(outbox_id), claim_token,
            )
        return res.split()[-1] == "1"

    async def mark_outbox_failed(self, outbox_id: str, error: str, claim_token: str) -> bool:
        async with self._p().acquire() as conn:
            res = await conn.execute(
                """UPDATE run_outbox SET status = 'PENDING', claim_token = NULL,
                   last_error = $1, updated_at = now()
                   WHERE outbox_id = $2 AND status = 'IN_FLIGHT' AND claim_token = $3""",
                str(error)[:500], _uuid(outbox_id), claim_token,
            )
        return res.split()[-1] == "1"

    async def list_outbox(self, run_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        async with self._p().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM run_outbox
                WHERE ($1::uuid IS NULL OR run_id = $1) AND ($2::text IS NULL OR status = $2)
                ORDER BY created_at ASC
                """,
                _uuid(run_id) if run_id else None, status,
            )
        return [_row(r) for r in rows]  # type: ignore[misc]

