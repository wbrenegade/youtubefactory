"""Source collection and claim verification.

A claim is VERIFIED only when (1) its supporting quote is found, after normalization, in the
text we actually fetched from the source URL, and (2) the source's domain tier is trusted
(tier 1 or 2 by default). Everything else is flagged for human review. Nothing here invents
citations: a source exists in sources.json only if we fetched it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .net import FetchError, html_to_text, http_request, normalize_for_match

log = logging.getLogger("ytf.evidence")
MIN_QUOTE_WORDS = 7
UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)(?:\s*|-)(volts?|v\b|millamps?|milliamps?|ma\b|amps?|a\b|%|percent|degrees|°f|°c|years?|minutes?|hours?|mph)", re.I)
UNIT_CANON = {"volt": "V", "volts": "V", "v": "V", "milliamp": "mA", "milliamps": "mA", "millamp": "mA", "millamps": "mA", "ma": "mA", "amp": "A", "amps": "A", "a": "A", "%": "%", "percent": "%", "degrees": "deg", "°f": "degF", "°c": "degC", "year": "yr", "years": "yr", "minute": "min", "minutes": "min", "hour": "h", "hours": "h", "mph": "mph"}


@dataclass
class Source:
    id: str
    url: str
    domain: str
    tier: int  # 1, 2, 3; 0 = blocked
    status: str  # ok | failed | blocked
    title: str = ""
    fetched_at: str = ""
    sha256: str = ""
    chars: int = 0
    snapshot: str = ""
    error: str = ""


@dataclass
class Claim:
    id: str
    text: str
    source_id: str
    quote: str
    quote_verified: bool
    status: str  # verified | needs_review | unsupported | disputed
    method: str  # llm_extracted | human
    topic: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class EvidencePack:
    sources: list[Source] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)

    def source(self, sid: str) -> Source | None:
        return next((s for s in self.sources if s.id == sid), None)

    def claim(self, cid: str) -> Claim | None:
        return next((c for c in self.claims if c.id == cid), None)

    def verified_claims(self) -> list[Claim]:
        return [c for c in self.claims if c.status == "verified"]

    def to_json(self) -> dict[str, Any]:
        return {"sources": [asdict(s) for s in self.sources], "claims": [asdict(c) for c in self.claims]}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "EvidencePack":
        return cls([Source(**s) for s in data.get("sources", [])], [Claim(**c) for c in data.get("claims", [])])

    @classmethod
    def load(cls, path: Path) -> "EvidencePack":
        return cls.from_json(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else cls()

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_json(), indent=2), encoding="utf-8")


def load_policy(root: Path) -> dict[str, Any]:
    return json.loads((root / "data" / "source_policy.json").read_text(encoding="utf-8"))


def classify_url(url: str, policy: dict[str, Any]) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "", 0
    domain = parsed.netloc.lower().split(":")[0]
    if domain.startswith("www."):
        domain = domain[4:]
    for pat in policy.get("blocked_patterns", []):
        if re.search(pat, url, re.I):
            return domain, 0
    for tier in ("1", "2"):
        for allowed in policy["tiers"].get(tier, []):
            if domain == allowed or domain.endswith("." + allowed):
                return domain, int(tier)
    return domain, 3


def fetch_sources(pack: EvidencePack, urls: list[str], snapshot_dir: Path, policy: dict[str, Any], fetcher: Callable[[str], tuple[int, dict[str, str], bytes]] | None = None) -> list[Source]:
    fetcher = fetcher or (lambda u: http_request(u, timeout=30, retries=2))
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    known = {s.url for s in pack.sources}
    added = []
    for url in urls:
        if url in known:
            continue
        sid = f"S{len(pack.sources) + 1}"
        domain, tier = classify_url(url, policy)
        src = Source(sid, url, domain, tier, "blocked" if tier == 0 else "failed")
        if tier == 0:
            src.error = "blocked by source policy (content farm / spam pattern or invalid URL)"
        else:
            try:
                _, headers, body = fetcher(url)
                ctype = headers.get("content-type", "")
                if "pdf" in ctype or body[:5] == b"%PDF-":
                    title, text = pdf_to_text(body)
                elif "html" not in ctype and "text" not in ctype:
                    raise FetchError(f"unsupported content type {ctype!r} (binary sources need manual text extraction)")
                else:
                    title, text = html_to_text(body.decode("utf-8", "replace"))
                if len(text) < 400:
                    raise FetchError(f"page text too short ({len(text)} chars); possibly blocked or script-rendered")
                snap = snapshot_dir / f"{sid}.txt"
                snap.write_text(f"URL: {url}\nTITLE: {title}\n\n{text}", encoding="utf-8")
                src.status, src.title, src.chars = "ok", title, len(text)
                src.sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
                src.snapshot = str(snap.relative_to(snapshot_dir.parent)).replace("\\", "/")
                src.fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            except (FetchError, UnicodeError) as exc:
                src.error = str(exc)[:300]
        log.info("source %s %s tier=%s %s", sid, src.status, tier, url)
        pack.sources.append(src)
        added.append(src)
    return added


def pdf_to_text(body: bytes, max_pages: int = 600) -> tuple[str, str]:
    """Text layer of a PDF (no OCR). Quotes are verified against exactly this text, like HTML."""
    try:
        import io

        from pypdf import PdfReader

        logging.getLogger("pypdf").setLevel(logging.ERROR)  # font-encoding notices are noise for text extraction
    except ImportError as exc:
        raise FetchError("PDF source: install pypdf to read PDFs (pip install pypdf)") from exc
    try:
        reader = PdfReader(io.BytesIO(body))
        pages = [(page.extract_text() or "") for page in reader.pages[:max_pages]]
        title = str((reader.metadata or {}).get("/Title") or "").strip()
    except Exception as exc:  # noqa: BLE001 - malformed/encrypted PDFs are a fetch failure, not a crash
        raise FetchError(f"PDF could not be read: {exc}") from exc
    text = re.sub(r"[ \t\r\f\v]+", " ", "\n\n".join(pages))
    text = re.sub(r"-\n(?=[a-z])", "", text)  # re-join words hyphenated across lines
    text = re.sub(r"(?<![.:;!?\n])\n(?!\n)", " ", text)  # unwrap hard line breaks inside paragraphs
    return title, re.sub(r"\n\s*\n+", "\n\n", text).strip()


def source_text(project_dir: Path, src: Source) -> str:
    if src.status != "ok" or not src.snapshot:
        return ""
    raw = (project_dir / src.snapshot).read_text(encoding="utf-8")
    return raw.split("\n\n", 1)[1] if "\n\n" in raw else raw


def verify_quote(quote: str, text: str) -> bool:
    q = normalize_for_match(quote)
    if len(q.split()) < MIN_QUOTE_WORDS:
        return False
    return q in normalize_for_match(text)


def add_claim(pack: EvidencePack, project_dir: Path, *, text: str, source_id: str, quote: str, method: str, policy: dict[str, Any], topic: str = "") -> Claim:
    src = pack.source(source_id)
    cid = f"C{len(pack.claims) + 1}"
    notes: list[str] = []
    if src is None or src.status != "ok":
        claim = Claim(cid, text.strip(), source_id, quote.strip(), False, "unsupported", method, topic, ["source missing or not fetched"])
        pack.claims.append(claim)
        return claim
    ok = verify_quote(quote, source_text(project_dir, src))
    if not ok:
        status = "unsupported"
        notes.append(f"quote not found verbatim in fetched source (min {MIN_QUOTE_WORDS} words)")
    elif src.tier > int(policy.get("min_tier_for_auto_support", 2)):
        status = "needs_review"
        notes.append(f"source tier {src.tier} requires human review")
    else:
        status = "verified"
    if ok and not _numbers_supported(text, quote):
        status = "needs_review"
        notes.append("claim contains numbers that do not appear in the supporting quote")
    if ok and status in ("verified", "needs_review") and _product_specific(text, src):
        status = "needs_review"
        notes.append("product/brand-specific claim; confirm it is relevant to diagnosis and not promotional")
    claim = Claim(cid, text.strip(), source_id, quote.strip(), ok, status, method, topic, notes)
    pack.claims.append(claim)
    return claim


MODEL_NUMBER_RE = re.compile(r"\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{2,}\b")
GENERIC_TOKENS = {"12v", "6v", "24v", "b+", "10a", "obd2", "obdii", "ac", "dc", "o2", "co2", "h2o", "nox"}
DTC_RE = re.compile(r"[pbcu][0-3][0-9a-f]{3}", re.I)  # SAE J2012 trouble codes (P0420) are not product model numbers


def _product_specific(text: str, src: Source | None) -> bool:
    lower = text.lower()
    brand = src.domain.split(".")[0] if src and src.domain else ""
    if brand and len(brand) > 3 and brand in lower:
        return True
    if re.search(r"\b(redtop|yellowtop|bluetop|virgin lead)\b", lower):
        return True
    return any(tok.lower() not in GENERIC_TOKENS for tok in MODEL_NUMBER_RE.findall(text) if not re.fullmatch(r"\d+(v|a|ma|mah|cca|f|c)", tok.lower()) and not DTC_RE.fullmatch(tok))


ONE_UNIT_RE = re.compile(r"\b(?:an?|one)\s+(hour|minute|year|volt|amp|degree)\b", re.I)


def _numbers(text: str, *, evidence: bool = False) -> set[tuple[str, str]]:
    """(value, unit) pairs. evidence=True also reads "an hour"/"one year" as 1, so narration saying "1 hour" matches a source that said
    "within an hour" (only on the evidence side: narration like "once a year" must not become a number that needs a citation)."""
    out = set()
    for num, unit in UNIT_RE.findall(text):
        out.add((num.rstrip("0").rstrip(".") if "." in num else num, UNIT_CANON.get(unit.lower(), unit.lower())))
    if evidence:
        for unit in ONE_UNIT_RE.findall(text):
            out.add(("1", UNIT_CANON.get(unit.lower() + "s", unit.lower())))
    return out


def _numbers_supported(claim_text: str, quote: str) -> bool:
    return _numbers(claim_text) <= _numbers(quote, evidence=True)


BOUND_RE = re.compile(r"\b(at least|at most|below|above|under|over|less than|more than|greater than|up to|or more|or less|minimum|maximum)\b", re.I)
UNIT_WORDS = {"volt", "volts", "v", "ma", "amp", "amps", "milliamps", "percent", "degrees", "minutes", "hours", "years", "mph"}


def _content_words(text: str) -> set[str]:
    from .topics import topic_tokens

    return {w for w in topic_tokens(text) if not w.replace(".", "").isdigit() and w not in UNIT_WORDS}


def flag_conflicts(pack: EvidencePack) -> list[tuple[str, str]]:
    """Heuristic: claims on the same subject (>=3 shared content words) citing different exact values in the same unit."""
    conflicts = []
    claims = [c for c in pack.claims if c.status in ("verified", "needs_review")]
    for i in range(len(claims)):
        for j in range(i + 1, len(claims)):
            a, b = claims[i], claims[j]
            na, nb = _numbers(a.text), _numbers(b.text)
            units = {u for _, u in na} & {u for _, u in nb}
            if not units or len(_content_words(a.text) & _content_words(b.text)) < 3:
                continue
            if BOUND_RE.search(a.text) or BOUND_RE.search(b.text):
                continue  # thresholds ("at least 12.6", "below 12.4") are bounds, not competing values
            for unit in units:
                va = {n for n, u in na if u == unit}
                vb = {n for n, u in nb if u == unit}
                if va and vb and va.isdisjoint(vb):
                    for c, other in ((a, b), (b, a)):
                        c.status = "disputed"
                        c.notes.append(f"possible conflict with {other.id} ({unit} values differ); human review required")
                    conflicts.append((a.id, b.id))
                    break
    return conflicts


def recheck_conflicts(pack: EvidencePack, policy: dict[str, Any], project_dir: Path | None = None) -> list[tuple[str, str]]:
    """Clear earlier conflict marks and re-run conflict detection (and the product-claim rule) with the current rules."""
    for c in pack.claims:
        if c.status == "verified" and _product_specific(c.text, pack.source(c.source_id)):
            c.status = "needs_review"
            c.notes.append("product/brand-specific claim; confirm it is relevant to diagnosis and not promotional")
        c.notes = [n for n in c.notes if not n.startswith("possible conflict")]
        if c.status == "disputed":
            if not c.quote_verified:
                c.status = "unsupported"
            elif c.notes:
                c.status = "needs_review"
            else:
                src = pack.source(c.source_id)
                c.status = "verified" if src and src.tier <= int(policy.get("min_tier_for_auto_support", 2)) else "needs_review"
    return flag_conflicts(pack)


EXTRACT_SYSTEM = (
    "You extract factual automotive claims from a source document for a fact-checked video script. "
    "Only use information stated in the document. For every claim you MUST copy a supporting quote "
    "exactly, word for word, from the document (at least 8 consecutive words). Never paraphrase the quote. "
    "Skip marketing, product pitches, and anything not about diagnosis, causes, symptoms, testing, or safety."
)


def extract_claims_with_llm(llm: Any, pack: EvidencePack, project_dir: Path, topic: str, policy: dict[str, Any], max_chunks_per_source: int = 3, chunk_chars: int = 5000) -> dict[str, int]:
    stats = {"proposed": 0, "verified": 0, "needs_review": 0, "rejected_quote_not_found": 0}
    for src in [s for s in pack.sources if s.status == "ok"]:
        text = source_text(project_dir, src)
        chunks = [text[i : i + chunk_chars] for i in range(0, len(text), chunk_chars)][:max_chunks_per_source]
        for k, chunk in enumerate(chunks):
            prompt = (
                f"Video topic: {topic}\n\nDocument (source {src.id}, part {k + 1}):\n\"\"\"\n{chunk}\n\"\"\"\n\n"
                'Return JSON: {"claims": [{"claim": "one factual sentence in plain English", "quote": "exact words copied from the document"}]}. '
                "Return at most 6 claims relevant to the topic. Return an empty list if none."
            )
            try:
                data = llm.generate_json(EXTRACT_SYSTEM, prompt, purpose=f"extract_claims:{src.id}:{k}")
            except Exception as exc:  # noqa: BLE001
                log.warning("claim extraction failed for %s part %d: %s", src.id, k, exc)
                continue
            for item in (data.get("claims") or [])[:6]:
                if not isinstance(item, dict) or not item.get("claim") or not item.get("quote"):
                    continue
                stats["proposed"] += 1
                claim = add_claim(pack, project_dir, text=str(item["claim"]), source_id=src.id, quote=str(item["quote"]), method="llm_extracted", policy=policy, topic=topic)
                if claim.status == "unsupported":
                    pack.claims.remove(claim)  # discard: the model's quote is not in the source
                    stats["rejected_quote_not_found"] += 1
                elif claim.status == "verified":
                    stats["verified"] += 1
                else:
                    stats["needs_review"] += 1
    flag_conflicts(pack)
    return stats
