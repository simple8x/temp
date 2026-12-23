"""Test tích hợp PostgresStore với PostgreSQL THẬT.

Bật bằng: HGAO_TEST_PG_DSN=postgresql://user@host:port/postgres (cần quyền CREATE DATABASE).
Mỗi lần chạy tạo một database tạm, áp migrations/001_init_postgres.sql rồi xóa.
"""
from __future__ import annotations

import asyncio
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from hgao.core.contracts import NodeSpec, RunContext, RunStatus
from hgao.core.runtime import GraphRuntime
from hgao.core.watchdog import WatchdogSweeper
from hgao.storage.sqlite_store import SQLiteStore
from hgao.workflows.research_publish import build_research_publish_runtime

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("HGAO_TEST_PG_DSN")


class S(BaseModel):
    value: int = 0


class Approval(BaseModel):
    reviewer: str


class Crash(BaseException):
    pass


@unittest.skipUnless(DSN, "đặt HGAO_TEST_PG_DSN để chạy test Postgres thật")
class TestPostgresStoreLive(unittest.TestCase):
    def setUp(self) -> None:
        import asyncpg

        self.dbname = f"hgao_t_{uuid.uuid4().hex[:10]}"

        async def mk() -> None:
            c = await asyncpg.connect(DSN)
            await c.execute(f'CREATE DATABASE "{self.dbname}"')
            await c.close()

        asyncio.run(mk())
        base, _, _ = DSN.rpartition("/")
        self.dsn = f"{base}/{self.dbname}"

    def tearDown(self) -> None:
        import asyncpg

        async def rm() -> None:
            c = await asyncpg.connect(DSN)
            await c.execute(f'DROP DATABASE IF EXISTS "{self.dbname}" WITH (FORCE)')
            await c.close()

        asyncio.run(rm())

    async def _store(self):
        from hgao.storage.postgres_store import PostgresStore

        st = PostgresStore(self.dsn)
        await st.connect()
        await st.apply_migrations(str(ROOT / "migrations" / "001_init_postgres.sql"))
        await st.apply_migrations(str(ROOT / "migrations" / "002_lease_outbox.sql"))
        return st

    def test_C1_full_workflow_hitl_restart_and_watchdog(self) -> None:
        async def go() -> None:
            st = await self._store()
            rt = build_research_publish_runtime(st, approve_on_attempt=2)
            r1 = await rt.start("researcher", {"topic": "pg"}, idempotency_key="k1")
            self.assertEqual(r1.status, RunStatus.SUSPENDED)
            again = await rt.start("researcher", {"topic": "pg"}, idempotency_key="k1")
            self.assertEqual(again.run_id, r1.run_id)
            await st.close()

            st2 = await self._store()  # mô phỏng restart process
            rt2 = build_research_publish_runtime(st2, approve_on_attempt=2)
            gates = await st2.list_waiting_gates()
            self.assertEqual([g["gate_id"] for g in gates], [r1.gate_id])
            done = await rt2.resume_gate(r1.gate_id, {"reviewer": "alice"})
            self.assertEqual(done.status, RunStatus.COMPLETED)
            self.assertTrue(done.state["published"])
            self.assertEqual(done.steps_used, 4)
            row = await st2.get_run(r1.run_id)
            self.assertEqual(row["status"], "COMPLETED")

            # Watchdog async: gate quá hạn -> EXPIRED + TIMED_OUT
            r3 = await rt2.start("researcher", {"topic": "exp"})
            future = datetime.now(timezone.utc) + timedelta(days=2)
            rep = await WatchdogSweeper(st2).asweep(now=future)
            self.assertEqual(rep.expired_gates, [r3.gate_id])
            self.assertEqual(rep.timed_out_runs, [r3.run_id])
            self.assertEqual((await st2.get_run(r3.run_id))["status"], "TIMED_OUT")
            with self.assertRaises(TypeError):
                WatchdogSweeper(st2).sweep()
            with self.assertRaises(ValueError):
                await st2.create_run("not-a-uuid", "wf", 1, 1)
            await st2.close()

        asyncio.run(go())

    def test_H2_concurrent_double_approval_single_side_effect(self) -> None:
        calls: list = []

        async def pub(ctx: RunContext, inp: S) -> S:
            calls.append(ctx.idempotency_key)
            await asyncio.sleep(0.05)
            return S(value=1)

        async def go() -> None:
            st = await self._store()
            rt = GraphRuntime(
                "wf",
                {"pub": NodeSpec("pub", S, S, pub, side_effect=True, requires_hitl=True, resume_model=Approval)},
                {"pub": lambda _: None},
                st,
            )
            r1 = await rt.start("pub", {})
            results = await asyncio.gather(
                *(rt.resume_gate(r1.gate_id, {"reviewer": f"u{i}"}) for i in range(5)),
                return_exceptions=True,
            )
            ok = [r for r in results if not isinstance(r, BaseException)]
            self.assertEqual(len(ok), 1, results)
            self.assertEqual(ok[0].status, RunStatus.COMPLETED)
            self.assertEqual(len(calls), 1)
            await st.close()

        asyncio.run(go())

    def test_H5_crash_recovery_and_atomic_commit(self) -> None:
        calls: list = []

        async def a(ctx: RunContext, inp: S) -> S:
            calls.append("a")
            return S(value=inp.value + 1)

        async def b(ctx: RunContext, inp: S) -> S:
            calls.append("b")
            return S(value=inp.value + 10)

        async def go() -> None:
            st = await self._store()
            rid = str(uuid.uuid4())
            rt = GraphRuntime("wf", {"a": NodeSpec("a", S, S, a), "b": NodeSpec("b", S, S, b)},
                              {"a": lambda _: "b", "b": lambda _: None}, st, snapshot_every=1)
            orig = st._update_run_conn
            fired = {"n": 0}

            async def flaky(conn, run_id, fields, expect_status=None):
                if fields.get("current_node") is None and "step_count" in fields and not fired["n"]:
                    fired["n"] = 1
                    raise Crash()  # chết đúng lúc commit node b
                return await orig(conn, run_id, fields, expect_status)

            st._update_run_conn = flaky  # type: ignore[assignment]
            with self.assertRaises(Crash):
                await rt.start("a", {"value": 5}, run_id=rid)
            st._update_run_conn = orig  # type: ignore[assignment]
            cps = [c["node_name"] for c in await st.list_checkpoints(rid)]
            self.assertEqual(cps, ["__init__", "a"])  # checkpoint của b đã rollback
            res = await rt.resume_run(rid)
            self.assertEqual(res.status, RunStatus.COMPLETED)
            self.assertEqual(res.state["value"], 16)
            self.assertEqual(calls, ["a", "b", "b"])
            await st.close()

        asyncio.run(go())

    def test_L4_sqlite_schema_matches_migration(self) -> None:
        async def go() -> dict[str, set[str]]:
            st = await self._store()
            async with st._p().acquire() as c:
                rows = await c.fetch(
                    "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='public'"
                )
            await st.close()
            out: dict[str, set[str]] = {}
            for r in rows:
                out.setdefault(r["table_name"], set()).add(r["column_name"])
            return out

        pg = asyncio.run(go())
        lite = SQLiteStore(":memory:")
        for table in ("workflow_runs", "run_checkpoints", "run_artifacts", "action_gates", "run_outbox"):
            cols = {r[1] for r in lite.conn.execute(f"PRAGMA table_info({table})")}
            self.assertEqual(cols, pg[table], table)
        lite.close()


if __name__ == "__main__":
    unittest.main()
