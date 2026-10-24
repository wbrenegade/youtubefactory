"""OpenAI Responses API `web_search` calls for source discovery, with a hard pre-call budget check.

- Uses the current `web_search` tool (not legacy `web_search_preview`), with `filters.allowed_domains`
  when a task is domain-restricted, `max_tool_calls` to bound search fees, and
  `include=["web_search_call.action.sources"]` so we see every URL the search returned.
- Cost = tokens at model rates (search content tokens arrive as input tokens) + $10 / 1k web
  search calls (data/model_prices.json "tools.web_search_per_call"). Every request is checked
  BEFORE sending against the run cap and the lifetime cap (YTF_MAX_SPEND_USD), and recorded in
  logs/llm_spend.json with model, tokens, search calls and cost. The API key is only placed in
  the Authorization header; it is never logged, cached or put in an exception message.
- Results are cached for 30 days (configurable); identical requests are not paid for twice.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..phase3.config import Settings
from ..phase3.llm import BudgetExceeded, LLMUnavailable, RunBudget, SpendLedger, load_prices
from ..phase3.net import FetchError, post_json
from ..phase4.youtube_api import ResponseCache, utcnow

PROMPT_VERSION = "p5-search-v1"
Transport = Callable[[dict[str, Any]], dict[str, Any]]


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


def http_transport(settings: Settings, timeout: float = 240.0) -> Transport:
    key = settings.openai_api_key
    if not key:
        raise LLMUnavailable("OPENAI_API_KEY is not set (environment or .env).")
    url = settings.openai_base_url.rstrip("/") + "/responses"

    def call(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return post_json(url, payload, headers={"Authorization": f"Bearer {key}"}, timeout=timeout, retries=0)
        except FetchError as exc:
            raise FetchError(_redact(str(exc), key)) from None

    return call


def tool_price_per_call(root: Path) -> float:
    data = json.loads((root / "data" / "model_prices.json").read_text(encoding="utf-8"))
    return float(data.get("tools", {}).get("web_search_per_call", 0.01))


def request_key(payload: dict[str, Any]) -> str:
    return hashlib.sha256((PROMPT_VERSION + json.dumps(payload, sort_keys=True)).encode("utf-8")).hexdigest()[:32]


def parse_response(data: dict[str, Any]) -> dict[str, Any]:
    """Text, citations, every searched URL, the queries the model ran, and usage."""
    text_parts, citations, searched, queries, calls = [], [], [], [], 0
    for item in data.get("output", []):
        if item.get("type") == "web_search_call":
            calls += 1
            action = item.get("action") or {}
            if action.get("query"):
                queries.append(action["query"])
            for q in action.get("queries") or []:
                queries.append(q)
            for src in action.get("sources") or []:
                if src.get("url"):
                    searched.append({"url": src["url"], "title": src.get("title", "")})
            if action.get("url"):
                searched.append({"url": action["url"], "title": ""})
        elif item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") in ("output_text", "text"):
                    text_parts.append(part.get("text", ""))
                    for ann in part.get("annotations") or []:
                        if ann.get("type") == "url_citation" and ann.get("url"):
                            citations.append({"url": ann["url"], "title": ann.get("title", "")})
    usage = data.get("usage") or {}
    return {
        "text": "\n".join(text_parts),
        "citations": citations,
        "searched_urls": searched,
        "queries": list(dict.fromkeys(queries)),
        "web_search_calls": calls,
        "status": data.get("status"),
        "incomplete_reason": (data.get("incomplete_details") or {}).get("reason"),
        "usage": {
            "input_tokens": int(usage.get("input_tokens", 0)),
            "cached_input_tokens": int((usage.get("input_tokens_details") or {}).get("cached_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
            "reasoning_tokens": int((usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)),
        },
        "model": data.get("model"),
    }


class WebSearchClient:
    def __init__(self, settings: Settings, model: str, *, run_budget: RunBudget, allow_paid: bool, transport: Transport | None = None,
                 cache_dir: Path | None = None, cache_days: float = 30, refresh: bool = False, audit_path: Path | None = None,
                 now: Callable[[], datetime] = utcnow):
        self.s, self.model, self.budget, self.allow_paid = settings, model, run_budget, allow_paid
        prices = load_prices(settings.root, model)
        if not prices:
            raise LLMUnavailable(f"No price for '{model}' in data/model_prices.json, so spending cannot be enforced.")
        self.prices = prices
        self.per_call = tool_price_per_call(settings.root)
        self.ledger = SpendLedger(settings.spend_ledger)
        self._transport = transport
        self.cache = ResponseCache((cache_dir or settings.root / "data" / "web_search_cache") / "responses.json", cache_days * 24, now)
        self.refresh = refresh
        self.audit_path = audit_path
        self.search_allowance_seen = 0  # largest observed input tokens per search call (adaptive estimate)
        self.paid_requests = 0
        self.cache_hits = 0

    # ---------------------------------------------------------------- cost
    def cost(self, usage: dict[str, int], calls: int) -> float:
        uncached = max(0, usage["input_tokens"] - usage["cached_input_tokens"])
        return (uncached * self.prices["input"] + usage["cached_input_tokens"] * self.prices.get("cached_input", self.prices["input"])
                + usage["output_tokens"] * self.prices["output"]) / 1e6 + calls * self.per_call

    def worst_case(self, payload: dict[str, Any], allowance_per_call: int) -> float:
        calls = int(payload.get("max_tool_calls") or 0) if payload.get("tools") else 0
        prompt_tokens = math.ceil(len(json.dumps(payload)) / 3.0)
        per_call = max(allowance_per_call, self.search_allowance_seen)
        in_tok = prompt_tokens + calls * per_call
        return (in_tok * self.prices["input"] + int(payload.get("max_output_tokens", 4096)) * self.prices["output"]) / 1e6 + calls * self.per_call

    def _guard(self, estimate: float, purpose: str) -> None:
        reasons = []
        if not self.allow_paid:
            reasons.append("paid web search not allowed (pass --allow-paid)")
        if self.s.max_spend_usd <= 0:
            reasons.append("YTF_MAX_SPEND_USD is 0")
        if self.ledger.total() + estimate > self.s.max_spend_usd:
            reasons.append(f"lifetime ledger ${self.ledger.total():.4f} + worst case ${estimate:.4f} > YTF_MAX_SPEND_USD ${self.s.max_spend_usd:.2f}")
        if self.budget.spent_usd + estimate > self.budget.cap_usd:
            reasons.append(f"this run ${self.budget.spent_usd:.4f} + worst case ${estimate:.4f} > run cap ${self.budget.cap_usd:.2f}")
        if reasons:
            reason = "; ".join(reasons)
            self.budget.calls.append({"purpose": purpose, "model": self.model, "refused": True, "estimated_max_usd": round(estimate, 6), "reason": reason})
            if self.allow_paid:
                self.ledger.record("openai_responses", self.model, purpose, 0, 0, 0.0, refused=True, estimated_max_usd=round(estimate, 6), reason=reason)
            raise BudgetExceeded("Paid web search refused before sending: " + reason)

    # ---------------------------------------------------------------- call
    def cached(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self.refresh:
            return None
        return self.cache.get(request_key(payload))

    def create(self, payload: dict[str, Any], *, purpose: str, allowance_per_call: int = 15000) -> dict[str, Any]:
        key = request_key(payload)
        hit = None if self.refresh else self.cache.get(key)
        if hit is not None:
            self.cache_hits += 1
            return {**hit, "from_cache": True, "cost_usd": 0.0, "fetched_at": self.cache.fetched_at(key)}
        estimate = self.worst_case(payload, allowance_per_call)
        self._guard(estimate, purpose)
        if self._transport is None:
            self._transport = http_transport(self.s)
        raw = self._transport(payload)
        parsed = parse_response(raw)
        usd = self.cost(parsed["usage"], parsed["web_search_calls"])
        self.paid_requests += 1
        self.budget.spent_usd += usd
        if parsed["web_search_calls"]:
            per = max(0, parsed["usage"]["input_tokens"]) // parsed["web_search_calls"]
            self.search_allowance_seen = max(self.search_allowance_seen, per)
        entry = {"purpose": purpose, "model": self.model, "input_tokens": parsed["usage"]["input_tokens"], "output_tokens": parsed["usage"]["output_tokens"],
                 "cached_input_tokens": parsed["usage"]["cached_input_tokens"], "reasoning_tokens": parsed["usage"]["reasoning_tokens"],
                 "web_search_calls": parsed["web_search_calls"], "usd": round(usd, 6), "estimated_max_usd": round(estimate, 6)}
        self.budget.calls.append(entry)
        self.ledger.record("openai_responses", self.model, purpose, parsed["usage"]["input_tokens"], parsed["usage"]["output_tokens"], usd,
                           cached_input_tokens=entry["cached_input_tokens"], reasoning_tokens=entry["reasoning_tokens"],
                           web_search_calls=parsed["web_search_calls"], tool_cost_usd=round(parsed["web_search_calls"] * self.per_call, 6),
                           estimated_max_usd=entry["estimated_max_usd"])
        self.cache.put(key, parsed)
        self.cache.save()
        if self.audit_path:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry, "queries": parsed["queries"],
                                     "searched_urls": len(parsed["searched_urls"]), "response_text": parsed["text"][:4000]}) + "\n")
        return {**parsed, "from_cache": False, "cost_usd": usd, "fetched_at": self.cache.fetched_at(key)}
