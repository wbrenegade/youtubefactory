"""Phase 8.2 domain-aware source relevance (non-automotive profiles). Deterministic and explained.

The automotive / legacy path keeps pack.assess_text (topic keyword count + diagnostic language) unchanged.
For profile projects a fetched source is eligible for claim extraction when it discusses the TOPIC's concepts,
not when it repeats the idea's raw words:

  topic concepts   the idea's own terms, each expanded through the profile's concept groups
                   ("slower" -> speed/throughput/bandwidth/latency..., "wi-fi" -> wireless/WLAN/802.11/router...)
  domain terms     the profile's fact vocabulary and remaining concept groups (context, never sufficient alone)
  question terms   content words of the research questions (context, never sufficient alone)

score = 3 x topic concepts in title/URL/headings + 2 x topic concepts in the body (>= 2 mentions, or 1 in short texts)
        + 0.5 x distinct domain terms (max 6) + 0.5 x distinct question terms (max 6) + tier bonus (A 2, B 1)
        + 1 if the triage publisher type is one the profile prefers
Eligible when at least `min_topic_concepts` distinct topic concepts appear (title/URL/headings or body), at least one
of them in the body, and score >= `min_score`; sales pages are never eligible. Claim counts are never used.
"""

from __future__ import annotations

import re
from typing import Any

STOP = {
    "why", "does", "do", "did", "is", "are", "was", "were", "how", "what", "when", "where", "which", "who", "can", "could", "should", "would",
    "will", "the", "a", "an", "of", "to", "in", "on", "at", "for", "and", "or", "it", "its", "my", "your", "our", "their", "get", "gets",
    "getting", "got", "be", "become", "becomes", "really", "actually", "so", "too", "than", "then", "there", "this", "that", "these", "those",
    "with", "from", "by", "about", "into", "as", "if", "not", "no", "some", "any", "all", "more", "most", "less", "very", "just", "work", "works",
    "happen", "happens", "mean", "means", "plain", "terms", "commonly", "misunderstood", "explanation", "supports", "evidence", "exceptions",
    "conditions", "matter", "varies", "product", "person", "location", "model", "time", "claims", "require", "professional", "official",
    "guidance", "viewer", "conclude", "mechanism", "cause", "causes", "happening", "seem", "seems", "appear", "appears",
}
# Ranking words say how a list is ordered, not what it is about: "Top 5 funniest celebrity interviews" is about celebrity
# interviews, and a page about famous interviews rarely says "top" or "funniest" (2026-12-06: the perfect Guardian source was skipped).
RANK_WORDS = {"top", "best", "worst", "greatest", "ranked", "ranking", "rankings", "ever", "all-time", "tier", "list", "countdown"}
SUPERLATIVE_RE = re.compile(r"^(?:\w{2,}iest|best|worst|most|least|biggest|smallest|fastest|slowest|strongest|weakest|richest|oldest|youngest|"
                            r"tallest|longest|shortest|hardest|toughest|coolest|wildest|strangest|weirdest|rarest|greatest|cheapest|smartest|"
                            r"dumbest|cutest|saddest|largest|deepest|highest|lowest|newest|latest|loudest|darkest|brightest|bravest|craziest)$")
SALES_RE = re.compile(r"\b(add to cart|buy now|in stock|free shipping|checkout|shop now|\$\d+\.\d{2})\b", re.I)
DEFAULTS = {"min_score": 7.0, "min_topic_concepts": 2, "body_mentions": 2, "short_text_chars": 3000}


