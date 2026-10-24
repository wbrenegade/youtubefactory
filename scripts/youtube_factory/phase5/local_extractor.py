"""Phase 8.2: the local (Ollama) extractor is optional. Unavailable is a recorded warning, never a fatal error.

The availability probe runs once per process and Ollama URL; later calls reuse the result (one warning, no retry storm).
Without a local extractor, find-sources still collects and fetches sources; with --allow-paid the pipeline's close-gaps
stage sends eligible fetched sources to the existing paid grounded extraction within the project's research budget.
The budget is never raised here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

_STATUS: dict[str, dict[str, Any]] = {}


def reset() -> None:
    _STATUS.clear()


def local_extractor(settings: Any, audit_dir: Path | None, progress: Callable[[str], None] = print,
                    factory: Callable[..., Any] | None = None) -> tuple[Any, dict[str, Any]]:
    """(client or None, status). status = {available, warning, probes, fallback}."""
    from ..phase3.llm import LLMClient, LLMUnavailable

    key = f"{getattr(settings, 'llm_provider', '')}|{getattr(settings, 'ollama_url', '')}|{getattr(settings, 'llm_model', '')}"
    cached = _STATUS.get(key)
    if cached is not None and not cached["available"]:
        return None, {**cached, "reused": True}
    try:
        client = (factory or LLMClient)(settings, audit_dir=audit_dir)
        if getattr(settings, "is_paid_provider", False):
            raise LLMUnavailable("default provider is paid; Phase 5 local extraction only runs on the local model")
        status = {"available": True, "warning": None, "probes": 1}
        _STATUS[key] = status
        return client, dict(status)
    except LLMUnavailable as exc:
        msg = str(exc).splitlines()[0]
        status = {"available": False, "probes": 1, "warning": f"local extractor unavailable: {msg}",
                  "fallback": "fetched sources stay eligible; with --allow-paid the close-gaps stage runs paid grounded extraction within the research budget"}
        _STATUS[key] = status
        progress(f"  WARNING {status['warning']} (not fatal; not retried again in this run)")
        return None, dict(status)
