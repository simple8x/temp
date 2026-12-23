from __future__ import annotations

import asyncio
import contextvars
import inspect
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from pydantic import ValidationError

from .contracts import (
    META_KEY,
    BudgetExceeded,
    GateStatus,
    GateSuspended,
    LeaseLost,
    NodeSpec,
    RunContext,
    RunStatus,
    SchemaValidationFailure,
    maybe_await,
    parse_utc,
)
from .gate import ActionGate


RouterFn = Callable[[dict[str, Any]], str | None]


def _public_state(state: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in state.items() if k != META_KEY}


@dataclass
class RunResult:
    run_id: str
    status: RunStatus
    state: dict[str, Any]
    steps_used: int
    tokens_used: int
    current_node: str | None = None
    gate_id: str | None = None
    error: str | None = None
    trace_events: list[dict[str, Any]] = field(default_factory=list)


class GraphRuntime:
    """Bộ điều phối đồ thị xác định (Control Plane) của HGAO.

    - Kiểm soát bước chạy (kiểm TRƯỚC khi chạy node), trần vòng lặp (max_visits, bền vững
      qua restart) và ngân sách token.
    - Xác thực Pydantic schema cho input/output mỗi node.
    - Ghi checkpoint + cập nhật run trong MỘT giao dịch (store.commit_checkpoint).
    - Crash recovery (`resume_run`) và typed HITL (`resume_gate`, duyệt nguyên tử, một lần).
    - Store có thể đồng bộ (SQLiteStore) hoặc bất đồng bộ (PostgresStore).

    Lease/heartbeat dùng token riêng cho từng lần acquire; checkpoint và heartbeat
    được fence theo token hiện hành. Side-effect ngoài vẫn cần idempotency key.
    """

    def __init__(
        self,
        workflow_name: str,
        nodes: dict[str, NodeSpec],
        router: dict[str, RouterFn],
        store: Any,
        gate: ActionGate | None = None,
        tracer: Any | None = None,
        snapshot_every: int = 10,
        *,
        worker_id: str | None = None,
        lease_ttl_sec: int = 30,
        heartbeat_sec: float | None = None,
    ) -> None:
        if snapshot_every < 1:
            raise ValueError("snapshot_every must be >= 1")
        if lease_ttl_sec < 1:
            raise ValueError("lease_ttl_sec must be >= 1")
        missing_lease = [name for name in ("acquire_lease", "renew_lease", "release_lease") if not hasattr(store, name)]
        if missing_lease:
            raise ValueError(f"Store lacks mandatory lease capabilities: {\", \".join(missing_lease)}")
        self.workflow_name = workflow_name
        self.nodes = nodes
        self.router = router
        self.store = store
        self.gate = gate or ActionGate()
        self.tracer = tracer
        self.snapshot_every = snapshot_every
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_ttl_sec = lease_ttl_sec
        self.heartbeat_sec = heartbeat_sec if heartbeat_sec is not None else max(1.0, lease_ttl_sec / 3)
        self._lease_owner = contextvars.ContextVar(f"hgao_lease_owner_{id(self)}", default=None)
        self._lease_lost_event = contextvars.ContextVar(f"hgao_lease_lost_{id(self)}", default=None)

    # ------------------------------------------------------------------ helpers
    async def _s(self, method: str, *args: Any, **kwargs: Any) -> Any:
        return await maybe_await(getattr(self.store, method)(*args, **kwargs))

    def _supports(self, method: str) -> bool:
        return hasattr(self.store, method)

    async def _heartbeat_loop(self, run_id: str, owner: str, lost_event: asyncio.Event) -> None:
        """Gia hạn lease định kỳ; mất lease -> đặt cờ để _execute dừng ở điểm kiểm kế tiếp."""
        try:
            while True:
                await asyncio.sleep(self.heartbeat_sec)
                ok = await self._s("renew_lease", run_id, owner, ttl_sec=self.lease_ttl_sec)
                if not ok:
                    lost_event.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # lỗi tạm thời: lần heartbeat sau thử lại; commit vẫn được kiểm lease

    def _check_lease(self) -> None:
        lost_event = self._lease_lost_event.get()
        if lost_event is not None and lost_event.is_set():
            raise LeaseLost(f"Worker {self.worker_id!r} lost the lease for its run")

    async def _acquire_lease(self, run_id: str) -> str:
        required = ("acquire_lease", "renew_lease", "release_lease")
        missing = [name for name in required if not self._supports(name)]
        if missing:
            raise LeaseLost(f"Store lacks mandatory lease capabilities: {', '.join(missing)}")
        if self._supports("acquire_lease"):
            # worker_id là danh tính cấu hình; lease owner phải duy nhất theo từng lần acquire.
            owner_token = f"{self.worker_id}:{uuid.uuid4().hex}"
            ok = await self._s("acquire_lease", run_id, owner_token, ttl_sec=self.lease_ttl_sec)
            if not ok:
                raise LeaseLost(f"Run {run_id} is already leased")
            return owner_token
        raise LeaseLost("Store does not support mandatory lease fencing")

    async def _release_lease(self, run_id: str, owner: str) -> None:
        if self._supports("release_lease"):
            try:
                await self._s("release_lease", run_id, owner)
            except Exception:
                pass

    def _emit_span(self, run_id: str, name: str, attributes: dict[str, Any]) -> None:
        if self.tracer is not None:
            self.tracer.record(run_id=run_id, name=name, attributes=attributes)

    def _validate_resume_payload(self, node: NodeSpec, payload: dict[str, Any]) -> dict[str, Any]:
        model = node.resume_model or node.output_model
        try:
            validated = model.model_validate(payload)
        except ValidationError as exc:
            raise SchemaValidationFailure(
                f"Invalid resume payload for gate '{node.name}': {exc}"
            ) from exc
        return validated.model_dump(mode="json")

    @staticmethod
    def _result_from_row(run_row: dict[str, Any], state: dict[str, Any], **extra: Any) -> RunResult:
        err = run_row.get("error_detail") or None
        return RunResult(
            run_id=str(run_row["run_id"]),
            status=RunStatus(run_row["status"]),
            state=_public_state(state),
            steps_used=run_row["step_count"],
            tokens_used=run_row["tokens_used"],
            current_node=run_row["current_node"],
            error=(err.get("error") or err.get("reason")) if isinstance(err, dict) else None,
            **extra,
        )

    async def _fail(self, ctx: RunContext, node_name: str | None, err: str) -> RunResult:
        ctx.flush_pending_tokens()
        fields: dict[str, Any] = {
            "status": RunStatus.FAILED,
            "step_count": ctx.steps_used,
            "tokens_used": ctx.tokens_used,
            "current_node": node_name,
            "error_detail": {"error": err},
        }
        if self._lease_owner.get() is not None and self._supports("acquire_lease"):
            fields["expect_lease_owner"] = self._lease_owner.get()
            fields["lease_owner"] = None
            fields["lease_expires_at"] = None
        try:
            await self._s("update_run", ctx.run_id, **fields)
        except RuntimeError as exc:
            if "Lease lost" in str(exc):
                raise LeaseLost(str(exc)) from exc
            raise
        self._emit_span(ctx.run_id, "run.failed", {"node": node_name, "error": err})
        return RunResult(
            run_id=ctx.run_id,
            status=RunStatus.FAILED,
            state=_public_state(ctx.state),
            steps_used=ctx.steps_used,
            tokens_used=ctx.tokens_used,
            current_node=node_name,
            error=err,
        )

    # ------------------------------------------------------------------ public API
    async def start(
        self,
        start_node: str,
        initial_input: dict[str, Any],
        *,
        run_id: str | None = None,
        budget_steps: int = 12,
        budget_tokens: int = 40_000,
        idempotency_key: str | None = None,
    ) -> RunResult:
        if start_node not in self.nodes:
            raise KeyError(f"Unknown start node: {start_node}")
        if budget_steps < 1 or budget_tokens < 0:
            raise ValueError("budget_steps must be >= 1 and budget_tokens >= 0")
        if META_KEY in initial_input:
            # Chặn giả mạo approved_gates/node_visits qua input (bypass HITL / loop cap).
            raise ValueError(f"initial_input must not contain reserved key '{META_KEY}'")

        if idempotency_key is not None:
            existing = await self._s("get_run_by_idempotency_key", idempotency_key)
            if existing is not None:
                state = await self._s("reconstruct_state", str(existing["run_id"]))
                return self._result_from_row(existing, state)

        rid = run_id or str(uuid.uuid4())
        await self._s(
            "create_run",
            run_id=rid,
            workflow_name=self.workflow_name,
            budget_steps=budget_steps,
            budget_tokens=budget_tokens,
            current_node=start_node,
            idempotency_key=idempotency_key,
        )
        ctx = RunContext(
            run_id=rid,
            workflow_name=self.workflow_name,
            state=dict(initial_input),
            budget_steps=budget_steps,
            budget_tokens=budget_tokens,
        )
        owner = await self._acquire_lease(rid)
        self._lease_owner.set(owner)
        lost_event = asyncio.Event()
        self._lease_lost_event.set(lost_event)
        hb = asyncio.create_task(self._heartbeat_loop(rid, owner, lost_event))
        try:
            kw: dict[str, Any] = {"expect_lease_owner": owner}
            await self._s(
                "commit_checkpoint",
                rid,
                node_name="__init__",
                state_patch=dict(initial_input),
                is_snapshot=True,
                run_fields={"status": RunStatus.RUNNING},
                **kw,
            )
            return await self._execute(ctx, start_node)
        finally:
            if hb is not None:
                hb.cancel()
            await self._release_lease(rid, owner)
            self._lease_owner.set(None)
            self._lease_lost_event.set(None)

    async def resume_run(self, run_id: str, *, retry_failed: bool = False) -> RunResult:
        """Phục hồi run PENDING/RUNNING (crash) từ checkpoint gần nhất.

        - COMPLETED / TIMED_OUT: trả kết quả, không chạy lại.
        - FAILED: trả kết quả, chỉ chạy lại khi retry_failed=True.
        - SUSPENDED: từ chối (phải đi qua resume_gate, nếu không sẽ tạo gate trùng).
        """
        run_row = await self._s("get_run", run_id)
        if not run_row:
            raise KeyError(f"Run not found: {run_id}")
        status = run_row["status"]
        state = await self._s("reconstruct_state", run_id)
        if status in (RunStatus.COMPLETED.value, RunStatus.TIMED_OUT.value) or (
            status == RunStatus.FAILED.value and not retry_failed
        ):
            return self._result_from_row(run_row, state)
        if status == RunStatus.SUSPENDED.value:
            raise ValueError(f"Run '{run_id}' is SUSPENDED at a gate; use resume_gate()")
        if run_row["workflow_name"] != self.workflow_name:
            raise ValueError(
                f"Run '{run_id}' belongs to workflow '{run_row['workflow_name']}', not '{self.workflow_name}'"
            )

        start_node = run_row["current_node"]
        if not start_node:
            raise ValueError(f"Run '{run_id}' has no current_node to resume")

        meta = dict(state.get(META_KEY, {}))
        node_visits = {str(k): int(v) for k, v in dict(meta.pop("node_visits", {})).items()}
        ctx = RunContext(
            run_id=run_id,
            workflow_name=run_row["workflow_name"],
            state=state,
            budget_steps=run_row["budget_steps"],
            budget_tokens=run_row["budget_tokens"],
            steps_used=run_row["step_count"],
            tokens_used=run_row["tokens_used"],
            metadata=meta,
            node_visits=node_visits,
        )
        self._emit_span(run_id, "run.resumed", {"node": start_node, "steps_used": ctx.steps_used})
        owner = await self._acquire_lease(run_id)
        self._lease_owner.set(owner)
        lost_event = asyncio.Event()
        self._lease_lost_event.set(lost_event)
        hb = asyncio.create_task(self._heartbeat_loop(run_id, owner, lost_event))
        try:
            return await self._execute(ctx, start_node)
        finally:
            if hb is not None:
                hb.cancel()
            await self._release_lease(run_id, owner)
            self._lease_owner.set(None)
            self._lease_lost_event.set(None)

    async def resume_gate(
        self,
        gate_id: str,
        resume_payload: dict[str, Any],
        *,
        approved: bool = True,
        now: datetime | None = None,
    ) -> RunResult:
        """Duyệt/từ chối một gate WAITING. Nguyên tử + chỉ một lần (chống duyệt trùng)."""
        gate_row = await self._s("get_gate", gate_id)
        if not gate_row:
            raise KeyError(f"Gate not found: {gate_id}")
        if gate_row["status"] != GateStatus.WAITING.value:
            raise ValueError(f"Gate '{gate_id}' is not WAITING (status={gate_row['status']})")

        run_id = str(gate_row["run_id"])
        node_name = gate_row["node_name"]
        if node_name not in self.nodes:
            raise KeyError(f"Gate '{gate_id}' references unknown node '{node_name}'")
        node = self.nodes[node_name]
        current = now or datetime.now(timezone.utc)

        if current >= parse_utc(gate_row["expires_at"]):
            await self._s(
                "resolve_gate_atomic",
                gate_id,
                GateStatus.EXPIRED,
                {"reason": "TTL expired before approval"},
                run_id=run_id,
                run_fields={
                    "status": RunStatus.TIMED_OUT,
                    "error_detail": {"reason": f"Gate {gate_id} expired"},
                },
                expect_run_status=RunStatus.SUSPENDED,
            )
            raise ValueError(f"Gate '{gate_id}' expired at {gate_row['expires_at']}")

        run_row = await self._s("get_run", run_id)
        if not run_row or run_row["status"] != RunStatus.SUSPENDED.value or run_row["current_node"] != node_name:
            raise ValueError(f"Run '{run_id}' is not suspended at node '{node_name}'")

        validated_payload = self._validate_resume_payload(node, resume_payload)

        if not approved:
            ok = await self._s(
                "resolve_gate_atomic",
                gate_id,
                GateStatus.REJECTED,
                validated_payload,
                run_id=run_id,
                run_fields={
                    "status": RunStatus.FAILED,
                    "error_detail": {"error": f"Gate '{node_name}' rejected", "payload": validated_payload},
                },
                expect_run_status=RunStatus.SUSPENDED,
                **({"expect_lease_owner": self._lease_owner.get()} if self._supports("acquire_lease") and self._lease_owner.get() and (run_row.get("lease_owner") == self._lease_owner.get()) else {}),
            )
            if not ok:
                raise ValueError(f"Gate '{gate_id}' was already resolved concurrently")
            state = await self._s("reconstruct_state", run_id)
            run_row = await self._s("get_run", run_id)
            return self._result_from_row(run_row, state, gate_id=gate_id)

        state = await self._s("reconstruct_state", run_id)
        meta = dict(state.get(META_KEY, {}))
        approved_gates = dict(meta.get("approved_gates", {}))
        approved_gates[node_name] = validated_payload
        meta["approved_gates"] = approved_gates
        patch = {META_KEY: meta, f"{node_name}_approval": validated_payload}

        ok = await self._s(
            "resolve_gate_atomic",
            gate_id,
            GateStatus.APPROVED,
            validated_payload,
            run_id=run_id,
            run_fields={"status": RunStatus.RUNNING, "current_node": node_name, "resume_ttl_at": None},
            checkpoint={"node_name": f"{node_name}:gate_approved", "state_patch": patch, "is_snapshot": False},
            expect_run_status=RunStatus.SUSPENDED,
            **({"expect_lease_owner": self._lease_owner.get()} if self._supports("acquire_lease") and self._lease_owner.get() and (run_row.get("lease_owner") == self._lease_owner.get()) else {}),
        )
        if not ok:
            raise ValueError(f"Gate '{gate_id}' was already resolved concurrently")
        self._emit_span(run_id, "gate.approved", {"gate_id": gate_id, "node": node_name})
        return await self.resume_run(run_id)

    # ------------------------------------------------------------------ engine
    async def _execute(self, ctx: RunContext, start_node: str) -> RunResult:
        current: str | None = start_node

        while current is not None:
            self._check_lease()
            if current not in self.nodes:
                return await self._fail(ctx, current, f"Unknown node '{current}'")
            node = self.nodes[current]
            visits = ctx.node_visits.get(current, 0)
            if node.max_visits is not None and visits >= node.max_visits:
                return await self._fail(
                    ctx, current, f"LoopExhausted: node '{current}' exceeded max_visits={node.max_visits}"
                )
            # Kiểm budget TRƯỚC khi chạy node để không phát sinh side-effect vượt trần.
            if ctx.steps_used >= ctx.budget_steps:
                return await self._fail(
                    ctx, current, f"Exceeded max steps ({ctx.steps_used} >= {ctx.budget_steps}) before node '{current}'"
                )
            if ctx.tokens_used >= ctx.budget_tokens:
                return await self._fail(
                    ctx, current, f"Exceeded max tokens ({ctx.tokens_used} >= {ctx.budget_tokens}) before node '{current}'"
                )

            try:
                inp = node.input_model.model_validate(_public_state(ctx.state))
                if node.side_effect or node.requires_hitl:
                    self.gate.check(ctx, node, inp)
            except GateSuspended as suspend:
                ttl_at = (datetime.now(timezone.utc) + timedelta(seconds=suspend.ttl_sec)).isoformat()
                _skw: dict[str, Any] = {"expect_lease_owner": self._lease_owner.get()}
                await self._s(
                    "suspend_at_gate",
                    ctx.run_id,
                    gate_id=suspend.gate_id,
                    node_name=current,
                    suspend_payload=suspend.suspend_payload,
                    expires_at=ttl_at,
                    run_fields={
                        "status": RunStatus.SUSPENDED,
                        "step_count": ctx.steps_used,
                        "tokens_used": ctx.tokens_used,
                        "current_node": current,
                        "resume_ttl_at": ttl_at,
                        "lease_owner": None,
                        "lease_expires_at": None,
                    },
                    **_skw,
                )
                self._emit_span(
                    ctx.run_id,
                    "gate.suspended",
                    {"gate_id": suspend.gate_id, "node": current, "ttl_sec": suspend.ttl_sec},
                )
                return RunResult(
                    run_id=ctx.run_id,
                    status=RunStatus.SUSPENDED,
                    state=_public_state(ctx.state),
                    steps_used=ctx.steps_used,
                    tokens_used=ctx.tokens_used,
                    current_node=current,
                    gate_id=suspend.gate_id,
                )
            except Exception as exc:
                return await self._fail(ctx, current, str(exc))

            ctx.idempotency_key = f"{ctx.run_id}:{current}:{visits}"
            # Node có side_effect KHÔNG được retry: lỗi sau khi đã gây side-effect sẽ lặp lại nó.
            attempts = 1 if node.side_effect else node.max_retries + 1
            last_error: str | None = None
            validated_out = None
            for attempt in range(attempts):
                try:
                    raw_out = await node.fn(ctx, inp)
                    raw_dict = raw_out.model_dump() if hasattr(raw_out, "model_dump") else raw_out
                    validated_out = node.output_model.model_validate(raw_dict)
                    break
                except ValidationError as exc:
                    last_error = f"Schema validation failed on attempt {attempt + 1}: {exc}"
                except Exception as exc:
                    last_error = f"Node '{current}' error on attempt {attempt + 1}: {type(exc).__name__}: {exc}"
            ctx.idempotency_key = None

            if validated_out is None:
                return await self._fail(ctx, current, last_error or f"Node '{current}' failed")

            self.gate.mark_executed(ctx, node)
            try:
                ctx.commit_step(current)
            except BudgetExceeded as exc:
                self._emit_span(ctx.run_id, "budget.exceeded", {"node": current, "error": str(exc)})
                return await self._fail(ctx, current, str(exc))

            patch = validated_out.model_dump(mode="json")
            patch.pop(META_KEY, None)  # output không được ghi đè metadata điều khiển
            patch[META_KEY] = ctx.persistent_meta()
            ctx.state.update(patch)
            try:
                next_node = self.router.get(current, lambda _: None)(_public_state(ctx.state))
            except Exception as exc:
                return await self._fail(ctx, current, f"Router error after '{current}': {exc}")
            if next_node is not None and next_node not in self.nodes:
                return await self._fail(ctx, current, f"Router returned unknown node '{next_node}'")

            is_snapshot = (ctx.steps_used % self.snapshot_every) == 0
            _ckw: dict[str, Any] = {}
            if self._lease_owner.get() is not None:
                _ckw["expect_lease_owner"] = self._lease_owner.get()
            _fields: dict[str, Any] = {
                "status": RunStatus.RUNNING if next_node else RunStatus.COMPLETED,
                "step_count": ctx.steps_used,
                "tokens_used": ctx.tokens_used,
                "current_node": next_node,
            }
            if not next_node:
                _fields["lease_owner"] = None
                _fields["lease_expires_at"] = None
            if node.side_effect and self._supports("enqueue_outbox"):
                _ckw["outbox"] = {
                    "node_name": current,
                    "idempotency_key": f"{ctx.run_id}:{current}:{visits}",
                    "payload": {k: v for k, v in patch.items() if k != META_KEY},
                }
            try:
                await self._s(
                    "commit_checkpoint",
                    ctx.run_id,
                    node_name=current,
                    state_patch=dict(ctx.state) if is_snapshot else patch,
                    is_snapshot=is_snapshot,
                    run_fields=_fields,
                    **_ckw,
                )
            except RuntimeError as exc:
                if "Lease lost" in str(exc):
                    raise LeaseLost(str(exc)) from exc
                raise
            self._emit_span(
                ctx.run_id,
                "node.completed",
                {
                    "node": current,
                    "next": next_node,
                    "steps_used": ctx.steps_used,
                    "tokens_used": ctx.tokens_used,
                    "snapshot": is_snapshot,
                },
            )
            current = next_node

        return RunResult(
            run_id=ctx.run_id,
            status=RunStatus.COMPLETED,
            state=_public_state(ctx.state),
            steps_used=ctx.steps_used,
            tokens_used=ctx.tokens_used,
            current_node=None,
        )


