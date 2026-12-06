"""Video formats (2026-11-28): the SHAPE of a video, on top of the domain profile that decides its subject and sources.

  explainer   the original researched explainer (default; every existing project and the automotive baseline)
  list        a researched countdown: "Top 10 fastest cars", "5 best Minecraft seeds"; one 'entry' section per item, #N down to #1
  news        "GTA 6: everything we know": researched, with what is officially CONFIRMED kept apart from what is only REPORTED
              (leaks, rumours, insiders), and every reported sentence attributed
  story       fiction: no research and no fact checks, a storyteller writer, AI pictures
  commentary  commentary over footage the customer uploads (gameplay); without footage it is made as a news video

The format is stored as topic.json "format". Detection is deterministic (no model) and only used when the customer leaves the format
on Auto. Formats only change generic-profile writers: the automotive repair writer and legacy prompts are never touched.
"""

from __future__ import annotations

import re
from typing import Any

FORMATS = ("explainer", "list", "news", "story", "commentary")
DEFAULT_FORMAT = "explainer"
LABELS = {"explainer": "Explainer", "list": "Top list", "news": "News / everything we know", "story": "Story (fiction)",
          "commentary": "Commentary on my footage"}

MIN_LIST, MAX_LIST, DEFAULT_LIST = 3, 10, 10
OPEN_LIST_MIN = 5   # a title with no number ("top funniest interviews") may count down 5-10, as many as the evidence supports
_WORDS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}

LIST_RE = re.compile(r"\btop\s*(\d{1,2}|three|four|five|six|seven|eight|nine|ten)\b|\b(\d{1,2}|three|four|five|six|seven|eight|nine|ten)\s+"
                     r"(best|worst|biggest|fastest|greatest|most|craziest|scariest|strangest|weirdest|cheapest|rarest|deadliest|top|things|reasons|"
                     r"ways|games|cars|facts|tips|secrets|mistakes|places|animals|movies|songs|characters|bosses|weapons)\b"
                     r"|\b(ranked|ranking|tier list)\b", re.I)
NEWS_RE = re.compile(r"\beverything (we|you need to) know\b|\b(leaks?|leaked|rumou?rs?|rumou?red|release date|launch date|trailer breakdown|"
                     r"news|announced|announcement|reveal(ed)?|delay(ed)?|what we know|confirmed|latest)\b", re.I)
STORY_RE = re.compile(r"\b(a |short |scary |bedtime |horror |creepy |sci-?fi |fantasy )?(story|stories|tale|fable|creepypasta|fiction|fictional)\b"
                      r"|\bonce upon a time\b|\bwrite me a\b", re.I)
COMMENTARY_RE = re.compile(r"\b(gameplay|playthrough|play-?through|walkthrough|let'?s play|commentary|reacts? to|reacting to|"
                           r"(gameplay |game |my )?highlights|montage|my footage|my clips?|my recording)\b", re.I)
# Lists with no number: "top funniest interviews", "funniest interviews ever", "most awkward interviews", "best boss fights of all time".
# A superlative (or "top"/"most X") followed by a plural noun. Questions ("why are the best players...") stay explainers.
_SUPERLATIVE = (r"(best|worst|greatest|biggest|smallest|fastest|slowest|strongest|weakest|richest|oldest|youngest|tallest|longest|shortest|"
                r"hardest|toughest|coolest|wildest|strangest|weirdest|rarest|deadliest|cheapest|smartest|dumbest|cutest|saddest|"
                r"\w{2,}iest|most \w+|least \w+)")
OPEN_LIST_RE = re.compile(r"^(?!(why|how|what|when|where|who|which|is|are|do|does|did|can|could|should|will|would)\b)"
                          r"(?!(the\s+)?best (practices?|way|time|place) to\b)(?!(the\s+)?best practices?\b)"
                          r"(the\s+)?(top\s+)?" + _SUPERLATIVE + r"\s+(\w+\s+){0,2}\w{3,}s\b|^top\s+\w+", re.I)
# a story ABOUT something real ("the story of the Titanic", "the true story behind...") is history, not fiction
TRUE_STORY_RE = re.compile(r"\b(true|real|untold|full|inside|origin) stor(y|ies)\b|\bstory (of|behind) (the|how|why)\b", re.I)


