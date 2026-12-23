from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from hgao.adapters.llm_router import MockLLMRouter
from hgao.core.contracts import NodeSpec, RunContext
from hgao.core.gate import ActionGate
from hgao.core.runtime import GraphRuntime


class ResearchInput(BaseModel):
    topic: str


class ResearchOutput(BaseModel):
    brief: str
    draft_version: int = 1


class ReviewInput(BaseModel):
    brief: str
    draft_version: int


class ReviewOutput(BaseModel):
    approved: bool
    feedback: str
    draft_version: int


class PublishInput(BaseModel):
    brief: str
    draft_version: int


class ApprovalDecision(BaseModel):
    reviewer: str = Field(min_length=1)
    note: str = ""


class PublishOutput(BaseModel):
    published: bool
    published_summary: str


def workflow_topology() -> tuple[str, list[str], list[tuple[str, str, str]]]:
    nodes = ["researcher", "reviewer", "publisher"]
    edges = [
        ("researcher", "reviewer", "brief"),
        ("reviewer", "reviewer", "revise (max 2)"),
        ("reviewer", "publisher", "approved + HITL gate"),
    ]
    return "research_and_publish", nodes, edges


def build_research_publish_runtime(
    store: Any,
    llm: MockLLMRouter | None = None,
    tracer: Any | None = None,
    *,
    approve_on_attempt: int = 2,
    worker_id: str | None = None,
    lease_ttl_sec: int = 30,
) -> GraphRuntime:
    router_llm = llm or MockLLMRouter()

    async def researcher_fn(ctx: RunContext, inp: ResearchInput) -> ResearchOutput:
        resp = await router_llm.complete(f"Research topic: {inp.topic}", tier="fast")
        ctx.record_tokens(resp.tokens_used)
        return ResearchOutput(brief=f"Brief about '{inp.topic}': {resp.content}", draft_version=1)

    async def reviewer_fn(ctx: RunContext, inp: ReviewInput) -> ReviewOutput:
        attempt = ctx.node_visits.get("reviewer", 0) + 1
        resp = await router_llm.complete(f"Review v{inp.draft_version}: {inp.brief}", tier="reasoning")
        ctx.record_tokens(resp.tokens_used)
        if attempt >= approve_on_attempt:
            return ReviewOutput(approved=True, feedback="Đạt yêu cầu xuất bản", draft_version=inp.draft_version)
        return ReviewOutput(
            approved=False,
            feedback=f"Cần bổ sung dẫn chứng (lần {attempt})",
            draft_version=inp.draft_version + 1,
        )

    async def publisher_fn(ctx: RunContext, inp: PublishInput) -> PublishOutput:
        return PublishOutput(
            published=True,
            published_summary=f"Đã xuất bản bản v{inp.draft_version}: {inp.brief[:80]}",
        )

    nodes = {
        "researcher": NodeSpec(
            name="researcher",
            input_model=ResearchInput,
            output_model=ResearchOutput,
            fn=researcher_fn,
            role="researcher",
            description="Thu thập thông tin và tạo brief ngắn",
        ),
        "reviewer": NodeSpec(
            name="reviewer",
            input_model=ReviewInput,
            output_model=ReviewOutput,
            fn=reviewer_fn,
            max_visits=3,
            role="reviewer",
            description="Phản biện chất lượng brief (bounded loop)",
        ),
        "publisher": NodeSpec(
            name="publisher",
            input_model=PublishInput,
            output_model=PublishOutput,
            fn=publisher_fn,
            side_effect=True,
            requires_hitl=True,
            suspend_model=PublishInput,
            resume_model=ApprovalDecision,
            hitl_ttl_sec=3600,
            role="publisher",
            description="Xuất bản sau khi qua ActionGate HITL",
        ),
    }

    router = {
        "researcher": lambda state: "reviewer",
        "reviewer": lambda state: "publisher" if state.get("approved") else "reviewer",
        "publisher": lambda state: None,
    }

    return GraphRuntime(
        workflow_name="research_and_publish",
        nodes=nodes,
        router=router,
        store=store,
        gate=ActionGate(gate_store=store),
        tracer=tracer,
        worker_id=worker_id,
        lease_ttl_sec=lease_ttl_sec,
    )
