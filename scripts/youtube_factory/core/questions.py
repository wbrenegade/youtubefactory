"""Generic research questions every project develops, plus the profile's specialized questions.

Questions become the coverage categories (question, importance, coverage, best_claim_ids, source_quality,
remaining_risk). 'critical' questions must be at least adequate before script generation.

Phase 8.2: wording comes from a deterministic parse of the idea (why / how / what / can / does / statement forms),
so "Why does Wi-Fi get slower at night?" yields "What is happening when Wi-Fi gets slower at night?" instead of
"what Why does Wi-Fi get slower at night is". No model is used to phrase questions.

Phase 9.1: the verb of a why-question is searched only BEFORE the first clause boundary ("when", "while", "at"...), with a
symptom-verb list and "the word before the boundary" as fallback, so "Why does my car shake when braking?" parses as
subject 'my car' / verb 'shake' / tail 'when braking' (not verb 'braking' -> "brakings", "brakinging"). Questions use a
neutral subject ("my car" -> "a car") and "when <x>ing" -> "while <x>ing".
"""

from __future__ import annotations

import re
from typing import Any

GENERIC = [
    {"id": "what_is_it", "importance": "critical", "section": "what_it_is", "intent": "{what_is_it}"},
    {"id": "why_it_happens", "importance": "critical", "section": "why_it_happens", "intent": "{why_it_happens}"},
    {"id": "misconceptions", "importance": "important", "section": "misconceptions", "intent": "What is commonly misunderstood about {about}?"},
    {"id": "evidence", "importance": "important", "section": "evidence", "intent": "What evidence supports the explanation of {topic}?"},
    {"id": "exceptions", "importance": "important", "section": "exceptions", "intent": "Which exceptions and conditions matter for {about}?"},
    {"id": "varies_by_context", "importance": "critical", "section": "it_depends", "intent": "What about {about} varies by product, person, location, model or time?"},
    {"id": "official_guidance", "importance": "optional", "section": "when_to_get_help", "intent": "Which claims about {about} require professional or official guidance?"},
    {"id": "not_conclude", "importance": "critical", "section": "what_not_to_conclude", "intent": "What should a viewer NOT conclude {not_conclude}?"},
]

SUPERLATIVE_RE = re.compile(r"(?i)\b(\w{3,}est|most|least|first|largest|biggest|smallest|oldest|best|worst|record|top)\b")
AUX = r"(?:does|do|did|is|are|was|were|can|could|should|would|will|has|have)"
IRREGULAR_3SG = {"be": "is", "have": "has", "do": "does", "go": "goes"}


def _third_person(verb: str) -> str:
    v = verb.lower()
    if v in IRREGULAR_3SG:
        return IRREGULAR_3SG[v]
    if re.search(r"(s|x|z|ch|sh|o)$", v):
        return verb + "es"
    if re.search(r"[^aeiou]y$", v):
        return verb[:-1] + "ies"
    return verb + "s"


PAST = {"fall": "fell", "go": "went", "get": "got", "run": "ran", "become": "became", "make": "made", "break": "broke", "grow": "grew", "lose": "lost",
        "rise": "rose", "sink": "sank", "freeze": "froze", "fly": "flew", "begin": "began", "do": "did", "have": "had", "be": "was", "feel": "felt",
        "keep": "kept", "mean": "meant", "build": "built", "find": "found", "think": "thought", "bring": "brought", "send": "sent",
        "make": "made", "write": "wrote", "teach": "taught", "catch": "caught", "spread": "spread", "hold": "held", "show": "showed", "burn": "burned", "win": "won", "take": "took", "come": "came", "give": "gave", "fight": "fought"}


def _past(verb: str) -> str:
    v = verb.lower()
    if v in PAST:
        return PAST[v]
    if v.endswith("e"):
        return verb + "d"
    if re.search(r"[^aeiou]y$", v):
        return verb[:-1] + "ied"
    return verb + "ed"


def _conjugate(aux: str, verb: str) -> str:
    """Declarative verb form after removing the question auxiliary: does -> 3rd person, do -> base, did -> past."""
    if not verb:
        return ""
    return {"does": _third_person(verb), "did": _past(verb)}.get(aux, verb)


def _gerund(verb: str) -> str:
    v = verb.lower()
    if v == "be":
        return "being"
    if v.endswith("ie"):
        return verb[:-2] + "ying"
    if v.endswith("e") and not v.endswith(("ee", "ye", "oe")):
        return verb[:-1] + "ing"
    if re.fullmatch(r"[^aeiou]*[aeiou][bdgmnprt]", v) and len(v) <= 4:  # get -> getting, run -> running
        return verb + verb[-1] + "ing"
    return verb + "ing"


