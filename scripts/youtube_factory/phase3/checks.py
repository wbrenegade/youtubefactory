"""Script-wide checks that produce review flags.

Severity:
- block:  must be fixed by editing the script/evidence; cannot be waived by a note.
- review: a human must read it and resolve it with a note (or fix it).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .evidence import EvidencePack, _numbers

_REPO = Path(__file__).resolve().parents[3]


def _profile_json(root: Path | None, profile_id: str) -> dict[str, Any]:
    for base in ([root] if root else []) + [_REPO]:
        path = base / "profiles" / f"{profile_id}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _consequence_policy(root: Path | None) -> dict[str, str]:
    for base in ([root] if root else []) + [_REPO]:
        path = base / "data" / "policies" / "safety_consequences.json"
        if path.exists():
            return dict(json.loads(path.read_text(encoding="utf-8"))["generic"])
    return {}


@dataclass
class Lexicon:
    """Phase 8.1 domain vocabulary: what looks like a factual/technical statement and which words are safety consequences.
    The generic rule (factual viewer-facing claims need evidence) is unchanged; profiles only add detection."""

    profile: str
    terms: tuple[str, ...]
    match: str  # "substring" (automotive, the original behavior) | "word"
    patterns: tuple[re.Pattern[str], ...]
    consequence: dict[str, re.Pattern[str]]
    same_harm: dict[str, re.Pattern[str]] = field(default_factory=dict)

    def fact_hits(self, text: str) -> list[str]:
        lower = text.lower()
        if self.match == "substring":
            hits = [t for t in self.terms if t in lower]
        else:
            hits = [t for t in self.terms if re.search(r"(?<![\w-])" + re.escape(t) + r"(?![\w-])", lower)]
        return hits + [m.group(0) for rx in self.patterns for m in [rx.search(lower)] if m]

    def supported(self, evidence: str) -> set[str]:
        """Consequences the evidence reports, also in other words for the same harm (profile safety.consequence_evidence)."""
        return set(self.consequences(evidence)) | {c for c, rx in self.same_harm.items() if rx.search(evidence)}

    def consequences(self, text: str) -> list[str]:
        text = QUOTED_TITLE.sub(" ", text)
        return [c for c, rx in self.consequence.items() if rx.search(text)]


QUOTED_TITLE = re.compile(r"[\"“]([^\"”]{1,40})[\"”]")  # a short quoted title is a name, not a claim
_LEXICONS: dict[tuple[str, str], Lexicon] = {}


def lexicon_for(profile_id: str | None, root: Path | None = None) -> Lexicon:
    """Legacy scripts (no domain) use the automotive lexicon, exactly as before Phase 8.1."""
    pid = profile_id or "automotive"
    key = (pid, str(root or _REPO))
    if key not in _LEXICONS:
        prof = _profile_json(root, pid) or _profile_json(root, "automotive")
        ft = prof.get("fact_terms") or {}
        cons = {**_consequence_policy(root), **(prof.get("safety") or {}).get("consequence_terms", {})}
        _LEXICONS[key] = Lexicon(
            profile=pid, terms=tuple(str(t).lower() for t in ft.get("terms", [])), match=ft.get("match", "word"),
            patterns=tuple(re.compile(x, re.I) for x in ft.get("patterns", [])),
            consequence={c: re.compile(r"(?<![\w-])(?:" + rx + r")(?![\w-])", re.I) for c, rx in cons.items()},
            same_harm={c: re.compile(r"(?<![\w-])(?:" + rx + r")(?![\w-])", re.I)
                       for c, rx in (prof.get("safety") or {}).get("consequence_evidence", {}).items()})
    return _LEXICONS[key]


TECH_TERMS = lexicon_for("automotive").terms  # kept for callers that import it; the vocabulary lives in profiles/automotive.json


@dataclass
class Flag:
    id: str
    severity: str  # block | review
    kind: str
    where: str
    message: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _scene_refs(script: dict[str, Any]):
    for si, section in enumerate(script.get("sections", [])):
        for ci, scene in enumerate(section.get("scenes", [])):
            yield f"{section.get('id', si)}/scene{ci + 1}", section, scene


def scene_text(scene: dict[str, Any]) -> str:
    parts = [scene.get("narration", ""), scene.get("headline", ""), scene.get("subhead", "")]
    parts += [c for c in scene.get("captions", []) if isinstance(c, str)]
    parts += [k.get("text", "") for k in scene.get("key_points", []) if isinstance(k, dict)]
    parts.append(json.dumps(scene.get("visual", {})))
    return " ".join(parts)


NON_TEXT_KEYS = {"type", "icon", "icons", "tone", "cue", "detail_cue", "theme", "filled_from"}  # filled_from: provenance note, never drawn


def visual_strings(visual: Any) -> list[str]:
    """Every viewer-visible string in a visual payload, for any scene type (keys that are styling are skipped)."""
    out: list[str] = []
    if isinstance(visual, dict):
        for k, v in visual.items():
            if k in NON_TEXT_KEYS or k.endswith("_cue"):
                continue
            out += visual_strings(v)
    elif isinstance(visual, list):
        for v in visual:
            out += visual_strings(v)
    elif isinstance(visual, (str, int, float)) and not isinstance(visual, bool):
        out.append(str(visual))
    return out


BARE_NUMBER = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)?")
ORDINAL_LABEL = re.compile(r"\b(step|mistake|cause|reason|part|tip|no\.?|number|#)\s*\d{1,2}\b", re.I)  # 'Mistake 1' is a label, not a value


def _domain_rules(script: dict[str, Any], root: Path) -> dict[str, Any]:
    """Automotive-only checks run for legacy scripts (no domain) and automotive; the safety-section rule follows the profile."""
    domain = script.get("domain")
    if not domain:
        return {"automotive": True, "safety_section_required": True, "lexicon": lexicon_for(None, root)}
    try:
        from ..core.profiles import load_profile

        prof = load_profile(root, domain)
        return {"automotive": domain == "automotive", "safety_section_required": bool(prof["safety"].get("safety_section_required")),
                "lexicon": lexicon_for(domain, root)}
    except Exception:  # noqa: BLE001 - unknown profile: keep every check on
        return {"automotive": True, "safety_section_required": True, "lexicon": lexicon_for(None, root)}


LEGACY_WRITER_MODES = (None, "legacy_battery", "legacy_automotive")  # scripts written before Phase 9.1.4 have no writer_mode


def _display_roundings(numbers: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Whole-number forms of decimal evidence values a card may show ("316 mph" for a cited 316.11 mph). Only when the rounding moves
    the value by under 0.5%, so a diagnostic reading like 12.6 V can never be shown as 13 V."""
    out = set()
    for value, unit in numbers:
        try:
            v = float(value)
        except ValueError:
            continue
        if "." in value and v:
            for whole in {int(v), round(v)}:
                if abs(whole - v) / abs(v) < 0.005:
                    out.add((str(whole), unit))
    return out


