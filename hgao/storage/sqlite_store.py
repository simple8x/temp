from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hgao.core.contracts import GateStatus, RunStatus, parse_utc


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    """Backend bền vững chạy cục bộ (delta checkpointing + snapshot + action gates)."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: tự quản lý giao dịch (BEGIN IMMEDIATE) cho các thao tác nguyên tử.
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL;")
            self.conn.execute("PRAGMA busy_timeout = 30000;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS workflow_runs (
                run_id          TEXT PRIMARY KEY,
                workflow_name   TEXT NOT NULL,
                status          TEXT NOT NULL,
                step_count      INTEGER NOT NULL DEFAULT 0,
                tokens_used     INTEGER NOT NULL DEFAULT 0,
                budget_steps    INTEGER NOT NULL,
                budget_tokens   INTEGER NOT NULL,
                idempotency_key TEXT UNIQUE,
                current_node    TEXT,
                resume_ttl_at   TEXT,
                error_detail    TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                lease_owner     TEXT,
                lease_expires_at TEXT,
                heartbeat_at    TEXT
            );

            CREATE TABLE IF NOT EXISTS run_checkpoints (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id          TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                seq             INTEGER NOT NULL,
                node_name       TEXT NOT NULL,
                state_patch     TEXT NOT NULL,
                is_snapshot     INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL,
                UNIQUE (run_id, seq)
            );

            CREATE TABLE IF NOT EXISTS run_artifacts (
                artifact_id     TEXT PRIMARY KEY,
                run_id          TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                kind            TEXT NOT NULL,
                storage_uri     TEXT NOT NULL,
                sha256          TEXT NOT NULL,
                size_bytes      INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS action_gates (
                gate_id         TEXT PRIMARY KEY,
                run_id          TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                node_name       TEXT NOT NULL,
                status          TEXT NOT NULL,
                suspend_payload TEXT NOT NULL,
                resume_payload  TEXT,
                expires_at      TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                resolved_at     TEXT
            );

            CREATE TABLE IF NOT EXISTS run_outbox (
                outbox_id   TEXT PRIMARY KEY,
                run_id      TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                node_name   TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload     TEXT NOT NULL,
                status      TEXT NOT NULL DEFAULT 'PENDING',
                attempts    INTEGER NOT NULL DEFAULT 0,
                last_error  TEXT,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                claim_token TEXT,
                UNIQUE (run_id, idempotency_key)
            );
            """
        )
        # Migrate DB v1.0.x: bo sung cot lease neu chua co.
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(workflow_runs)")}
        for col in ("lease_owner", "lease_expires_at", "heartbeat_at"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE workflow_runs ADD COLUMN {col} TEXT")
        outbox_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(run_outbox)")}
        if "claim_token" not in outbox_cols:
            self.conn.execute("ALTER TABLE run_outbox ADD COLUMN claim_token TEXT")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def _tx(self):
        """Giao dịch ghi nguyên tử; BEGIN IMMEDIATE khóa ghi ngay để chống race giữa process."""
        if self.conn.in_transaction:
            yield self.conn
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    @staticmethod
    def _run_set_clause(run_fields: dict[str, Any]) -> tuple[list[str], list[Any]]:
        allowed = {"status", "step_count", "tokens_used", "current_node", "resume_ttl_at", "error_detail", "updated_at", "lease_owner", "lease_expires_at", "heartbeat_at"}
        unknown = set(run_fields) - allowed
        if unknown:
            raise ValueError(f"Unknown run fields: {sorted(unknown)}")
        fields = ["updated_at = ?"]
        values: list[Any] = [run_fields.get("updated_at") or _utc_now()]
        for key, val in run_fields.items():
            if key == "updated_at":
                continue
            if key == "status":
                val = RunStatus(val).value
            elif key == "error_detail":
                val = None if val is None else json.dumps(val, ensure_ascii=False)
            fields.append(f"{key} = ?")  # key đã nằm trong allowlist -> không SQL injection
            values.append(val)
        return fields, values

    def create_run(
        self,
        run_id: str,
        workflow_name: str,
        budget_steps: int,
        budget_tokens: int,
        current_node: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        now = _utc_now()
        self.conn.execute(
            """
            INSERT INTO workflow_runs (
                run_id, workflow_name, status, step_count, tokens_used,
                budget_steps, budget_tokens, idempotency_key, current_node,
                created_at, updated_at
            ) VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                workflow_name,
                RunStatus.PENDING.value,
                budget_steps,
                budget_tokens,
                idempotency_key,
                current_node,
                now,
                now,
            ),
        )
        self.conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("error_detail"):
            d["error_detail"] = json.loads(d["error_detail"])
        return d

    def list_runs_by_status(self, status: RunStatus) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM workflow_runs WHERE status = ?", (status.value,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("error_detail"):
                d["error_detail"] = json.loads(d["error_detail"])
            out.append(d)
        return out

    def update_run(
        self,
        run_id: str,
        *,
        status: RunStatus | None = None,
        step_count: int | None = None,
        tokens_used: int | None = None,
        current_node: str | None = ...,  # type: ignore[assignment]
        resume_ttl_at: str | None = ...,  # type: ignore[assignment]
        error_detail: dict[str, Any] | None = None,
        updated_at: str | None = None,
        lease_owner: str | None = ...,
        lease_expires_at: str | None = ...,
        heartbeat_at: str | None = ...,
        expect_lease_owner: str | None = None,
    ) -> None:
        run_fields: dict[str, Any] = {}
        if status is not None:
            run_fields["status"] = status
        if step_count is not None:
            run_fields["step_count"] = step_count
        if tokens_used is not None:
            run_fields["tokens_used"] = tokens_used
        if current_node is not ...:
            run_fields["current_node"] = current_node
        if resume_ttl_at is not ...:
            run_fields["resume_ttl_at"] = resume_ttl_at
        if error_detail is not None:
            run_fields["error_detail"] = error_detail
        if updated_at is not None:
            run_fields["updated_at"] = updated_at
        if lease_owner is not ...:
            run_fields["lease_owner"] = lease_owner
        if lease_expires_at is not ...:
            run_fields["lease_expires_at"] = lease_expires_at
        if heartbeat_at is not ...:
            run_fields["heartbeat_at"] = heartbeat_at
        with self._tx() as conn:
            n = self._call_update_run_tx(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} on update_run")

    def _call_update_run_tx(self, conn: sqlite3.Connection, run_id: str, run_fields: dict[str, Any],
                            expect_status: RunStatus | None = None,
                            expect_lease_owner: str | None = None) -> int:
        # Tương thích ngược: test cũ monkeypatch _update_run_tx với chữ ký cũ (chưa có lease).
        if expect_lease_owner is None and expect_status is None:
            try:
                return self._update_run_tx(conn, run_id, run_fields)
            except TypeError:
                return self._update_run_tx(conn, run_id, run_fields, expect_status=expect_status,
                                           expect_lease_owner=expect_lease_owner)
        try:
            return self._update_run_tx(conn, run_id, run_fields, expect_status=expect_status,
                                       expect_lease_owner=expect_lease_owner)
        except TypeError as exc:
            if "expect_lease_owner" not in str(exc) and "unexpected keyword" not in str(exc):
                raise
            return self._update_run_tx(conn, run_id, run_fields, expect_status=expect_status)

    def _update_run_tx(self, conn: sqlite3.Connection, run_id: str, run_fields: dict[str, Any],
                       expect_status: RunStatus | None = None,
                       expect_lease_owner: str | None = None) -> int:
        fields, values = self._run_set_clause(run_fields)
        sql = f"UPDATE workflow_runs SET {', '.join(fields)} WHERE run_id = ?"
        values.append(run_id)
        if expect_status is not None:
            sql += " AND status = ?"
            values.append(RunStatus(expect_status).value)
        if expect_lease_owner is not None:
            sql += " AND lease_owner = ? AND lease_expires_at > ?"
            values.extend([expect_lease_owner, _utc_now()])
        return conn.execute(sql, values).rowcount

    def get_run_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT run_id FROM workflow_runs WHERE idempotency_key = ?", (key,)
        ).fetchone()
        return self.get_run(row["run_id"]) if row else None

    def _insert_checkpoint_tx(self, conn: sqlite3.Connection, run_id: str, node_name: str,
                              state_patch: dict[str, Any], is_snapshot: bool, seq: int | None = None) -> int:
        if seq is None:
            seq = int(conn.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM run_checkpoints WHERE run_id = ?", (run_id,)
            ).fetchone()[0])
        conn.execute(
            """
            INSERT INTO run_checkpoints (run_id, seq, node_name, state_patch, is_snapshot, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, seq, node_name, json.dumps(state_patch, ensure_ascii=False),
             1 if is_snapshot else 0, _utc_now()),
        )
        return seq

    def commit_checkpoint(
        self,
        run_id: str,
        *,
        node_name: str,
        state_patch: dict[str, Any],
        is_snapshot: bool,
        run_fields: dict[str, Any],
        expect_lease_owner: str | None = None,
        outbox: dict[str, Any] | None = None,
    ) -> int:
        """Checkpoint + cập nhật run (+ ghi outbox) trong MỘT giao dịch.

        Nếu `expect_lease_owner` được truyền mà lease không còn khớp -> raise
        RuntimeError và toàn bộ giao dịch rollback (worker đã mất quyền ghi).
        `outbox` = {node_name, idempotency_key, payload} ghi cùng giao dịch với checkpoint.
        """
        with self._tx() as conn:
            seq = self._insert_checkpoint_tx(conn, run_id, node_name, state_patch, is_snapshot)
            n = self._call_update_run_tx(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id}: owner={expect_lease_owner!r} no longer holds it")
            if outbox is not None:
                self._insert_outbox_tx(conn, run_id, outbox["node_name"], outbox["idempotency_key"], outbox.get("payload") or {})
        return seq

    def suspend_at_gate(
        self,
        run_id: str,
        *,
        gate_id: str,
        node_name: str,
        suspend_payload: dict[str, Any],
        expires_at: str,
        run_fields: dict[str, Any],
        expect_lease_owner: str | None = None,
    ) -> None:
        with self._tx() as conn:
            self._insert_gate_tx(conn, gate_id, run_id, node_name, suspend_payload, expires_at)
            n = self._call_update_run_tx(conn, run_id, run_fields, expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} at suspend")

    def resolve_gate_atomic(
        self,
        gate_id: str,
        status: GateStatus,
        resume_payload: dict[str, Any],
        *,
        run_id: str,
        run_fields: dict[str, Any],
        checkpoint: dict[str, Any] | None = None,
        expect_run_status: RunStatus | None = None,
        expect_lease_owner: str | None = None,
    ) -> bool:
        """Chỉ gate còn WAITING mới được resolve (compare-and-set). Trả False nếu thua race."""
        with self._tx() as conn:
            if not self._resolve_gate_tx(conn, gate_id, status, resume_payload):
                return False
            if checkpoint is not None:
                self._insert_checkpoint_tx(conn, run_id, checkpoint["node_name"],
                                           checkpoint["state_patch"], bool(checkpoint.get("is_snapshot")))
            n = self._call_update_run_tx(conn, run_id, run_fields, expect_status=expect_run_status,
                                         expect_lease_owner=expect_lease_owner)
            if expect_lease_owner is not None and n != 1:
                raise RuntimeError(f"Lease lost for run {run_id} while resolving gate")
        return True

    def save_checkpoint(
        self,
        run_id: str,
        seq: int,
        node_name: str,
        state_patch: dict[str, Any],
        is_snapshot: bool = False,
    ) -> None:
        with self._tx() as conn:
            self._insert_checkpoint_tx(conn, run_id, node_name, state_patch, is_snapshot, seq=seq)

    def list_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM run_checkpoints WHERE run_id = ? ORDER BY seq ASC",
            (run_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["state_patch"] = json.loads(d["state_patch"])
            d["is_snapshot"] = bool(d["is_snapshot"])
            out.append(d)
        return out

    def reconstruct_state(self, run_id: str) -> dict[str, Any]:
        """Khôi phục state từ snapshot gần nhất + replay các delta patch phía sau."""
        snap = self.conn.execute(
            """
            SELECT seq, state_patch FROM run_checkpoints
            WHERE run_id = ? AND is_snapshot = 1
            ORDER BY seq DESC LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if snap:
            state: dict[str, Any] = json.loads(snap["state_patch"])
            start_seq = int(snap["seq"])
        else:
            state = {}
            start_seq = -1

        deltas = self.conn.execute(
            """
            SELECT state_patch FROM run_checkpoints
            WHERE run_id = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (run_id, start_seq),
        ).fetchall()
        for d in deltas:
            patch = json.loads(d["state_patch"])
            state.update(patch)
        return state

    def _insert_gate_tx(self, conn: sqlite3.Connection, gate_id: str, run_id: str, node_name: str,
                        suspend_payload: dict[str, Any], expires_at: str) -> None:
        conn.execute(
            """
            INSERT INTO action_gates (
                gate_id, run_id, node_name, status, suspend_payload, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (gate_id, run_id, node_name, GateStatus.WAITING.value,
             json.dumps(suspend_payload, ensure_ascii=False), expires_at, _utc_now()),
        )

    def create_gate(
        self,
        gate_id: str,
        run_id: str,
        node_name: str,
        suspend_payload: dict[str, Any],
        expires_at: str,
    ) -> None:
        with self._tx() as conn:
            self._insert_gate_tx(conn, gate_id, run_id, node_name, suspend_payload, expires_at)

    def get_gate(self, gate_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM action_gates WHERE gate_id = ?", (gate_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["suspend_payload"] = json.loads(d["suspend_payload"])
        if d.get("resume_payload"):
            d["resume_payload"] = json.loads(d["resume_payload"])
        return d

    def list_waiting_gates(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM action_gates WHERE status = ? ORDER BY created_at ASC",
            (GateStatus.WAITING.value,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["suspend_payload"] = json.loads(d["suspend_payload"])
            out.append(d)
        return out

    def _resolve_gate_tx(self, conn: sqlite3.Connection, gate_id: str, status: GateStatus,
                         resume_payload: dict[str, Any]) -> bool:
        cur = conn.execute(
            """
            UPDATE action_gates
            SET status = ?, resume_payload = ?, resolved_at = ?
            WHERE gate_id = ? AND status = ?
            """,
            (GateStatus(status).value, json.dumps(resume_payload, ensure_ascii=False), _utc_now(),
             gate_id, GateStatus.WAITING.value),
        )
        return cur.rowcount == 1

    def resolve_gate(
        self,
        gate_id: str,
        status: GateStatus,
        resume_payload: dict[str, Any],
    ) -> bool:
        """Compare-and-set: chỉ resolve gate đang WAITING. Trả True nếu thành công."""
        with self._tx() as conn:
            return self._resolve_gate_tx(conn, gate_id, status, resume_payload)

    def record_artifact(
        self,
        artifact_id: str,
        run_id: str,
        kind: str,
        storage_uri: str,
        sha256: str,
        size_bytes: int,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO run_artifacts (artifact_id, run_id, kind, storage_uri, sha256, size_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (artifact_id, run_id, kind, storage_uri, sha256, size_bytes, _utc_now()),
        )

    # ------------------------------------------------------------------ lease / heartbeat (v1.1.0)
    def acquire_lease(self, run_id: str, owner: str, ttl_sec: int = 30,
                      now: datetime | None = None) -> bool:
        """Nhận lease nếu chưa có chủ hoặc lease đã hết hạn (CAS). Trả True nếu nhận được."""
        ts = now or datetime.now(timezone.utc)
        exp = (ts + timedelta(seconds=ttl_sec)).isoformat()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT lease_owner, lease_expires_at FROM workflow_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return False
            cur_owner, cur_exp = row["lease_owner"], row["lease_expires_at"]
            if cur_owner is not None and (cur_exp is None or parse_utc(cur_exp) > ts):
                return False
            conn.execute(
                "UPDATE workflow_runs SET lease_owner = ?, lease_expires_at = ?, heartbeat_at = ?, updated_at = ? WHERE run_id = ?",
                (owner, exp, ts.isoformat(), ts.isoformat(), run_id),
            )
            return True

    def renew_lease(self, run_id: str, owner: str, ttl_sec: int = 30,
                    now: datetime | None = None) -> bool:
        """Gia hạn lease (heartbeat). False nếu không còn là chủ lease."""
        ts = now or datetime.now(timezone.utc)
        exp = (ts + timedelta(seconds=ttl_sec)).isoformat()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE workflow_runs SET lease_expires_at = ?, heartbeat_at = ?, updated_at = ? WHERE run_id = ? AND lease_owner = ? AND lease_expires_at > ?",
                (exp, ts.isoformat(), ts.isoformat(), run_id, owner, ts.isoformat()),
            )
            return cur.rowcount == 1

    def release_lease(self, run_id: str, owner: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE workflow_runs SET lease_owner = NULL, lease_expires_at = NULL WHERE run_id = ? AND lease_owner = ?",
                (run_id, owner),
            )
            return cur.rowcount == 1

    def lease_expired(self, run_id: str, now: datetime | None = None) -> bool:
        ts = now or datetime.now(timezone.utc)
        row = self.conn.execute(
            "SELECT lease_expires_at FROM workflow_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None or not row["lease_expires_at"]:
            return True
        return parse_utc(row["lease_expires_at"]) <= ts

    # ------------------------------------------------------------------ transactional outbox (v1.1.0)
    def _insert_outbox_tx(self, conn: sqlite3.Connection, run_id: str, node_name: str,
                          idempotency_key: str, payload: dict[str, Any]) -> str:
        import uuid as _uuid

        oid = str(_uuid.uuid4())
        conn.execute(
            """
            INSERT OR IGNORE INTO run_outbox (outbox_id, run_id, node_name, idempotency_key, payload, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (oid, run_id, node_name, idempotency_key, json.dumps(payload, ensure_ascii=False),
             _utc_now(), _utc_now()),
        )
        return oid

    def enqueue_outbox(self, run_id: str, node_name: str, idempotency_key: str,
                       payload: dict[str, Any]) -> str:
        with self._tx() as conn:
            return self._insert_outbox_tx(conn, run_id, node_name, idempotency_key, payload)

    def claim_outbox(self, limit: int = 100, lease_sec: int = 60) -> list[dict[str, Any]]:
        """Claim PENDING hoặc reclaim IN_FLIGHT đã hết hạn; token fencing chống worker cũ."""
        if limit < 1 or lease_sec < 1:
            raise ValueError("limit and lease_sec must be >= 1")
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        stale_before = (now - timedelta(seconds=lease_sec)).isoformat()
        with self._tx() as conn:
            rows = conn.execute(
                """
                SELECT * FROM run_outbox
                WHERE status = 'PENDING'
                   OR (status = 'IN_FLIGHT' AND julianday(updated_at) <= julianday(?))
                ORDER BY created_at ASC LIMIT ?
                """,
                (stale_before, limit),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                token = str(uuid.uuid4())
                conn.execute(
                    """UPDATE run_outbox
                       SET status = 'IN_FLIGHT', attempts = attempts + 1,
                           claim_token = ?, updated_at = ?
                       WHERE outbox_id = ?""",
                    (token, now_text, d["outbox_id"]),
                )
                d["payload"] = json.loads(d["payload"])
                d["status"] = "IN_FLIGHT"
                d["attempts"] = int(d["attempts"]) + 1
                d["updated_at"] = now_text
                d["claim_token"] = token
                out.append(d)
            return out

    def mark_outbox_done(self, outbox_id: str, claim_token: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                """UPDATE run_outbox SET status = 'DONE', claim_token = NULL, updated_at = ?
                   WHERE outbox_id = ? AND status = 'IN_FLIGHT' AND claim_token = ?""",
                (_utc_now(), outbox_id, claim_token),
            )
            return cur.rowcount == 1

    def mark_outbox_failed(self, outbox_id: str, error: str, claim_token: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                """UPDATE run_outbox SET status = 'PENDING', claim_token = NULL,
                   last_error = ?, updated_at = ?
                   WHERE outbox_id = ? AND status = 'IN_FLIGHT' AND claim_token = ?""",
                (str(error)[:500], _utc_now(), outbox_id, claim_token),
            )
            return cur.rowcount == 1

    def list_outbox(self, run_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM run_outbox"
        conds, args = [], []
        if run_id is not None:
            conds.append("run_id = ?"); args.append(run_id)
        if status is not None:
            conds.append("status = ?"); args.append(status)
        if conds:
            q += " WHERE " + " AND ".join(conds)
        q += " ORDER BY created_at ASC"
        out = []
        for r in self.conn.execute(q, args).fetchall():
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

