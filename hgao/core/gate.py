from __future__ import annotations

import uuid
from typing import Any, Callable, Protocol

from pydantic import BaseModel

from .contracts import GateStatus, GateSuspended, NodeSpec, PolicyDenied, RunContext


PolicyRule = Callable[[RunContext, NodeSpec, BaseModel], tuple[bool, str]]


def side_effect_key(ctx: RunContext, node: NodeSpec) -> str:
    return f"{ctx.run_id}:{node.name}:{ctx.node_visits.get(node.name, 0)}"


class GateStoreProtocol(Protocol):
    def get_gate(self, gate_id: str) -> dict[str, Any] | None: ...

    def resolve_gate(
        self,
        gate_id: str,
        status: GateStatus,
        resume_payload: dict[str, Any],
    ) -> bool: ...


class ActionGate:
    """Chốt kiểm soát tại ranh giới hành động (action boundary).

    - Kiểm tra policy (RBAC / tenant / domain rule).
    - Chặn side-effect lặp dựa trên khóa idempotency lưu BỀN VỮNG trong ctx.metadata
      (được checkpoint cùng state; v1.0 dùng set trong RAM nên mất khi restart).
    - requires_hitl=True mà chưa có phê duyệt cho lần ghé hiện tại: phát GateSuspended.
      Việc ghi gate xuống store do GraphRuntime làm nguyên tử cùng trạng thái SUSPENDED.

    Tham số `gate_store` giữ để tương thích API v1.0 nhưng không còn được dùng.
    """

    def __init__(
        self,
        gate_store: GateStoreProtocol | None = None,
        policies: list[PolicyRule] | None = None,
    ) -> None:
        self.gate_store = gate_store
        self.policies = list(policies or [])

    def register_policy(self, rule: PolicyRule) -> None:
        self.policies.append(rule)

    def check(self, ctx: RunContext, node: NodeSpec, inp: BaseModel) -> None:
        for rule in self.policies:
            allowed, reason = rule(ctx, node, inp)
            if not allowed:
                raise PolicyDenied(f"Policy denied node '{node.name}': {reason}")

        if node.side_effect:
            idem_key = side_effect_key(ctx, node)
            if idem_key in ctx.metadata.get("executed_side_effects", []):
                raise PolicyDenied(f"Duplicate side-effect blocked for '{idem_key}'")

        approved_gates: dict[str, Any] = ctx.metadata.get("approved_gates", {})
        if node.requires_hitl and node.name not in approved_gates:
            resume_model = node.resume_model or node.output_model
            suspend_model = node.suspend_model or node.input_model
            suspend_obj = suspend_model.model_validate(inp.model_dump())
            raise GateSuspended(
                gate_id=str(uuid.uuid4()),
                node_name=node.name,
                suspend_payload=suspend_obj.model_dump(mode="json"),
                resume_model=resume_model,
                ttl_sec=node.hitl_ttl_sec,
            )

    def mark_executed(self, ctx: RunContext, node: NodeSpec) -> None:
        """Gọi TRƯỚC khi node_visits tăng (khóa = lần ghé vừa thực thi)."""
        if node.side_effect:
            executed = list(ctx.metadata.get("executed_side_effects", []))
            executed.append(side_effect_key(ctx, node))
            ctx.metadata["executed_side_effects"] = executed
        if node.requires_hitl:
            # Phê duyệt chỉ có hiệu lực cho đúng một lần thực thi node.
            approved = dict(ctx.metadata.get("approved_gates", {}))
            approved.pop(node.name, None)
            ctx.metadata["approved_gates"] = approved
