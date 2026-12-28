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


# 2026-11-13: customers pick "Automotive" for any car topic, but the automotive profile is a repair/diagnosis profile (its critical
# questions are "which checks before replacing parts", its sources are service data). A record or how-it-works question
# ("What is the fastest 0 to 60 production car?") could never pass its coverage gate. Only symptom, fault and maintenance topics
# keep the repair profile; every other car topic is made with the "cars" profile. When unsure, a topic goes to "cars": a repair
# question there still gets a normal explainer, while a non-repair question in the repair profile always stops.
REPAIR_RE = re.compile(
    r"\b(won'?t|wont|doesn'?t|does not|will not|can'?t|isn'?t|keeps?|stopped)\b.{0,40}\b(start|crank|turn|work|charg|shift|stop|idle|run)"
    r"|\b(noises?|squeal\w*|squeak\w*|grind\w*|rattl\w*|knock\w*|clunk\w*|whin\w*|hum(ming)?|whistl\w*|leak\w*|drips?|smells?|smok\w*|vibrat\w*|shak\w*|"
    r"shudder\w*|wobbl\w*|pulls? to|pulling to|overheat\w*|stall\w*|misfir\w*|rough idle|hesitat\w*|sputter\w*|surg(e|es|ing)|check engine|"
    r"warning light|light (is |stays |comes )?on|(trouble|error|fault|obd2?|obd-ii|dtc) codes?|diagnos\w*|symptoms?|replac\w*|repair\w*|fix\w*|"
    r"broken|failing|failed|failure|worn|wear(ing)? out|dying|dead battery|drain\w*|no start|hard start|maintenance|service interval|oil change|"
    r"how often|when should|should i|problems?|issues?|troubleshoot\w*|warp\w*|pulsat\w*|spongy|soft pedal|slipp\w*|clogged|corrod\w*|"
    r"bad (spark|battery|alternator|starter|sensor|o2|fuel|brake|wheel|tie|ball|cv|catalytic)|mpg (dropped|drop)|gas mileage (dropped|drop))\b",
    re.I)
REPAIR_CODE_RE = re.compile(r"\b[pbcu][0-3][0-9a-f]{3}\b", re.I)


def is_repair_topic(idea: str) -> bool:
    """A symptom, fault, diagnosis or maintenance question (the automotive repair profile's job). Wording only: the Phase 4
    taxonomy was dropped here because it matched "How does a hybrid car save gas?" (fuel economy) as a repair topic."""
    return bool(REPAIR_RE.search(idea) or REPAIR_CODE_RE.search(idea))


# 2026-11-15: "General education" is the topic form's default, so customers save car questions there without choosing a profile
# ("What's the fastest production car?" was researched as general education and hedged "no definitive holder"). A topic that is
# clearly about cars goes to the car profiles from the default too. Narrow on purpose: "engine", "tire" or "battery" alone are
# not car topics ("How does a search engine work?").
CAR_TOPIC_RE = re.compile(
    r"\b(cars?|trucks?|pickups?|suvs?|vehicles?|automobiles?|supercars?|hypercars?|sports ?cars?|muscle cars?|race ?cars?|evs?|"
    r"electric cars?|horsepower|top speed|0[- ]?(to[- ]?)?60|quarter[- ]mile|lap record|nurburgring|nürburgring|drag rac\w*|"
    r"ferrari|porsche|lamborghini|bugatti|koenigsegg|mclaren|tesla|corvette|mustang|camaro|toyota|honda|nissan|subaru|"
    r"chevrolet|chevy|ford|dodge|jeep|bmw|mercedes|audi|volkswagen|vw|hyundai|kia|mazda|rimac|pagani|yangwang)\b", re.I)


GAME_TOPIC_RE = re.compile(
    r"\b(video ?games?|gaming|gameplay|playthrough|walkthrough|let'?s play|speedrun\w*|esports|ps5|ps4|playstation|xbox|nintendo|steam deck|"
    r"gta ?(vi|v|6|5)?|grand theft auto|minecraft|fortnite|roblox|call of duty|warzone|elden ring|zelda|pok[eé]mon|league of legends|valorant|"
    r"apex legends|overwatch|counter-strike|cs2|god of war|cyberpunk 2077|red dead redemption|skyrim|resident evil|baldur'?s gate|starfield|"
    r"animal crossing|genshin impact|dark souls|hollow knight|rocket league|among us)\b", re.I)