def run_checks(script: dict[str, Any], pack: EvidencePack, root: Path, word_range: tuple[int, int] | None = None) -> list[Flag]:
    flags: list[Flag] = []
    domain_rules = _domain_rules(script, root)
    writer_mode = script.get("writer_mode")
    fiction = script.get("format") in ("story", "commentary")   # 2026-11-28: written without research (fiction / commentary on own footage):
    # no citations, numbers or coverage to check; unsafe instructions, repetition and length still are
    legacy_writer = writer_mode in LEGACY_WRITER_MODES

    def add(sev: str, kind: str, where: str, msg: str) -> None:
        flags.append(Flag(f"F{len(flags) + 1}", sev, kind, where, msg))

    claims = {c.id: c for c in pack.claims}
    rules = json.loads((root / "data" / "safety_rules.json").read_text(encoding="utf-8"))
    full_text = []

    for where, _section, scene in _scene_refs(script):
        text = scene_text(scene)
        full_text.append(text)
        narration = scene.get("narration", "")
        ids = scene.get("claim_ids", [])
        for cid in ids:
            c = claims.get(cid)
            if c is None:
                add("block", "citation", where, f"cites {cid}, which is not in the evidence pack")
            elif c.status == "unsupported":
                add("block", "citation", where, f"cites {cid}, whose supporting quote was not found in the source")
            elif c.status in ("needs_review", "disputed"):
                add("review", "citation", where, f"cites {cid} ({c.status}): {'; '.join(c.notes) or 'human review required'}")
        if fiction:
            for rule in rules["block"]:
                if re.search(rule["pattern"], text, re.I) and not PROHIBITION.search(text):
                    add("block", "unsafe", where, f"unsafe instruction: {rule['reason']}")
                    break
            continue
        cited_numbers = set()
        for cid in ids:
            if cid in claims:
                cited_numbers |= _numbers(claims[cid].text, evidence=True) | _numbers(claims[cid].quote, evidence=True)
        for num in sorted(_numbers(narration + " " + " ".join(scene.get("captions", []))) - cited_numbers):
            add("block", "unverified_number", where, f"states '{num[0]} {num[1]}' but no cited claim contains that value")
        lower = narration.lower()
        tech_hits = len(domain_rules["lexicon"].fact_hits(lower))
        if not ids and (tech_hits >= 2 or _numbers(narration)):
            add("review", "uncited_technical", where, "technical statement without any cited claim; verify or add evidence")
        for rule in rules["block"]:
            for m in re.finditer(rule["pattern"], text, re.I):
                clause_start = max(text.rfind(".", 0, m.start()), text.rfind(";", 0, m.start())) + 1
                if PROHIBITION.search(text[clause_start:m.start() + 12]) or re.search(r"\bwithout\b", m.group(0), re.I):
                    continue  # the text forbids the action (or says "without"), it does not instruct it
                add("block", "unsafe", where, f"unsafe instruction: {rule['reason']}")
                break

    joined = " ".join(full_text)
    for rule in rules["require"]:
        trigger = rule["trigger"] if legacy_writer or not rule.get("trigger_scoped") else rule["trigger_scoped"]  # Phase 9.1.5
        if re.search(trigger, joined, re.I) and not re.search(rule["caution"], joined, re.I):
            add("review", "missing_caution", "script", rule["message"])

    for section in script.get("sections", []):
        for problem in section.get("generation_problems", []):
            add("review", "generation", section.get("id", "?"), problem)
    for where, _section, scene in _scene_refs(script):
        if scene.get("visual_fallback"):
            add("review", "visual_fallback", where, scene["visual_fallback"])

    cited = {cid for _w, _s, sc in _scene_refs(script) for cid in sc.get("claim_ids", [])}
    unused = [c.id for c in pack.verified_claims() if c.id not in cited]
    if unused and not fiction and len(unused) >= max(3, len(pack.verified_claims()) // 3):
        add("review", "coverage", "script", f"{len(unused)} verified claims are never used ({', '.join(unused[:12])}); check that no supported cause is missing")

    kinds = [s.get("kind") for s in script.get("sections", [])]
    if writer_mode == "automotive_diagnostic":
        # Phase 9.1.5: no dedicated safety section is required just because the topic is automotive. Safety SENTENCES are still checked
        # (unsupported_safety / unsupported_safety_rationale); here: verified safety evidence must not be silently left out.
        safety_ev = [c.id for c in pack.verified_claims() if SAFETY_CUE.search(c.text)]
        if safety_ev and not set(safety_ev) & cited:
            add("review", "safety_evidence", "script", f"verified safety evidence is not addressed anywhere in the script ({', '.join(safety_ev[:8])})")
    elif "safety" not in kinds and domain_rules["safety_section_required"] and not fiction:
        add("review", "structure", "script", "no dedicated safety section")

    # repetition: identical 7-word sequences across different scenes
    seen: dict[str, str] = {}
    for where, _section, scene in _scene_refs(script):
        words = re.findall(r"[a-z0-9']+", scene.get("narration", "").lower())
        for i in range(len(words) - 6):
            gram = " ".join(words[i : i + 7])
            if gram in seen and seen[gram] != where:
                add("review", "repetition", where, f"repeats wording from {seen[gram]}: '{gram}'")
                break
            seen.setdefault(gram, where)
    common = Counter(s.get("headline", "") for _w, _s2, s in _scene_refs(script))
    for headline, n in common.items():
        if headline and n > 2:
            add("review", "repetition", "script", f"headline '{headline}' used {n} times")

    if not fiction:
        sentence_checks(script, pack, add, automotive=domain_rules["automotive"], lexicon=domain_rules["lexicon"],
                        strict_safety=domain_rules["automotive"] or domain_rules["safety_section_required"],
                        battery_causes=script.get("writer_mode", "legacy_battery") in ("legacy_battery", "legacy_automotive"))
        onscreen_grounding(script, pack, add)
    if script.get("offline_draft"):
        add("block", "offline_draft", "script", "written by the offline fallback model; regenerate with the production model before approval")
    for item in script.get("missing_evidence", []):
        add("review", "missing_evidence", str(item.get("needed_for", "script"))[:40], f"missing evidence reported by the writer: {str(item.get('description', ''))[:160]}")
    for r in script.get("resolutions", []):
        if r.get("action") == "missing_evidence":
            add("review", "missing_evidence", str(r.get("finding_id")), f"review finding could not be corrected from evidence: {str(r.get('note', ''))[:160]}")

    if word_range:
        words = sum(len(s.get("narration", "").split()) for _w, _s2, s in _scene_refs(script))
        if not word_range[0] <= words <= word_range[1]:
            add("review", "length", "script", f"narration is {words} words; target range is {word_range[0]}-{word_range[1]}")
    return flags


# ---------------------------------------------------------------- Phase 3.1 sentence-level QC (PASS 5)

SAFETY_CUE = re.compile(r"\b(never|do not|don't|wear|careful|caution|danger\w*|safety|protect\w*|hazard\w*|avoid (injur\w*|sparks?|burns?|shocks?|contact|explosion\w*|fires?))\b", re.I)
# Generic profiles (2026-11-15): "do not" / "never" are ordinary words in an explainer ("These results do not establish one holder"),
# so they count as a safety instruction only when they open the sentence as a command. Real safety vocabulary always counts.
# Automotive and safety-section profiles (home repair) keep the strict cue.
GENERIC_SAFETY_CUE = re.compile(r"^\W*(never|do not|don't)\b|\b(wear (a |an |the |your )?(\w+ )?(helmets?|gloves?|goggles|glasses|masks?|respirators?|boots|protect\w*|ear \w+|eye \w+|seat ?belts?|harness\w*)|careful|caution|danger\w*|safety|protective|hazard\w*|"
                                r"avoid (injur\w*|sparks?|burns?|shocks?|contact|explosion\w*|fires?))\b", re.I)
PROHIBITION = re.compile(r"\b(never|do not|don't|must not|should not|avoid)\b", re.I)
CONTRAST = re.compile(r"\b(do not confuse|don't confuse|not as an?|rather than|instead of|separate from|separately from|not the same as|different from)\b", re.I)
META = re.compile(r"\b(supplied|provided|available) (evidence|threshold|sources?|claims?|data)\b|\bthe evidence\b|\bevidence (here|does|doesn't|did)\b|\bsupported possibilities\b|\bsupported (checks?|inspection|steps?|causes?|tests?|areas?|procedures?)\b|\bclaim ids?\b"
                  # 2026-11-28 (FaceFree MX-5 video): gaps in the research read out loud ("... test conditions are not specified here")
                  r"|\b(?:not|n't) (?:specified|stated|given|provided|listed|reported|included|documented|disclosed) here\b"
                  r"|\b(?:in|from) (?:the|these|our) sources\b|\bthe sources (?:do|did|don't|didn't|does|doesn't)\b"
                  r"|\b(?:test|testing) (?:conditions|details) (?:are|were|aren't|weren't) (?:not )?(?:specified|stated|given|provided|known|available)\b", re.I)
RATIONALE_CUE = re.compile(r"\b(because|or you|otherwise|can cause|could cause|may cause|will cause|to prevent|to avoid|which can|that can|risk\w*|or it|so you don't|can damage|could damage)\b", re.I)


def consequences(text: str, lexicon: Lexicon | None = None) -> list[str]:
    """Safety-consequence concepts in the text, matched on whole tokens: 'fire hazard' counts, 'misfire', 'firewall',
    'unburned', 'damage-control' and 'the short answer' do not. Applied to both the text and its evidence.
    Default lexicon = automotive (generic concepts + surge/blow/corrosion/hydrogen/fry)."""
    return (lexicon or lexicon_for("automotive")).consequences(text)


KEY_OFF = re.compile(r"\b(parasitic|key[- ]off|sleep mode|asleep|engine (is )?off|ignition off|in series|fuse (one|by)|pull(ing)? fuses|remove fuses)\b", re.I)
ENGINE_RUNNING = re.compile(r"\b(engine (is )?running|while (it'?s |the engine is )?running|at idle|idling|with the engine started|start the engine and|revv?ing)\b", re.I)
IMPERATIVE = re.compile(r"^(?:(?:first|next|then|finally|now|after that|once [^,]+|to [^,]+),\s*)?(disconnect|connect|remove|pull|insert|set|turn|measure|test|check|wait|let|start|charge|clamp|use|read|switch|reconnect|inspect|record|attach|unplug|touch|run|leave|close|look)\b", re.I)
DISCHARGED = re.compile(r"\b(discharged|dead|flat|drained|run down|below 1[0-2](\.\d+)? ?v(olts)?)\b", re.I)
FAILED = re.compile(r"\b(failed|failing|bad battery|battery is bad|is shot|needs? (to be )?replac\w*|must be replaced|is ruined|has failed)\b", re.I)
NEGATION = re.compile(r"\b(not|n't|doesn't|isn't|only|may not|might not|without|rather than|instead of|before you|before replacing|doesn't mean)\b", re.I)
SPOKEN_ID = re.compile(r"\bC\d{1,3}\b|\[|\]|\bclaim id")
CAUSE_GROUPS = {
    "battery condition / discharge": re.compile(r"sulfat|discharg|load[- ]test|cold cranking|aging|capacity|12\.[4-8]|recharg", re.I),
    "parasitic draw": re.compile(r"parasitic|drain|draw|sleep mode|fuse", re.I),
    "charging system / connections": re.compile(r"alternator|charging|voltage drop|ground strap|bat\+|b\+|undercharg|overcharg", re.I),
}


def _verb_supported(verb: str, evidence_text: str) -> bool:
    verb = verb.lower()
    roots = {verb, verb.rstrip("e"), verb[:-1] if verb.endswith("s") else verb}
    if verb in ("let", "leave", "wait"):
        roots |= {"let", "sit", "wait", "allow", "leave"}
    if verb in ("check", "inspect", "look", "test", "measure", "read"):
        roots |= {"check", "inspect", "test", "measur", "read", "evaluat"}
    if verb in ("remove", "pull", "unplug", "disconnect"):
        roots |= {"remov", "pull", "disconnect", "unplug"}
    if verb in ("connect", "attach", "clamp", "reconnect"):
        roots |= {"connect", "attach", "clamp"}
    if verb in ("start", "run", "turn"):
        roots |= {"start", "run", "turn"}
    return any(r and r in evidence_text for r in roots)


def sentence_checks(script: dict[str, Any], pack: EvidencePack, add: Any, automotive: bool = True, lexicon: Lexicon | None = None,
                    battery_causes: bool = True, strict_safety: bool = True) -> None:
    lexicon = lexicon or lexicon_for("automotive")
    claims = {c.id: c for c in pack.claims}
    any_sentences = False
    for where, _section, scene in _scene_refs(script):
        sentences = scene.get("sentences")
        if not sentences:
            continue
        any_sentences = True
        procs = {s.get("procedure", "none") for s in sentences}
        if {"key_off", "engine_running"} <= procs:
            add("block", "procedure_mix", where, "scene mixes key-off and engine-running procedure steps")
        for k, s in enumerate(sentences, start=1):
            text = s.get("text", "")
            ref = f"{where}/s{k}"
            ids = [i for i in s.get("claim_ids", []) if i in claims]
            ev = " ".join((claims[i].text + " " + claims[i].quote) for i in ids).lower()
            ev_numbers = set()
            for i in ids:
                ev_numbers |= _numbers(claims[i].text, evidence=True) | _numbers(claims[i].quote, evidence=True)
            if SPOKEN_ID.search(text):
                add("block", "spoken_citation", ref, f"spoken text contains a claim id or bracket: {text[:80]!r}")
            stype = s.get("type")
            if stype not in ("technical", "nontechnical"):
                add("block", "unclassified", ref, f"sentence is not classified technical/nontechnical: {text[:80]!r}")
            if stype == "technical" and not ids:
                add("block", "unmapped_technical", ref, f"technical sentence maps to no claim: {text[:80]!r}")
            unverified = [c for c in s.get("claim_ids", []) if c in claims and claims[c].status != "verified"]
            if unverified:
                add("block", "unverified_evidence", ref, f"cites non-verified claims {unverified}: {text[:60]!r}")
            for num in sorted(_numbers(text) - ev_numbers):
                add("block", "unsupported_number", ref, f"'{num[0]} {num[1]}' is not in this sentence's cited evidence: {text[:80]!r}")
            if stype == "nontechnical":
                hits = lexicon.fact_hits(text)
                if len(hits) >= 2 or IMPERATIVE.search(text.strip()):
                    add("review", "possible_hidden_fact", ref, f"nontechnical sentence may state a fact ({', '.join(hits) or 'instruction'}): {text[:80]!r}")
            if (SAFETY_CUE if strict_safety else GENERIC_SAFETY_CUE).search(text):
                if not ids:
                    add("block", "unsupported_safety", ref, f"safety statement without evidence: {text[:80]!r}")
                elif RATIONALE_CUE.search(text) or consequences(text, lexicon):
                    missing = [c for c in consequences(text, lexicon) if c not in lexicon.supported(ev)]
                    if missing:
                        add("block", "unsupported_safety_rationale", ref, f"safety reason {missing} is not in the cited evidence: {text[:80]!r}")
            tagged = s.get("procedure", "none")
            contrast = bool(CONTRAST.search(text))
            if META.search(text):
                add("block", "meta_narration", ref, f"narration talks about the evidence/sources instead of the topic (viewers would hear this): {text[:90]!r}")
            if contrast and not re.search(r"\b(then|afterward|after that|next|before)\b", text, re.I):
                pass  # e.g. "Do not confuse these running measurements with the key-off test"
            elif KEY_OFF.search(text) and ENGINE_RUNNING.search(text):
                add("block", "procedure_mix", ref, f"sentence mixes key-off and engine-running conditions: {text[:80]!r}")
            elif tagged == "key_off" and ENGINE_RUNNING.search(text):
                add("block", "procedure_mix", ref, f"key-off step mentions an engine-running condition: {text[:80]!r}")
            elif tagged == "engine_running" and KEY_OFF.search(text) and not contrast:
                add("block", "procedure_mix", ref, f"engine-running step mentions a key-off condition: {text[:80]!r}")
            m = IMPERATIVE.search(text.strip())
            if m and re.match(r"(start|begin) by\b", text.strip()[m.start(1):], re.I):
                m = None  # discourse marker, not the action "start (the engine)"
            if m and not text.strip().lower().startswith(("do not", "don't", "never")):
                if not ids or not _verb_supported(m.group(1), ev):
                    add("block", "invented_procedure", ref, f"procedural step '{m.group(1)}' is not supported by the cited evidence: {text[:80]!r}")
            if automotive and DISCHARGED.search(text) and FAILED.search(text) and not NEGATION.search(text):
                add("block", "discharged_as_failed", ref, f"describes a discharged battery as failed: {text[:80]!r}")
    # on-screen text (captions, key points, visual payload) must not add numbers or safety reasons
    for where, _section, scene in _scene_refs(script):
        if not scene.get("sentences"):
            continue
        ids = [i for i in scene.get("claim_ids", []) if i in claims]
        ev = " ".join((claims[i].text + " " + claims[i].quote) for i in ids).lower()
        ev_numbers = set()
        for i in ids:
            ev_numbers |= _numbers(claims[i].text, evidence=True) | _numbers(claims[i].quote, evidence=True)
        onscreen = [scene.get("headline", ""), scene.get("subhead", "")] + [c for c in scene.get("captions", []) if isinstance(c, str)]
        onscreen += [k.get("text", "") for k in scene.get("key_points", []) if isinstance(k, dict)]
        vis = scene.get("visual", {})
        onscreen += visual_strings(vis)
        screen = " | ".join(t for t in onscreen if t)
        for num in sorted(_numbers(screen) - ev_numbers - _display_roundings(ev_numbers)):
            add("block", "onscreen_number", where, f"on-screen text shows '{num[0]} {num[1]}' not found in the scene's cited evidence")
        if vis.get("type") == "image_placeholder":
            add("block", "placeholder_visual", where, "image/footage placeholder must be replaced with a licensed asset or a diagram before rendering")
        missing = [c for c in consequences(screen, lexicon) if c not in lexicon.supported(ev)]
        if missing:
            add("block", "onscreen_safety_rationale", where, f"on-screen text adds a safety reason {missing} that the cited evidence does not support: {screen[:120]!r}")

    if any_sentences and automotive and battery_causes:  # Phase 9.1.4: battery cause groups only for battery-era writer modes
        cited = {cid for _w, _s, sc in _scene_refs(script) for st in sc.get("sentences", []) for cid in st.get("claim_ids", [])}
        for group, rx in CAUSE_GROUPS.items():
            group_claims = [c.id for c in pack.verified_claims() if rx.search(c.text)]
            if len(group_claims) >= 2 and not (set(group_claims) & cited):
                add("review", "missing_cause", "script", f"major verified cause '{group}' ({len(group_claims)} claims) is not covered by the script")


GROUND_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "into", "onto", "your", "you", "its", "it's", "are", "was", "were", "has", "have",
    "had", "can", "may", "will", "not", "does", "did", "but", "any", "all", "each", "too", "than", "then", "when", "while", "before",
    "after", "only", "also", "even", "just", "very", "more", "most", "less", "out", "off", "about", "what", "which", "who", "how", "why",
    "one", "two", "three", "there", "their", "them", "they", "our", "his", "her", "own", "being", "been", "via", "per", "a", "an", "of",
    "to", "in", "on", "at", "by", "or", "if", "is", "be", "as", "so", "no", "do", "it",
}


