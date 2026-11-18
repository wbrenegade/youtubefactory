"""Configurable LLM providers with a hard spending guard.

- ollama: local and free (default recommendation).
- openai_compatible / anthropic: optional paid APIs. Blocked unless YTF_PAID_API_ENABLED=true
  AND YTF_MAX_SPEND_USD > 0 AND per-token prices are configured. Every call is checked against
  the projected cost and recorded in logs/llm_spend.json. Nothing ever buys credits.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .net import FetchError, get_json, post_json

log = logging.getLogger("ytf.llm")


class TruncatedOutput(RuntimeError):
    """The model stopped at the output-token limit. Paid calls are not retried automatically."""


class LLMUnavailable(RuntimeError):
    """No usable provider. The message always contains a setup path."""


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class RunBudget:
    """Extra per-run spending cap shared by every client in one command (e.g. $1.00 for a test run)."""

    cap_usd: float
    spent_usd: float = 0.0
    calls: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "cap_usd": self.cap_usd,
            "paid_calls": len([c for c in self.calls if not c.get("refused")]),
            "refused_calls": len([c for c in self.calls if c.get("refused")]),
            "input_tokens": sum(c.get("input_tokens", 0) for c in self.calls),
            "cached_input_tokens": sum(c.get("cached_input_tokens", 0) for c in self.calls),
            "output_tokens": sum(c.get("output_tokens", 0) for c in self.calls),
            "reasoning_tokens": sum(c.get("reasoning_tokens", 0) for c in self.calls),
            "cost_usd": round(self.spent_usd, 6),
            "calls": self.calls,
        }


def load_prices(root: Path, model: str) -> dict[str, float] | None:
    path = root / "data" / "model_prices.json"
    if not path.exists():
        return None
    table = json.loads(path.read_text(encoding="utf-8"))["models"]
    if model in table:
        return table[model]
    base = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model)  # dated snapshot -> family price
    return table.get(base)


SETUP_HELP = """No AI model provider is configured, so research extraction, script generation and
metadata generation cannot run. Nothing will be faked with templates.

Free local setup (recommended):
  1. Install Ollama from https://ollama.com (Windows installer).
  2. ollama pull qwen2.5:7b        (about 4.7 GB; any instruct model works)
  3. Add to .env in the project root:
       YTF_LLM_PROVIDER=ollama
       YTF_LLM_MODEL=qwen2.5:7b
  4. Check: .\\.venv\\Scripts\\python.exe factory.py doctor

