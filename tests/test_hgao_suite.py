from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from hgao.adapters.llm_router import MockLLMRouter
from hgao.adapters.mcp_pool import ProgressiveToolRegistry, ToolSpec
from hgao.adapters.sandbox import SubprocessSandbox
from hgao.adapters.telemetry import JSONLSpanRecorder
from hgao.core.contracts import (
    GateStatus,
    NodeSpec,
    RunContext,
    RunStatus,
    SchemaValidationFailure,
)
from hgao.core.dsl import export_topology_json, export_topology_mermaid
from hgao.core.gate import ActionGate
from hgao.core.runtime import GraphRuntime
from hgao.core.watchdog import WatchdogSweeper
from hgao.storage.artifacts import LocalArtifactStore
from hgao.storage.memory import SQLiteMemoryStore
from hgao.storage.sqlite_store import SQLiteStore
from hgao.workflows.research_publish import (
    build_research_publish_runtime,
    workflow_topology,
)


class StepState(BaseModel):
    value: int = 0
    log: list[str] = []


class TestHGAOSuite(unittest.TestCase):
    def _tmp_db(self, tmpdir: str) -> Path:
        return Path(tmpdir) / "hgao.db"

    def test_hitl_suspend_typed_resume_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = self._tmp_db(tmpdir)
            trace_file = Path(tmpdir) / "traces.jsonl"

            store1 = SQLiteStore(db)
            tracer = JSONLSpanRecorder(trace_file)
            rt1 = build_research_publish_runtime(store=store1, tracer=tracer, approve_on_attempt=2)
            res = asyncio.run(rt1.start("researcher", {"topic": "HGAO"}))
            self.assertEqual(res.status, RunStatus.SUSPENDED)
            self.assertIsNotNone(res.gate_id)
            self.assertEqual(res.current_node, "publisher")
            gate_id = res.gate_id
            store1.close()

            # Mô phỏng process restart hoàn toàn: mở store & runtime mới từ SQLite
            store2 = SQLiteStore(db)
            rt2 = build_research_publish_runtime(store=store2, tracer=tracer, approve_on_attempt=2)

            # Sai kiểu dữ liệu resume payload -> phải bị từ chối
            with self.assertRaises(SchemaValidationFailure):
                asyncio.run(rt2.resume_gate(gate_id, {"reviewer": ""}))

            # Đúng schema -> tiếp tục từ publisher và hoàn tất
            done = asyncio.run(
                rt2.resume_gate(gate_id, {"reviewer": "alice", "note": "Ship it"}, approved=True)
            )
            self.assertEqual(done.status, RunStatus.COMPLETED)
            self.assertTrue(done.state["published"])
            self.assertTrue(trace_file.exists())
            store2.close()

    def test_crash_recovery_skips_completed_nodes(self) -> None:
        calls: list[str] = []

        async def node_a(ctx: RunContext, inp: StepState) -> StepState:
            calls.append("a")
            return StepState(value=inp.value + 1, log=inp.log + ["a"])

        async def node_b(ctx: RunContext, inp: StepState) -> StepState:
            calls.append("b")
            return StepState(value=inp.value + 10, log=inp.log + ["b"])

        with tempfile.TemporaryDirectory() as tmpdir:
            db = self._tmp_db(tmpdir)
            store = SQLiteStore(db)
            # Tạo run giả lập đã chạy xong node_a, đang dừng trước node_b sau crash
            store.create_run("r-crash", "wf", budget_steps=10, budget_tokens=1000, current_node="b")
            store.save_checkpoint("r-crash", 0, "__init__", {"value": 5, "log": []}, is_snapshot=True)
            store.save_checkpoint("r-crash", 1, "a", {"value": 6, "log": ["a"]}, is_snapshot=False)
            store.update_run("r-crash", status=RunStatus.RUNNING, step_count=1, current_node="b")
            store.close()

            store2 = SQLiteStore(db)
            rt = GraphRuntime(
                workflow_name="wf",
                nodes={
                    "a": NodeSpec("a", StepState, StepState, node_a),
                    "b": NodeSpec("b", StepState, StepState, node_b),
                },
                router={"a": lambda _: "b", "b": lambda _: None},
                store=store2,
            )
            res = asyncio.run(rt.resume_run("r-crash"))
            self.assertEqual(res.status, RunStatus.COMPLETED)
            self.assertEqual(calls, ["b"])  # Không chạy lặp node_a
            self.assertEqual(res.state["value"], 16)
            self.assertEqual(res.state["log"], ["a", "b"])
            store2.close()

    def test_budget_steps_and_loop_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = SQLiteStore(self._tmp_db(tmpdir))
            # approve_on_attempt=99 khiến reviewer luôn trả approved=False
            rt = build_research_publish_runtime(store=store, approve_on_attempt=99)
            res = asyncio.run(rt.start("researcher", {"topic": "Infinite"}, budget_steps=10))
            self.assertEqual(res.status, RunStatus.FAILED)
            self.assertIn("LoopExhausted", res.error or "")

            # Kiểm tra cắt cứng theo max_tokens
            llm = MockLLMRouter(handler=lambda p, t: "x" * 4000)
            rt2 = build_research_publish_runtime(store=store, llm=llm, approve_on_attempt=1)
            res2 = asyncio.run(rt2.start("researcher", {"topic": "Big"}, budget_tokens=100))
            self.assertEqual(res2.status, RunStatus.FAILED)
            self.assertIn("Exceeded max tokens", res2.error or "")
            store.close()

    def test_action_gate_policy_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = SQLiteStore(self._tmp_db(tmpdir))
            gate = ActionGate(
                gate_store=store,
                policies=[lambda ctx, node, inp: (False, "tenant blocked") if node.side_effect else (True, "")],
            )

            async def dangerous(ctx: RunContext, inp: StepState) -> StepState:
                return StepState(value=999)

            rt = GraphRuntime(
                workflow_name="policy_wf",
                nodes={"danger": NodeSpec("danger", StepState, StepState, dangerous, side_effect=True)},
                router={"danger": lambda _: None},
                store=store,
                gate=gate,
            )
            res = asyncio.run(rt.start("danger", {"value": 1}))
            self.assertEqual(res.status, RunStatus.FAILED)
            self.assertIn("Policy denied", res.error or "")
            store.close()

    def test_watchdog_expires_gate_and_flags_stale_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = SQLiteStore(self._tmp_db(tmpdir))
            now = datetime.now(timezone.utc)
            past = (now - timedelta(hours=2)).isoformat()

            store.create_run("r-stale", "wf", 5, 1000, current_node="x")
            store.update_run("r-stale", status=RunStatus.RUNNING, updated_at=past)

            store.create_run("r-exp", "wf", 5, 1000, current_node="publisher")
            store.update_run("r-exp", status=RunStatus.SUSPENDED, resume_ttl_at=past)
            store.create_gate("g-exp", "r-exp", "publisher", {"brief": "x"}, expires_at=past)

            report = WatchdogSweeper(store, stale_timeout_sec=300).sweep(now=now)
            self.assertIn("r-stale", report.stale_runs)
            self.assertIn("g-exp", report.expired_gates)
            self.assertIn("r-exp", report.timed_out_runs)
            self.assertEqual(store.get_gate("g-exp")["status"], GateStatus.EXPIRED.value)
            self.assertEqual(store.get_run("r-exp")["status"], RunStatus.TIMED_OUT.value)
            store.close()

    def test_artifact_store_sha256_and_ltm_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = SQLiteStore(self._tmp_db(tmpdir))
            store.create_run("r1", "wf", 10, 1000, current_node="report")
            artifacts = LocalArtifactStore(Path(tmpdir) / "artifacts", db_store=store)
            meta = artifacts.put_text("r1", "report", "Nội dung dài HGAO")
            raw = artifacts.get_bytes(meta["uri"], expected_sha256=meta["sha256"])
            self.assertEqual(raw.decode("utf-8"), "Nội dung dài HGAO")
            with self.assertRaises(ValueError):
                artifacts.get_bytes(meta["uri"], expected_sha256="deadbeef")

            mem = SQLiteMemoryStore(Path(tmpdir) / "ltm.db")
            t0 = datetime.now(timezone.utc)
            mem.put("user-1", "pref", "short-lived", ttl_sec=60, now=t0)
            mem.put("user-1", "pref", "persistent", ttl_sec=None, now=t0)
            later = t0 + timedelta(seconds=120)
            recalled = mem.recall("user-1", "pref", now=later)
            self.assertEqual([r["content"] for r in recalled], ["persistent"])
            self.assertEqual(mem.prune_expired(now=later), 1)
            mem.close()
            store.close()

    def test_progressive_tool_registry(self) -> None:
        reg = ProgressiveToolRegistry()
        reg.register(
            ToolSpec(
                name="math:add",
                summary="Cộng hai số",
                json_schema={"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
                fn=lambda a, b: a + b,
            )
        )
        compact = reg.list_compact()
        self.assertEqual(compact, [{"name": "math:add", "summary": "Cộng hai số"}])
        expanded = reg.expand(["math:add"])
        self.assertIn("schema", expanded["math:add"])
        self.assertEqual(reg.call("math:add", a=2, b=5), 7)

    def test_sandbox_timeout_and_env_isolation(self) -> None:
        os.environ["HGAO_SECRET_TEST_TOKEN"] = "super-secret"
        try:
            sbx = SubprocessSandbox(timeout_sec=1.0)
            res = sbx.run_python("import os; print(os.environ.get('HGAO_SECRET_TEST_TOKEN', 'CLEAN'))")
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(res.stdout.strip(), "CLEAN")

            res_to = sbx.run_python("import time; time.sleep(5)")
            self.assertTrue(res_to.timed_out)
            self.assertEqual(res_to.exit_code, 124)
        finally:
            os.environ.pop("HGAO_SECRET_TEST_TOKEN", None)

    def test_topology_exports(self) -> None:
        name, nodes, edges = workflow_topology()
        mermaid = export_topology_mermaid(name, nodes, edges)
        js = export_topology_json(name, nodes, edges)
        self.assertIn("flowchart LR", mermaid)
        self.assertIn('"workflow": "research_and_publish"', js)


if __name__ == "__main__":
    unittest.main()
