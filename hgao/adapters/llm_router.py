from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class LLMResponse:
    content: str
    model: str
    tokens_used: int
    raw: dict[str, Any] | None = field(default=None, repr=False)


class LLMRouterError(RuntimeError):
    """Lỗi gọi LLM (HTTP lỗi, phản hồi sai định dạng). Không chứa API key."""


class MockLLMRouter:
    """Router cục bộ để test và chạy demo không cần API key."""

    def __init__(self, handler: Callable[[str, str], str] | None = None) -> None:
        self.handler = handler
        self.calls: list[dict[str, str]] = []

    async def complete(self, prompt: str, *, tier: str = "fast", system: str | None = None) -> LLMResponse:
        self.calls.append({"prompt": prompt, "tier": tier, "system": system})
        text = self.handler(prompt, tier) if self.handler else f"[{tier}] {prompt[:80]}"
        tokens = max(16, (len(prompt) + len(text)) // 4)
        return LLMResponse(content=text, model=f"mock-{tier}", tokens_used=tokens)


class OpenAICompatibleRouter:
    """Adapter production gọi OpenAI / vLLM / Ollama / LiteLLM proxy qua httpx.

    httpx được import lười (chỉ khi gọi complete), nên chạy offline với MockLLMRouter
    không cần cài httpx. Đã test với HTTP server giả lập cục bộ; chưa test với API thật
    (không có API key trong môi trường kiểm) — giao diện tuân thủ chuẩn
    OpenAI-compatible `/chat/completions` nên chạy được với OpenAI/vLLM/Ollama thật.

    v1.1.0: hỗ trợ `system` prompt, timeout riêng theo tier (`tier_timeouts`),
    `extra_body` (vd temperature), và `ahealth()` để kiểm tra endpoint.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        tier_models: dict[str, str] | None = None,
        timeout_sec: float = 60.0,
        *,
        max_retries: int = 2,
        tier_timeouts: dict[str, float] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.tier_models = dict(tier_models or {"fast": "gpt-4o-mini", "reasoning": "o3-mini"})
        if "fast" not in self.tier_models:
            raise ValueError("tier_models must define a 'fast' tier (fallback)")
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.tier_timeouts = dict(tier_timeouts or {})
        self.extra_body = dict(extra_body or {})

    @property
    def api_key(self) -> str:
        return self._api_key

    def __repr__(self) -> str:  # không lộ API key qua log/trace
        return f"OpenAICompatibleRouter(base_url={self.base_url!r}, tiers={sorted(self.tier_models)})"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "OpenAICompatibleRouter":
        import os

        e = env if env is not None else os.environ
        key = e.get("HGAO_LLM_API_KEY", "")
        if not key or key == "your-api-key-here":
            raise ValueError("HGAO_LLM_API_KEY is not set")
        return cls(
            base_url=e.get("HGAO_LLM_BASE_URL", "http://localhost:11434/v1"),
            api_key=key,
            tier_models={
                "fast": e.get("HGAO_LLM_MODEL_FAST", "gpt-4o-mini"),
                "reasoning": e.get("HGAO_LLM_MODEL_REASONING", "o3-mini"),
            },
        )

    async def complete(self, prompt: str, *, tier: str = "fast", system: str | None = None) -> LLMResponse:
        import asyncio

        import httpx  # lazy import

        model = self.tier_models.get(tier, self.tier_models["fast"])
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        payload = {"model": model, "messages": messages, **self.extra_body}
        url = f"{self.base_url}/chat/completions"
        timeout = float(self.tier_timeouts.get(tier, self.timeout_sec))

        last_exc: Exception | None = None
        async with httpx.AsyncClient(timeout=timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(url, headers=headers, json=payload)
                except httpx.TransportError as exc:
                    last_exc = exc
                else:
                    if resp.status_code == 429 or resp.status_code >= 500:
                        last_exc = LLMRouterError(f"LLM HTTP {resp.status_code} from {url}")
                    elif resp.status_code >= 400:
                        raise LLMRouterError(f"LLM HTTP {resp.status_code} from {url}: {resp.text[:200]}")
                    else:
                        return self._parse(resp, model)
                if attempt < self.max_retries:
                    await asyncio.sleep(min(2.0, 0.25 * (2 ** attempt)))
        raise LLMRouterError(f"LLM request failed after {self.max_retries + 1} attempts: {last_exc}")

    async def ahealth(self) -> bool:
        """Kiểm tra endpoint sống được (GET /models). False nếu lỗi mạng/HTTP."""
        import httpx

        try:
            async with httpx.AsyncClient(timeout=min(self.timeout_sec, 10.0)) as client:
                resp = await client.get(
                    f"{self.base_url}/models",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
            return resp.status_code < 400
        except Exception:
            return False

    @staticmethod
    def _parse(resp: Any, model: str) -> LLMResponse:
        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMRouterError(f"Malformed LLM response: {type(exc).__name__}") from exc
        if not isinstance(content, str):
            raise LLMRouterError("Malformed LLM response: content is not a string")
        usage = data.get("usage") or {}
        try:
            tokens = max(0, int(usage.get("total_tokens", 0)))
        except (TypeError, ValueError):
            tokens = 0
        return LLMResponse(content=content, model=str(data.get("model") or model), tokens_used=tokens, raw=data)
