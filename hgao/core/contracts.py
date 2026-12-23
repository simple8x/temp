from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Type

from pydantic import BaseModel


#: Khóa dành riêng trong state để lưu metadata bền vững (approved_gates, node_visits,
#: executed_side_effects). Không cho input/output của người dùng ghi vào khóa này.
META_KEY = "__meta__"


class RunStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUSPENDED = "SUSPENDED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


class GateStatus(str, Enum):
    WAITING = "WAITING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class BudgetExceeded(RuntimeError):
    """Vượt trần max_steps hoặc max_tokens của workflow."""


class LoopExhausted(RuntimeError):
    """Vòng lặp bounded loop chạm trần max_turns mà chưa thỏa điều kiện dừng."""


class PolicyDenied(PermissionError):
    """ActionGate từ chối thực thi node có side-effect."""


class SchemaValidationFailure(ValueError):
    """Output/resume payload không khớp Pydantic schema sau số lần retry cho phép."""


class LeaseLost(RuntimeError):
    """Worker mất lease (worker khác đã takeover) -> dừng ngay, không được commit nữa."""


class GateSuspended(Exception):
    """Ngoại lệ điều khiển báo runtime phải tạm dừng để chờ duyệt HITL."""

    def __init__(
        self,
        gate_id: str,
        node_name: str,
        suspend_payload: dict[str, Any],
        resume_model: Type[BaseModel],
        ttl_sec: int,
    ) -> None:
        super().__init__(f"Suspended at gate '{node_name}' (gate_id={gate_id})")
        self.gate_id = gate_id
        self.node_name = node_name
        self.suspend_payload = suspend_payload
        self.resume_model = resume_model
        self.ttl_sec = ttl_sec


@dataclass
class RunContext:
    run_id: str
    workflow_name: str
    state: dict[str, Any] = field(default_factory=dict)
    budget_steps: int = 12
    budget_tokens: int = 40_000
    steps_used: int = 0
    tokens_used: int = 0
    artifacts: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    node_visits: dict[str, int] = field(default_factory=dict)
    #: Khóa idempotency ổn định cho lần thực thi node hiện tại (run_id:node:visit).
    #: Node có side_effect nên chuyển khóa này cho hệ thống ngoài (API thanh toán, publish...)
    #: để không bị lặp khi crash xảy ra sau side-effect nhưng trước khi checkpoint.
    idempotency_key: str | None = None
    _pending_tokens: int = 0

    def record_tokens(self, tokens: int) -> None:
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        self._pending_tokens += tokens

    def flush_pending_tokens(self) -> None:
        """Ghi nhận token của các lần thử thất bại (không tăng step)."""
        self.tokens_used += self._pending_tokens
        self._pending_tokens = 0

    def persistent_meta(self) -> dict[str, Any]:
        meta = dict(self.metadata)
        meta["node_visits"] = dict(self.node_visits)
        return meta

    def commit_step(self, node_name: str) -> None:
        self.steps_used += 1
        self.tokens_used += self._pending_tokens
        self._pending_tokens = 0
        self.node_visits[node_name] = self.node_visits.get(node_name, 0) + 1
        if self.steps_used > self.budget_steps:
            raise BudgetExceeded(
                f"Exceeded max steps ({self.steps_used} > {self.budget_steps}) at node '{node_name}'"
            )
        if self.tokens_used > self.budget_tokens:
            raise BudgetExceeded(
                f"Exceeded max tokens ({self.tokens_used} > {self.budget_tokens}) at node '{node_name}'"
            )


NodeFn = Callable[[RunContext, BaseModel], Awaitable[BaseModel | dict[str, Any]]]


@dataclass
class NodeSpec:
    name: str
    input_model: Type[BaseModel]
    output_model: Type[BaseModel]
    fn: NodeFn
    max_retries: int = 2
    max_visits: int | None = None
    side_effect: bool = False
    requires_hitl: bool = False
    suspend_model: Type[BaseModel] | None = None
    resume_model: Type[BaseModel] | None = None
    hitl_ttl_sec: int = 86_400
    role: str = "worker"
    description: str = ""


def parse_utc(value: Any) -> "datetime":
    """Chuẩn hóa timestamp từ SQLite (chuỗi ISO) hoặc Postgres (datetime) về UTC-aware."""
    from datetime import datetime, timezone

    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


async def maybe_await(value: Any) -> Any:
    """Cho phép runtime dùng cả store đồng bộ (SQLite) lẫn bất đồng bộ (asyncpg)."""
    import inspect

    if inspect.isawaitable(value):
        return await value
    return value
