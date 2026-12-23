from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from hgao.config import HGAOSettings
from hgao.core.contracts import LeaseLost
from hgao.core.dsl import export_topology_json, export_topology_mermaid
from hgao.core.runtime import OutboxDispatcher
from hgao.core.watchdog import WatchdogSweeper
from hgao.workflows.research_publish import build_research_publish_runtime, workflow_topology


def _settings(args: argparse.Namespace) -> HGAOSettings:
    """Cấu hình từ env, ghi đè bởi --db/--dsn/--backend trên dòng lệnh."""
    s = HGAOSettings.from_env()
    backend = args.backend or s.db_backend
    sqlite_path = args.db or s.sqlite_path
    dsn = args.dsn or s.postgres_dsn
    if args.db:
        backend = "sqlite"
    if args.dsn:
        backend = "postgres"
    elif backend == "sqlite" and not args.db and dsn:
        backend = "postgres"
    if backend == "postgres" and not dsn:
        raise ValueError("Postgres backend requires --dsn or HGAO_POSTGRES_DSN")
    return HGAOSettings(**{**s.__dict__, "db_backend": backend, "sqlite_path": sqlite_path, "postgres_dsn": dsn})


def _build_runtime(store: Any, settings: HGAOSettings, tracer: Any = None):
    return build_research_publish_runtime(
        store=store,
        tracer=tracer,
        worker_id=settings.worker_id or None,
        lease_ttl_sec=settings.lease_ttl_sec,
    )


def _print_result(res: Any) -> None:
    print(json.dumps({
        "run_id": res.run_id,
        "status": res.status.value,
        "steps_used": res.steps_used,
        "tokens_used": res.tokens_used,
        "error": res.error,
        "state": res.state,
    }, indent=2, ensure_ascii=False))