class OutboxDispatcher:
    """Giao các bản ghi outbox cho hệ thống ngoài (ít nhất một lần).

    Handler nhận (record) với record chứa `idempotency_key` ổn định — phía hệ
    ngoài phải dùng khóa này để chống trùng khi crash xảy ra sau khi xử lý
    nhưng trước khi đánh dấu DONE. Handler có thể là hàm thường hoặc async.
    """

    def __init__(self, store: Any, handler: Any, *, batch: int = 100) -> None:
        self.store = store
        self.handler = handler
        self.batch = batch

    async def _s(self, method: str, *args: Any, **kwargs: Any) -> Any:
        return await maybe_await(getattr(self.store, method)(*args, **kwargs))

    async def drain(self) -> dict[str, int]:
        stats = {"claimed": 0, "done": 0, "failed": 0}
        rows = await self._s("claim_outbox", self.batch)
        stats["claimed"] = len(rows)
        for rec in rows:
            try:
                res = self.handler(rec)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:  # handler lỗi -> trả lại PENDING để thử lại
                released = await self._s(
                    "mark_outbox_failed", rec["outbox_id"],
                    f"{type(exc).__name__}: {exc}", rec["claim_token"],
                )
                if released:
                    stats["failed"] += 1
            else:
                completed = await self._s("mark_outbox_done", rec["outbox_id"], rec["claim_token"])
                if completed:
                    stats["done"] += 1
                else:
                    # Claim lease đã bị reclaim; worker cũ không được finalize.
                    stats["failed"] += 1
        return stats

