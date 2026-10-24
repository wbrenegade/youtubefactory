"""Settings from environment variables and an optional .env file. Secrets never live in source code."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def load_dotenv(path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE, # comments). Existing environment variables win."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _flag(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    root: Path
    llm_provider: str = "none"  # none | ollama | openai_compatible | anthropic
    llm_model: str = ""
    ollama_url: str = "http://localhost:11434"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    paid_api_enabled: bool = False
    max_spend_usd: float = 0.0
    price_input_per_mtok: float = 0.0
    price_output_per_mtok: float = 0.0
    youtube_api_key: str = ""
    youtube_max_searches: int = 10
    discovery_max_quota: int = 3000  # Phase 4: refuse a discovery run estimated above this many units
    yt_search_cache_hours: float = 168.0
    yt_details_cache_hours: float = 48.0
    research_model: str = "gpt-5.6-luna"  # Phase 5 web_search discovery model (URL discovery/triage only)
    research_cache_days: float = 30.0
    script_provider: str = ""  # production script model (Phase 3.1); empty = use llm_provider
    script_model: str = ""
    reasoning_effort: str = "medium"
    llm_timeout_s: float = 900.0
    llm_retries: int = 2
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def projects_dir(self) -> Path:
        return self.root / "projects"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def spend_ledger(self) -> Path:
        return self.root / "logs" / "llm_spend.json"

    @property
    def is_paid_provider(self) -> bool:
        return self.llm_provider in {"openai_compatible", "anthropic"} and not self.openai_base_url.startswith("http://localhost")

    def describe(self) -> dict[str, object]:
        """Safe summary for logs: never includes secret values."""
        return {
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "script_provider": self.script_provider or None,
            "script_model": self.script_model or None,
            "ollama_url": self.ollama_url if self.llm_provider == "ollama" else None,
            "paid_api_enabled": self.paid_api_enabled,
            "max_spend_usd": self.max_spend_usd,
            "openai_api_key_set": bool(self.openai_api_key),
            "anthropic_api_key_set": bool(self.anthropic_api_key),
            "youtube_api_key_set": bool(self.youtube_api_key),
        }


def load_settings(root: Path | None = None, env: dict[str, str] | None = None) -> Settings:
    root = root or PROJECT_ROOT
    merged = load_dotenv(root / ".env")
    merged.update({k: v for k, v in (env if env is not None else os.environ).items()})
    get = merged.get
    return Settings(
        root=root,
        llm_provider=(get("YTF_LLM_PROVIDER") or "none").strip().lower(),
        llm_model=get("YTF_LLM_MODEL") or "",
        ollama_url=get("YTF_OLLAMA_URL") or "http://localhost:11434",
        openai_base_url=get("YTF_OPENAI_BASE_URL") or "https://api.openai.com/v1",
        openai_api_key=get("OPENAI_API_KEY") or "",
        anthropic_api_key=get("ANTHROPIC_API_KEY") or "",
        paid_api_enabled=_flag(get("YTF_PAID_API_ENABLED"), False),
        max_spend_usd=float(get("YTF_MAX_SPEND_USD") or 0.0),
        price_input_per_mtok=float(get("YTF_PRICE_INPUT_PER_MTOK") or 0.0),
        price_output_per_mtok=float(get("YTF_PRICE_OUTPUT_PER_MTOK") or 0.0),
        youtube_api_key=get("YOUTUBE_API_KEY") or "",
        youtube_max_searches=int(get("YTF_YOUTUBE_MAX_SEARCHES") or 10),
        discovery_max_quota=int(get("YTF_DISCOVERY_MAX_QUOTA") or 3000),
        yt_search_cache_hours=float(get("YTF_YT_SEARCH_CACHE_HOURS") or 168),
        yt_details_cache_hours=float(get("YTF_YT_DETAILS_CACHE_HOURS") or 48),
        research_model=get("YTF_RESEARCH_MODEL") or "gpt-5.6-luna",
        research_cache_days=float(get("YTF_RESEARCH_CACHE_DAYS") or 30),
        script_provider=(get("YTF_SCRIPT_PROVIDER") or "").strip().lower(),
        script_model=get("YTF_SCRIPT_MODEL") or "",
        reasoning_effort=(get("YTF_REASONING_EFFORT") or "medium").strip().lower(),
        llm_timeout_s=float(get("YTF_LLM_TIMEOUT_S") or 900),
        llm_retries=int(get("YTF_LLM_RETRIES") or 2),
    )