VERBS = {"get", "go", "become", "make", "work", "happen", "cause", "need", "use", "affect", "change", "turn", "keep", "stop", "start",
         "slow", "drain", "die", "fail", "run", "feel", "look", "seem", "appear", "matter", "hurt", "help", "lose", "drop", "purr", "fall",
         "rise", "grow", "break", "burn", "show", "mean", "count", "raise", "lower", "increase", "decrease", "damage", "charge", "fly", "float",
         "sink", "melt", "freeze", "boil", "move", "spin", "sound", "smell", "taste", "stay", "shrink", "expand",
         # symptom verbs (vehicles, appliances, devices): never mistaken for part of the subject
         "shake", "vibrate", "shudder", "wobble", "pulsate", "pulse", "hesitate", "stall", "surge", "jerk", "buck", "sputter", "misfire", "idle",
         "overheat", "smoke", "leak", "drip", "pull", "drift", "squeal", "squeak", "grind", "rattle", "knock", "ping", "tick", "whine", "hum",
         "clunk", "click", "buzz", "hiss", "whistle", "creak", "bounce", "sway", "sag", "slip", "flicker", "blink", "beep", "crack", "rust",
         "warp", "wear", "freeze", "fog", "flash", "crash", "lag", "disconnect", "reboot", "restart", "itch", "ache", "swell", "bleed"}
BOUNDARY = {"when", "while", "after", "before", "during", "at", "in", "on", "if", "until", "whenever", "under", "over", "with", "without",
            "from", "since", "because", "every", "each", "only", "so", "too", "more", "less"}


def _split_subject(rest: str) -> tuple[str, str, str]:
    """'Wi-Fi get slower at night' -> ('Wi-Fi', 'get', 'slower at night'); 'my car shake when braking' -> ('my car', 'shake', 'when braking').
    The verb is searched only before the first clause boundary (when/while/at/...): first a known verb, else the word just before
    the boundary. Without a boundary and without a known verb, the last word is the verb (old behaviour)."""
    words = rest.split()
    b = next((i for i, w in enumerate(words) if i >= 2 and w.lower() in BOUNDARY), len(words))
    for i, w in enumerate(words[1:b], start=1):
        if w.lower() in VERBS:
            return " ".join(words[:i]), w, " ".join(words[i + 1:])
    if b < len(words):
        return " ".join(words[:b - 1]), words[b - 1], " ".join(words[b:])
    if len(words) >= 2:
        return " ".join(words[:-1]), words[-1], ""
    return rest, "", ""


HOW_VERBS = VERBS | {"build", "save", "learn", "find", "choose", "pick", "write", "read", "train", "cook", "store", "clean", "fix", "repair",
                     "prevent", "protect", "reduce", "avoid", "invest", "pay", "earn", "measure", "detect", "communicate", "navigate", "survive",
                     "sleep", "breathe", "eat", "digest", "see", "hear", "know", "tell", "form", "create", "produce", "make", "keep", "spread",
                     "fight", "heal", "remember", "predict", "travel", "migrate", "hunt", "talk", "think", "work", "start", "get", "improve"}
PARTICIPLES = {"made", "built", "done", "grown", "known", "taken", "given", "found", "held", "sold", "written", "kept", "brought", "taught",
               "chosen", "drawn", "worn", "born", "seen", "spread", "set", "put", "cut", "run", "shown", "thrown", "frozen", "broken", "spun"}


def _split_how(rest: str, aux: str) -> tuple[str, str, str]:
    """Subject / verb / tail for "How <aux> ...". After is/are/was/were the verb is a participle or -ing form ("paperclips made",
    "AI changing jobs"); after do/does/did/can/... it is the first known verb ("the Romans build roads", "I save money").
    Falls back to _split_subject when nothing looks like a verb."""
    words = rest.split()
    for i, w in enumerate(words[1:], start=1):
        lw = w.lower()
        if aux in ("is", "are", "was", "were"):
            hit = lw in PARTICIPLES or lw in HOW_VERBS or re.fullmatch(r"[a-z-]{3,}(ed|ing)", lw) is not None
        else:
            hit = lw in HOW_VERBS
        if hit:
            return " ".join(words[:i]), w, " ".join(words[i + 1:])
    return _split_subject(rest)


POSSESSIVE = re.compile(r"(?i)^(my|your|our)\s+")


