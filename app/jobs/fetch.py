"""Fetch a job posting from a URL the user gave us, safely.

Server-side fetching of user-supplied URLs is an SSRF risk, so:
* http(s) only, default ports only; no credentials in the URL
* the host must resolve only to public IPs (no loopback, private, link-local, cloud
  metadata, multicast or reserved ranges); every redirect hop is re-checked
* linkedin.com is refused (LinkedIn ToS: no scraping)
* short timeouts, a size cap, text/html or text/plain only
The page text is untrusted data: it only ever goes into a delimited prompt block.
"""

import ipaddress
import socket
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
USER_AGENT = "ResumeEditor/1.0 (job description fetch)"
BLOCKED_HOSTS = ("linkedin.com",)

Resolver = Callable[[str], list[str]]


class FetchError(ValueError):
    """The URL can't be fetched; the message is safe to show the user."""


def _resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("We couldn't find that website. Check the URL.") from exc
    return sorted({str(info[4][0]) for info in infos})


def check_url(url: str, resolve: Resolver = _resolve) -> str:
    """Validate ``url`` for fetching. Returns it normalised, or raises FetchError."""
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError("Only http(s) links can be fetched.")
    if parts.username or parts.password:
        raise FetchError("Links with a username or password can't be fetched.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise FetchError("That doesn't look like a web address.")
    if parts.port not in (None, 80, 443):
        raise FetchError("Only standard web ports can be fetched.")
    if any(host == b or host.endswith(f".{b}") for b in BLOCKED_HOSTS):
        raise FetchError(
            "LinkedIn pages can't be fetched (their terms forbid it). Paste the text instead."
        )
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        addresses = resolve(host)
    if not addresses:
        raise FetchError("We couldn't find that website. Check the URL.")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise FetchError("That address isn't a public website, so it can't be fetched.")
    return url


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template", "iframe"}
    BLOCK = {
        "p",
        "div",
        "li",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "ul",
        "ol",
        "header",
        "footer",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def fetch_text(
    url: str, resolve: Resolver = _resolve, transport: httpx.BaseTransport | None = None
) -> str:
    """Fetch a posting's visible text. Blocking: call from a threadpool."""
    url = check_url(url, resolve)
    with httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=False,
        transport=transport,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"},
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", url) as response:
                    if response.is_redirect:
                        location = response.headers.get("location", "")
                        url = check_url(urljoin(url, location), resolve)  # re-check every hop
                        continue
                    if response.status_code >= 400:
                        raise FetchError(
                            f"The site returned an error ({response.status_code}). "
                            "Paste the job description text instead."
                        )
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if kind not in ("text/html", "text/plain", "application/xhtml+xml", ""):
                        raise FetchError("That link isn't a web page. Paste the text instead.")
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            raise FetchError("That page is too large. Paste the text instead.")
                    text = body.decode(response.encoding or "utf-8", errors="replace")
                    return text if kind == "text/plain" else html_to_text(text)
            except httpx.HTTPError as exc:
                raise FetchError("We couldn't load that page. Paste the text instead.") from exc
    raise FetchError("That link redirects too many times.")
