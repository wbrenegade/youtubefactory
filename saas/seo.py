"""Search-engine HTML for public pages.

The SaaS front end is a React single-page app: without help every URL returns the same empty <div id="root"> with the
title "FaceFree". Crawlers that don't run JavaScript (Bing often, social previews, AI search) then see nothing, and Google
sees the same title and description on every page. This module fills the page in on the server before it is sent:

- a unique <title>, meta description, canonical link, Open Graph/Twitter tags and a robots rule per path;
- structured data (Organization, WebSite, SoftwareApplication with the plan prices, FAQPage, BreadcrumbList);
- the page's real text inside <div id="root"> (React replaces it on load, so people never see it twice);
- a 404 status for unknown paths instead of a soft 404 (the homepage with a 200).

The landing-page copy lives in ui/frontend/public/seo-pages.json so the React pages and this module share one source.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

SITE = "FaceFree"
DEFAULT_TITLE = "FaceFree: AI Faceless YouTube Video Maker"
DEFAULT_DESCRIPTION = ("Type a topic and get a finished faceless YouTube video: a researched script, AI narration, visuals, "
                       "thumbnail, captions and Shorts. Your first video is free.")

REPO_PUBLIC = Path(__file__).resolve().parents[1] / "ui" / "frontend" / "public"

# Pages that exist but are useless (or private) in search results: served normally, marked noindex.
NOINDEX_PREFIXES = ("app", "admin", "login", "verify-email", "reset-password", "oauth")

HOME_FAQ = [
    ("Do I need to install anything?", "No. Everything runs in your browser and in our cloud."),
    ("How long does a video take?", "Usually under an hour from topic to finished video. You get an email when it is ready."),
    ("What kinds of videos can it make?", "Explainers, top-10 lists, news and \"everything we know\" videos, narrated fiction stories, "
     "and commentary over gameplay you recorded yourself. Every video also comes with three vertical Shorts."),
    ("Is the background music safe to use on YouTube?", "Yes. FaceFree writes the music itself, note by note, so it comes from no stock library and there is nothing for Content ID to match. Pick a mood for each video or turn the music off."),
    ("Is the content AI-generated?", "The narration and some visuals are made with AI, and scripts are written with AI from collected "
     "sources. YouTube asks you to mark this kind of video as altered or synthetic content when you upload; we remind you how."),
    ("Should I fact-check the videos?", "Yes. Scripts are checked against their sources, but AI can still get things wrong. Watch every video before you post it."),
    ("Does it guarantee views or subscribers?", "No. Performance depends on many things outside our control."),
]

HOME_STEPS = [
    ("Type a topic", "Any question your audience searches for, a top-10 list, a news story, a story idea, or your own gameplay."),
    ("FaceFree makes it", "Research, script, narration, visuals and rendering run in the cloud while you do something else."),
    ("You review it", "Watch the whole thing. Nothing goes anywhere without your approval."),
    ("Post it", "Send it to your YouTube channel, or download the video, thumbnail, title, description and captions."),
]

STATIC = {
    "": ("FaceFree: AI Faceless YouTube Video Maker", DEFAULT_DESCRIPTION),
    "pricing": ("FaceFree Pricing: Plans from $19 a Month, First Video Free",
                "Compare FaceFree plans for faceless YouTube videos: Starter, Creator and Pro, monthly or yearly. Your first video is free with no card needed."),
    "use-cases": ("What You Can Make with FaceFree: Video Types",
                  "Faceless explainers, top-10 lists, news recaps, narrated stories, gameplay commentary, Shorts and cartoon episodes: everything FaceFree can make."),
    "how-to-use": ("How to Use FaceFree: Step-by-Step Guide",
                   "Set up your account, connect your YouTube channel, make and edit a faceless video, then post or schedule it. Every FaceFree feature, step by step."),
    "signup": ("Make Your First Faceless Video Free | FaceFree", "Create a FaceFree account and make your first faceless YouTube video free. No card needed."),
    "login": ("Log in | FaceFree", "Log in to your FaceFree studio."),
    "privacy": ("Privacy Policy | FaceFree", "What FaceFree collects, why, who it is shared with, and how YouTube data is handled and deleted."),
    "terms": ("Terms of Service | FaceFree", "The terms for using FaceFree, including plans, refunds, acceptable use and ownership of your videos."),
    "data-deletion": ("Data Deletion | FaceFree", "How to delete your FaceFree workspace and data, and what happens to connected YouTube access."),
    "contact": ("Contact FaceFree", "How to reach FaceFree support and report a security issue."),
    "verify-email": ("Verify your email | FaceFree", ""),
    "reset-password": ("Reset your password | FaceFree", ""),
}


@dataclass
class PageMeta:
    path: str
    title: str
    description: str
    status: int = 200
    index: bool = True
    body: str = ""
    jsonld: list[dict[str, Any]] = field(default_factory=list)


def e(text: str) -> str:
    return html.escape(text, quote=True)


@lru_cache(maxsize=4)
def _load_pages(path: str, mtime: float) -> dict[str, dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {p["slug"]: p for p in data.get("pages", [])}


def landing_pages(dist: Path | None = None) -> dict[str, dict[str, Any]]:
    for base in ([dist] if dist else []) + [REPO_PUBLIC]:
        f = Path(base) / "seo-pages.json"
        if f.is_file():
            return _load_pages(str(f), f.stat().st_mtime)
    return {}


def guide(dist: Path | None = None) -> dict[str, Any]:
    """The How to use guide (ui/frontend/public/how-to.json, copied into dist by the build)."""
    for base in ([dist] if dist else []) + [REPO_PUBLIC]:
        f = Path(base) / "how-to.json"
        if f.is_file():
            return json.loads(f.read_text(encoding="utf-8"))
    return {"h1": "How to use FaceFree", "lede": STATIC["how-to-use"][1], "groups": []}


def public_paths(dist: Path | None = None) -> list[str]:
    """Indexable paths, in sitemap order ("" is the homepage)."""
    return ["", "pricing", "use-cases", "how-to-use", *landing_pages(dist), "signup", "privacy", "terms", "data-deletion", "contact"]


def _known(path: str, pages: dict[str, Any]) -> bool:
    first = path.split("/", 1)[0]
    if path in STATIC or path in pages:
        return True
    return first in ("app", "admin") or path.startswith("oauth/")


# ---------------------------------------------------------------- structured data
def organization(base: str) -> dict[str, Any]:
    return {"@type": "Organization", "@id": f"{base}/#org", "name": SITE, "url": f"{base}/",
            "logo": f"{base}/assets/brand/favicon-192.png"}


def website(base: str) -> dict[str, Any]:
    return {"@type": "WebSite", "@id": f"{base}/#site", "name": SITE, "url": f"{base}/", "publisher": {"@id": f"{base}/#org"}}


def software(base: str, plans: list[dict[str, Any]]) -> dict[str, Any]:
    offers = [{"@type": "Offer", "name": p["name"], "price": str(p["price_usd_month"]), "priceCurrency": "USD",
               "url": f"{base}/pricing", "category": "subscription"}
              for p in plans if p.get("purchasable") and p.get("price_usd_month")]
    app: dict[str, Any] = {"@type": "SoftwareApplication", "@id": f"{base}/#app", "name": SITE, "url": f"{base}/",
                           "applicationCategory": "MultimediaApplication", "operatingSystem": "Web browser",
                           "description": DEFAULT_DESCRIPTION, "publisher": {"@id": f"{base}/#org"}}
    if offers:
        app["offers"] = [{"@type": "Offer", "name": "Free trial", "price": "0", "priceCurrency": "USD", "url": f"{base}/signup"}, *offers]
    return app


def faq_page(items: list[tuple[str, str]] | list[list[str]]) -> dict[str, Any]:
    return {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
                                              for q, a in items]}


def breadcrumbs(base: str, trail: list[tuple[str, str]]) -> dict[str, Any]:
    return {"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": f"{base}/{p}"}
                                                           for i, (n, p) in enumerate(trail)]}


# ---------------------------------------------------------------- static body text (replaced by React on load)
def _nav(pages: dict[str, Any]) -> str:
    links = "".join(f'<a href="/{e(s)}">{e(p.get("nav") or p["h1"])}</a>' for s, p in pages.items())
    return (f'<header class="pub-nav"><a class="brand" href="/">FaceFree</a><nav aria-label="Main"><a href="/how-to-use">How to use</a><a href="/use-cases">What you can make</a>'
            f'<a href="/pricing">Pricing</a><a href="/login">Log in</a><a href="/signup">Start free</a></nav></header>'), links


def _footer(links: str) -> str:
    return (f'<footer class="pub-footer"><nav aria-label="Video types">{links}</nav><a href="/how-to-use">How to use</a><a href="/privacy">Privacy</a><a href="/terms">Terms</a>'
            f'<a href="/data-deletion">Data deletion</a><a href="/contact">Contact</a></footer>')


def _faq_html(items: list[Any]) -> str:
    return '<div class="faq">' + "".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in items) + "</div>"


def _wrap(main: str, pages: dict[str, Any]) -> str:
    head, links = _nav(pages)
    return f'<div class="pub">{head}<main class="pub-main">{main}</main>{_footer(links)}</div>'


def home_body(pages: dict[str, Any]) -> str:
    steps = "".join(f"<li><b>{e(a)}</b><span>{e(b)}</span></li>" for a, b in HOME_STEPS)
    kinds = "".join(f'<li><a href="/{e(s)}">{e(p.get("nav") or p["h1"])}</a>: {e(p["description"])}</li>' for s, p in pages.items())
    return _wrap(
        '<div class="wrap"><section class="hero"><div><h1>Faceless YouTube videos, researched and ready to post.</h1>'
        '<p class="hero-lede">Type a topic. FaceFree researches it, writes a sourced script, adds narration and visuals, and renders a '
        'finished video with its thumbnail, title, description, captions and Shorts. You watch it, approve it, and post it to your channel.</p>'
        '<p><a class="button primary large" href="/signup">Make your first video free</a></p>'
        '<p class="hero-note">Your first video is free. No card needed. We make no promises about views, subscribers or revenue.</p></div></section></div>'
        f'<section id="how" class="pub-section"><div class="wrap"><h2>From a question to a finished video</h2><ol class="steps">{steps}</ol></div></section>'
        f'<section id="features" class="pub-section"><div class="wrap"><h2>What you can make</h2><ul>{kinds}</ul></div></section>'
        f'<section id="faq" class="pub-section"><div class="wrap"><h2>Questions</h2>{_faq_html(HOME_FAQ)}</div></section>', pages)


def landing_body(page: dict[str, Any], pages: dict[str, Any]) -> str:
    points = "".join(f'<div class="feature"><div><b>{e(h)}</b><p>{e(p)}</p></div></div>' for h, p in page.get("points", []))
    others = "".join(f'<li><a href="/{e(s)}">{e(p.get("nav") or p["h1"])}</a></li>' for s, p in pages.items() if s != page["slug"])
    return _wrap(
        f'<div class="wrap"><section class="hero"><div><h1>{e(page["h1"])}</h1><p class="hero-lede">{e(page["lede"])}</p>'
        '<p><a class="button primary large" href="/signup">Make your first video free</a></p></div></section></div>'
        f'<section class="pub-section"><div class="wrap"><div class="feature-grid">{points}</div></div></section>'
        f'<section class="pub-section"><div class="wrap"><h2>Questions</h2>{_faq_html(page.get("faq", []))}</div></section>'
        f'<section class="pub-section"><div class="wrap"><h2>More you can make</h2><ul>{others}</ul></div></section>', pages)


def hub_body(pages: dict[str, Any]) -> str:
    cards = "".join(f'<div class="feature"><div><b><a href="/{e(s)}">{e(p.get("nav") or p["h1"])}</a></b><p>{e(p["description"])}</p></div></div>'
                    for s, p in pages.items())
    return _wrap('<div class="wrap"><section class="pub-section"><h1>What you can make with FaceFree</h1>'
                 f'<div class="feature-grid">{cards}</div></section></div>', pages)


def _rich(text: str) -> str:
    """**bold** and [label](target) in the guide's text, everything else escaped."""
    out = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", e(text))
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', out)


