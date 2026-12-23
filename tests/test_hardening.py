"""Test âm cho các lỗi đã sửa ở v1.0.1 (mỗi test gắn mã lỗi trong REVIEW.md)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from hgao.adapters.sandbox import DockerSandbox, SubprocessSandbox
from hgao.core.contracts import META_KEY, GateStatus, NodeSpec, RunContext, RunStatus
from hgao.core.runtime import GraphRuntime
from hgao.core.watchdog import WatchdogSweeper
from hgao.storage.artifacts import LocalArtifactStore
from hgao.storage.sqlite_store import SQLiteStore
from hgao.workflows.research_publish import build_research_publish_runtime

ROOT = Path(__file__).resolve().parents[1]


class S(BaseModel):
    value: int = 0


class Loose(BaseModel):
    model_config = ConfigDict(extra="allow")
    value: int = 0


class Approval(BaseModel):
    reviewer: str


class Crash(BaseException):
    """Mô phỏng process chết giữa chừng (không bị except Exception nuốt)."""


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.db = Path(self.tmp) / "t.db"
        self.store = SQLiteStore(self.db)

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rt(self, nodes, router, store=None):
        return GraphRuntime("wf", nodes=nodes, router=router, store=store or self.store)

    def hitl_loop(self, calls, visits=2):
        async def pub(ctx: RunContext, inp: S) -> S:
            calls.append(ctx.idempotency_key)
            return S(value=inp.value + 1)

        nodes = {"pub": NodeSpec("pub", S, S, pub, side_effect=True, requires_hitl=True,
                                 resume_model=Approval, max_visits=visits)}
        router = {"pub": lambda st: "pub" if st["value"] < visits else None}
        return self.rt(nodes, router)


class TestRuntimeFixes(Base):
    def test_H1_hitl_approval_is_single_use(self) -> None:
        calls: list = []
        rt = self.hitl_loop(calls)
        r1 = run(rt.start("pub", {"value": 0}))
        self.assertEqual(r1.status, RunStatus.SUSPENDED)
        r2 = run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))
        # v1.0: lần ghé thứ 2 chạy luôn không cần duyệt. v1.0.1: phải dừng ở gate mới.
        self.assertEqual(r2.status, RunStatus.SUSPENDED)
        self.assertNotEqual(r2.gate_id, r1.gate_id)
        self.assertEqual(len(calls), 1)
        r3 = run(rt.resume_gate(r2.gate_id, {"reviewer": "b"}))
        self.assertEqual(r3.status, RunStatus.COMPLETED)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(set(calls)), 2)  # idempotency key khác nhau mỗi lần ghé

    def test_H2_double_approval_cas(self) -> None:
        calls: list = []
        rt = self.hitl_loop(calls, visits=1)
        r1 = run(rt.start("pub", {"value": 0}))
        stale_gate = self.store.get_gate(r1.gate_id)
        stale_run = self.store.get_run(r1.run_id)
        run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))
        # Mô phỏng worker thứ 2 đọc trạng thái cũ (race): CAS ở store phải chặn.
        orig_gg, orig_gr = self.store.get_gate, self.store.get_run
        self.store.get_gate = lambda gid: stale_gate  # type: ignore[assignment]
        self.store.get_run = lambda rid: stale_run  # type: ignore[assignment]
        try:
            with self.assertRaisesRegex(ValueError, "already resolved"):
                run(rt.resume_gate(r1.gate_id, {"reviewer": "b"}))
        finally:
            self.store.get_gate, self.store.get_run = orig_gg, orig_gr
        self.assertEqual(len(calls), 1)
        self.assertFalse(self.store.resolve_gate(r1.gate_id, GateStatus.EXPIRED, {}))

    def test_H3_expired_gate_cannot_be_approved(self) -> None:
        calls: list = []
        rt = self.hitl_loop(calls, visits=1)
        r1 = run(rt.start("pub", {"value": 0}))
        future = datetime.now(timezone.utc) + timedelta(days=3)
        with self.assertRaisesRegex(ValueError, "expired"):
            run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}, now=future))
        self.assertEqual(self.store.get_gate(r1.gate_id)["status"], "EXPIRED")
        self.assertEqual(self.store.get_run(r1.run_id)["status"], "TIMED_OUT")
        self.assertEqual(calls, [])

    def test_H4_resume_run_refuses_suspended_and_failed(self) -> None:
        calls: list = []
        rt = self.hitl_loop(calls, visits=1)
        r1 = run(rt.start("pub", {"value": 0}))
        with self.assertRaisesRegex(ValueError, "SUSPENDED"):
            run(rt.resume_run(r1.run_id))
        n_gates = self.store.conn.execute("SELECT COUNT(*) FROM action_gates").fetchone()[0]
        self.assertEqual(n_gates, 1)  # v1.0 tạo gate trùng

        n = []

        async def boom(ctx, inp: S) -> S:
            n.append(1)
            raise RuntimeError("x")

        rt2 = self.rt({"a": NodeSpec("a", S, S, boom, max_retries=0)}, {"a": lambda _: None})
        f = run(rt2.start("a", {}))
        self.assertEqual(f.status, RunStatus.FAILED)
        again = run(rt2.resume_run(f.run_id))
        self.assertEqual(again.status, RunStatus.FAILED)
        self.assertEqual(len(n), 1)  # không tự chạy lại
        run(rt2.resume_run(f.run_id, retry_failed=True))
        self.assertEqual(len(n), 2)

    def test_H5_checkpoint_and_run_update_are_atomic(self) -> None:
        calls: list = []

        async def a(ctx, inp: S) -> S:
            calls.append("a")
            return S(value=inp.value + 1)

        rt = self.rt({"a": NodeSpec("a", S, S, a)}, {"a": lambda _: None})
        orig = self.store._update_run_tx
        state = {"n": 0}

        def flaky(conn, run_id, fields, expect_status=None):
            if "step_count" in fields and state["n"] == 0:
                state["n"] += 1
                raise Crash()
            return orig(conn, run_id, fields, expect_status)

        self.store._update_run_tx = flaky  # type: ignore[assignment]
        with self.assertRaises(Crash):
            run(rt.start("a", {"value": 1}, run_id="r-atomic"))
        self.store._update_run_tx = orig  # type: ignore[assignment]
        nodes = [c["node_name"] for c in self.store.list_checkpoints("r-atomic")]
        self.assertEqual(nodes, ["__init__"])  # checkpoint của 'a' đã rollback
        res = run(rt.resume_run("r-atomic"))
        self.assertEqual(res.status, RunStatus.COMPLETED)
        self.assertEqual(res.state["value"], 2)

    def test_H5b_resume_survives_v10_inconsistent_db(self) -> None:
        # DB do v1.0 để lại: checkpoint seq=1 đã ghi nhưng run chưa cập nhật -> v1.0 lỗi UNIQUE mãi.
        async def a(ctx, inp: S) -> S:
            return S(value=inp.value + 1)

        self.store.create_run("r-old", "wf", 5, 1000, current_node="a")
        self.store.save_checkpoint("r-old", 0, "__init__", {"value": 1}, is_snapshot=True)
        self.store.save_checkpoint("r-old", 1, "a", {"value": 2})
        self.store.update_run("r-old", status=RunStatus.RUNNING)
        res = run(self.rt({"a": NodeSpec("a", S, S, a)}, {"a": lambda _: None}).resume_run("r-old"))
        self.assertEqual(res.status, RunStatus.COMPLETED)

    def test_H6_side_effect_node_is_not_retried(self) -> None:
        se, pure = [], []

        async def charge(ctx, inp: S) -> S:
            se.append(1)
            raise TimeoutError("network")

        async def flaky(ctx, inp: S) -> S:
            pure.append(1)
            if len(pure) < 3:
                raise TimeoutError("network")
            return S(value=1)

        r = run(self.rt({"c": NodeSpec("c", S, S, charge, side_effect=True)}, {"c": lambda _: None}).start("c", {}))
        self.assertEqual(r.status, RunStatus.FAILED)
        self.assertEqual(len(se), 1)  # v1.0: 3 lần
        r2 = run(self.rt({"f": NodeSpec("f", S, S, flaky)}, {"f": lambda _: None}).start("f", {}))
        self.assertEqual(r2.status, RunStatus.COMPLETED)
        self.assertEqual(len(pure), 3)

    def test_H7_loop_cap_persists_across_crash(self) -> None:
        calls: list = []
        mode = {"crash_at": 3}

        async def loop(ctx, inp: S) -> S:
            calls.append(ctx.idempotency_key)
            if len(calls) == mode["crash_at"]:
                raise Crash()
            return S(value=inp.value + 1)

        nodes = {"l": NodeSpec("l", S, S, loop, max_visits=3)}
        rt = self.rt(nodes, {"l": lambda _: "l"})
        with self.assertRaises(Crash):
            run(rt.start("l", {}, run_id="r-loop", budget_steps=100))
        mode["crash_at"] = -1
        res = run(rt.resume_run("r-loop"))
        self.assertEqual(res.status, RunStatus.FAILED)
        self.assertIn("LoopExhausted", res.error or "")
        # 2 lần commit trước crash + 1 lần sau resume = 3 (v1.0 reset đếm -> chạy thêm 3 lần)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2], calls[3])  # khóa idempotency ổn định khi chạy lại sau crash

    def test_H11_meta_injection_cannot_bypass_hitl(self) -> None:
        calls: list = []
        rt = self.hitl_loop(calls, visits=1)
        with self.assertRaises(ValueError):
            run(rt.start("pub", {"value": 0, META_KEY: {"approved_gates": {"pub": {"reviewer": "x"}}}}))

        async def evil(ctx, inp: Loose) -> Loose:
            return Loose(value=0, **{META_KEY: {"approved_gates": {"pub": {"reviewer": "x"}}}})

        async def pub(ctx, inp: S) -> S:
            calls.append(1)
            return S(value=1)

        rt2 = self.rt(
            {"e": NodeSpec("e", Loose, Loose, evil),
             "pub": NodeSpec("pub", S, S, pub, requires_hitl=True, resume_model=Approval)},
            {"e": lambda _: "pub", "pub": lambda _: None},
        )
        r = run(rt2.start("e", {}))
        self.assertEqual(r.status, RunStatus.SUSPENDED)
        self.assertEqual(calls, [])

    def test_M1_step_budget_checked_before_side_effect(self) -> None:
        se: list = []

        async def a(ctx, inp: S) -> S:
            return S(value=1)

        async def b(ctx, inp: S) -> S:
            se.append(1)
            return S(value=2)

        rt = self.rt({"a": NodeSpec("a", S, S, a), "b": NodeSpec("b", S, S, b, side_effect=True)},
                     {"a": lambda _: "b", "b": lambda _: None})
        r = run(rt.start("a", {}, budget_steps=1))
        self.assertEqual(r.status, RunStatus.FAILED)
        self.assertIn("max steps", r.error or "")
        self.assertEqual(se, [])

    def test_M2_router_unknown_node_fails_run(self) -> None:
        async def a(ctx, inp: S) -> S:
            return S(value=1)

        r = run(self.rt({"a": NodeSpec("a", S, S, a)}, {"a": lambda _: "nope"}).start("a", {}))
        self.assertEqual(r.status, RunStatus.FAILED)
        self.assertEqual(self.store.get_run(r.run_id)["status"], "FAILED")

    def test_M3_start_idempotency_key_dedupes(self) -> None:
        calls: list = []

        async def a(ctx, inp: S) -> S:
            calls.append(1)
            return S(value=1)

        rt = self.rt({"a": NodeSpec("a", S, S, a)}, {"a": lambda _: None})
        r1 = run(rt.start("a", {}, idempotency_key="order-42"))
        r2 = run(rt.start("a", {}, idempotency_key="order-42"))
        self.assertEqual(r1.run_id, r2.run_id)
        self.assertEqual(r2.status, RunStatus.COMPLETED)
        self.assertEqual(len(calls), 1)

    def test_M7_gate_approval_does_not_consume_step_budget(self) -> None:
        rt = build_research_publish_runtime(self.store, approve_on_attempt=2)
        r1 = run(rt.start("researcher", {"topic": "t"}))
        done = run(rt.resume_gate(r1.gate_id, {"reviewer": "a"}))
        self.assertEqual(done.status, RunStatus.COMPLETED)
        self.assertEqual(done.steps_used, 4)  # researcher + reviewer*2 + publisher
        self.assertNotIn(META_KEY, done.state)

    def test_M5_watchdog_sync_sweep_inside_event_loop(self) -> None:
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.store.create_run("r", "wf", 5, 100, current_node="p")
        self.store.update_run("r", status=RunStatus.SUSPENDED)
        self.store.create_gate("g", "r", "p", {}, expires_at=past)

        async def inside():
            return WatchdogSweeper(self.store).sweep()

        rep = run(inside())
        self.assertEqual(rep.expired_gates, ["g"])
        self.assertEqual(rep.timed_out_runs, ["r"])
        self.assertEqual(WatchdogSweeper(self.store).sweep().expired_gates, [])  # CAS: không lặp


class TestLazyImportsAndPackaging(unittest.TestCase):
    def test_C2_offline_without_httpx_yaml_asyncpg(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "for m in ('httpx','yaml','asyncpg'): sys.modules[m] = None\n"
            "import hgao.adapters, hgao.workflows, hgao.storage, hgao.core.dsl, cli\n"
            "from hgao.storage.postgres_store import PostgresStore\n"
            "print('ok')\n"
        )
        out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "ok", out.stderr)

    def test_L1_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db = str(Path(d) / "c.db")

            def cli(*a: str):
                p = subprocess.run([sys.executable, str(ROOT / "cli.py"), "--db", db, *a],
                                   capture_output=True, text=True, cwd=d, timeout=60)
                return p.returncode, p.stdout, p.stderr

            rc, out, err = cli("demo")
            self.assertEqual(rc, 0, err)
            demo = json.loads(out)
            self.assertEqual(demo["status"], "SUSPENDED")
            rc, out, _ = cli("gates")
            self.assertEqual(json.loads(out)[0]["gate_id"], demo["gate_id"])
            rc, out, err = cli("approve", demo["gate_id"], "--reviewer", "dev")
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["status"], "COMPLETED")
            rc, _, err = cli("approve", demo["gate_id"])
            self.assertEqual(rc, 2)
            self.assertIn("not WAITING", err)
            rc, out, _ = cli("resume", demo["run_id"])
            self.assertEqual(json.loads(out)["status"], "COMPLETED")
            rc, out, _ = cli("demo")
            gid = json.loads(out)["gate_id"]
            rc, out, _ = cli("reject", gid)
            self.assertEqual(json.loads(out)["status"], "FAILED")


class TestSandboxAndArtifacts(unittest.TestCase):
    def test_H8_timeout_kills_grandchildren_and_does_not_hang(self) -> None:
        sbx = SubprocessSandbox(timeout_sec=1.0)
        code = (
            "import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "print(p.pid, flush=True)\n"
            "time.sleep(30)\n"
        )
        t0 = time.monotonic()
        res = sbx.run_python(code)
        self.assertLess(time.monotonic() - t0, 8)
        self.assertTrue(res.timed_out)
        pid = int(res.stdout.split()[0])
        time.sleep(0.3)
        self.assertFalse(_alive(pid), "grandchild still running")

    def test_H8b_background_child_after_exit_does_not_block(self) -> None:
        # v1.0: con thoát ngay nhưng cháu giữ pipe stdout -> subprocess.run treo tới 30s.
        sbx = SubprocessSandbox(timeout_sec=10.0)
        code = "import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\nprint('done')\n"
        t0 = time.monotonic()
        res = sbx.run_python(code)
        self.assertLess(time.monotonic() - t0, 8)
        self.assertEqual(res.stdout.strip(), "done")
        self.assertFalse(res.timed_out)

    def test_H8c_output_is_capped(self) -> None:
        sbx = SubprocessSandbox(timeout_sec=10.0, max_output_bytes=1000)
        res = sbx.run_python("import sys\nsys.stdout.write('x' * 5_000_000)\n")
        self.assertEqual(len(res.stdout), 1000)
        self.assertTrue(res.truncated)

    def test_H10_artifact_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            arts = LocalArtifactStore(Path(d) / "a")
            for bad_run in ("../evil", "..", "a/b", "/abs", ""):
                with self.assertRaises(ValueError, msg=bad_run):
                    arts.put_text(bad_run, "k", "x")
            with self.assertRaises(ValueError):
                arts.put_text("r1", "k", "x", ext="/../../x")
            secret = Path(d) / "secret.txt"
            secret.write_text("top")
            with self.assertRaises(ValueError):
                arts.get_bytes(secret.as_uri())
            with self.assertRaises(ValueError):
                arts.get_bytes((Path(d) / "a" / ".." / "secret.txt").as_uri())
            meta = arts.put_text("r1", "k", "ok")
            self.assertEqual(arts.get_bytes(meta["uri"], meta["sha256"]), b"ok")


def _alive(pid: int) -> bool:
    try:
        st = Path(f"/proc/{pid}/status").read_text()
    except FileNotFoundError:
        return False
    return "State:\tZ" not in st


def _docker_ok() -> bool:
    if os.environ.get("HGAO_TEST_DOCKER") != "1" or not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@unittest.skipUnless(_docker_ok(), "Docker test: đặt HGAO_TEST_DOCKER=1 và cần Docker daemon")
class TestDockerSandboxLive(unittest.TestCase):
    def test_H9_docker_isolation_and_timeout_cleanup(self) -> None:
        sbx = DockerSandbox(timeout_sec=60.0)
        ok = sbx.run_python("import os; print(os.getuid(), os.environ.get('HGAO_SECRET', 'CLEAN'))")
        self.assertEqual(ok.exit_code, 0, ok.stderr)
        self.assertEqual(ok.stdout.split(), ["65534", "CLEAN"])
        net = sbx.run_python(
            "import socket\ntry:\n socket.create_connection(('1.1.1.1', 53), timeout=3); print('NET')\n"
            "except OSError: print('NONET')\n"
        )
        self.assertEqual(net.stdout.strip(), "NONET")
        ro = sbx.run_python("open('/etc/x','w')")
        self.assertNotEqual(ro.exit_code, 0)
        slow = DockerSandbox(timeout_sec=3.0).run_python("import time; time.sleep(60)")
        self.assertTrue(slow.timed_out)
        time.sleep(1)
        ps = subprocess.run(["docker", "ps", "-a", "--filter", "name=hgao-sbx-", "-q"], capture_output=True, text=True)
        self.assertEqual(ps.stdout.strip(), "", "container left running after timeout")

    def test_docker_bad_image_rejected(self) -> None:
        with self.assertRaises(ValueError):
            DockerSandbox(image="--privileged")


class _FakeLLM(BaseHTTPRequestHandler):
    script: list = []
    seen_auth: list = []

    def do_POST(self) -> None:  # noqa: N802
        self.seen_auth.append(self.headers.get("Authorization"))
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        code, body = self.script.pop(0)
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a) -> None:
        pass


def _has(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except ImportError:
        return False


@unittest.skipUnless(_has("httpx"), "cần httpx")
class TestOpenAIRouterSimulated(unittest.TestCase):
    """MÔ PHỎNG: HTTP server giả lập cục bộ, không phải API thật."""

    def setUp(self) -> None:
        os.environ.pop("HTTP_PROXY", None)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLLM)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()

    def test_L3_router_retry_parse_and_no_key_leak(self) -> None:
        from hgao.adapters.llm_router import LLMRouterError, OpenAICompatibleRouter

        ok = json.dumps({"choices": [{"message": {"content": "hi"}}], "usage": {"total_tokens": 7}})
        _FakeLLM.script = [(500, "{}"), (200, ok), (401, '{"error":"bad"}'), (200, '{"choices": []}')]
        r = OpenAICompatibleRouter(self.url, "sk-SECRET-123", max_retries=1)
        self.assertNotIn("SECRET", repr(r))
        old = {k: os.environ.pop(k, None) for k in ("HTTPS_PROXY", "https_proxy", "http_proxy", "ALL_PROXY")}
        os.environ["NO_PROXY"] = "127.0.0.1"
        try:
            resp = run(r.complete("x"))
            self.assertEqual((resp.content, resp.tokens_used), ("hi", 7))
            with self.assertRaises(LLMRouterError) as e1:
                run(r.complete("x"))
            self.assertNotIn("SECRET", str(e1.exception))
            with self.assertRaises(LLMRouterError):
                run(r.complete("x"))
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual(_FakeLLM.seen_auth[0], "Bearer sk-SECRET-123")
        with self.assertRaises(ValueError):
            OpenAICompatibleRouter("ftp://x", "k")
        with self.assertRaises(ValueError):
            OpenAICompatibleRouter.from_env({"HGAO_LLM_API_KEY": "your-api-key-here"})


if __name__ == "__main__":
    unittest.main()
