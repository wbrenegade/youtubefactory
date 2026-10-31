"""AI still-image fallback (sections 19-21). DISABLED by default (data/visual_policy.json providers.ai_image.enabled=false).

A generation call is only possible when ALL of these hold: the policy enables it, a model, an explicit quality and size (never 'auto')
and an estimated cost per image are configured by the owner, the API key is present, the caller passed explicit paid permission with a
budget, and the per-project image / cost limits, the run budget and the lifetime cap (YTF_MAX_SPEND_USD) all have room.

estimated_cost_per_image is a BUDGET RESERVATION checked before every request, not a claim about the provider's price. Image pricing is
token based: when pricing_per_million_tokens is configured, the actual cost of each request is calculated from the API's usage block and
recorded (the reservation is only recorded when usage is missing). If an actual cost exceeds the reservation, the reservation for every
later request is raised to the highest actual cost seen, so the pre-request budget check stays conservative. Requests are never retried;
a failure after the request may have been billed (timeout, connection loss, 5xx, unreadable response) is recorded at the reservation
as possibly charged and stops the batch. Generative video is not implemented.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

from .models import Candidate, now

NOT_EXPLICIT = (None, "", "auto")


class AIGenerationRefused(RuntimeError):
    cost = 0.0


class AIGenerationUncertain(AIGenerationRefused):
    """The request may have been billed but produced no usable image; the reservation is recorded as spent and the batch stops."""

    def __init__(self, msg: str, *, cost: float, provenance: dict[str, Any]) -> None:
        super().__init__(msg)
        self.cost = cost
        self.provenance = provenance


def usage_cost(usage: dict[str, Any], rates: dict[str, Any]) -> float:
    """USD for one request from the API usage block. Conservative: cached-token discounts are ignored, output tokens without a breakdown
    are billed as image output, and any text output is billed at the image-output rate."""
    it = usage.get("input_tokens_details") or {}
    ot = usage.get("output_tokens_details") or {}
    total_in = int(usage.get("input_tokens") or 0)
    img_in = int(it.get("image_tokens") or 0)
    text_in = int(it["text_tokens"]) if it.get("text_tokens") is not None else max(0, total_in - img_in)
    total_out = int(usage.get("output_tokens") or 0)
    text_out = int(ot.get("text_tokens") or 0)
    img_out = int(ot["image_tokens"]) if ot.get("image_tokens") is not None else max(0, total_out - text_out)
    out_rate = float(rates["image_output"])
    usd = (text_in * float(rates["text_input"]) + img_in * float(rates["image_input"]) + img_out * out_rate
           + text_out * float(rates.get("text_output") or out_rate)) / 1e6
    return round(usd, 6)


class AIImageProvider:
    name = "ai_image"

    def __init__(self, cfg: dict[str, Any], *, settings: Any = None, transport: Callable[..., Any] | None = None) -> None:
        self.cfg = dict(cfg or {})
        self.settings = settings
        self._transport = transport
        self.max_actual = 0.0  # highest reconciled cost seen by this provider instance (one batch)

    def available(self) -> tuple[bool, str]:
        if not self.cfg.get("enabled"):
            return False, "AI image fallback disabled (data/visual_policy.json providers.ai_image.enabled=false)"
        if not self.cfg.get("model"):
            return False, "no AI image model configured (the owner must choose and set providers.ai_image.model)"
        if self.cfg.get("estimated_cost_per_image") in (None, ""):
            return False, "no estimated_cost_per_image configured; refusing to spend without a known price"
        if self.cfg.get("quality") in NOT_EXPLICIT or self.cfg.get("size") in NOT_EXPLICIT:
            return False, "providers.ai_image.quality and size must be set explicitly (never 'auto')"
        if not os.environ.get(self.cfg.get("api_key_env", "OPENAI_API_KEY")):
            return False, f"no API key ({self.cfg.get('api_key_env', 'OPENAI_API_KEY')} not set)"
        return True, ""

    def reservation(self) -> float:
        return max(float(self.cfg["estimated_cost_per_image"]), self.max_actual)

    def check_budget(self, *, used_images: int, used_cost: float, run_budget: float) -> float:
        cost = self.reservation()
        if used_images + 1 > int(self.cfg.get("max_images_per_project", 8)):
            raise AIGenerationRefused(f"max_images_per_project ({self.cfg.get('max_images_per_project')}) reached")
        if used_cost + cost > float(self.cfg.get("max_cost_per_project", 1.0)) + 1e-9:
            raise AIGenerationRefused(f"max_cost_per_project ${self.cfg.get('max_cost_per_project')} would be exceeded "
                                      f"(${used_cost:.4f} spent + ${cost:.4f} reserved)")
        if used_cost + cost > run_budget + 1e-9:
            raise AIGenerationRefused(f"--budget ${run_budget:.2f} would be exceeded (${used_cost:.4f} spent + ${cost:.4f} reserved)")
        if self.settings is not None:
            from ..phase3.llm import SpendLedger

            cap = float(getattr(self.settings, "max_spend_usd", 0.0) or 0.0)
            total = SpendLedger(self.settings.spend_ledger).total()
            if cap <= 0 or total + cost > cap + 1e-9:
                raise AIGenerationRefused(f"lifetime cap: ${total:.4f} spent of ${cap:.2f}; ${cost:.4f} more is not allowed")
        return cost

    def _ledger(self, project: Any, scene_id: str, usd: float, usage: dict[str, Any], basis: str) -> None:
        if self.settings is None:
            return
        from ..phase3.llm import SpendLedger

        SpendLedger(self.settings.spend_ledger).record("openai", self.cfg["model"], f"visuals:ai_image:{project.slug}:{scene_id}",
                                                       int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), usd, cost_basis=basis)

    def generate_image(self, prompt: str, *, project: Any, scene_id: str, dest: Path, used_images: int, used_cost: float, run_budget: float,
                       reference_images: list[Path] | None = None) -> Candidate:
        """reference_images: a consistent character's reference sheet(s); the request goes to the image EDITS endpoint with them as input."""
        ok, why = self.available()
        if not ok:
            raise AIGenerationRefused(why)
        reserved = self.check_budget(used_images=used_images, used_cost=used_cost, run_budget=run_budget)
        transport = self._transport
        if transport is None:
            from ..phase3.net import http_request

            transport = http_request
        size, quality = self.cfg["size"], self.cfg["quality"]
        payload = {"model": self.cfg["model"], "prompt": prompt, "size": size, "quality": quality, "n": 1}
        auth = {"Authorization": f"Bearer {os.environ[self.cfg.get('api_key_env', 'OPENAI_API_KEY')]}"}
        if reference_images:
            url = "https://api.openai.com/v1/images/edits"
            body_bytes, ctype = multipart(payload, [("image[]", Path(p)) for p in reference_images])
        else:
            url, body_bytes, ctype = "https://api.openai.com/v1/images/generations", json.dumps(payload).encode("utf-8"), "application/json"
        prov = {"provider": self.cfg.get("provider"), "model": self.cfg["model"], "prompt": prompt, "size": size, "quality": quality,
                "project": project.slug, "scene": scene_id, "requested_at": now(), "reserved_usd": reserved,
                "reference_images": [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in reference_images or []]}

        def uncertain(reason: str, usd: float, usage: dict[str, Any], basis: str) -> AIGenerationUncertain:
            self._ledger(project, scene_id, usd, usage, basis)
            return AIGenerationUncertain(f"{reason}; ${usd:.4f} recorded as {'charged' if basis == 'usage' else 'possibly charged'}; "
                                         "stopping the batch (no retry)", cost=usd, provenance={**prov, "usage": usage, "cost_usd": usd, "cost_basis": basis})

        try:
            status, _h, body = transport(url, data=body_bytes, headers={**auth, "Content-Type": ctype},
                                         timeout=300.0, retries=0)  # never retried: a retry may bill twice
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)[:300]
            if msg.startswith("HTTP 4"):  # rejected request (bad parameter, auth): not billed
                raise AIGenerationRefused(f"image API refused the request: {msg}") from exc
            raise uncertain(f"image request failed ({type(exc).__name__}: {msg})", reserved, {}, "reservation") from exc
        if status != 200:
            if 400 <= int(status) < 500:
                raise AIGenerationRefused(f"image API HTTP {status}: {body[:200]!r}")
            raise uncertain(f"image API HTTP {status}", reserved, {}, "reservation")
        try:
            resp = json.loads(body.decode("utf-8"))
        except ValueError:
            raise uncertain("image API returned unreadable JSON", reserved, {}, "reservation") from None
        usage = dict(resp.get("usage") or {})
        rates = self.cfg.get("pricing_per_million_tokens") or {}
        if usage and rates:
            cost, basis = usage_cost(usage, rates), "usage"
        else:
            cost, basis = reserved, "reservation"  # no usage block (or no rates): the reservation is recorded
        item = (resp.get("data") or [{}])[0]
        raw = base64.b64decode(item["b64_json"]) if item.get("b64_json") else None
        if raw is None:
            raise uncertain("image API returned no inline image data", cost, usage, basis)
        self._ledger(project, scene_id, cost, usage, basis)
        self.max_actual = max(self.max_actual, cost)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        from PIL import Image

        with Image.open(dest) as im:
            w, h = im.size
        decl = dict(self.cfg.get("license_declaration") or {})  # the owner declares the provider's output terms; otherwise human_review
        return Candidate(provider=self.name, provider_asset_id=f"{project.slug}:{scene_id}:{now()}", media_type="image", title=f"AI image for {scene_id}",
                         description=prompt[:300], width=w, height=h, creator=f"AI ({self.cfg['model']})",
                         license_name=decl.get("license_name", "ai-generated (provider terms not declared)"), license_url=decl.get("license_url", ""),
                         commercial_use_status=decl.get("commercial_use_status", "unknown"), modification_status=decl.get("modification_status", "unknown"),
                         attribution_required=bool(decl.get("attribution_required", False)), origin="ai_generated", local_path=str(dest),
                         raw_metadata={**prov, "generated_at": now(), "usage": usage, "cost_usd": cost, "cost_basis": basis,
                                       "over_reservation": bool(cost > reserved + 1e-9), "revised_prompt": item.get("revised_prompt"),
                                       "license_declaration": decl.get("declaration_text"), "sha256": hashlib.sha256(raw).hexdigest()})