def _guide_block(b: dict[str, Any]) -> str:
    if "h" in b:
        return f"<h3>{e(b['h'])}</h3>"
    if "steps" in b or "list" in b:
        tag, items = ("ol", b["steps"]) if "steps" in b else ("ul", b["list"])
        return f"<{tag}>" + "".join(f"<li>{_rich(x)}</li>" for x in items) + f"</{tag}>"
    if "table" in b:
        head = "".join(f"<th>{e(x)}</th>" for x in b["table"]["head"])
        rows = "".join("<tr>" + "".join(f"<td>{e(x)}</td>" for x in r) + "</tr>" for r in b["table"]["rows"])
        return f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>"
    return f"<p>{_rich(b.get('p') or b.get('note') or '')}</p>"


def guide_body(g: dict[str, Any], pages: dict[str, Any]) -> str:
    out = []
    for sec in (sec for grp in g["groups"] for sec in grp["sections"]):
        img = sec.get("image")
        out.append(f'<section id="{e(sec["id"])}"><h2>{e(sec["title"])}</h2>' + (f"<p>{_rich(sec['intro'])}</p>" if sec.get("intro") else "")
                   + (f'<img src="{e(img["src"])}" alt="{e(img["alt"])}" loading="lazy" width="1200" height="750" />' if img else "")
                   + (_faq_html(sec["faq"]) if sec.get("faq") else "") + "".join(_guide_block(b) for b in sec["blocks"]) + "</section>")
    return _wrap(f'<div class="wrap guide-page"><header class="guide-head"><h1>{e(g["h1"])}</h1><p>{e(g["lede"])}</p></header>'
                 f'<div class="guide-body">{"".join(out)}</div></div>', pages)


