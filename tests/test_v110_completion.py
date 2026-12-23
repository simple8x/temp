"""Test cho các hạng mục còn UNKNOWN ở v1.0.1, nay đã hoàn thiện ở v1.1.0:

- Lease/heartbeat: hai worker không cùng chạy một run; mất lease -> LeaseLost.
- Transactional outbox: side-effect được giao ít nhất một lần kể cả sau crash.
- HGAOSettings đọc toàn bộ biến HGAO_*.
- ProgressiveToolRegistry.validate theo JSON Schema.
- SQLiteMemoryStore có cột created_at (khớp migration) + tự migrate DB cũ.
- PostgresMemoryStore trên PostgreSQL thật (bỏ qua nếu không có HGAO_TEST_PG_DSN).
- SubprocessSandbox.network_isolated phản ánh đúng khả năng unshare của máy.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from hgao.adapters.mcp_pool import ProgressiveToolRegistry, ToolArgumentError, ToolSpec
from hgao.adapters.sandbox import SubprocessSandbox
from hgao.config import HGAOSettings
from hgao.core.contracts import LeaseLost, NodeSpec, RunContext, RunStatus
from hgao.core.runtime import GraphRuntime, OutboxDispatcher
from hgao.core.watchdog import WatchdogSweeper
from hgao.storage.memory import SQLiteMemoryStore
from hgao.storage.sqlite_store import SQLiteStore

DSN = os.environ.get("HGAO_TEST_PG_DSN")


class S(BaseModel):
    value: int = 0


class Approval(BaseModel):
    reviewer: str


class Crash(BaseException):
    pass


def run(coro):
    return asyncio.run(coro)


class TestLeaseHeartbeat(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.db = Path(self.tmp) / "t.db"

    def _runtime(self, store, worker_id, ttl=30, fn=None, calls=None):
        async def default_fn(ctx: RunContext, inp: S) -> S:
            if calls is not None:
                calls.append(ctx.idempotency_key)
            return S(value=inp.value + 1)

        nodes = {"a": NodeSpec("a", S, S, fn or default_fn)}
        return GraphRuntime("wf", nodes, {"a": lambda _: None}, store,
                            worker_id=worker_id, lease_ttl_sec=ttl)

    def test_two_workers_cannot_run_same_run_concurrently(self) -> None:
        store = SQLiteStore(self.db)
        calls: list = []
        gate = asyncio.Event()

        async def slow(ctx: RunContext, inp: S) -> S:
            calls.append("slow")
            await asyncio.sleep(0.4)
            return S(value=1)

        rt1 = self._runtime(store, "w1", fn=slow)
        rt2 = self._runtime(store, "w2", fn=slow)

        async def go():
            t1 = asyncio.create_task(rt1.start("a", {}, run_id="r-race"))
            await asyncio.sleep(0.15)  # w1 đang giữ lease và chạy node
            with self.assertRaises(LeaseLost):
                await rt2.resume_run("r-race")  # w2 không giành được lease
            return await t1

        res = run(go())
        self.assertEqual(res.status, RunStatus.COMPLETED)
        self.assertEqual(calls, ["slow"])  # node chỉ chạy một lần
        store.close()

    def test_same_worker_id_cannot_reenter_active_lease(self) -> None:
        store = SQLiteStore(self.db)

        async def slow(ctx: RunContext, inp: S) -> S:
            await asyncio.sleep(0.35)
            return S(value=1)

        rt1 = self._runtime(store, "shared-worker", fn=slow)
        rt2 = self._runtime(store, "shared-worker", fn=slow)

        async def go():
            task = asyncio.create_task(rt1.start("a", {}, run_id="r-same-owner"))
            await asyncio.sleep(0.10)
            with self.assertRaises(LeaseLost):
                await rt2.resume_run("r-same-owner")
            return await task

        result = run(go())
        self.assertEqual(result.status, RunStatus.COMPLETED)
        store.close()

    def test_lease_takeover_after_expiry(self) -> None:
        store = SQLiteStore(self.db)
        store.create_run("r-old", "wf", 10, 1000, current_node="a")
        store.save_checkpoint("r-old", 0, "__init__", {"value": 5}, is_snapshot=True)
        store.update_run("r-old", status=RunStatus.RUNNING, step_count=0)
        # Lease của worker đã chết, đã hết hạn
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        store.update_run("r-old", lease_owner="dead-worker", lease_expires_at=past)
        store.close()

        store2 = SQLiteStore(self.db)
        calls: list = []
        rt = self._runtime(store2, "w2", fn=None, calls=calls)
        res = run(rt.resume_run("r-old"))
        self.assertEqual(res.status, RunStatus.COMPLETED)
        self.assertEqual(res.state["value"], 6)
        store2.close()

    def test_expired_lease_cannot_renew_or_commit(self) -> None:
        store = SQLiteStore(self.db)
        store.create_run("r-expired", "wf", 5, 100)
        self.assertTrue(store.acquire_lease("r-expired", "lease-token", ttl_sec=1))
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        store.conn.execute(
            "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
            (past, "r-expired"),
        )
        self.assertFalse(store.renew_lease("r-expired", "lease-token", ttl_sec=30))
        with self.assertRaises(RuntimeError):
            store.update_run("r-expired", status=RunStatus.RUNNING, expect_lease_owner="lease-token")
        store.close()

    def test_incomplete_lease_fails_closed(self) -> None:
        store = SQLiteStore(self.db)
        store.create_run("r-incomplete", "wf", 5, 100)
        store.update_run("r-incomplete", lease_owner="orphaned-owner", lease_expires_at=None)
        self.assertFalse(store.acquire_lease("r-incomplete", "new-owner"))
        store.close()

    def test_watchdog_reports_lease_expired_runs(self) -> None:
        store = SQLiteStore(self.db)
        now = datetime.now(timezone.utc)
        past = (now - timedelta(seconds=30)).isoformat()
        store.create_run("r1", "wf", 5, 100, current_node="a")
        store.update_run("r1", status=RunStatus.RUNNING, lease_owner="w1", lease_expires_at=past)
        rep = WatchdogSweeper(store).sweep(now=now)
        self.assertIn("r1", rep.lease_expired_runs)
        store.close()


    def test_one_runtime_can_execute_distinct_runs_concurrently(self) -> None:
        store = SQLiteStore(self.db)
        calls: list[str] = []

        async def slow(ctx: RunContext, inp: S) -> S:
            calls.append(ctx.run_id)
            await asyncio.sleep(0.15)
            return S(value=inp.value + 1)

        rt = self._runtime(store, "shared-runtime", fn=slow)

        async def go():
            return await asyncio.gather(
                rt.start("a", {"value": 1}, run_id="r-concurrent-a"),
                rt.start("a", {"value": 10}, run_id="r-concurrent-b"),
            )

        results = run(go())
        self.assertEqual([r.status for r in results], [RunStatus.COMPLETED, RunStatus.COMPLETED])
        self.assertEqual({r.run_id for r in results}, {"r-concurrent-a", "r-concurrent-b"})
        self.assertEqual(set(calls), {"r-concurrent-a", "r-concurrent-b"})
        self.assertEqual(store.get_run("r-concurrent-a")["status"], RunStatus.COMPLETED.value)
        self.assertEqual(store.get_run("r-concurrent-b")["status"], RunStatus.COMPLETED.value)
        store.close()

    def test_runtime_rejects_store_without_lease_capabilities(self) -> None:
        nodes = {"a": NodeSpec("a", S, S, lambda ctx, inp: inp)}
        with self.assertRaisesRegex(ValueError, "mandatory lease capabilities"):
            GraphRuntime("wf", nodes, {"a": lambda _: None}, object())


class TestOutbox(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.db = Path(self.tmp) / "t.db"
        self.store = SQLiteStore(self.db)

    def tearDown(self) -> None:
        self.store.close()

    def _rt(self, fn):
        nodes = {"pub": NodeSpec("pub", S, S, fn, side_effect=True, requires_hitl=True, resume_model=Approval)}
        return GraphRuntime("wf", nodes, {"pub": lambda _: None}, self.store)

    def test_outbox_written_atomically_and_dispatched_once(self) -> None:
        delivered: list = []

        async def pub(ctx: RunContext, inp: S) -> S:
            return S(value=inp.value + 1)

        rt = self._rt(pub)
        r1 = run(rt.start("pub", {"value": 0}))
        self.assertEqual(self.store.list_outbox(r1.run_id), [])  # chưa chạy node -> chưa có outbox
        r2 = run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))
        self.assertEqual(r2.status, RunStatus.COMPLETED)
        rows = self.store.list_outbox(r2.run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "PENDING")
        self.assertEqual(rows[0]["payload"], {"value": 1})

        async def handler(rec):
            delivered.append(rec["idempotency_key"])

        stats = run(OutboxDispatcher(self.store, handler).drain())
        self.assertEqual(stats, {"claimed": 1, "done": 1, "failed": 0})
        stats2 = run(OutboxDispatcher(self.store, handler).drain())
        self.assertEqual(stats2["claimed"], 0)  # không giao lại bản đã DONE
        self.assertEqual(len(delivered), 1)
        self.assertEqual(self.store.list_outbox(r2.run_id)[0]["status"], "DONE")

    def test_outbox_survives_crash_between_side_effect_and_dispatch(self) -> None:
        calls: list = []

        async def pub(ctx: RunContext, inp: S) -> S:
            calls.append(ctx.idempotency_key)
            return S(value=7)

        rt = self._rt(pub)
        r1 = run(rt.start("pub", {}))
        # Crash ngay sau khi node chạy xong và checkpoint+outbox đã commit,
        # nhưng trước khi dispatcher giao cho hệ ngoài.
        r2 = run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))
        self.assertEqual(r2.status, RunStatus.COMPLETED)
        self.store.close()

        # Process mới: outbox vẫn còn PENDING, giao được, khóa idempotency ổn định.
        self.store = SQLiteStore(self.db)
        delivered: list = []

        def handler(rec):
            delivered.append(rec)

        stats = run(OutboxDispatcher(self.store, handler).drain())
        self.assertEqual(stats["done"], 1)
        self.assertEqual(delivered[0]["payload"], {"value": 7})
        self.assertEqual(delivered[0]["idempotency_key"], f"{r2.run_id}:pub:0")
        self.assertEqual(delivered[0]["idempotency_key"], calls[0])

    def test_outbox_reclaims_expired_claim_and_fences_old_worker(self) -> None:
        self.store.create_run("run-claim", "wf", 5, 100)
        self.store.enqueue_outbox("run-claim", "publish", "idem-claim", {"value": 9})
        first = self.store.claim_outbox(lease_sec=60)
        self.assertEqual(len(first), 1)
        old_token = first[0]["claim_token"]

        # Process restart after claim: the row remains IN_FLIGHT in durable storage.
        self.store.close()
        self.store = SQLiteStore(self.db)
        stale = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        self.store.conn.execute(
            "UPDATE run_outbox SET updated_at = ? WHERE outbox_id = ?",
            (stale, first[0]["outbox_id"]),
        )

        second = self.store.claim_outbox(lease_sec=60)
        self.assertEqual(len(second), 1)
        new_token = second[0]["claim_token"]
        self.assertNotEqual(old_token, new_token)
        self.assertFalse(self.store.mark_outbox_done(first[0]["outbox_id"], old_token))
        self.assertTrue(self.store.mark_outbox_done(second[0]["outbox_id"], new_token))
        self.assertEqual(self.store.list_outbox()[0]["status"], "DONE")

    def test_cli_drain_refuses_without_delivery_adapter(self) -> None:
        import contextlib
        import io
        from cli import main

        self.store.create_run("run-cli", "wf", 5, 100)
        self.store.enqueue_outbox("run-cli", "publish", "idem-cli", {"value": 3})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--db", str(self.db), "outbox", "--drain"])
        self.assertEqual(code, 2)
        self.assertIn('"status": "BLOCKED"', output.getvalue())
        self.assertEqual(self.store.list_outbox("run-cli")[0]["status"], "PENDING")

    def test_outbox_handler_failure_returns_to_pending(self) -> None:
        async def pub(ctx: RunContext, inp: S) -> S:
            return S(value=1)

        rt = self._rt(pub)
        r1 = run(rt.start("pub", {}))
        run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))

        def bad(rec):
            raise RuntimeError("downstream down")

        stats = run(OutboxDispatcher(self.store, bad).drain())
        self.assertEqual(stats, {"claimed": 1, "done": 0, "failed": 1})
        row = self.store.list_outbox()[0]
        self.assertEqual(row["status"], "PENDING")
        self.assertIn("downstream down", row["last_error"])


class TestSettings(unittest.TestCase):
    def test_from_env_reads_all_vars_and_masks_key(self) -> None:
        env = {
            "HGAO_DB_BACKEND": "postgres",
            "HGAO_POSTGRES_DSN": "postgresql://u@h/db",
            "HGAO_ARTIFACT_DIR": "/tmp/art",
            "HGAO_TRACE_PATH": "/tmp/tr.jsonl",
            "HGAO_LLM_BASE_URL": "http://x/v1",
            "HGAO_LLM_API_KEY": "sk-secret",
            "HGAO_LLM_MODEL_FAST": "m1",
            "HGAO_LLM_MODEL_REASONING": "m2",
            "HGAO_SANDBOX_MODE": "docker",
            "HGAO_DOCKER_IMAGE": "python:3.12-slim",
            "HGAO_STALE_TIMEOUT_SEC": "123",
            "HGAO_SWEEP_INTERVAL_SEC": "7",
            "HGAO_LEASE_TTL_SEC": "9",
            "HGAO_WORKER_ID": "w-1",
            "HGAO_SANDBOX_NETWORK_NONE": "false",
        }
        s = HGAOSettings.from_env(env)
        self.assertEqual(s.db_backend, "postgres")
        self.assertEqual(s.postgres_dsn, "postgresql://u@h/db")
        self.assertEqual(s.artifact_dir, "/tmp/art")
        self.assertEqual(s.trace_path, "/tmp/tr.jsonl")
        self.assertEqual(s.llm_model_fast, "m1")
        self.assertEqual(s.sandbox_mode, "docker")
        self.assertEqual(s.docker_image, "python:3.12-slim")
        self.assertEqual(s.stale_timeout_sec, 123)
        self.assertEqual(s.sweep_interval_sec, 7)
        self.assertEqual(s.lease_ttl_sec, 9)
        self.assertEqual(s.worker_id, "w-1")
        self.assertFalse(s.sandbox_network_none)
        self.assertEqual(s.as_dict()["llm_api_key"], "***")

    def test_invalid_values_raise(self) -> None:
        with self.assertRaises(ValueError):
            HGAOSettings.from_env({"HGAO_DB_BACKEND": "oracle"})
        with self.assertRaises(ValueError):
            HGAOSettings.from_env({"HGAO_STALE_TIMEOUT_SEC": "abc"})


class TestToolValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = ProgressiveToolRegistry()
        self.reg.register(ToolSpec(
            name="math:add", summary="Cộng",
            json_schema={
                "type": "object",
                "properties": {
                    "a": {"type": "number"},
                    "b": {"type": "number"},
                    "mode": {"type": "string", "enum": ["fast", "exact"]},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            fn=lambda a, b, mode="fast": a + b,
        ))

    def test_valid_call_and_acall(self) -> None:
        self.assertEqual(self.reg.call("math:add", a=2, b=5), 7)
        self.assertEqual(run(self.reg.acall("math:add", a=1.5, b=2, mode="exact")), 3.5)

    def test_missing_required_rejected(self) -> None:
        with self.assertRaises(ToolArgumentError):
            self.reg.call("math:add", a=2)

    def test_wrong_type_rejected(self) -> None:
        with self.assertRaises(ToolArgumentError):
            self.reg.call("math:add", a="x", b=1)
        with self.assertRaises(ToolArgumentError):
            self.reg.call("math:add", a=True, b=1)  # bool không phải number

    def test_unexpected_arg_and_bad_enum_rejected(self) -> None:
        with self.assertRaises(ToolArgumentError):
            self.reg.call("math:add", a=1, b=2, c=3)
        with self.assertRaises(ToolArgumentError):
            self.reg.call("math:add", a=1, b=2, mode="slow")


class TestSQLiteMemoryMigration(unittest.TestCase):
    def test_created_at_column_and_old_db_migration(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "old.db"
            # Tạo DB theo schema v1.0.1 (không có created_at)
            conn = sqlite3.connect(str(db))
            conn.execute(
                """
                CREATE TABLE long_term_memory (
                    memory_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, category TEXT NOT NULL,
                    content TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}',
                    expires_at TEXT, updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO long_term_memory VALUES ('m1','u','c','hello','{}',NULL,'2026-01-01T00:00:00+00:00')"
            )
            conn.commit(); conn.close()

            mem = SQLiteMemoryStore(db)
            rows = mem.recall("u", "c")
            self.assertEqual(rows[0]["content"], "hello")
            self.assertEqual(rows[0]["created_at"], "2026-01-01T00:00:00+00:00")  # backfilled từ updated_at
            mem.put("u", "c", "new")
            rows2 = mem.recall("u", "c")
            self.assertTrue(all(r.get("created_at") for r in rows2))
            mem.close()