def _neutral_subject(subject: str, aux: str) -> str:
    """'my car' -> 'a car', 'my engine' -> 'an engine', plural 'my brakes' (do) -> 'brakes': questions about the topic, not one viewer's car."""
    rest = POSSESSIVE.sub("", subject)
    if rest == subject or not rest:
        return subject
    if aux in ("do", "are", "were", "have"):
        return rest
    return ("an " if rest[0].lower() in "aeiou" else "a ") + rest


def _neutral_tail(tail: str) -> str:
    """'when braking' -> 'while braking' (a gerund after 'when' reads as 'while'); other tails unchanged."""
    return re.sub(r"(?i)\bwhen\s+(?=\w+ing\b)", "while ", tail)


def parse_idea(idea: str) -> dict[str, str]:
    """Deterministic parse of an idea into question-building pieces: form, subject, clause (declarative) and topic (noun phrase)."""
    text = " ".join(idea.strip().split()).rstrip("?.! ")
    m = re.match(r"(?i)^why\s+(is|are|was|were)\s+(.+)$", text)
    if m:  # "Why is the sky blue?" -> subject 'the sky', complement 'blue'
        aux, rest = m.group(1).lower(), m.group(2)
        words = rest.split()
        subject, complement = (" ".join(words[:-1]), words[-1]) if len(words) >= 2 else (rest, "")
        if len(words) >= 3 and words[0].lower() in ("the", "a", "an", "my", "your"):
            subject, complement = " ".join(words[:2]), " ".join(words[2:])
        clause = f"{subject} {aux} {complement}".strip()
        return {"form": "why_be", "subject": subject, "clause": clause, "topic": f"why {clause}",
                "what_is_it": f"What makes {subject} {complement}?" if complement else f"What is {subject}, in plain terms?",
                "why_it_happens": f"What mechanism or cause explains why {clause}?"}
    m = re.match(rf"(?i)^why\s+({AUX})\s+(.+)$", text)
    if m:  # "Why does Wi-Fi get slower at night?" / "Why do cats purr?" / "Why did the Roman Empire fall?"
        aux = m.group(1).lower()
        subject, verb, tail = _split_subject(m.group(2))
        clause = " ".join(x for x in (subject, _conjugate(aux, verb), tail) if x)
        gerund = " ".join(x for x in (subject, _gerund(verb) if verb else "", tail) if x)
        gsubject, gtail = _neutral_subject(subject, aux), _neutral_tail(tail)
        gclause = " ".join(x for x in (gsubject, _conjugate(aux, verb), gtail) if x)
        about = " ".join(x for x in (gsubject, _gerund(verb) if verb else "", gtail) if x)
        what = f"What happened when {gclause}?" if aux == "did" else f"What is happening when {gclause}?"
        cause = " ".join(x for x in (f"What {'caused' if aux == 'did' else 'causes'} {gsubject} to {verb}", gtail) if x) + "?" if verb else f"What mechanism or cause explains {gerund}?"
        case = f"{gsubject} that {' '.join(x for x in (_conjugate(aux, verb), gtail) if x)}" if aux in ("does", "do") and verb else f"why {gclause}"
        return {"form": "why", "subject": subject, "clause": clause, "topic": f"why {gclause}", "about": about, "case": case,
                "not_conclude": f"just because {gclause}", "what_is_it": what, "why_it_happens": cause}
    m = re.match(r"(?i)^how\s+(?:does|do|did|is|are)\s+(.+?)\s+work$", text)
    if m:  # "How does credit utilization work?"
        subject = m.group(1)
        return {"form": "how_work", "subject": subject, "clause": f"{subject} works", "topic": f"how {subject} works",
                "what_is_it": f"What is {subject}, in plain terms?", "why_it_happens": f"How does {subject} work: what is the mechanism behind it?"}
    m = re.match(rf"(?i)^how\s+({AUX})\s+(.+)$", text)
    if m:  # "How do vaccines train the immune system?" / "How are paperclips made?" / "How does a fridge keep food cold?"
        aux = m.group(1).lower()
        subject, verb, tail = _split_how(m.group(2), aux)
        if aux in ("do", "does", "did"):   # do-support disappears in the statement: "a fridge keeps food cold", "the Romans built roads"
            verb_phrase = _conjugate(aux, verb)
        else:                               # be / modal / have stays: "paperclips are made", "I can save money", "AI is changing jobs"
            verb_phrase = " ".join(x for x in (aux, verb) if x)
        clause = " ".join(x for x in (subject, verb_phrase, tail) if x)
        return {"form": "how", "subject": subject, "clause": clause, "topic": f"how {clause}",
                "what_is_it": f"What is involved when {clause}?", "why_it_happens": f"What is the mechanism by which {clause}?"}
    # "What the fastest car?" / "Whats the fastest car" / "Which is the tallest building?": a missing or contracted verb is read as "is"
    # (2026-11-13: "What the fastest 0 to 60 ..." became "What is What the fastest 0 to 60 ...?" and research found nothing).
    m = (re.match(r"(?i)^(?:what|which|who)(?:\s*['’]?s|\s+(?:is|are|was|were))?\s+((?:the|a|an)\s+.+)$", text)
         or re.match(r"(?i)^what\s+(?:is|are)\s+(.+)$", text))
    if m and SUPERLATIVE_RE.search(m.group(1)):  # a record question: name the holder and how it was measured
        subject = re.sub(r"(?i)\s+(?:is|are|was|were)$", "", m.group(1))
        who = "Who" if text.lower().startswith("who") else "Which"
        return {"form": "record", "subject": subject, "clause": subject, "topic": subject,
                "what_is_it": f"{who} is {subject}, and what evidence or measured figure supports it?",
                "why_it_happens": f"What explains why it is {subject}: which features or conditions make the difference?"}
    if m:  # "What is credit utilization?"
        subject = m.group(1)
        return {"form": "what", "subject": subject, "clause": subject, "topic": subject,
                "what_is_it": f"What is {subject}, in plain terms?", "why_it_happens": f"What mechanism or cause underlies {subject}?"}
    m = re.match(r"(?i)^(can|could)\s+(.+)$", text)
    if m:  # "Can cold weather drain a car battery?"
        subject, verb, tail = _split_subject(m.group(2))
        clause = " ".join(x for x in (subject, "can", verb, tail) if x)
        return {"form": "can", "subject": subject, "clause": clause, "topic": f"whether {clause}",
                "what_is_it": f"What does it mean to say that {clause}?", "why_it_happens": f"Under what conditions, and by what mechanism, {clause}?"}
    m = re.match(r"(?i)^(does|do|is|are)\s+(.+)$", text)
    if m:  # "Does charging overnight damage a phone battery?"
        aux = m.group(1).lower()
        subject, verb, tail = _split_subject(m.group(2))
        if aux in ("does", "do"):
            clause = " ".join(x for x in (subject, _third_person(verb) if verb and aux == "does" else verb, tail) if x)
        else:
            clause = " ".join(x for x in (subject, aux, verb, tail) if x)
        return {"form": "yes_no", "subject": subject, "clause": clause, "topic": f"whether {clause}",
                "what_is_it": f"What would it mean if {clause}?", "why_it_happens": f"What mechanism or cause would explain whether {clause}?"}
    if re.match(r"(?i)^(what|which|who|where|when|how)\b", text):  # any other question ("What causes rust?"): ask it as written
        return {"form": "question", "subject": text, "clause": text, "topic": text, "about": f"the question \"{text}?\"",
                "not_conclude": f"from the answer to \"{text}?\"", "what_is_it": f"{text}?",
                "why_it_happens": f"What explains the answer to \"{text}?\": which mechanism, cause or evidence?"}
    return {"form": "statement", "subject": text, "clause": text, "topic": text,
            "what_is_it": f"What is {text}, in plain terms?", "why_it_happens": f"What mechanism or cause explains {text}?"}