# 2026-12-07: "Top 5 funniest celebrity interviews" left on the default was researched with science/reference sources (BBC, AP
# archives) and found nothing usable. Pop-culture topics go to the entertainment profile and its entertainment press.
ENT_TOPIC_RE = re.compile(
    r"\b(celebrit(y|ies)|celebs?|talk shows?|late[- ]night|(funny|funniest|awkward|iconic|viral|famous|craziest|weirdest|wildest|best|worst|most \w+) interviews?|red carpet|hollywood|actors?|actress(es)?|sitcoms?|box office|"
    r"oscars?|academy awards|emmys?|grammys?|golden globes|met gala|halftime show|singers?|rappers?|pop stars?|boy bands?|comedians?|"
    r"stand-?up|bloopers?|music videos?|reality (tv|shows?)|award shows?|movie scenes?|tv shows?|netflix|marvel|star wars|pixar|"
    r"oprah|ellen|fallon|kimmel|graham norton|letterman|conan|hot ones|kardashians?|taylor swift|beyonc[eé])\b", re.I)


# 2026-12-23: "Top 5 craziest police chases" left on the default was researched with science/reference sites and stopped with no
# verified facts. Real incidents go to the "real_events" profile (news archives, police and court records). Film and game
# questions keep their own profiles, and "how/why does it work" questions stay explainers.
EVENT_TOPIC_RE = re.compile(
    r"\b((police|cop|car|high[- ]speed|freeway|highway) (chases?|pursuits?)|manhunts?|fugitives?|heists?|(bank|train|jewel\w*|art|armou?red \w+) (robber\w*|thefts?|thieves)|"
    r"robberies|(prison|jail|alcatraz) (escapes?|breaks?|breakouts?)|escaped? (from )?(prison|jail|alcatraz)|true crime|serial killers?|murders?|murder (cases?|mysteries)|"
    r"street[- ]rac(e|es|ers?|ing)|street takeovers?|"   # 2026-12-27: "top street racing clips"
    r"cold cases?|unsolved (\w+ )?(cases?|mysteries|crimes?|disappearances?)|kidnappings?|disappearances|(plane|train|airline) (crash(es)?|hijackings?)|hijackings?|"
    r"shipwrecks?|survival stories|rescue (missions?|stories)|hostage (situations?|crisis|crises)|con artists?|hoaxes|mobsters?|mafia|"
    r"(craziest|wildest|dumbest|famous|notorious|infamous|worst|biggest) (\w+ )?(criminals?|crimes?|arrests?|scams?|disasters?))\b", re.I)
# 2026-12-25: "Top 5 road rage moments caught on camera" was researched as general education: local TV news, which is where such
# incidents are reported, counted as low-trust there and its claims were held. Needs a word for the incidents themselves, so
# "Dangers of road rage" stays an explainer and "Funniest animals caught on camera" is not news.
_INCIDENT = (r"(moments?|incidents?|cases?|attacks?|encounters?|confrontations?|fights?|shootings?|stories|crash(es)?|collisions?|wrecks?|accidents?|"
             r"arrests?|crimes?|robber(y|ies)|robbers?|thefts?|thieves|thief|burglar\w*|carjack\w*|assaults?|hit[- ]and[- ]runs?|road rage)")
CAMERA_EVENT_RE = re.compile(
    r"\broad[- ]rage (\w+ ){0,2}" + _INCIDENT + r"\b|\broad[- ]rage\b.*\bcaught on\b|\b(craziest|wildest|worst|scariest|most \w+) road[- ]rage\b|"
    r"\bdash ?-?cam (\w+ ){0,2}" + _INCIDENT + r"\b|\b(crash(es)?|collisions?|wrecks?|accidents?|arrests?|crimes?|robber(y|ies)|robbers?|thefts?|thieves|burglar\w*|"
    r"carjack\w*|assaults?|shootings?|hit[- ]and[- ]runs?)\b.*\bcaught on (\w+ )?(camera|cam|dash ?-?cam|bodycam|video|tape|cctv)\b", re.I)