def _stem(word: str) -> str:
    w = word.lower().strip("'").replace("'s", "")
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    for suf in ("ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[: -len(suf)]
            break
    return w.rstrip("e")


def _content_stems(text: str) -> set[str]:
    words = re.findall(r"[A-Za-z][A-Za-z']+", text)
    return {_stem(w) for w in words if w.lower() not in GROUND_STOP and len(w) > 2}


def onscreen_grounding(script: dict[str, Any], pack: EvidencePack, add: Any) -> None:
    """Every content word in captions, key points and visual cards must appear in the scene's narration or cited claims."""
    claims = {c.id: c for c in pack.claims}
    for where, _section, scene in _scene_refs(script):
        if not scene.get("sentences"):
            continue
        ref = scene.get("narration", "") + " " + " ".join(claims[i].text + " " + claims[i].quote for i in scene.get("claim_ids", []) if i in claims)
        allowed = _content_stems(ref)
        texts = [c for c in scene.get("captions", []) if isinstance(c, str)]
        texts += [k.get("text", "") for k in scene.get("key_points", []) if isinstance(k, dict)]
        vis = scene.get("visual", {})
        texts += visual_strings(vis)
        ungrounded = sorted(_content_stems(" ".join(texts)) - allowed)
        if ungrounded:
            add("block", "onscreen_ungrounded", where, f"on-screen words not found in this scene's narration or cited claims: {ungrounded[:12]}")
        ref_numbers = {n.replace(",", "") for n in BARE_NUMBER.findall(ref)}
        bare = sorted({n.replace(",", "") for n in BARE_NUMBER.findall(ORDINAL_LABEL.sub(" ", " ".join(visual_strings(vis))))} - ref_numbers)
        if bare:
            add("block", "onscreen_number", where, f"on-screen numbers/dates not found in this scene's narration or cited claims: {bare[:8]}")


def save_flags(path: Path, flags: list[Flag]) -> None:
    path.write_text(json.dumps([f.to_json() for f in flags], indent=2), encoding="utf-8")


def load_flags(path: Path) -> list[Flag]:
    if not path.exists():
        return []
    return [Flag(**f) for f in json.loads(path.read_text(encoding="utf-8"))]