def simple_body(title: str, description: str, pages: dict[str, Any]) -> str:
    return _wrap(f'<div class="wrap"><section class="pub-section"><h1>{e(title)}</h1><p>{e(description)}</p></section></div>', pages)


# ---------------------------------------------------------------- per path
def page_meta(path: str, *, base: str, plans: list[dict[str, Any]], dist: Path | None = None) -> PageMeta:
    path = path.strip("/")
    pages = landing_pages(dist)
    first = path.split("/", 1)[0]
    if not _known(path, pages):
        return PageMeta(path, "Page not found | FaceFree", "This page doesn't exist.", status=404, index=False,
                        body=simple_body("Page not found", "This page doesn't exist. Try the homepage.", pages))
    index = first not in NOINDEX_PREFIXES
    graph: list[dict[str, Any]] = []
    if path in pages:
        p = pages[path]
        graph = [faq_page(p.get("faq", [])), breadcrumbs(base, [("Home", ""), ("What you can make", "use-cases"), (p.get("nav") or p["h1"], path)])]
        return PageMeta(path, p["title"], p["description"], body=landing_body(p, pages), jsonld=graph)
    if path in STATIC:
        title, desc = STATIC[path]
        if path == "":
            body = home_body(pages)
            graph = [organization(base), website(base), software(base, plans), faq_page(HOME_FAQ)]
        elif path == "pricing":
            body = simple_body("Pricing", desc, pages)
            graph = [software(base, plans), breadcrumbs(base, [("Home", ""), ("Pricing", "pricing")])]
        elif path == "how-to-use":
            g = guide(dist)
            body = guide_body(g, pages)
            faq = [x for grp in g["groups"] for sec in grp["sections"] for x in sec.get("faq", [])]
            graph = ([faq_page(faq)] if faq else []) + [breadcrumbs(base, [("Home", ""), ("How to use", "how-to-use")])]
        elif path == "use-cases":
            body = hub_body(pages)
            graph = [breadcrumbs(base, [("Home", ""), ("What you can make", "use-cases")])]
        else:
            body = simple_body(title.split(" | ")[0], desc, pages)
        return PageMeta(path, title, desc or DEFAULT_DESCRIPTION, index=index, body=body, jsonld=graph)
    return PageMeta(path, "FaceFree Studio", DEFAULT_DESCRIPTION, index=False)   # app/admin/oauth: private, nothing to pre-fill