def detect_format(title: str) -> str:
    """The format a title asks for, or "explainer". Order matters: "GTA 6 gameplay leaks" is commentary-shaped wording about news,
    and with no footage commentary becomes news anyway."""
    t = " ".join(str(title or "").replace("’", "'").split())
    if COMMENTARY_RE.search(t):
        return "commentary"
    if STORY_RE.search(t) and not TRUE_STORY_RE.search(t):
        return "story"
    if LIST_RE.search(t) or OPEN_LIST_RE.search(t):
        return "list"
    if NEWS_RE.search(t):
        return "news"
    return DEFAULT_FORMAT


def list_count(title: str) -> int:
    """How many entries a list video counts down: the number in the title (3-10), else 10."""
    m = LIST_RE.search(str(title or ""))
    if not m or not (m.group(1) or m.group(2)):
        return DEFAULT_LIST
    raw = (m.group(1) or m.group(2)).lower()
    n = _WORDS.get(raw) or (int(raw) if raw.isdigit() else DEFAULT_LIST)
    return max(MIN_LIST, min(MAX_LIST, n))


def list_range(title: str) -> tuple[int, int]:
    """(fewest, most) entries. A number in the title is a promise, so it is exact; with no number the countdown may stop short
    of 10 instead of failing when research only backs up some of the examples (2026-12-06: a top-5 failed on 3 unsourced entries)."""
    n = list_count(title)
    m = LIST_RE.search(str(title or ""))
    has_number = bool(m and (m.group(1) or m.group(2)))
    return (n, n) if has_number else (min(OPEN_LIST_MIN, n), n)


def list_subject(title: str) -> str:
    """What is being ranked: "Top 5 funniest interviews ever" -> "funniest interviews"."""
    t = " ".join(str(title or "").rstrip("?.! ").split())
    t = re.sub(r"^(the\s+)?top\s+((\d{1,2}|three|four|five|six|seven|eight|nine|ten)\s+)?", "", t, flags=re.I)
    t = re.sub(r"^(\d{1,2}|three|four|five|six|seven|eight|nine|ten)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+(ranked|ranking|tier list|ever|of all time|in history)$", "", t, flags=re.I)
    return (t[:1].lower() + t[1:]) if t else str(title or "")


def normalize(fmt: str | None, title: str = "") -> str:
    """A stored format ("auto"/None means: detect from the title)."""
    f = str(fmt or "").strip().lower()
    if f in FORMATS:
        return f
    return detect_format(title)


def effective_format(fmt: str, *, has_footage: bool) -> str:
    """Commentary needs the customer's footage; without it the video is made as news ("everything we know") instead."""
    return "news" if fmt == "commentary" and not has_footage else fmt


# Research targets added to the project's research plan (questions, not claims).
def research_questions(fmt: str, title: str) -> list[dict[str, Any]]:
    topic = str(title or "").rstrip("?.! ")
    if fmt == "list":
        n = list_count(title)
        subject = list_subject(topic)
        return [{"id": "list_ranking", "importance": "critical", "section": "how_it_works",
                 "intent": f"Which specific, named real examples are most often listed among the {subject} (aim for {n}; for each: who or what, "
                           "when, and where it happened or aired)?"},
                {"id": "list_details", "importance": "important", "section": "evidence",
                 "intent": f"For the best-known {subject}, what exactly happened or was said in each one, and how did people react?"},
                {"id": "list_measure", "importance": "important", "section": "it_depends",
                 "intent": f"How widely was each of the best-known {subject} seen, covered or recognised (views, ratings, awards, records, press coverage)?"}]
    if fmt == "news":
        return [{"id": "news_confirmed", "importance": "critical", "section": "how_it_works",
                 "intent": f"What has the developer, publisher or company officially confirmed about {topic}, and when?"},
                {"id": "news_reported", "importance": "important", "section": "it_depends",
                 "intent": f"What do credible outlets report from leaks, insiders or rumours about {topic}, and who reported it?"}]
    return []


ATTRIBUTION_RE = re.compile(r"\b(reportedly|rumou?r\w*|leak\w*|allegedly|according to|reports? (say|suggest|claim)|is said to|are said to|"
                            r"insiders?|unconfirmed|not (yet )?confirmed|claims?|suggests?|supposedly|speculat\w*|fans? (believe|think|expect)|"
                            r"may|might|could|is expected|are expected|apparently|so far)\b", re.I)

