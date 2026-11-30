"""Canonical Studio document metadata and shared BookingBot PWA runtime.

Never serves a second manifest/worker or modifies authentication or CSP.
"""
from html.parser import HTMLParser

MANIFEST = "/manifest.webmanifest"
CORE = "/pwa-core.js"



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
            if "manifest" in rel:
                self.manifests.append(values.get("href"))
        elif tag == "meta":
            self.meta.add((values.get("name") or "").lower())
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
    line, column = head.end
    end = sum(len(part) for part in page.splitlines(keepends=True)[:line - 1]) + column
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
    return page[:end] + "".join(additions) + page[end:]