class TestSandboxNetworkFlag(unittest.TestCase):
    def test_network_isolated_flag_is_honest(self) -> None:
        res = SubprocessSandbox(timeout_sec=5).run_python("print('hi')")
        self.assertEqual(res.stdout.strip(), "hi")
        # Trong sandbox không có CAP_SYS_ADMIN thì False; máy có unshare thì True.
        # Chỉ cần flag là bool và không nói dối: nếu True thì mạng thật sự bị chặn.
        self.assertIsInstance(res.network_isolated, bool)
        if res.network_isolated:
            res2 = SubprocessSandbox(timeout_sec=5).run_python(
                "import socket\n"
                "try:\n socket.create_connection(('1.1.1.1',53),timeout=2); print('NET')\n"
                "except OSError: print('NONET')\n"
            )
            self.assertEqual(res2.stdout.strip(), "NONET")


@unittest.skipUnless(DSN, "đặt HGAO_TEST_PG_DSN để chạy test PostgresMemoryStore thật")
class TestPostgresMemoryLive(unittest.TestCase):
    def setUp(self) -> None:
        import asyncpg

        self.dbname = f"hgao_t_{uuid.uuid4().hex[:10]}"

        async def mk() -> None:
            c = await asyncpg.connect(DSN)
            await c.execute(f'CREATE DATABASE "{self.dbname}"')
            await c.close()

        run(mk())
        base, _, _ = DSN.rpartition("/")
        self.dsn = f"{base}/{self.dbname}"

    def tearDown(self) -> None:
        import asyncpg

        async def rm() -> None:
            c = await asyncpg.connect(DSN)
            await c.execute(f'DROP DATABASE IF EXISTS "{self.dbname}" WITH (FORCE)')
            await c.close()

        run(rm())

    def test_put_recall_ttl_and_created_at(self) -> None:
        from hgao.storage.postgres_memory import PostgresMemoryStore
        from hgao.storage.postgres_store import PostgresStore

        async def go() -> None:
            st = PostgresStore(self.dsn)
            await st.connect()
            await st.apply_migrations(str(Path(__file__).resolve().parents[1] / "migrations" / "001_init_postgres.sql"))
            await st.apply_migrations(str(Path(__file__).resolve().parents[1] / "migrations" / "002_lease_outbox.sql"))
            mem = PostgresMemoryStore(pool=st._p())
            t0 = datetime.now(timezone.utc)
            mid = await mem.put("user-1", "pref", "short", ttl_sec=60, metadata={"k": 1}, now=t0)
            await mem.put("user-1", "pref", "keep", ttl_sec=None, now=t0)
            rows = await mem.recall("user-1", "pref", now=t0 + timedelta(seconds=120))
            self.assertEqual([r["content"] for r in rows], ["keep"])
            self.assertTrue(rows[0]["created_at"])
            self.assertEqual(await mem.prune_expired(now=t0 + timedelta(seconds=120)), 1)
            self.assertTrue(mid)
            await st.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