def _norm(word: str) -> str:
    w = word.lower().strip("'’-")
    w = {"wifi": "wi-fi", "wi fi": "wi-fi"}.get(w, w)
    for suf, rep in (("ier", "y"), ("ies", "y")):
        if w.endswith(suf) and len(w) > 5:
            return w[: -len(suf)] + rep
    for suf in ("er", "est", "ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3 and not w.endswith("ss"):
            return w[: -len(suf)]
    return w


def idea_terms(idea: str) -> list[str]:
    """Normalized content terms of the idea ('Why does Wi-Fi get slower at night?' -> ['wi-fi', 'slow', 'night'])."""
    words = re.findall(r"[a-z0-9][a-z0-9'’-]*[a-z0-9]|[a-z0-9]", idea.lower().replace("wi fi", "wi-fi").replace("wifi", "wi-fi"))
    out = []
    for w in words:
        if w in STOP or len(w) < 2 or w in RANK_WORDS or SUPERLATIVE_RE.match(w) or w.isdigit():
            continue
        n = _norm(w)
        if n not in out:
            out.append(n)
    return out


def compound_splits(term: str) -> list[str]:
    """'paperclip' -> ['pap erclip', ..., 'paper clip', ...]: a closed compound may be written open ("paper clip") in sources.
    Only for one long word; split points leave at least 3 letters on each side. Nonsense splits simply never match."""
    t = term.lower()
    if not re.fullmatch(r"[a-z]{7,}", t):
        return []
    return [f"{t[:i]} {t[i:]}" for i in range(3, len(t) - 2)]


def _term_re(term: str) -> re.Pattern[str]:
    alts = [re.escape(x).replace(r"\ ", r"[\s-]+").replace(r"\-", r"[\s-]?") for x in [term.lower(), *compound_splits(term)]]
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alts) + r")(?:s|es|ed|ing|er|ers)?(?![a-z0-9])", re.I)


def _silent_e(idea: str) -> dict[str, str]:
    """{normalized term: the word with its silent e}: "chases" is cut to "chas", which never matched "chase" (2026-12-23: every
    police-chase article was skipped). Only for words cut at -es/-ed/-ing, so "cars" still never matches "care"."""
    out = {}
    for w in re.findall(r"[a-z]{5,}", idea.lower()):
        n = _norm(w)
        if w in (n + "es", n + "ed", n + "ing"):   # "crashe" is no word and never matches
            out[n] = n + "e"
    return out


