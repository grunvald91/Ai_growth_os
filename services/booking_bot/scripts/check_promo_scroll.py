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


async def check_two_editions(browser, origin, output):
    from urllib.parse import urlsplit, parse_qs
    public_origin = "http://promo.servgo.ru:" + str(urlsplit(origin).port) + "/"
    for name, width, height, reduced, js in (
        ("desktop", 1440, 900, "no-preference", True),
        ("mobile", 390, 844, "no-preference", True),
        ("small", 320, 720, "no-preference", True),
        ("reduced", 390, 844, "reduce", True),
        ("no-js", 390, 844, "no-preference", False),
    ):
        context = await browser.new_context(viewport={"width": width, "height": height},
            reduced_motion=reduced, java_script_enabled=js, is_mobile=width <= 900, has_touch=width <= 900)
        writes = []
        async def local_only(route):
            if route.request.method not in ("GET", "HEAD"):
                writes.append(route.request.method)
                await route.abort()
            elif route.request.url.startswith(public_origin):
                await route.continue_()
            else:
                await route.abort()
        await context.route("**/*", local_only)
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(public_origin + "?utm_source=fixture&exp=demo&secret=ignored", wait_until="load")
        switch = page.locator('[data-promo-version="presentation"]')
        assert await switch.is_visible(), name
        rect = await switch.bounding_box()
        assert rect and rect["height"] >= 44 and rect["x"] >= 0 and rect["x"] + rect["width"] <= width + 1, (name, rect)
        await page.screenshot(path=str(output / f"versions-{name}-details.png"))
        await switch.click()
        await page.wait_for_url("**/presentation?**")
        assert await page.locator("h1#headline").is_visible(), name
        assert "У роста" in await page.locator("h1").inner_text(), name
        assert parse_qs(urlsplit(page.url).query) == {"utm_source": ["fixture"], "exp": ["demo"]}, page.url
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), name
        await page.screenshot(path=str(output / f"versions-{name}-story.png"))
        if js and reduced == "no-preference":
            assert await page.evaluate("document.documentElement.dataset.chapter === 'top'"), name
            await page.locator(".chapter-next").focus()
            await page.keyboard.press("Enter")
            await page.wait_for_function("document.documentElement.dataset.playing === 'yes'")
            await page.wait_for_function("document.documentElement.dataset.chapter === 'friday' && !document.documentElement.dataset.playing", timeout=15000)
            assert await page.locator(".opening-poster img").get_attribute("src") == "/static/promo-story-v1/assets/beat-d-1.webp", name
            await page.screenshot(path=str(output / f"versions-{name}-story-friday.png"))
            await page.locator(".chapter-next").focus()
            await page.keyboard.press("Enter")
            await page.wait_for_function("document.documentElement.dataset.playing === 'yes'")
            await page.wait_for_function("document.documentElement.dataset.chapter === 'campaign' && !document.documentElement.dataset.playing", timeout=15000)
            await page.screenshot(path=str(output / f"versions-{name}-story-campaign.png"))
        else:
            assert not await page.evaluate("document.documentElement.classList.contains('chapter-mode')"), name
        back = page.locator('[data-promo-version="details"]')
        assert await back.is_visible(), name
        rect = await back.bounding_box()
        assert rect and rect["height"] >= 44 and rect["x"] >= 0 and rect["x"] + rect["width"] <= width + 1, (name, rect)
        await back.click()
        await page.wait_for_url(public_origin + "?**")
        assert await page.locator("[data-base-calc]").count() == 1, name
        assert parse_qs(urlsplit(page.url).query) == {"utm_source": ["fixture"], "exp": ["demo"]}, page.url
        await page.locator('[data-promo-version="presentation"]').click()
        await page.wait_for_url("**/presentation?**")
        await page.locator(".mast-end").click()
        await page.wait_for_url("**promo_connect=1#launch")
        if js:
            assert await page.locator("[data-connect-modal]").is_visible(), name
            await page.locator("[data-close-connect-form]").first.click()
        assert not writes, (name, writes)
        assert not errors, (name, errors)
        await context.close()