def _replace_or_insert(page: str, pattern: str, tag: str) -> str:
    new, n = re.subn(pattern, lambda _m: tag, page, count=1, flags=re.I | re.S)
    return new if n else page.replace("</head>", f"    {tag}\n  </head>", 1)


def render(template: str, meta: PageMeta, *, base: str) -> str:
    url = f"{base}/{meta.path}" if meta.path else f"{base}/"
    page = _replace_or_insert(template, r"<title>.*?</title>", f"<title>{e(meta.title)}</title>")
    page = _replace_or_insert(page, r'<meta name="description"[^>]*>', f'<meta name="description" content="{e(meta.description)}" />')
    page = _replace_or_insert(page, r'<meta property="og:title"[^>]*>', f'<meta property="og:title" content="{e(meta.title)}" />')
    page = _replace_or_insert(page, r'<meta property="og:description"[^>]*>', f'<meta property="og:description" content="{e(meta.description)}" />')
    extra = [f'<meta name="robots" content="{"index, follow, max-image-preview:large" if meta.index else "noindex, follow"}" />']
    if meta.status == 200 and meta.index:
        extra += [f'<link rel="canonical" href="{e(url)}" />', f'<meta property="og:url" content="{e(url)}" />']
    extra += [f'<meta name="twitter:title" content="{e(meta.title)}" />', f'<meta name="twitter:description" content="{e(meta.description)}" />',
              f'<meta name="twitter:image" content="{e(base)}/assets/brand/og-image.png" />']
    if meta.jsonld:
        data = json.dumps({"@context": "https://schema.org", "@graph": meta.jsonld}, ensure_ascii=False).replace("</", "<\\/")
        extra.append(f'<script type="application/ld+json">{data}</script>')
    page = page.replace("</head>", "    " + "\n    ".join(extra) + "\n  </head>", 1)
    if meta.body:
        page = page.replace('<div id="root"></div>', f'<div id="root">{meta.body}</div>', 1)
    return page


