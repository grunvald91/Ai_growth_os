"""Offline browser smoke for the ServGo brandbook. No API, credentials or paid work."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
import json

SITE = Path(__file__).resolve().parents[1] / "docs" / "brand-site" / "index.html"

def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (320, 360, 390, 768, 1440):
            context = browser.new_context(viewport={"width": width, "height": 900}, accept_downloads=True, color_scheme="light")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(SITE.as_uri())
            expect(page.locator("h1")).to_contain_text("Меньше шума.")
            for theme in ("light", "dark"):
                if theme == "dark":
                    page.locator("#theme").click()
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, theme)
                assert page.locator(".hex").first.inner_text() == ("#F2F2F7" if theme == "light" else "#101620")
            page.locator('[data-duration="60"]').click()
            expect(page.locator('[data-duration="60"]')).to_have_attribute("aria-pressed", "true")
            page.locator("summary").first.click()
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
                    tokens = json.loads(path.read_text(encoding="utf-8"))
                    assert tokens["soft"]["light"]["--s-accent"] == "#1764d5"
                    assert tokens["soft"]["dark"]["--sg-soft-primary"] == "#448bf5"
                if filename.endswith(".svg"):
                    assert path.read_text(encoding="utf-8").startswith("<svg")
            assert not errors, (width, errors)
            context.close()
            print(f"PASS {width}px: both themes, controls, checklist, five downloads")
        browser.close()

if __name__ == "__main__":
    main()
