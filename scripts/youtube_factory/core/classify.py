"""Free, local, deterministic domain classification.

Each profile lists weighted keywords/phrases and regex patterns. An idea's score for a profile is the
sum of matched weights (+3 for patterns, +3 for automotive when the Phase 4 taxonomy recognizes a
specific automotive problem). Confidence = top / (top + runner-up + 1). Below the thresholds the idea
falls back to general_education: a domain is never forced to match.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .profiles import FALLBACK, list_profiles, load_profile

MIN_SCORE = 3.0
MIN_CONFIDENCE = 0.55


@dataclass
class Classification:
    domain: str
    confidence: float
    reason: str
    alternate: str | None
    scores: dict[str, float]
    matched: dict[str, list[str]]

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _norm(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9()+.\- ]+", " ", text.lower().replace("’", "'").replace("'", "")) + " "


def score_profile(idea: str, profile: dict[str, Any]) -> tuple[float, list[str]]:
    t = _norm(idea)
    score, hits = 0.0, []
    for kw, w in profile["classifier"].get("keywords", {}).items():
        if re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()) + r"(?![a-z0-9])", t):
            score += float(w)
            hits.append(kw)
    for pat in profile["classifier"].get("patterns", []):
        if re.search(pat, idea, re.I):
            score += 3.0
            hits.append(f"/{pat}/")
    if profile["id"] == "automotive":
        try:
            from ..phase4.taxonomy import classify as auto_classify

            m = auto_classify(idea)
            if m and m.concept.specificity >= 2:
                score += 3.0
                hits.append(f"taxonomy:{m.concept.id}")
        except Exception:  # noqa: BLE001 - taxonomy is a bonus signal only
            pass
    return score, hits


def classify(root: Path, idea: str) -> Classification:
    scores, matched = {}, {}
    for pid in list_profiles(root):
        if pid == FALLBACK:
            continue
        s, hits = score_profile(idea, load_profile(root, pid))
        scores[pid], matched[pid] = round(s, 2), hits
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    (top, top_s), (second, second_s) = ranked[0], ranked[1] if len(ranked) > 1 else (None, 0.0)
    confidence = round(top_s / (top_s + second_s + 1.0), 2) if top_s > 0 else 0.0
    if top_s >= MIN_SCORE and confidence >= MIN_CONFIDENCE:
        reason = f"matched {', '.join(matched[top])}" + (f"; runner-up {second} ({second_s})" if second_s else "")
        return Classification(top, confidence, reason, second if second_s > 0 else FALLBACK, scores, matched)
    why = "no domain keywords matched" if top_s == 0 else f"weak/ambiguous match (best {top} score {top_s}, confidence {confidence})"
    return Classification(FALLBACK, round(1.0 - confidence, 2) if top_s else 1.0, f"fallback: {why}", top if top_s > 0 else None, scores, matched)