STORY_SYSTEM = (
    "You are {persona}. You write original short fiction for a narrated YouTube video. Everything is invented: characters, places and events. "
    "Never present a real, living person as a character, never imitate an existing book, film, game or show (no famous characters or plots), and "
    "never present invented events as real news or history. Keep it suitable for a general audience: no graphic violence, sexual content, hate or "
    "self-harm. Write for the ear: short spoken sentences, vivid concrete detail, a clear arc (a hook that drops the viewer into the moment, rising "
    "tension, a turn, a satisfying ending), a little dialogue where it helps. Say each beat once; never pad. Output JSON only."
)
STORY_REVIEW = ("confusing or contradictory plot point", "slow, padded or repetitive passage", "weak hook or flat ending",
                "real person, brand or existing story used as if it were part of the fiction", "content unsuitable for a general audience",
                "invented events presented as real news or history")


UNSOURCED_FORMATS = ("story", "commentary")   # written without research: no citations, numbers or coverage are checked

COMMENTARY_SYSTEM = (
    "You are {persona}. You narrate over the creator's OWN footage (usually their gameplay): the video shows each highlight while you talk. "
    "React to what is visible in each highlight: what is happening, why it is a great, funny, tense or clever moment, what to watch for. Speak to the "
    "viewer like an energetic, likeable commentator. Never state facts about the game, its makers, release dates, prices or numbers that are not "
    "visible in the footage; never claim the footage is official or someone else's. Keep it suitable for a general audience. Short spoken sentences; "
    "say each point once. Output JSON only."
)
COMMENTARY_REVIEW = ("comment does not match what the highlight shows", "fact about the game that the footage does not show",
                     "slow, padded or repetitive passage", "weak hook or flat ending", "content unsuitable for a general audience")


