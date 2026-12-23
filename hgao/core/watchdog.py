from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .contracts import GateStatus, RunStatus, maybe_await, parse_utc


@dataclass
class SweepReport:
    stale_runs: list[str] = field(default_factory=list)
    expired_gates: list[str] = field(default_factory=list)
    timed_out_runs: list[str] = field(default_factory=list)
    lease_expired_runs: list[str] = field(default_factory=list)


class WatchdogSweeper:
    """Giám sát chủ động.

    - Chuyển gate WAITING quá expires_at -> EXPIRED và run SUSPENDED tương ứng -> TIMED_OUT,
      trong một giao dịch, compare-and-set (không đè lên gate vừa được duyệt).
    - Báo cáo run RUNNING có updated_at cũ hơn stale_timeout_sec (KHÔNG tự resume).
    - Báo cáo `lease_expired_runs`: lease đã hết hạn -> worker chết, run an toàn để
      takeover bằng `resume_run` (lease CAS sẽ cho nhận).
    """

    def __init__(self, store: Any, stale_timeout_sec: int = 300) -> None:
        self.store = store
        self.stale_timeout_sec = stale_timeout_sec

    async def asweep(self, now: datetime | None = None) -> SweepReport:
        current = now or datetime.now(timezone.utc)
        report = SweepReport()
        s = self.store

        for gate in await maybe_await(s.list_waiting_gates()):
            if current < parse_utc(gate["expires_at"]):
                continue
            gate_id, run_id = str(gate["gate_id"]), str(gate["run_id"])
            run_before = await maybe_await(s.get_run(run_id))
            resolved = await maybe_await(
                s.resolve_gate_atomic(
                    gate_id,
                    GateStatus.EXPIRED,
                    {"reason": "TTL expired by watchdog"},
                    run_id=run_id,
                    run_fields={
                        "status": RunStatus.TIMED_OUT,
                        "error_detail": {"reason": f"Gate {gate_id} expired"},
                    },
                    expect_run_status=RunStatus.SUSPENDED,
                )
            )
            if not resolved:
                continue  # đã bị duyệt/từ chối đồng thời
            report.expired_gates.append(gate_id)
            if run_before and run_before["status"] == RunStatus.SUSPENDED.value:
                report.timed_out_runs.append(run_id)

        cutoff = current - timedelta(seconds=self.stale_timeout_sec)
        for run in await maybe_await(s.list_runs_by_status(RunStatus.RUNNING)):
            if parse_utc(run["updated_at"]) <= cutoff:
                report.stale_runs.append(str(run["run_id"]))
            # Lease đã hết hạn -> worker đã chết, run an toàn để worker khác takeover.
            exp = run.get("lease_expires_at")
            if exp and parse_utc(exp) <= current:
                report.lease_expired_runs.append(str(run["run_id"]))
        return report

    def sweep(self, now: datetime | None = None) -> SweepReport:
        """Bản đồng bộ cho store đồng bộ (SQLite). Với PostgresStore dùng `await asweep()`."""
        if inspect.iscoroutinefunction(getattr(self.store, "list_waiting_gates", None)):
            raise TypeError("Async store: use 'await WatchdogSweeper.asweep()'")
        coro = self.asweep(now)
        try:
            coro.send(None)  # store đồng bộ -> coroutine không bao giờ thực sự chờ
        except StopIteration as stop:
            return stop.value
        coro.close()
        raise TypeError("Store returned awaitables; use 'await WatchdogSweeper.asweep()'")