Optional paid API (disabled by default; you set the budget):
  YTF_LLM_PROVIDER=openai_compatible  (or anthropic)
  YTF_LLM_MODEL=<model id>
  OPENAI_API_KEY=... / ANTHROPIC_API_KEY=...   (in .env or environment, never in code)
  YTF_PAID_API_ENABLED=true
  YTF_MAX_SPEND_USD=5
  YTF_PRICE_INPUT_PER_MTOK=<USD per 1M input tokens>
  YTF_PRICE_OUTPUT_PER_MTOK=<USD per 1M output tokens>"""


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in a model response (tolerates code fences and prose)."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("model response did not contain valid JSON")


@dataclass
class SpendLedger:
    path: Path

    def load(self) -> dict[str, Any]:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {"total_usd": 0.0, "calls": []}

    def total(self) -> float:
        return float(self.load()["total_usd"])

    def record(self, provider: str, model: str, purpose: str, in_tok: int, out_tok: int, usd: float, **extra: Any) -> None:
        """Never receives or stores secrets: only model ids, token counts and costs."""
        data = self.load()
        data["total_usd"] = round(float(data["total_usd"]) + usd, 6)
        data["calls"].append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "provider": provider, "model": model, "purpose": purpose, "input_tokens": in_tok, "output_tokens": out_tok, "usd": round(usd, 6), **extra})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")


IMAGE_TOKEN_ESTIMATE = 600   # a low-detail image is ~85 tokens on OpenAI's published scheme; counted high so the spend guard never under-reserves


class LLMClient:
    def __init__(self, settings: Settings, audit_dir: Path | None = None, *, role: str = "default", allow_paid: bool = False, run_budget: RunBudget | None = None) -> None:
        if role == "script" and settings.script_provider:
            settings = replace(settings, llm_provider=settings.script_provider, llm_model=settings.script_model)
        if allow_paid:  # explicit per-command opt-in (e.g. `factory.py script --allow-paid`)
            settings = replace(settings, paid_api_enabled=True)
        prices = load_prices(settings.root, settings.llm_model) if settings.llm_provider == "openai_compatible" else None
        if prices and settings.price_input_per_mtok <= 0 and settings.price_output_per_mtok <= 0:
            settings = replace(settings, price_input_per_mtok=prices["input"], price_output_per_mtok=prices["output"])
        self.price_cached_per_mtok = (prices or {}).get("cached_input", settings.price_input_per_mtok)
        self.s = settings
        self.role = role
        self.audit_dir = audit_dir
        self.ledger = SpendLedger(settings.spend_ledger)
        self.run_budget = run_budget
        self.calls = 0
        self._check_configured()

    @property
    def label(self) -> str:
        return f"{self.s.llm_provider}:{self.s.llm_model}"

    def _check_configured(self) -> None:
        p = self.s.llm_provider
        if p in ("", "none"):
            raise LLMUnavailable(SETUP_HELP)
        if not self.s.llm_model:
            raise LLMUnavailable("YTF_LLM_MODEL is not set.\n\n" + SETUP_HELP)
        if p == "ollama":
            try:
                tags = get_json(f"{self.s.ollama_url}/api/tags", timeout=5, retries=1)
            except (FetchError, ValueError) as exc:
                raise LLMUnavailable(f"Ollama is not reachable at {self.s.ollama_url} ({exc}). Start the Ollama app or run 'ollama serve'.\n\n" + SETUP_HELP) from exc
            names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
            if self.s.llm_model not in names and f"{self.s.llm_model}:latest" not in names:
                raise LLMUnavailable(f"Ollama model '{self.s.llm_model}' is not pulled. Run: ollama pull {self.s.llm_model}")
            return
        if p in ("openai_compatible", "anthropic"):
            key = self.s.anthropic_api_key if p == "anthropic" else self.s.openai_api_key
            paid = self.s.is_paid_provider
            if not key and paid:
                raise LLMUnavailable(f"{p} selected but no API key is set (use .env or environment variables).\n\n" + SETUP_HELP)
            if paid:
                if not self.s.paid_api_enabled:
                    raise LLMUnavailable("Paid API calls are disabled (YTF_PAID_API_ENABLED is not true and the command was not run with --allow-paid). This is the default.")
                if self.s.max_spend_usd <= 0:
                    raise LLMUnavailable("YTF_MAX_SPEND_USD must be > 0 to allow paid calls.")
                if self.s.price_input_per_mtok <= 0 or self.s.price_output_per_mtok <= 0:
                    raise LLMUnavailable(f"No price known for model '{self.s.llm_model}'. Add it to data/model_prices.json or set YTF_PRICE_INPUT_PER_MTOK and YTF_PRICE_OUTPUT_PER_MTOK so spending can be enforced.")
            return
        raise LLMUnavailable(f"Unknown provider '{p}'.\n\n" + SETUP_HELP)

    # ---- budget

    def _cost(self, in_tok: int, out_tok: int, cached_tok: int = 0) -> float:
        if not self.s.is_paid_provider:
            return 0.0
        uncached = max(0, in_tok - cached_tok)
        return uncached / 1e6 * self.s.price_input_per_mtok + cached_tok / 1e6 * self.price_cached_per_mtok + out_tok / 1e6 * self.s.price_output_per_mtok

    def worst_case_cost(self, prompt_tokens: int, max_out: int) -> float:
        """Upper bound for one call: all input uncached, every allowed output token used (reasoning included)."""
        return self._cost(prompt_tokens, max_out)

    def _guard(self, prompt_tokens: int, max_out: int, purpose: str) -> float:
        if not self.s.is_paid_provider:
            return 0.0
        estimate = self.worst_case_cost(prompt_tokens, max_out)
        reasons = []
        if self.ledger.total() + estimate > self.s.max_spend_usd:
            reasons.append(f"lifetime ledger ${self.ledger.total():.4f} + worst case ${estimate:.4f} > YTF_MAX_SPEND_USD ${self.s.max_spend_usd:.2f}")
        if self.run_budget and self.run_budget.spent_usd + estimate > self.run_budget.cap_usd:
            reasons.append(f"this run ${self.run_budget.spent_usd:.4f} + worst case ${estimate:.4f} > run cap ${self.run_budget.cap_usd:.2f}")
        if reasons:
            entry = {"purpose": purpose, "model": self.s.llm_model, "refused": True, "estimated_max_usd": round(estimate, 6), "reason": "; ".join(reasons)}
            if self.run_budget:
                self.run_budget.calls.append(entry)
            self.ledger.record(self.s.llm_provider, self.s.llm_model, purpose, 0, 0, 0.0, refused=True, estimated_max_usd=round(estimate, 6), reason=entry["reason"])
            raise BudgetExceeded("Paid call refused before sending: " + entry["reason"])
        return estimate

    # ---- calls

    def generate(self, system: str, prompt: str, *, purpose: str, json_mode: bool = True, max_tokens: int = 4096, temperature: float = 0.4,
                 images: list[str] | None = None) -> str:
        """images: data URIs sent at low detail (openai_compatible only); each is counted as IMAGE_TOKEN_ESTIMATE input tokens."""
        if images and self.s.llm_provider != "openai_compatible":
            raise LLMUnavailable(f"image input is only wired for openai_compatible, not {self.s.llm_provider}")
        # conservative estimate (chars/3.5) so the pre-call bound is not optimistic
        in_tok = max(estimate_tokens(system + prompt), int(len(system + prompt) / 3.5)) + IMAGE_TOKEN_ESTIMATE * len(images or [])
        last: Exception | None = None
        retries = 1 if self.s.is_paid_provider else self.s.llm_retries
        for attempt in range(retries + 1):
            estimate = self._guard(in_tok, max_tokens, purpose)  # checked before EVERY paid attempt
            started = time.time()
            try:
                text, usage = self._call(system, prompt, json_mode, max_tokens, temperature, images)
                in_used = usage.get("input", in_tok)
                out_used = usage.get("output", estimate_tokens(text))
                cached = usage.get("cached", 0)
                usd = self._cost(in_used, out_used, cached)
                if self.s.is_paid_provider:
                    extra = {"cached_input_tokens": cached, "reasoning_tokens": usage.get("reasoning", 0), "estimated_max_usd": round(estimate, 6), "finish_reason": usage.get("finish_reason")}
                    self.ledger.record(self.s.llm_provider, self.s.llm_model, purpose, in_used, out_used, usd, **extra)
                    if self.run_budget:
                        self.run_budget.spent_usd += usd
                        self.run_budget.calls.append({"purpose": purpose, "model": self.s.llm_model, "input_tokens": in_used, "output_tokens": out_used, "usd": round(usd, 6), **extra})
                self.calls += 1
                self._audit(purpose, system, prompt, text, time.time() - started, in_used, out_used, usd)
                if usage.get("finish_reason") == "length":
                    raise TruncatedOutput(f"{purpose}: output hit the {max_tokens}-token limit (cost already recorded); not retrying automatically")
                return text
            except TruncatedOutput:
                raise
            except (FetchError, KeyError, ValueError) as exc:
                last = exc
                log.warning("LLM call failed (%s, attempt %d): %s", purpose, attempt + 1, exc)
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"LLM call failed after retries ({purpose}): {last}")

    def generate_json(self, system: str, prompt: str, *, purpose: str, max_tokens: int = 4096, temperature: float = 0.3, validator: Any = None, repairs: int = 1,
                      images: list[str] | None = None) -> Any:
        """Generate JSON; on parse/validation failure, re-ask up to `repairs` times with the errors."""
        text = self.generate(system, prompt, purpose=purpose, json_mode=True, max_tokens=max_tokens, temperature=temperature, images=images)
        for attempt in range(repairs + 1):
            try:
                data = extract_json(text)
                errors = validator(data) if validator else []
                if not errors:
                    return data
                problem = "; ".join(errors[:12])
            except ValueError as exc:
                data, problem = None, str(exc)
            if attempt == repairs:
                raise ValueError(f"model output failed validation ({purpose}): {problem}")
            fix = prompt + f"\n\nYour previous answer had these problems: {problem}\nReturn corrected JSON only."
            text = self.generate(system, fix, purpose=purpose + ":repair", json_mode=True, max_tokens=max_tokens, temperature=temperature, images=images)
        raise ValueError("unreachable")

    def _call(self, system: str, prompt: str, json_mode: bool, max_tokens: int, temperature: float, images: list[str] | None = None) -> tuple[str, dict[str, int]]:
        p = self.s.llm_provider
        timeout = self.s.llm_timeout_s
        if p == "ollama":
            payload: dict[str, Any] = {
                "model": self.s.llm_model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 16384},
            }
            if json_mode:
                payload["format"] = "json"
            data = post_json(f"{self.s.ollama_url}/api/chat", payload, timeout=timeout, retries=0)
            return data["message"]["content"], {"input": int(data.get("prompt_eval_count", 0)), "output": int(data.get("eval_count", 0))}
        if p == "openai_compatible":
            reasoning_model = self.s.llm_model.startswith(("gpt-5", "o1", "o3", "o4"))
            user: Any = prompt
            if images:
                user = [{"type": "text", "text": prompt}] + [{"type": "image_url", "image_url": {"url": u, "detail": "low"}} for u in images]
            payload = {
                "model": self.s.llm_model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            }
            if reasoning_model:  # reasoning models: max_completion_tokens covers reasoning + visible output; no temperature
                payload["max_completion_tokens"] = max_tokens
                if self.s.reasoning_effort:
                    payload["reasoning_effort"] = self.s.reasoning_effort
            else:
                payload["max_tokens"] = max_tokens
                payload["temperature"] = temperature
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            headers = {"Authorization": f"Bearer {self.s.openai_api_key}"} if self.s.openai_api_key else {}
            data = post_json(f"{self.s.openai_base_url.rstrip('/')}/chat/completions", payload, headers=headers, timeout=timeout, retries=0)
            usage = data.get("usage", {})
            choice = data["choices"][0]
            return choice["message"].get("content") or "", {
                "input": int(usage.get("prompt_tokens", 0)),
                "output": int(usage.get("completion_tokens", 0)),
                "cached": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)),
                "reasoning": int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)),
                "finish_reason": choice.get("finish_reason"),
            }
        if p == "anthropic":
            payload = {"model": self.s.llm_model, "max_tokens": max_tokens, "temperature": temperature, "system": system, "messages": [{"role": "user", "content": prompt + ("\n\nRespond with JSON only." if json_mode else "")}]}
            headers = {"x-api-key": self.s.anthropic_api_key, "anthropic-version": "2023-06-01"}
            data = post_json("https://api.anthropic.com/v1/messages", payload, headers=headers, timeout=timeout, retries=0)
            text = "".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
            usage = data.get("usage", {})
            return text, {"input": int(usage.get("input_tokens", 0)), "output": int(usage.get("output_tokens", 0))}
        raise LLMUnavailable(f"Unknown provider {p}")

    def _audit(self, purpose: str, system: str, prompt: str, response: str, seconds: float, in_tok: int, out_tok: int, usd: float) -> None:
        if not self.audit_dir:
            return
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "provider": self.label, "purpose": purpose, "seconds": round(seconds, 1), "input_tokens": in_tok, "output_tokens": out_tok, "usd": round(usd, 6), "system": system, "prompt": prompt, "response": response}
        with open(self.audit_dir / "llm_calls.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