def multipart(fields: dict[str, Any], files: list[tuple[str, Path]]) -> tuple[bytes, str]:
    """multipart/form-data body for the image edits endpoint (PNG reference files)."""
    boundary = "ytf" + hashlib.sha256(os.urandom(16)).hexdigest()[:24]
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    for name, path in files:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\nContent-Type: image/png\r\n\r\n'.encode("utf-8")
                     + path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def generation_status(cfg: dict[str, Any]) -> list[str]:
    """Consistent wording for every status screen (Phase 10.4.1): the provider configuration, the automatic gather fallback (always off by
    design) and manual planned generation are separate things."""
    ok, why = AIImageProvider(cfg).available()
    configured = bool(cfg.get("enabled") and cfg.get("model"))
    who = f"{cfg.get('provider') or 'provider'} {cfg.get('model') or ''}".strip()
    detail = (f" ({cfg.get('quality')}, {cfg.get('size')}, reserve ${float(cfg['estimated_cost_per_image']):.3f}/image)"
              if configured and cfg.get("estimated_cost_per_image") not in (None, "") else "")
    return ["AI generation:",
            f"  {who} configured: {'yes' + detail if configured else 'no (' + why + ')'}",
            "  Automatic gather fallback: disabled (by design; gather-assets never generates AI images)",
            "  Manual planned generation: " + ("enabled (factory.py ai-visual-plan, then generate-ai-visuals --allow-paid)" if ok else f"not available ({why})")]


def generate_video(*_args: Any, **_kwargs: Any) -> None:
    """Future interface (section 21). Not implemented in Phase 10: no paid generative video."""
    raise NotImplementedError("AI video generation is not part of Phase 10")