def build_questions(idea: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    parsed = parse_idea(idea)
    fields = {"about": parsed["topic"], "case": parsed["topic"], "not_conclude": f"about {parsed['topic']}", **parsed, "idea": idea.rstrip("?.! ")}
    seen, out = set(), []
    for q in GENERIC + list(profile.get("questions", [])):
        if q["id"] in seen:
            continue
        seen.add(q["id"])
        generic = q in GENERIC
        if generic:   # a profile may lower a generic question ("what not to conclude" is a safety point for repair and money, not for trivia)
            q = {**q, "importance": (profile.get("question_importance") or {}).get(q["id"], q["importance"])}
        intent = q["intent"].format(**fields)
        intent = intent[0].upper() + intent[1:] if intent else intent
        out.append({**q, "intent": intent, "required": q["importance"] == "critical", "origin": "generic" if generic else profile["id"]})
    return out


def coverage_categories(questions: list[dict[str, Any]], profile: dict[str, Any]) -> list[dict[str, Any]]:
    cats = []
    for q in questions:
        cat = {"id": q["id"], "label": q["intent"], "questions": [q["id"]], "critical": q["importance"] == "critical", "importance": q["importance"]}
        if q["id"] == "varies_by_context":
            cat["kind"] = "specific_context_segregation"  # identified and kept specific (like vehicle-specific), or stated generally
            cat["context_label"] = profile["specific_context"]["label"]
        cats.append(cat)
    return cats
