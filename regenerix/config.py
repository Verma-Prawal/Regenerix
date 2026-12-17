"""Settings from environment variables. API keys are only read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    runs_dir: Path = field(default_factory=lambda: Path(os.getenv("REGENERIX_RUNS_DIR", str(REPO_ROOT / "runs"))).resolve())

    # LLM
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o"))
    openai_base_url: str | None = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL") or None)

    # Execution
    test_timeout_s: int = field(default_factory=lambda: _int("REGENERIX_TEST_TIMEOUT_S", 600))
    mutant_timeout_s: int = field(default_factory=lambda: _int("REGENERIX_MUTANT_TIMEOUT_S", 60))
    mutation_workers: int = field(default_factory=lambda: _int("REGENERIX_MUTATION_WORKERS", 2))
    max_repairs: int = field(default_factory=lambda: _int("REGENERIX_MAX_REPAIRS", 2))
    worker_threads: int = field(default_factory=lambda: _int("REGENERIX_WORKER_THREADS", 1))

    # Healing
    heal_threshold: float = field(default_factory=lambda: _float("REGENERIX_HEAL_THRESHOLD", 0.62))
    heal_margin: float = field(default_factory=lambda: _float("REGENERIX_HEAL_MARGIN", 0.08))

    # Dashboard: if set, runs that call an LLM require header X-API-Key
    api_key: str | None = field(default_factory=lambda: os.getenv("APP_API_KEY") or None)

    # Monitoring: if set, GET /metrics requires "Authorization: Bearer <token>" (Prometheus: authorization.credentials)
    metrics_token: str | None = field(default_factory=lambda: os.getenv("METRICS_TOKEN") or None)


def get_settings() -> Settings:
    return Settings()