NOT_EVENT_RE = re.compile(r"^\s*(how (do|does|can|to)|why (do|does|are|is)|what (is|are|causes?))\b|\b(movies?|films?|scenes?|tv|shows?|series|songs?|games?|books?|novels?)\b", re.I)


def is_event_topic(idea: str) -> bool:
    """A topic about real incidents (chases, heists, escapes, crimes, crashes, rescues)."""
    t = idea.replace("’", "'")
    return bool(EVENT_TOPIC_RE.search(t) or CAMERA_EVENT_RE.search(t)) and not NOT_EVENT_RE.search(t)


def refine_domain(domain: str, idea: str) -> str:
    """The profile a video is actually made with. "automotive" stays only for repair topics; other car topics use "cars".
    A clearly car-related topic left on the "general_education" default is treated as if Automotive had been picked."""
    if domain == FALLBACK and GAME_TOPIC_RE.search(idea.replace("’", "'")):   # 2026-11-28: "Make a GTA6 gameplay video" left on the default
        return "gaming"
    if domain in (FALLBACK, "automotive") and is_event_topic(idea):   # "Craziest car chases" is news history, not a car question
        return "real_events"
    if domain == FALLBACK and ENT_TOPIC_RE.search(idea.replace("’", "'")):
        return "entertainment"
    if domain == FALLBACK and CAR_TOPIC_RE.search(idea.replace("’", "'")):
        domain = "automotive"
    if domain == "automotive" and not is_repair_topic(idea):
        return "cars"
    return domain


# 2026-12-26: a customer's topic type can simply be wrong ("Technology" for a true-crime title), and then research looks in the wrong
# places and finds nothing. The title corrects it, but only when it clearly belongs to another profile. Brand names alone are not
# enough here ("Who was Gerald Ford?" picked as History), so this is narrower than CAR_TOPIC_RE.
CLEAR_CAR_RE = re.compile(r"(?<!cable )(?<!street )(?<!rail )(?<!train )\b(cars?|pickup trucks?|suvs?|supercars?|hypercars?|horsepower)\b", re.I)
PICK_FITS = 2.0   # keyword score at which the picked type fits the title well enough to be kept
REPO_ROOT = Path(__file__).resolve().parents[3]


def customer_type(domain: str) -> str:
    """The topic type customers see: "cars" is the non-repair half of Automotive."""
    return "automotive" if domain == "cars" else domain


def resolve_domain(picked: str | None, idea: str, channel: str | None = None, root: Path | None = None) -> str:
    """The profile to make a video with, from the type the customer picked, the title and the channel's type. Never refuses.

    General education (the form's default) counts as "not chosen". A specific pick is kept when the title fits it or says nothing clear;
    otherwise the profile the title clearly belongs to is used. Applying it to its own result changes nothing."""
    root = root or REPO_ROOT
    picked = picked or FALLBACK
    default = refine_domain(FALLBACK, idea)
    guess = classify(root, idea).domain
    if picked == FALLBACK:
        if default == FALLBACK and channel and guess == customer_type(channel):
            return refine_domain(guess, idea)
        return default
    kept = refine_domain(picked, idea)
    if customer_type(default) == customer_type(picked) or kept not in (picked, "cars"):
        return kept
    if is_event_topic(idea):
        return kept if picked == "history" else "real_events"   # history covers real events too
    if guess == FALLBACK and CLEAR_CAR_RE.search(idea):
        guess = "automotive"
    if guess in (FALLBACK, customer_type(picked)):
        return kept
    names = ("automotive", "cars") if customer_type(picked) == "automotive" else (picked,)
    fits = any((root / "profiles" / f"{n}.json").is_file() and score_profile(idea, load_profile(root, n))[0] >= PICK_FITS for n in names)
    return kept if fits else refine_domain(guess, idea)