def apply_to_context(ctx: Any, fmt: str, title: str, *, footage: dict[str, Any] | None = None) -> Any:
    """The generic writer context reshaped for a format. explainer/unknown: unchanged. commentary needs `footage` (footage/highlights.json)."""
    import dataclasses

    from ..phase3.multipass import GENERIC_KINDS

    if fmt == "list":
        lo, n = list_range(title)
        size = f"exactly {n}" if lo == n else f"{lo} to {n}"
        how_many = (f"Use exactly {n} 'entry' sections" if lo == n else
                    f"Use between {lo} and {n} 'entry' sections: one for every item the verified claims back up, up to {n}. Never add an entry "
                    "without its own verified claims to reach a round number")
        return dataclasses.replace(
            ctx, kinds=GENERIC_KINDS + ("entry",), required_kinds=("hook", "entry", "ending"), cause_kinds=("entry",), min_cause=lo,
            cause_message=f"plan needs {size} 'entry' sections, one per ranked item, counted down to #1",
            technical_kinds=ctx.technical_kinds + ("entry",), min_sections=lo + 2, max_sections=n + 4, fmt="list", list_count=n, list_min=lo,
            plan_rules=(f"first section hook, last section ending. This is a countdown list of {size} items. {how_many}, in "
                        f"countdown order, the highest number first and #1 last before the ending; each entry's title starts with its rank and names the item "
                        f"(e.g. \"#{n} Bugatti Chiron\"). Every entry is ONE specific, named real example (a particular person, event, interview, game, "
                        "moment or thing, with who and when), never a general quality, type or tip: \"funniest interviews\" means ten actual "
                        "interviews, not what makes an interview funny. Tell what happened in each one. Rank by one clear measure the evidence supports and say what it is in the hook. Each entry "
                        "needs its own verified claims (the figure or reason that earns its place). An optional short 'context' section after the hook "
                        "may explain the measure. Keep entries similar in length; the top 3 may be a little longer. Set procedure_context to \"none\"."),
            system=ctx.system + f" This video is a countdown of {size} items: build anticipation toward #1, and never rank an item without a verified reason.")
    if fmt == "news":
        return dataclasses.replace(
            ctx, kinds=GENERIC_KINDS + ("confirmed", "reported"), required_kinds=("hook", "confirmed", "ending"), cause_kinds=("confirmed", "reported"),
            min_cause=2, cause_message="plan needs at least 2 'confirmed' or 'reported' sections",
            technical_kinds=ctx.technical_kinds + ("confirmed", "reported"), fmt="news",
            plan_rules=("first section hook, last section ending. This is an 'everything we know' news video. Put what the developer, publisher or "
                        "company has OFFICIALLY confirmed in 'confirmed' sections (only claims from official or first-hand sources), and leaks, rumours, "
                        "insider reports and speculation in separate 'reported' sections. Never mix the two in one section. Order by what viewers care "
                        "about most (release date, platforms, price, what's new). The ending recaps what is certain and what is still unknown. "
                        "Set procedure_context to \"none\"."),
            system=ctx.system + (" Keep confirmed facts and unconfirmed reports strictly apart. Every sentence in a 'reported' section must say it is "
                                 "unconfirmed and who reported it (\"according to...\", \"reportedly\", \"leaked footage suggests\"); never state a rumour as fact."))
    if fmt == "story":
        from ..phase3.multipass import REPETITION_CATEGORY

        persona = "an award-winning short-story writer and narrator for a storytelling YouTube channel"
        cats = list(STORY_REVIEW) + [REPETITION_CATEGORY]
        return dataclasses.replace(
            ctx, system=STORY_SYSTEM.format(persona=persona), kinds=("hook", "setup", "scene", "twist", "climax", "ending"),
            required_kinds=("hook", "ending"), cause_kinds=("scene", "twist", "climax"), min_cause=3,
            cause_message="plan needs at least 3 'scene', 'twist' or 'climax' sections", technical_kinds=(), fmt="story", fiction=True,
            review_system=("You are a demanding fiction editor. Find every problem that would make a viewer stop watching or would make the story "
                           "unsuitable to publish. Output JSON only."),
            review_categories={i + 1: c for i, c in enumerate(cats)}, min_sections=5, max_sections=10,
            plan_rules=("first section hook, last section ending. Plan an original story with a clear arc: hook (drop the viewer into a moment), setup, "
                        "2-5 scenes with rising tension, a twist or climax, and an ending that pays it off. Every claim_ids list is empty. "
                        "Set procedure_context to \"none\"."),
            write_procedure_rule='Set every sentence\'s procedure to "none". Every sentence is "nontechnical" with an empty claim_ids list.',
            excluded_example="(none: fiction uses no evidence)", numbers_example='(e.g. "3 in the morning")', dedupe=True, minutes=(3.0, 5.0))
    if fmt == "commentary" and footage and footage.get("highlights"):
        from ..footage import highlights_block
        from ..phase3.multipass import REPETITION_CATEGORY

        n = len(footage["highlights"])
        seconds = sum(float(h["length"]) for h in footage["highlights"])
        minutes = (max(0.8, seconds / 60 * 0.95), max(1.2, seconds / 60 * 1.6))   # the footage plays on while the narrator finishes a thought
        cats = list(COMMENTARY_REVIEW) + [REPETITION_CATEGORY]
        return dataclasses.replace(
            ctx, system=COMMENTARY_SYSTEM.format(persona="a popular gaming commentator who narrates highlight videos"),
            kinds=("hook", "highlight", "ending"), required_kinds=("hook", "highlight", "ending"), cause_kinds=("highlight",), min_cause=n,
            cause_message=f"plan needs exactly {n} 'highlight' sections, one per highlight H1-H{n} in order", technical_kinds=(), fmt="commentary",
            fiction=True, list_count=n, min_sections=n + 2, max_sections=n + 2, minutes=minutes,
            review_system="You are a demanding video editor reviewing highlight commentary before it is published. Output JSON only.",
            review_categories={i + 1: c for i, c in enumerate(cats)},
            plan_context=highlights_block(footage),
            plan_rules=(f"first section hook (sets up what the video is and teases the best moment), then exactly {n} 'highlight' sections in order "
                        f"(the first is H1, the last is H{n}; title each after what happens, e.g. \"The rooftop escape\"), last section ending. "
                        "Give each highlight about as many words as fit its length at a natural pace. Every claim_ids list is empty. "
                        "Set procedure_context to \"none\"."),
            write_procedure_rule='Set every sentence\'s procedure to "none". Every sentence is "nontechnical" with an empty claim_ids list.',
            excluded_example="(none: commentary uses no evidence)", numbers_example='(e.g. "3 enemies")', dedupe=True)
    return ctx