async def run():
    output = Path(os.environ.get("PROMO_SHOTS", "promo-shots"))
    output.mkdir(parents=True, exist_ok=True)
    async with TestClient(TestServer(create_webapp())) as client:
        origin = str(client.make_url("/"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=True, args=["--autoplay-policy=no-user-gesture-required", "--host-resolver-rules=MAP promo.servgo.ru 127.0.0.1", "--no-proxy-server"])
            for name, width, height, theme, reduced, js in (
                ("desktop", 1440, 900, "light", "no-preference", True),
                ("desktop-dark", 1440, 900, "dark", "no-preference", True),
                ("mobile", 390, 844, "light", "no-preference", True),
                ("mobile-dark", 390, 844, "dark", "no-preference", True),
                ("small", 320, 720, "dark", "no-preference", True),
                ("short", 390, 360, "light", "no-preference", True),
                ("mobile-reduced", 390, 844, "dark", "reduce", True),
                ("reduced", 1440, 900, "light", "reduce", True),
                ("no-js", 390, 844, "light", "no-preference", False),
            ):
                context = await browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=theme, reduced_motion=reduced,
                    java_script_enabled=js, is_mobile=width <= 900, has_touch=width <= 900,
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
                if name in ("mobile", "mobile-dark", "small"):
                    assert await page.evaluate("""() => {
                        const node = document.querySelector('.growth-orbit-center').getBoundingClientRect();
                        const dock = document.querySelector('.dock').getBoundingClientRect();
                        return node.top + 24 <= dock.top;
                    }"""), (name, "platform visual must begin above the fixed dock")
                assert await page.locator("#growth").count() == 1
                assert await page.locator("#studio").count() == 1
                assert await page.locator("#studio .section-head > p:not(.eyebrow)").count() == 1, name
                assert await page.locator(".growth-team-board").evaluate(
                    "el => !!(el.compareDocumentPosition(document.querySelector('.growth-team-channels')) & Node.DOCUMENT_POSITION_FOLLOWING)"
                ), name
                if width <= 900:
                    distance = await page.evaluate("""() => {
                        const title = document.querySelector('#story-studio-title').getBoundingClientRect();
                        const board = document.querySelector('.growth-team-board').getBoundingClientRect();
                        return board.top - title.bottom;
                    }""")
                    assert 0 <= distance <= 200, (name, "marketing demonstration starts too far below title", distance)
                team = page.locator("[data-growth-team-step]")
                assert await team.count() == 4, name
                assert await team.evaluate_all("els => els.map(el => el.dataset.growthTeamStep)") == ["research", "strategy", "content", "review"], name
                assert await team.evaluate_all("els => els.every(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.left >= -1 && r.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1; })"), (name, "growth team cards clipped")
                assert await page.locator("#growth").evaluate(
                    "el => !!(el.compareDocumentPosition(document.querySelector('#how')) & Node.DOCUMENT_POSITION_FOLLOWING)"
                ), name
                if js:
                    animated = reduced == "no-preference" and name != "short"
                    act = page.locator("[data-story-voice-act]")
                    if animated:
                        await page.wait_for_function(
                            "document.documentElement.classList.contains('sc-ready')"
                        )
                        assert await act.get_attribute("data-sc-act") == "pin", name
                        assert await act.get_attribute("data-story-mode") == (
                            "mobile-pin" if width <= 900 else "desktop-pin"
                        ), name
                        assert await page.locator("[data-story-stage]").evaluate(
                            "el => getComputedStyle(el).position === 'sticky'"
                        ), name
                        values = []
                        phases = []
                        stage_positions = []
                        token_positions = []
                        for n in (0, 0.25, 0.5, 0.75, 1):
                            await act.evaluate(
                                "(el,p) => window.scrollTo({top:el.getBoundingClientRect().top + scrollY + (el.offsetHeight-innerHeight)*p,behavior:'instant'})", n
                            )
                            await page.wait_for_function(
                                """p => Math.abs(Number(document.querySelector('[data-story-voice-act]').style.getPropertyValue('--sc-p')) - p) < .035""", arg=n
                            )
                            await page.wait_for_timeout(120)
                            values.append(float(await act.evaluate(
                                "el => el.style.getPropertyValue('--sc-p')"
                            )))
                            phases.append(await act.get_attribute("data-story-phase"))
                            stage_positions.append(await page.locator("[data-story-stage]").evaluate(
                                "el => el.getBoundingClientRect().top"
                            ))
                            token_positions.append(await page.locator(".story-token").evaluate(
                                "(el, mobile) => mobile ? el.getBoundingClientRect().top : el.getBoundingClientRect().left",
                                width <= 900,
                            ))
                            assert await page.evaluate("""() => {
                                const board = document.querySelector('.story-voice-board').getBoundingClientRect();
                                const dock = document.querySelector('.dock');
                                const bottom = getComputedStyle(dock).display === 'none'
                                    ? innerHeight : dock.getBoundingClientRect().top;
                                const title = document.querySelector('#story-voice-title').getBoundingClientRect();
                                return board.top >= -2 && board.bottom <= bottom + 2
                                    && title.top >= -2 && title.bottom <= bottom + 2;
                            }"""), (name, n, "scene clipped or covered by dock")
                            await page.screenshot(path=str(output / f"{name}-voice-{n}.png"))
                        assert values[-1] - values[0] > .8, (name, values)
                        assert max(abs(y) for y in stage_positions[1:4]) < 3, (name, stage_positions)
                        assert token_positions[-1] - token_positions[0] > 30, (name, token_positions)
                        assert phases[0] == "say" and phases[2] == "parse" and phases[-1] == "book", (name, phases)
                        if name == "mobile":
                            field = page.locator('input[name="clients"]')
                            await field.focus()
                            pinned_height = await act.evaluate("el => el.offsetHeight")
                            await page.set_viewport_size({"width": 390, "height": 360})
                            await page.wait_for_timeout(200)
                            assert await act.get_attribute("data-story-mode") == "mobile-pin"
                            assert await act.evaluate("el => el.offsetHeight") == pinned_height
                            await field.blur()
                            await page.wait_for_function("document.querySelector('[data-story-voice-act]').dataset.storyMode === 'flow'")
                            await page.set_viewport_size({"width": 390, "height": 844})
                            await page.wait_for_function("document.querySelector('[data-story-voice-act]').dataset.storyMode === 'mobile-pin'")
                            await page.set_viewport_size({"width": 390, "height": 360})
                            await page.wait_for_function("document.querySelector('[data-story-voice-act]').dataset.storyMode === 'flow'")
                            await page.set_viewport_size({"width": 390, "height": 844})
                            await page.wait_for_function("document.querySelector('[data-story-voice-act]').dataset.storyMode === 'mobile-pin'")
                        # Native video is not attached to the muted scrub engine.
                        assert await page.evaluate("ScrollCraft.instances[0].clips.length") == 0
                        await page.emulate_media(reduced_motion="reduce")
                        await page.wait_for_function(
                            "!document.documentElement.classList.contains('sc-ready')"
                        )
                        assert await act.get_attribute("data-sc-act") == "flow"
                    else:
                        assert await act.get_attribute("data-sc-act") == "flow", name
                        if name == "short":
                            await page.wait_for_function("document.querySelector('[data-story-voice-act]').dataset.storyMode === 'flow'")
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
                    if name in ("desktop", "mobile"):
                        await video.scroll_into_view_if_needed()
                        await video.evaluate("async v => { await v.play(); }")
                        await page.wait_for_function(
                            "document.querySelector('video').currentTime > 0.2"
                        )
                        assert await video.evaluate("v => !v.muted && v.volume > 0")
                        await video.evaluate("v => v.pause()")
                else:
                    assert await page.locator("[data-story-voice-act]").get_attribute("data-sc-act") == "flow"
                if name in ("desktop", "desktop-dark", "mobile", "mobile-dark", "small"):
                    for section in ("growth", "studio", "management", "calculator", "offer", "launch"):
                        await page.locator("#" + section).evaluate(
                            "el => el.scrollIntoView({block:'start',behavior:'instant'})"
                        )
                        await page.wait_for_timeout(160)
                        await page.screenshot(path=str(output / f"{name}-{section}.png"))
                await video.scroll_into_view_if_needed()
                await page.screenshot(path=str(output / f"{name}-video.png"))
                assert not errors, (name, errors)
                await context.close()
            await check_two_editions(browser, origin, output)
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run())
