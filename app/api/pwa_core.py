"""Canonical Studio document metadata and shared BookingBot PWA runtime.

Never serves a second manifest/worker or modifies authentication or CSP.
"""
from html.parser import HTMLParser
import re

MANIFEST = "/manifest.webmanifest"
CORE = "/pwa-core.js"
HEAD_END = re.compile(r"</head\s*>", re.I)


class _Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_head = False
        self.manifests = []
        self.links = set()
        self.meta = set()
        self.scripts = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "head":
            self.in_head = True
        if not self.in_head:
            return
        if tag == "link":
            rel = (values.get("rel") or "").lower().split()
            self.links.update(rel)
            if "manifest" in rel:
                self.manifests.append(values.get("href"))
        elif tag == "meta":
            self.meta.add((values.get("name") or "").lower())
        elif tag == "script":
            self.scripts.add(values.get("src"))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


def attach_pwa_core(page: str, *, canonical: bool) -> str:
    """Idempotent addition to full canonical HTML documents only.

    Do not overwrite pre-existing metadata or add a competing manifest.
    The canonical asset is delivered by BookingBot, never by Growth.
    """
    if not canonical or not re.search(r"<head(?:\s[^>]*)?>", page, re.I):
        return page
    end = HEAD_END.search(page)
    if not end:
        return page
    head = _Head()
    head.feed(page[:end.end()])
    if head.manifests and head.manifests != [MANIFEST]:
        return page
    additions = []
    if not head.manifests:
        additions.append('<link rel="manifest" href="/manifest.webmanifest">')
    if "apple-touch-icon" not in head.links:
        additions.append('<link rel="apple-touch-icon" href="/apple-touch-icon.png">')
    if "viewport" not in head.meta:
        additions.append('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">')
    if "theme-color" not in head.meta:
        additions.append('<meta name="theme-color" content="#ffffff">')
    if "apple-mobile-web-app-capable" not in head.meta:
        additions.append('<meta name="apple-mobile-web-app-capable" content="yes">')
    if CORE not in head.scripts:
        additions.append('<script defer src="/pwa-core.js"></script>')
    return page[:end.start()] + "".join(additions) + page[end.start():]