async def _run_pg(args: argparse.Namespace, settings: HGAOSettings) -> int:
    from hgao.adapters.telemetry import JSONLSpanRecorder
    from hgao.storage.postgres_store import PostgresStore

    store = PostgresStore(settings.postgres_dsn)
    await store.connect()
    root = Path(__file__).resolve().parent
    try:
        if args.cmd == "migrate":
            await store.apply_migrations(str(root / "migrations" / "001_init_postgres.sql"))
            await store.apply_migrations(str(root / "migrations" / "002_lease_outbox.sql"))
            print(json.dumps({"migrated": ["001_init_postgres.sql", "002_lease_outbox.sql"]}))
            return 0
        tracer = JSONLSpanRecorder(settings.trace_path)
        runtime = _build_runtime(store, settings, tracer=tracer)
        if args.cmd == "demo":
            res = await runtime.start("researcher", {"topic": args.topic})
            print(json.dumps({
                "run_id": res.run_id, "status": res.status.value,
                "current_node": res.current_node, "gate_id": res.gate_id,
                "steps_used": res.steps_used, "tokens_used": res.tokens_used,
            }, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "gates":
            print(json.dumps(await store.list_waiting_gates(), indent=2, ensure_ascii=False, default=str))
            return 0
        if args.cmd == "approve":
            _print_result(await runtime.resume_gate(args.gate_id, {"reviewer": args.reviewer, "note": args.note}, approved=True))
            return 0
        if args.cmd == "reject":
            _print_result(await runtime.resume_gate(args.gate_id, {"reviewer": args.reviewer, "note": args.note}, approved=False))
            return 0
        if args.cmd == "resume":
            _print_result(await runtime.resume_run(args.run_id, retry_failed=args.retry_failed))
            return 0
        if args.cmd == "watchdog":
            rep = await WatchdogSweeper(store, stale_timeout_sec=args.stale_sec).asweep()
            print(json.dumps({
                "stale_runs": rep.stale_runs, "expired_gates": rep.expired_gates,
                "timed_out_runs": rep.timed_out_runs, "lease_expired_runs": rep.lease_expired_runs,
            }, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "outbox":
            return await _outbox_pg(args, store)
        return 0
    finally:
        await store.close()


async def _outbox_pg(args: argparse.Namespace, store: Any) -> int:
    if args.drain:
        delivered: list[dict[str, Any]] = []

        def handler(rec: dict[str, Any]) -> None:
            delivered.append(rec)
            print(json.dumps({"delivered": rec["node_name"], "idempotency_key": rec["idempotency_key"], "payload": rec["payload"]}, ensure_ascii=False))

        stats = await OutboxDispatcher(store, handler).drain()
        print(json.dumps({"outbox_drain": stats, "delivered_count": len(delivered)}))
        return 0
    rows = await store.list_outbox(args.run_id, args.status)
    print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
    return 0


def _run_sqlite(args: argparse.Namespace, settings: HGAOSettings) -> int:
    from hgao.adapters.telemetry import JSONLSpanRecorder
    from hgao.storage.sqlite_store import SQLiteStore

    db_path = Path(settings.sqlite_path)
    store = SQLiteStore(db_path)
    tracer = JSONLSpanRecorder(settings.trace_path)
    runtime = _build_runtime(store, settings, tracer=tracer)
    try:
        if args.cmd == "demo":
            res = asyncio.run(runtime.start("researcher", {"topic": args.topic}))
            print(json.dumps({
                "run_id": res.run_id, "status": res.status.value,
                "current_node": res.current_node, "gate_id": res.gate_id,
                "steps_used": res.steps_used, "tokens_used": res.tokens_used,
            }, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "gates":
            print(json.dumps(store.list_waiting_gates(), indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "approve":
            _print_result(asyncio.run(runtime.resume_gate(args.gate_id, {"reviewer": args.reviewer, "note": args.note}, approved=True)))
            return 0
        if args.cmd == "reject":
            _print_result(asyncio.run(runtime.resume_gate(args.gate_id, {"reviewer": args.reviewer, "note": args.note}, approved=False)))
            return 0
        if args.cmd == "resume":
            _print_result(asyncio.run(runtime.resume_run(args.run_id, retry_failed=args.retry_failed)))
            return 0
        if args.cmd == "watchdog":
            rep = WatchdogSweeper(store, stale_timeout_sec=args.stale_sec).sweep()
            print(json.dumps({
                "stale_runs": rep.stale_runs, "expired_gates": rep.expired_gates,
                "timed_out_runs": rep.timed_out_runs, "lease_expired_runs": rep.lease_expired_runs,
            }, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "outbox":
            if args.drain:
                delivered: list[dict[str, Any]] = []

                def handler(rec: dict[str, Any]) -> None:
                    delivered.append(rec)
                    print(json.dumps({"delivered": rec["node_name"], "idempotency_key": rec["idempotency_key"], "payload": rec["payload"]}, ensure_ascii=False))

                stats = asyncio.run(OutboxDispatcher(store, handler).drain())
                print(json.dumps({"outbox_drain": stats, "delivered_count": len(delivered)}))
                return 0
            print(json.dumps(store.list_outbox(args.run_id, args.status), indent=2, ensure_ascii=False))
            return 0
        return 0
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HGAO v1.1.0 CLI")
    parser.add_argument("--db", default=None, help="Đường dẫn file SQLite (mặc định: $HGAO_SQLITE_PATH)")
    parser.add_argument("--dsn", default=None, help="Postgres DSN (mặc định: $HGAO_POSTGRES_DSN); đặt vào là dùng Postgres")
    parser.add_argument("--backend", choices=["sqlite", "postgres"], default=None, help="Backend lưu trữ (mặc định: $HGAO_DB_BACKEND hoặc sqlite)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_demo = sub.add_parser("demo", help="Chạy demo research -> review -> HITL gate (SUSPENDED)")
    p_demo.add_argument("--topic", default="Hybrid Agent Orchestration")

    sub.add_parser("gates", help="Liệt kê các gate đang WAITING")
    sub.add_parser("migrate", help="Áp migration Postgres 001 + 002 (chỉ backend postgres)")
    sub.add_parser("config", help="In cấu hình hiện tại (API key bị che)")

    p_approve = sub.add_parser("approve", help="Duyệt một ActionGate đang chờ")
    p_approve.add_argument("gate_id")
    p_approve.add_argument("--reviewer", default="lead")
    p_approve.add_argument("--note", default="Approved via CLI")

    p_reject = sub.add_parser("reject", help="Từ chối một ActionGate đang chờ (run -> FAILED)")
    p_reject.add_argument("gate_id")
    p_reject.add_argument("--reviewer", default="lead")
    p_reject.add_argument("--note", default="Rejected via CLI")

    p_resume = sub.add_parser("resume", help="Crash recovery: chạy tiếp run RUNNING/PENDING từ checkpoint (nhận lease)")
    p_resume.add_argument("run_id")
    p_resume.add_argument("--retry-failed", action="store_true", help="Cho phép chạy lại run FAILED")

    p_wd = sub.add_parser("watchdog", help="Chạy Watchdog quét STALE runs, EXPIRED gates, lease hết hạn")
    p_wd.add_argument("--stale-sec", type=int, default=None, help="Mặc định: $HGAO_STALE_TIMEOUT_SEC (300)")

    p_out = sub.add_parser("outbox", help="Liệt kê / giao các bản ghi transactional outbox")
    p_out.add_argument("--run-id", default=None)
    p_out.add_argument("--status", default=None, choices=["PENDING", "IN_FLIGHT", "DONE"])
    p_out.add_argument("--drain", action="store_true", help="Giao các bản ghi PENDING cho handler mặc định (in ra stdout)")

    p_topo = sub.add_parser("topology", help="Xuất topology chỉ đọc từ code")
    p_topo.add_argument("--format", choices=["mermaid", "json"], default="mermaid")

    args = parser.parse_args(argv)

    try:
        settings = _settings(args)
    except ValueError as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2

    if args.cmd == "topology":
        name, nodes, edges = workflow_topology()
        print(export_topology_mermaid(name, nodes, edges) if args.format == "mermaid" else export_topology_json(name, nodes, edges))
        return 0

    if args.cmd == "config":
        print(json.dumps(settings.as_dict(), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "watchdog" and args.stale_sec is None:
        args.stale_sec = settings.stale_timeout_sec

    try:
        if settings.db_backend == "postgres":
            return asyncio.run(_run_pg(args, settings))
        if args.cmd == "migrate":
            print(json.dumps({"error": "migrate chỉ dùng cho backend postgres (--dsn ...)"}, ensure_ascii=False), file=sys.stderr)
            return 2
        return _run_sqlite(args, settings)
    except LeaseLost as exc:
        print(json.dumps({"error": f"LeaseLost: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (KeyError, ValueError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
