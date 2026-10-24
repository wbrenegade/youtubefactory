"""Rights/provenance policy (section 9). Conservative by construction:

  approved           rights explicitly allow commercial use AND modification, no attribution needed (e.g. CC0 / public domain)
  needs_attribution  rights allow commercial use and modification, attribution required (e.g. CC BY), and the project can output it
  human_review       unknown, missing, share-alike, restricted or contradictory rights: never used automatically
  rejected           rights forbid commercial use or modification (NC / ND / all rights reserved / non-free)

Being downloadable is never evidence of rights. Provider-supplied license metadata is stored as-is and judged here; nothing in this
module asserts what a provider's general terms are.
"""

from __future__ import annotations

import re
from typing import Any

from .models import Candidate


def _match(patterns: list[str], text: str) -> str | None:
    for p in patterns:
        if re.search(p, text, re.I):
            return p
    return None


def license_statuses(license_name: str, policy: dict[str, Any]) -> tuple[str, str, bool | None]:
    """(commercial_use_status, modification_status, attribution_required) implied by a license NAME; unknown when not recognized."""
    r = policy["rights"]
    name = " ".join(str(license_name or "").strip().lower().split())
    if not name:
        return "unknown", "unknown", None
    if _match(r["rejected_license_patterns"], name):
        nc = bool(re.search(r"\bnc\b|noncommercial|non-commercial|all rights reserved|fair use|non-free", name))
        nd = bool(re.search(r"\bnd\b|noderiv|no derivatives|all rights reserved|fair use|non-free", name))
        return ("not_allowed" if nc else "unknown"), ("not_allowed" if nd else "unknown"), None
    if _match(r["approved_license_patterns"], name):
        return "allowed", "allowed", False
    if _match(r["attribution_license_patterns"], name):
        return "allowed", "allowed", True
    return "unknown", "unknown", None


def classify(c: Candidate, policy: dict[str, Any]) -> dict[str, Any]:
    """Rights decision for one candidate: {status, reasons, attribution_required, share_alike}."""
    r = policy["rights"]
    reasons: list[str] = []
    name = " ".join(str(c.license_name or "").split())
    implied_c, implied_m, implied_attr = license_statuses(name, policy)
    commercial, modification = c.commercial_use_status, c.modification_status
    # contradictions between declared statuses and the license name
    if implied_c != "unknown" and commercial not in ("unknown", implied_c):
        return {"status": "human_review", "reasons": [f"contradictory rights: commercial use '{commercial}' vs license '{name}'"], "attribution_required": True, "share_alike": False}
    if implied_m != "unknown" and modification not in ("unknown", implied_m):
        return {"status": "human_review", "reasons": [f"contradictory rights: modification '{modification}' vs license '{name}'"], "attribution_required": True, "share_alike": False}
    commercial = commercial if commercial != "unknown" else implied_c
    modification = modification if modification != "unknown" else implied_m
    attribution = bool(c.attribution_required) or bool(implied_attr)
    share_alike = bool(_match(r["share_alike_patterns"], name.lower()))
    if commercial == "not_allowed" or modification == "not_allowed":
        return {"status": "rejected", "reasons": [f"license '{name or '?'}' does not allow " + " and ".join(
            x for x, s in (("commercial use", commercial), ("modification", modification)) if s == "not_allowed")], "attribution_required": attribution, "share_alike": share_alike}
    if c.origin == "web" and not (c.source_page_url and name):
        reasons.append("no provenance (source page and license name are both required)")
    if commercial != "allowed":
        reasons.append(f"commercial use is '{commercial}'")
    if modification != "allowed":
        reasons.append(f"modification is '{modification}'")
    flags = [x for x in c.restrictions if str(x).strip().lower() in r["restriction_flags_need_review"]]
    if flags:
        reasons.append("restrictions need review: " + ", ".join(flags))
    if share_alike and not r.get("share_alike_allowed", False):
        reasons.append(f"share-alike license '{name}' (project policy: human review)")
    if attribution and not c.creator:
        reasons.append("attribution required but no creator recorded")
    if reasons:
        return {"status": "human_review", "reasons": reasons, "attribution_required": attribution, "share_alike": share_alike}
    if attribution:
        if not r.get("attribution_supported", False):
            return {"status": "human_review", "reasons": ["attribution required but the project cannot output attribution"], "attribution_required": True, "share_alike": share_alike}
        return {"status": "needs_attribution", "reasons": [f"license '{name}' requires attribution"], "attribution_required": True, "share_alike": share_alike}
    return {"status": "approved", "reasons": [f"license '{name or 'declared'}' allows commercial use and modification without attribution"],
            "attribution_required": False, "share_alike": share_alike}
