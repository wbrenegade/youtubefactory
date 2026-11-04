"""HTTP with retries/backoff and HTML-to-text extraction (stdlib only)."""

from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

log = logging.getLogger("ytf.net")
USER_AGENT = "YouTubeFactory-Research/1.0 (+offline educational research; contact: site owner)"


class FetchError(RuntimeError):
    pass


class CertificateError(FetchError):
    """TLS certificate verification failed. Never bypassed: the source is a safe failure, not evidence."""


def _cert_failure(exc: BaseException) -> ssl.SSLCertVerificationError | None:
    reason = getattr(exc, "reason", exc)
    return reason if isinstance(reason, ssl.SSLCertVerificationError) else None


def _outbound_guard_on() -> bool:
    import os

    return os.environ.get("YTF_OUTBOUND_GUARD") == "1"


def _check_outbound(url: str) -> None:
    """SaaS mode (YTF_OUTBOUND_GUARD=1): refuse URLs that could reach internal infrastructure (private/loopback/link-local/metadata
    addresses, file:// and other schemes, odd ports). Checked for the first request AND every redirect. Off in local desktop mode."""
    from saas.security import UnsafeURL, validate_outbound_url

    parts = urllib.parse.urlsplit(url)
    via_proxy = bool(urllib.request.getproxies().get(parts.scheme)) and not urllib.request.proxy_bypass(parts.hostname or "")
    try:
        validate_outbound_url(url, via_proxy=via_proxy)
    except UnsafeURL as exc:
        raise FetchError(f"blocked outbound request ({exc}): {urllib.parse.urlsplit(url).netloc}") from exc


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _check_outbound(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = 30.0, retries: int = 3, backoff: float = 1.5) -> tuple[int, dict[str, str], bytes]:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    hdrs.update(headers or {})
    last: Exception | None = None
    guarded = _outbound_guard_on()
    if guarded:
        _check_outbound(url)
    opener = urllib.request.build_opener(_GuardedRedirect()) if guarded else None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
            with (opener.open(req, timeout=timeout) if opener else urllib.request.urlopen(req, timeout=timeout)) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (400, 401, 403, 404, 410):  # not retryable
                body = exc.read()[:500].decode("utf-8", "replace")
                raise FetchError(f"HTTP {exc.code} for {url}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as exc:  # HTTPException: a body cut off mid-read (IncompleteRead)
            last = exc
            cert = _cert_failure(exc)
            if cert is not None:  # retrying cannot fix an untrusted certificate; verification stays on
                host = urllib.parse.urlparse(url).netloc
                log.warning("TLS certificate verification failed for %s (%s); not retried, not bypassed", host, getattr(cert, "verify_message", "") or cert)
                raise CertificateError(f"TLS certificate verification failed for {host}: {getattr(cert, 'verify_message', '') or cert} "
                                       f"(certificate verification is never disabled; recorded as a failed source): {url}") from exc
        if attempt < retries:
            wait = backoff * (2**attempt)
            log.warning("request failed (%s), retrying in %.1fs: %s", last, wait, url)
            time.sleep(wait)
    raise FetchError(f"request failed after {retries + 1} attempts: {url}: {last}")


def get_json(url: str, **kwargs: Any) -> Any:
    _, _, body = http_request(url, headers={"Accept": "application/json"}, **kwargs)
    return json.loads(body.decode("utf-8"))


def post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    hdrs.update(headers or {})
    _, _, body = http_request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, **kwargs)
    return json.loads(body.decode("utf-8"))


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "button"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "section", "article", "td", "th", "dd", "dt"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.skip_depth:
            self.skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self.skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return parser.title.strip(), text.strip()


def normalize_for_match(text: str) -> str:
    """Normalization used to verify that a quote really appears in a source."""
    text = text.lower()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = text.replace("–", "-").replace("—", "-").replace(" ", " ").replace("°", " degrees ")
    text = re.sub(r"[^a-z0-9.%'\- ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()
