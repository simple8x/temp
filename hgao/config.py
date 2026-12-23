"""Đọc cấu hình từ biến môi trường HGAO_* (xem .env.example).

Mọi biến đều có giá trị mặc định an toàn; `HGAOSettings.from_env()` là điểm
đọc duy nhất được CLI và các adapter dùng, thay cho việc rải `os.environ.get`
khắp nơi như v1.0.1.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer, got {raw!r}") from exc


def _float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be a number, got {raw!r}") from exc


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class HGAOSettings:
    db_backend: str = "sqlite"  # sqlite | postgres
    sqlite_path: str = "./.hgao_data/hgao.db"
    postgres_dsn: str = ""
    artifact_dir: str = "./.hgao_data/artifacts"
    trace_path: str = "./.hgao_data/traces.jsonl"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = ""
    llm_model_fast: str = "gpt-4o-mini"
    llm_model_reasoning: str = "o3-mini"
    sandbox_mode: str = "subprocess"  # subprocess | docker
    docker_image: str = "python:3.11-slim"
    sandbox_network_none: bool = True
    stale_timeout_sec: int = 300
    sweep_interval_sec: int = 60
    lease_ttl_sec: int = 30
    worker_id: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "HGAOSettings":
        e: Mapping[str, str] = os.environ if env is None else env
        backend = (e.get("HGAO_DB_BACKEND") or "sqlite").strip().lower()
        if backend not in ("sqlite", "postgres"):
            raise ValueError(f"HGAO_DB_BACKEND must be 'sqlite' or 'postgres', got {backend!r}")
        return cls(
            db_backend=backend,
            sqlite_path=e.get("HGAO_SQLITE_PATH") or "./.hgao_data/hgao.db",
            postgres_dsn=e.get("HGAO_POSTGRES_DSN") or "",
            artifact_dir=e.get("HGAO_ARTIFACT_DIR") or "./.hgao_data/artifacts",
            trace_path=e.get("HGAO_TRACE_PATH") or "./.hgao_data/traces.jsonl",
            llm_base_url=e.get("HGAO_LLM_BASE_URL") or "http://localhost:11434/v1",
            llm_api_key=e.get("HGAO_LLM_API_KEY") or "",
            llm_model_fast=e.get("HGAO_LLM_MODEL_FAST") or "gpt-4o-mini",
            llm_model_reasoning=e.get("HGAO_LLM_MODEL_REASONING") or "o3-mini",
            sandbox_mode=(e.get("HGAO_SANDBOX_MODE") or "subprocess").strip().lower(),
            docker_image=e.get("HGAO_DOCKER_IMAGE") or "python:3.11-slim",
            sandbox_network_none=_bool(e, "HGAO_SANDBOX_NETWORK_NONE", True),
            stale_timeout_sec=_int(e, "HGAO_STALE_TIMEOUT_SEC", 300),
            sweep_interval_sec=_int(e, "HGAO_SWEEP_INTERVAL_SEC", 60),
            lease_ttl_sec=_int(e, "HGAO_LEASE_TTL_SEC", 30),
            worker_id=e.get("HGAO_WORKER_ID") or "",
        )

    def llm_tier_models(self) -> dict[str, str]:
        return {"fast": self.llm_model_fast, "reasoning": self.llm_model_reasoning}

    def sqlite_db_path(self) -> Path:
        return Path(self.sqlite_path)

    def as_dict(self) -> dict[str, Any]:
        """Trạng thái cấu hình để hiển thị/log; API key bị che."""
        d = dict(self.__dict__)
        if d.get("llm_api_key"):
            d["llm_api_key"] = "***"
        return d