def topic_concepts(idea: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """One concept per idea term: the term plus every profile concept group that contains it."""
    groups = [list(map(str.lower, g)) for g in (profile.get("relevance") or {}).get("concept_groups", [])]
    out, silent_e = [], _silent_e(idea)
    for term in idea_terms(idea):
        variants = {term} | ({silent_e[term]} if term in silent_e else set())
        for g in groups:
            if any(_norm(x) == term or x == term for x in g):
                variants |= set(g)
        out.append({"concept": term, "terms": sorted(variants)})
    return out


def headings(text: str, n: int = 40) -> str:
    """Short heading-like lines from the top of the fetched text (titles, section names)."""
    lines = [ln.strip() for ln in text.splitlines()[:400] if 3 <= len(ln.strip()) <= 90 and not ln.strip().endswith((".", ",", ";"))]
    return " | ".join(lines[:n])


def _count(terms: list[str], text: str) -> int:
    return sum(len(_term_re(t).findall(text)) for t in terms)


def _edit1(a: str, b: str) -> bool:
    """True when a and b differ by at most one inserted, deleted or changed letter."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = diff = 0
    while i < len(a) and j < len(b):
        if a[i] != b[j]:
            diff += 1
            if diff > 1:
                return False
            if len(a) == len(b):
                i += 1
            j += 1
        else:
            i, j = i + 1, j + 1
    return diff + (len(b) - j) + (len(a) - i) <= 1


def with_spelling_fixes(concepts: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """A misspelt idea word ("interiews") also matches the word the source actually uses ("interviews"): one letter off, at
    least 6 letters, and only when the misspelling itself never appears. Short words are never stretched ("car" is not "cat")."""
    words: set[str] | None = None
    out = []
    for c in concepts:
        term = c["concept"]
        if len(term) >= 6 and re.fullmatch(r"[a-z]+", term) and not _count(c["terms"], text):
            if words is None:
                words = {_norm(w) for w in re.findall(r"[a-z]{5,}", text.lower())}
            near = sorted(w for w in words if w != term and _edit1(w, term))
            if near:
                c = {**c, "terms": sorted(set(c["terms"]) | set(near[:2])), "spelling": near[:2]}
        out.append(c)
    return out


def assess_relevance(text: str, *, title: str, url: str, idea: str, profile: dict[str, Any], questions: list[dict[str, Any]],
                     tier: str = "", publisher_type: str = "") -> dict[str, Any]:
    cfg = {**DEFAULTS, **((profile.get("relevance") or {}).get("thresholds") or {})}
    concepts = with_spelling_fixes(topic_concepts(idea, profile), f"{title} {text}")
    head = f"{title} {re.sub(r'[/_.?=&-]+', ' ', url)} {headings(text)}"
    short = len(text) < cfg["short_text_chars"]
    need = 1 if short else int(cfg["body_mentions"])
    in_title, in_body, mentions = [], [], {}
    for c in concepts:
        n_body = _count(c["terms"], text)
        mentions[c["concept"]] = n_body
        if _count(c["terms"], head):
            in_title.append(c["concept"])
        if n_body >= need:
            in_body.append(c["concept"])
    topic_terms = {t for c in concepts for t in c["terms"]}
    domain_vocab = set(map(str.lower, (profile.get("fact_terms") or {}).get("terms", [])))
    domain_vocab |= {t.lower() for g in (profile.get("relevance") or {}).get("concept_groups", []) for t in g}
    domain_vocab -= topic_terms
    domain_hits = sorted(t for t in domain_vocab if _term_re(t).search(text))
    q_words = {w for q in questions for w in idea_terms(q.get("intent", ""))} - {c["concept"] for c in concepts}
    q_hits = sorted(w for w in q_words if len(w) > 3 and _term_re(w).search(text))
    tier_bonus = {"A": 2.0, "B": 1.0}.get(tier, 0.0)
    type_bonus = 1.0 if publisher_type and publisher_type in (profile.get("preferred_source_types") or []) else 0.0
    score = 3 * len(in_title) + 2 * len(in_body) + 0.5 * min(len(domain_hits), 6) + 0.5 * min(len(q_hits), 6) + tier_bonus + type_bonus
    present = sorted(set(in_title) | set(in_body))
    sales = len(SALES_RE.findall(text))
    min_concepts = min(int(cfg["min_topic_concepts"]), max(1, len(concepts)))
    reasons = []
    if len(present) < min_concepts:
        reasons.append(f"only {len(present)} of {len(concepts)} topic concepts present ({', '.join(present) or 'none'}; need {min_concepts})")
    if not in_body:
        reasons.append("no topic concept is discussed in the body text")
    if score < cfg["min_score"]:
        reasons.append(f"relevance score {score:.1f} < {cfg['min_score']}")
    if sales >= 5:
        reasons.append("reads like a sales page")
    usable = not reasons
    explain = (f"topic concepts in title/URL/headings: {', '.join(in_title) or 'none'}; in body: {', '.join(in_body) or 'none'}; "
               f"domain terms: {', '.join(domain_hits[:8]) or 'none'}; question terms: {', '.join(q_hits[:6]) or 'none'}; tier {tier or '?'}")
    return {"method": "relevance_v1", "usable": usable, "decision": "extract" if usable else "skipped: not relevant enough", "score": round(score, 2),
            "min_score": cfg["min_score"], "topic_concepts": [c["concept"] for c in concepts], "concepts_in_title": in_title, "concepts_in_body": in_body,
            "concept_mentions": mentions, "domain_terms": domain_hits, "question_terms": q_hits, "tier_bonus": tier_bonus, "type_bonus": type_bonus,
            "sales_terms": sales, "reasons": reasons, "explanation": explain, "chars": len(text)}


def relevance_terms(idea: str, profile: dict[str, Any]) -> list[str]:
    """Terms used to rank excerpts of long documents (all topic-concept variants)."""
    terms = {t for c in topic_concepts(idea, profile) for t in c["terms"]}
    for t in list(terms):  # plain substring counting downstream: add "paper clip" / "paper-clip" for "paperclip"
        for s in compound_splits(t):
            terms |= {s, s.replace(" ", "-")}
    return sorted(terms)