def sitemap(base: str, dist: Path | None = None, lastmod: str | None = None) -> str:
    def entry(p: str) -> str:
        pri = "1.0" if p == "" else "0.8" if p in landing_pages(dist) or p in ("pricing", "use-cases", "how-to-use") else "0.3"
        lm = f"<lastmod>{lastmod}</lastmod>" if lastmod else ""
        return f"<url><loc>{e(base)}/{e(p)}</loc>{lm}<priority>{pri}</priority></url>"
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(entry(p) for p in public_paths(dist)) + "</urlset>")


def llms_txt(base: str, plans: list[dict[str, Any]], dist: Path | None = None) -> str:
    pages = landing_pages(dist)
    prices = ", ".join(f"{p['name']} {p['display_price']}" for p in plans if p.get("purchasable") and p.get("display_price"))
    lines = [f"# {SITE}", "", f"> {DEFAULT_DESCRIPTION}", "",
             "FaceFree is a web app that makes finished faceless YouTube videos from a topic: research, a sourced script, AI narration, "
             "visuals, thumbnail, title, description with chapters, captions and three vertical Shorts. Users review every video and either "
             "download it or post it to their own channel after approving it. " + (f"Plans: {prices}; first video free." if prices else "First video free."),
             "", "## Video types", ""]
    lines += [f"- [{p.get('nav') or p['h1']}]({base}/{s}): {p['description']}" for s, p in pages.items()]
    lines += ["", "## More", "", f"- [How to use FaceFree]({base}/how-to-use)", f"- [Pricing]({base}/pricing)", f"- [Privacy Policy]({base}/privacy)", f"- [Terms of Service]({base}/terms)"]
    return "\n".join(lines) + "\n"
