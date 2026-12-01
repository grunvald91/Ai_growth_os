"""Canonical Studio document metadata and shared BookingBot PWA runtime.

Never serves a second manifest/worker or modifies authentication or CSP.
"""
from html.parser import HTMLParser
from html import escape
import re

MANIFEST = "/manifest.webmanifest"
CORE = "/pwa-core.js"
CONTROLS = "/pwa-controls.css"



class _Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_head = False
        self.has_html = False
        self.end = None
        self.manifests = []
        self.links = set()
        self.meta = set()
        self.scripts = set()
        self.stylesheets = set()
        self.viewports = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "html":
            self.has_html = True
        if tag == "head" and self.has_html and self.end is None:
            self.in_head = True
        if not self.in_head:
            return
        if tag == "link":
            rel = (values.get("rel") or "").lower().split()
            self.links.update(rel)
            if "stylesheet" in rel:
                self.stylesheets.add(values.get("href"))
            if "manifest" in rel:
                self.manifests.append(values.get("href"))
        elif tag == "meta":
            name = (values.get("name") or "").lower()
            self.meta.add(name)
            if name == "viewport":
                self.viewports.append((self.getpos(), self.get_starttag_text(), values.get("content") or ""))
        elif tag == "script":
            self.scripts.add(values.get("src"))

    def handle_endtag(self, tag):
        if tag == "head" and self.in_head:
            self.end = self.getpos()
            self.in_head = False


def pwa_document_path(path: str) -> bool:
    """Conservative path filter in addition to the HTML response check."""
    if path == "/intelligence":
        return True
    if path != "/studio" and not path.startswith("/studio/"):
        return False
    segments = set(path.casefold().split("/"))
    return not segments.intersection({
        "sso", "login", "logout", "oauth", "callback", "group-callback",
        "api", "assets", "files", "design-preview",
    })


def attach_pwa_core(page: str, *, canonical: bool) -> str:
    """Idempotent addition to full canonical HTML documents only.

    Do not overwrite pre-existing metadata or add a competing manifest.
    The canonical asset is delivered by BookingBot, never by Growth.
    """
    if not canonical:
        return page
    head = _Head()
    head.feed(page)
    if not head.has_html or head.end is None:
        return page
    # HTMLParser counts LF, not Unicode paragraph separators or bare CR.
    lines = page.split("\n")
    def offset(pos):
        line, column = pos
        return sum(len(part) + 1 for part in lines[:line - 1]) + column
    end = offset(head.end)
    if head.manifests and head.manifests != [MANIFEST]:
        return page
    additions = []
    if not head.manifests:
        additions.append('<link rel="manifest" href="/manifest.webmanifest">')
    if "apple-touch-icon" not in head.links:
        additions.append('<link rel="apple-touch-icon" href="/apple-touch-icon.png">')
    if not head.viewports:
        additions.append('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">')
    elif len(head.viewports) == 1:
        pos, raw, value = head.viewports[0]
        if not re.search(r"(?:^|,)\s*viewport-fit\s*=", value, re.I):
            start = offset(pos)
            updated = '<meta name="viewport" content="' + escape(value.rstrip(", ") + ",viewport-fit=cover", quote=True) + '">'
            # Replace only the actual parsed viewport tag, preserving surrounding HTML.
            if page[start:start + len(raw)] == raw:
                page = page[:start] + updated + page[start + len(raw):]
                end += len(updated) - len(raw)
    if "theme-color" not in head.meta:
        additions.append('<meta name="theme-color" content="#ffffff">')
    if "apple-mobile-web-app-capable" not in head.meta:
        additions.append('<meta name="apple-mobile-web-app-capable" content="yes">')
    if CONTROLS not in head.stylesheets:
        additions.append('<link rel="stylesheet" href="/pwa-controls.css">')
    if CORE not in head.scripts:
        additions.append('<script defer src="/pwa-core.js"></script>')
    return page[:end] + "".join(additions) + page[end:]
