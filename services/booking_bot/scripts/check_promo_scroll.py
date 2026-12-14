"""Browser acceptance for the real server-rendered ServGo promo landing.

No lead is submitted. The database is isolated and external requests are blocked.
"""
import asyncio
import os
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "123:test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from aiohttp.test_utils import TestClient, TestServer
from playwright.async_api import async_playwright
from webapp.server import create_webapp


async def run():
    output = Path(os.environ.get("PROMO_SHOTS", "promo-shots"))
    output.mkdir(parents=True, exist_ok=True)
    async with TestClient(TestServer(create_webapp())) as client:
        origin = str(client.make_url("/"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
            for name, width, height, theme, reduced, js in (
                ("desktop", 1440, 900, "light", "no-preference", True),
                ("desktop-dark", 1440, 900, "dark", "no-preference", True),
                ("mobile", 390, 844, "light", "no-preference", True),
                ("small", 320, 720, "dark", "no-preference", True),
                ("reduced", 1440, 900, "light", "reduce", True),
                ("no-js", 1440, 900, "light", "no-preference", False),
            ):
                context = await browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=theme, reduced_motion=reduced,
                    java_script_enabled=js,
                )

                async def local_only(route):
                    if route.request.url.startswith(origin):
                        await route.continue_()
                    else:
                        await route.abort()

                await context.route("**/*", local_only)
                page = await context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(origin, wait_until="load")
                assert await page.locator("h1").is_visible(), name
                assert await page.locator("video").count() == 1, name
                video = page.locator("video")
                assert await video.get_attribute("controls") is not None, name
                assert await video.get_attribute("muted") is None, name
                assert await video.get_attribute("autoplay") is None, name
                assert await video.get_attribute("preload") == "none", name
                assert await page.locator(".story-voice-board").is_visible(), name
                await page.screenshot(path=str(output / f"{name}-hero.png"))
                if js:
                    animated = width >= 1000 and height >= 780 and reduced == "no-preference"
                    act = page.locator("[data-story-voice-act]")
                    if animated:
                        await page.wait_for_function(
                            "document.documentElement.classList.contains('sc-ready')"
                        )
                        assert await act.get_attribute("data-sc-act") == "pin", name
                        values = []
                        for n in (0, 0.25, 0.5, 0.75, 1):
                            await act.evaluate(
                                "(el,p) => window.scrollTo({top:el.getBoundingClientRect().top + scrollY + (el.offsetHeight-innerHeight)*p,behavior:'instant'})", n
                            )
                            await page.wait_for_timeout(150)
                            values.append(float(await act.evaluate(
                                "el => el.style.getPropertyValue('--sc-p')"
                            )))
                            await page.screenshot(path=str(output / f"{name}-voice-{n}.png"))
                        assert values[-1] - values[0] > .8, (name, values)
                        # Native video is not attached to the muted scrub engine.
                        assert await page.evaluate("ScrollCraft.instances[0].clips.length") == 0
                        await page.emulate_media(reduced_motion="reduce")
                        await page.wait_for_function(
                            "!document.documentElement.classList.contains('sc-ready')"
                        )
                        assert await act.get_attribute("data-sc-act") == "flow"
                    else:
                        assert await act.get_attribute("data-sc-act") == "flow", name
                    assert await page.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth + 1"
                    ), name
                    await page.locator('input[name="clients"]').fill("100")
                    await page.locator('input[name="check"]').fill("2000")
                    await page.locator('input[name="share"]').fill("25")
                    assert await page.locator("[data-base-calc-total]").inner_text() == "50 000 ₽", name
                    await page.locator(".hero-actions [data-open-connect-form]").click()
                    assert await page.locator("[data-connect-modal]").is_visible(), name
                    await page.locator("[data-close-connect-form]").first.click()
                    assert not await page.locator("[data-connect-modal]").is_visible(), name
                    if name == "desktop":
                        await video.scroll_into_view_if_needed()
                        await video.evaluate("async v => { await v.play(); }")
                        await page.wait_for_function(
                            "document.querySelector('video').currentTime > 0.2"
                        )
                        assert await video.evaluate("v => !v.muted && v.volume > 0")
                        await video.evaluate("v => v.pause()")
                else:
                    assert await page.locator("[data-story-voice-act]").get_attribute("data-sc-act") == "flow"
                await video.scroll_into_view_if_needed()
                await page.screenshot(path=str(output / f"{name}-video.png"))
                assert not errors, (name, errors)
                await context.close()
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run())
