"""Brandbook smoke over HTTP with production-style CSP; no production requests."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "brand-site"
BOOKING = ROOT / "services" / "booking_bot"
LOGOS = BOOKING / "docs" / "brand" / "logos"
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def log_message(self, *_):
        pass

def declarations(block):
    return dict((key, value.strip()) for key, value in re.findall(r"(--[\w-]+):\s*([^;]+);", block))

def canonical_tokens():
    source = (ROOT / "app/api/assets/growth-servgo-air.css").read_text(encoding="utf-8").split("/* ServGo Soft", 1)[1]
    soft = re.findall(r'html\[data-theme(?:="dark")?\]:has\(body\[data-growth-design="v4"\]\)\s*\{([^}]+)\}', source)
    assert len(soft) == 2, "Soft selector changed; review the brandbook export"
    light = declarations(soft[0])
    dark = {**light, **declarations(soft[1])}
    air = (BOOKING / "web/frontend/src/styles/design-system.css").read_text(encoding="utf-8")
    air_light = declarations(re.search(r":root,\s*\[data-theme='light'\]\s*\{([^}]+)\}", air).group(1))
    air_dark = {**air_light, **declarations(re.search(r"\[data-theme='dark'\]\s*\{([^}]+)\}", air).group(1))}
    return {"soft": {"light": light, "dark": dark}, "air": {"light": air_light, "dark": air_dark}}

def contrast(a, b):
    def luminance(value):
        rgb = [int(value[i:i+2], 16) / 255 for i in (1, 3, 5)]
        rgb = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
        return sum(x * y for x, y in zip(rgb, (.2126, .7152, .0722)))
    x, y = sorted((luminance(a), luminance(b)))
    return (y + .05) / (x + .05)

def validate_tokens(tokens, source):
    for profile in ("soft", "air"):
        for theme in ("light", "dark"):
            exported = tokens[profile][theme]
            assert len(exported) >= 19
            for key, value in exported.items():
                assert value == source[profile][theme][key], (profile, theme, key)
            if profile == "soft":
                assert contrast(exported["--s-accent-ink"], exported["--sg-soft-primary"]) >= 4.5
                assert contrast(exported["--s-muted"], exported["--s-surface-2"]) >= 4.5
                assert contrast(exported["--s-muted"], exported["--s-surface-2"]) >= 3

def run(url):
    source = canonical_tokens()
    html = (SITE / "index.html").read_text(encoding="utf-8")
    assert html.index('localStorage.getItem("servgo-brand-theme")') < html.index("<style>") < html.index("<body>")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (320, 360, 390, 768, 1440):
            context = browser.new_context(viewport={"width": width, "height": 900}, accept_downloads=True, color_scheme="light", reduced_motion="reduce")
            page = context.new_page()
            errors, external, violations = [], [], []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda req: external.append(req.url) if urlparse(req.url).scheme in ("http", "https") and not req.url.startswith(url) else None)
            page.add_init_script("window.__cspViolations=[];document.addEventListener('securitypolicyviolation',e=>window.__cspViolations.push(e.violatedDirective))")
            page.goto(url)
            expect(page.locator("h1")).to_contain_text("Меньше шума.")
            for theme in ("light", "dark"):
                if theme == "dark":
                    page.locator("#theme").click()
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                expect(page.locator("#theme")).to_have_attribute("aria-pressed", str(theme == "dark").lower())
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, theme)
                expect(page.locator(".hex").first.locator(f".{theme}-value")).to_be_visible()
                expect(page.locator(".hex").first.locator(f".{theme}-value")).to_have_text("#F2F2F7" if theme == "light" else "#101620")
                geometry = page.evaluate("""() => [...document.querySelectorAll('button:not(:disabled), .action, .nav a, .brand, .profile>a, summary, select, input[type=text]')].filter(e => e.getClientRects().length).map(e => [e.textContent.trim().slice(0,30),e.getBoundingClientRect().width,e.getBoundingClientRect().height])""")
                assert all(w >= 44 and h >= 44 for _, w, h in geometry), (width, theme, geometry)
                chevron = page.locator(".chevron").first.evaluate("""e=>({width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height,opacity:getComputedStyle(e).opacity,stroke:getComputedStyle(e).strokeWidth,duration:getComputedStyle(e).transitionDuration})""")
                assert chevron == {"width": 14, "height": 14, "opacity": "0.65", "stroke": "1.5px", "duration": "0s"}, chevron
            page.reload()
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            page.locator('[data-duration="60"]').focus()
            page.keyboard.press("Enter")
            expect(page.locator('[data-duration="60"]')).to_have_attribute("aria-pressed", "true")
            page.locator("summary").first.focus()
            page.keyboard.press("Enter")
            page.locator("#model").select_option("ChatGPT")
            expect(page.locator("#model-label")).to_have_text("ChatGPT")
            page.locator("#demo-submit").click()
            expect(page.locator("#demo-result")).to_contain_text("60 сек. · ChatGPT")
            page.locator(".checklist input").first.check()
            expect(page.locator("#review-count")).to_have_text("1 из 7 проверок")
            page.locator("#reset-review").click()
            expect(page.locator("#review-count")).to_have_text("0 из 7 проверок")
            for filename in ("servgo-tokens.json", "servgo-logo.svg", "servgo-logo-on-dark.svg", "servgo-mark.svg", "servgo-agent-rules.txt"):
                with page.expect_download() as event:
                    page.locator(f'[download="{filename}"]').click()
                download = event.value
                assert download.suggested_filename == filename
                path = Path(download.path())
                assert path.stat().st_size > 0
                if filename.endswith(".json"):
                    validate_tokens(json.loads(path.read_text(encoding="utf-8")), source)
                if filename.endswith(".svg"):
                    assert path.read_bytes() == (LOGOS / filename).read_bytes(), filename
                if filename.endswith(".txt"):
                    assert path.read_text(encoding="utf-8") == page.locator("#agent-text").input_value()
            page.locator("#copy-agent").click()
            expect(page.locator("#copy-status")).not_to_be_empty()
            violations.extend(page.evaluate("window.__cspViolations"))
            assert not (errors or external or violations), (width, errors, external, violations)
            context.close()
            print(f"PASS {width}px: themes, keyboard, touch geometry, CSP, original downloads, source token parity")
        context = browser.new_context(color_scheme="dark", forced_colors="active")
        page = context.new_page()
        page.goto(url)
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        assert page.locator(".chevron").first.evaluate("e=>getComputedStyle(e).opacity") == "1"
        context.close()
        browser.close()

def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(SITE)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        run(f"http://127.0.0.1:{server.server_port}/")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

if __name__ == "__main__":
    main()
