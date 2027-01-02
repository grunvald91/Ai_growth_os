"""Regression: standalone AI Chat content scrolls behind floating controls.

Uses real HTML+CSS without provider requests, credentials, or data mutations.
CI: python scripts/check_ai_chat_floating_header.py
"""
from __future__ import annotations

from pathlib import Path
import os
import re

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "app/api/ai_chat_assets/chat.html"
STYLES = ROOT / "app/api/ai_chat_assets/ai-chat.css"
SCRIPT = ROOT / "app/api/ai_chat_assets/ai-chat.js"
VOICE_SDK = ROOT / "app/api/assets/tinyasr-client.js"
TOKENS = ROOT / "app/api/assets/servgo-air-tokens.css"
SOFT = ROOT / "app/api/assets/servgo-soft-tokens.css"
CAPTURES = Path("/tmp/servgo-growth-voice-ui")


def _static_html() -> str:
    html = TEMPLATE.read_text(encoding="utf-8")
    html = re.sub(r'<link\s+rel="stylesheet"[^>]*>', "", html)
    html = re.sub(r'<script\b[^>]*\bsrc="[^"]+"[^>]*></script>', "", html)
    from app.api.ai_chat import _chat_mobile_nav
    from uuid import UUID
    html = html.replace("__BOOT_CONFIG__", "{}").replace("__MOBILE_NAV__", _chat_mobile_nav(UUID(int=1)))
    return html.replace("</head>", (
        "<style>" + TOKENS.read_text(encoding="utf-8") + "</style>"
        "<style>" + SOFT.read_text(encoding="utf-8") + "</style>"
        "<style>" + STYLES.read_text(encoding="utf-8") + "</style></head>"
    ), 1)



def _check_mobile_keyboard(browser, html: str) -> None:
    def boot(page) -> None:
        def serve(route) -> None:
            if route.request.url == "https://studio.test/":
                route.fulfill(content_type="text/html; charset=utf-8", body=html)
            else:
                route.fulfill(json={"specialists": [], "models": [], "conversations": []})

        page.route("https://studio.test/**", serve)
        page.goto("https://studio.test/")
        page.add_script_tag(content=VOICE_SDK.read_text(encoding="utf-8"))
        page.add_script_tag(content=SCRIPT.read_text(encoding="utf-8"))
        language = page.locator('.sg-voice-language')
        language.wait_for(state='visible')
        language.click()
        assert language.inner_text() == 'EN'
        language.click()
        assert language.inner_text() == 'RU'

    def viewport(page, height, offset=0, scale=1, signal="resize"):
        page.evaluate("""async ({height, offset, scale, signal}) => {
          Object.defineProperties(window.visualViewport, {
            height: {value: height, configurable: true},
            offsetTop: {value: offset, configurable: true},
            scale: {value: scale, configurable: true},
          });
          window.visualViewport.dispatchEvent(new Event(signal));
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }""", dict(height=height, offset=offset, scale=scale, signal=signal))

    page = browser.new_page(viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    boot(page)
    nav = page.locator(".ai-mobile-nav")
    field = page.locator("#composer-input")
    root = page.locator("html")
    shell = page.locator(".ai-app")
    composer = page.locator("#composer-dropzone")
    page.evaluate("""() => {
      const root=document.documentElement;
      root.dataset.pwaMode="installed";
      // Emulate the global runtime callback before the chat initializes or
      // after a resume. A stale shared flag cannot hide the chat footer.
      root.dataset.sgKeyboard="open";
      root.style.setProperty("--sg-keyboard-height","400px");
      window.dispatchEvent(new Event("pageshow"));
    }""")
    assert nav.is_visible()
    assert nav.bounding_box()["y"] + nav.bounding_box()["height"] <= 801
    viewport(page, 480)
    assert nav.is_visible(), "No keyboard without composer focus."
    assert nav.bounding_box()["y"] + nav.bounding_box()["height"] <= 481
    viewport(page, 800)
    box = field.bounding_box()
    assert box
    page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert field.evaluate("e => e === document.activeElement")
    viewport(page, 730)
    assert nav.is_visible(), "Small browser chrome changes are not a keyboard."
    viewport(page, 480, 20, 1.4)
    assert nav.is_visible(), "Pinch zoom is not a keyboard."
    viewport(page, 480, 20)
    assert shell.get_attribute("data-ai-keyboard") == "open"
    assert root.get_attribute("data-sg-keyboard") == "open"
    assert not nav.is_visible()
    assert abs(page.locator(".ai-app").evaluate("e => e.getBoundingClientRect().top") - 20) <= 1
    assert abs(composer.evaluate("e => e.getBoundingClientRect().bottom") - 500) <= 1
    viewport(page, 480, 45, signal="scroll")
    assert abs(composer.evaluate("e => e.getBoundingClientRect().bottom") - 525) <= 1
    viewport(page, 800)
    assert field.evaluate("e => e === document.activeElement")
    assert nav.is_visible(), "Android Back may dismiss the keyboard without blurring the textarea."
    viewport(page, 480)
    assert not nav.is_visible()
    field.blur()
    page.wait_for_function('!document.querySelector(".ai-app").hasAttribute("data-ai-keyboard")')
    assert nav.is_visible()
    assert shell.evaluate('e => e.style.getPropertyValue("--ai-keyboard-height")') == ""
    assert root.evaluate('e => e.style.getPropertyValue("--sg-keyboard-height")') == "400px"
    assert not errors, errors
    page.close()

    desktop = browser.new_page(viewport={"width": 800, "height": 800})
    boot(desktop)
    desktop.locator("#composer-input").focus()
    viewport(desktop, 480)
    assert desktop.locator(".ai-app").get_attribute("data-ai-keyboard") is None
    assert desktop.locator(".ai-mobile-nav").is_visible()
    desktop.close()


def main() -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 390, "height": 800})
        page.emulate_media(reduced_motion="reduce")
        html = _static_html()
        for width in (320, 360, 390, 430, 768, 860, 861, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 800})
            for mode in ("light", "dark"):
                page.set_content(html, wait_until="domcontentloaded")
                page.add_script_tag(content=VOICE_SDK.read_text(encoding="utf-8"))
                page.evaluate("() => { ServGoTinyASR.languageButton(document.querySelector('#send-btn')); }")
                assert page.locator('.ai-composer-controls').evaluate("""row => {
                    const button = row.querySelector('.sg-voice-language').getBoundingClientRect();
                    return row.scrollWidth <= row.clientWidth + 1 && button.width >= 44 && button.height >= 44;
                }"""), (width, mode)
                page.evaluate("""(theme) => {
                  document.documentElement.dataset.theme = theme;
                  document.getElementById('empty-state').hidden = true;
                  const list=document.getElementById('message-list');
                  for(let i=0;i<38;i++) {
                    const item=document.createElement('div');
                    item.className='ai-msg ai-msg-assistant';
                    const card=document.createElement('div');
                    card.className='ai-msg-card';
                    card.textContent='Тест прокрутки: сообщение '+i;
                    item.appendChild(card);
                    list.appendChild(item);
                  }
                }""", mode)
                result=page.evaluate("""() => {
                  const rect=(selector)=>document.querySelector(selector).getBoundingClientRect();
                  const header=document.querySelector('.ai-topbar');
                  const feed=document.querySelector('.ai-chat-scroll');
                  const first=document.querySelector('#message-list .ai-msg');
                  const control=document.querySelector('.ai-model-trigger');
                  const left=rect('.ai-topbar-left'),right=rect('.ai-topbar-right');
                  const controlRect=control.getBoundingClientRect();
                  const feedRect=feed.getBoundingClientRect();
                  feed.scrollTop=0;
                  const initial=first.getBoundingClientRect().top;
                  feed.scrollTop=90;
                  const moved=first.getBoundingClientRect().top;
                  const computed=getComputedStyle(header);
                  const fill=getComputedStyle(control).backgroundColor;
                  const underlay=feedRect.top<=3 && feedRect.top<controlRect.bottom &&
                    initial>=controlRect.bottom &&
                    moved<controlRect.bottom-16 &&
                    moved>=feedRect.top-20 &&
                    feed.scrollTop>=85;
                  const hit=document.elementFromPoint(controlRect.left+controlRect.width/2,
                    controlRect.top+controlRect.height/2);
                  return {width:innerWidth,headerHeight:header.getBoundingClientRect().height,
                    headerBackground:computed.backgroundColor,headerPointer:computed.pointerEvents,
                    controlFill:fill,controlOpacity:getComputedStyle(control).opacity,
                    leftRight:left.right,rightLeft:right.left,
                    feedTop:feedRect.top,controlsBottom:controlRect.bottom,
                    initial,moved,scrollTop:feed.scrollTop,underlay,
                    controlHit:control.contains(hit),contentWidth:document.documentElement.scrollWidth,
                    composeBottom:rect('.ai-composer-shell').bottom,
                    viewportHeight:innerHeight,
                    palette:getComputedStyle(document.body).backgroundColor,
                    text:getComputedStyle(document.body).color,
                    modelHeight:controlRect.height,
                    disclosureWidth:getComputedStyle(control.querySelector('svg')).width,
                    disclosureStroke:getComputedStyle(control.querySelector('svg')).strokeWidth,
                    disclosureOpacity:getComputedStyle(control.querySelector('svg')).opacity,
                    sidebarHeight:rect('#sidebar-open-btn').height,
                    cardRadius:getComputedStyle(document.documentElement).getPropertyValue('--r-xl').trim()};
                }""")
                assert result["headerHeight"]<=2,result
                assert result["headerBackground"]=="rgba(0, 0, 0, 0)",result
                assert result["headerPointer"]=="none",result
                assert result["controlOpacity"]=="1",result
                assert result["controlFill"]!="rgba(0, 0, 0, 0)",result
                assert result["underlay"],result
                assert result["contentWidth"]<=width,result
                assert result["controlHit"],result
                assert result["composeBottom"]<=801,result
                assert result["palette"]==("rgb(242, 242, 247)" if mode=="light" else "rgb(16, 22, 32)"),result
                assert result["text"]==("rgb(25, 27, 34)" if mode=="light" else "rgb(247, 247, 250)"),result
                assert result["cardRadius"]=="18px" and result["modelHeight"]>=43.5,result
                assert result["disclosureWidth"]=="14px" and result["disclosureStroke"]=="1.5px" and result["disclosureOpacity"]=="0.65",result
                if width<=860:
                    assert result["sidebarHeight"]>=43.5,result
                page.locator('#model-picker-btn').evaluate("e=>e.setAttribute('aria-expanded','true')")
                assert page.locator('#model-picker-btn svg').evaluate("e=>getComputedStyle(e).transform")=="matrix(-1, 0, 0, -1, 0, 0)"
                page.locator('#model-picker-btn').evaluate("e=>e.setAttribute('aria-expanded','false')")
                # The Soft file is explicit opt-in, not a mutation of Air pages.
                page.evaluate("document.documentElement.removeAttribute('data-servgo-soft')")
                assert page.locator('body').evaluate("e=>getComputedStyle(e).backgroundColor")==("rgb(255, 255, 255)" if mode=="light" else "rgb(17, 26, 41)")
                page.evaluate("document.documentElement.setAttribute('data-servgo-soft','')")
                # Exercise the actual catalog renderer with deterministic mixed access rows.
                js = SCRIPT.read_text(encoding="utf-8")
                renderer = js.split("  function renderCatalog() {", 1)[1].split("  function updateSelectedModelDisplay()", 1)[0]
                picker = page.evaluate("""(body) => {
                  const el = {catalogWarning:document.getElementById("catalog-warning"),modelTabs:document.getElementById("model-tabs"),modelList:document.getElementById("model-list")};
                  const models=[{id:"blocked",name:"Very long model ".repeat(8),provider:"Very long provider ".repeat(8),available:true,access_enabled:false,supports_text:true},{id:"active",name:"Working model",provider:"Provider",available:true,access_enabled:true,supports_text:true},{id:"offline",name:"Offline",provider:"Provider",available:false,access_enabled:true,supports_text:true}];
                  const state={catalog:{models,split_categories:true},modelTab:"text",selectedModelId:"active"};
                  const updateSelectedModelDisplay=()=>{},validateComposerCapabilities=()=>{};
                  eval("function renderCatalog() {"+body+"; renderCatalog();");
                  const pop=document.getElementById("model-popover");pop.hidden=false;
                  const r=pop.getBoundingClientRect(),nav=document.querySelector(".ai-mobile-nav"),nr=nav.getBoundingClientRect(),composer=document.querySelector(".ai-composer-shell").getBoundingClientRect();
                  const buttons=[...el.modelList.querySelectorAll("button")];
                  return {left:r.left,right:r.right,bottom:r.bottom,first:buttons[0].disabled,remaining:buttons.slice(1).every(b=>b.disabled),scroll:el.modelList.scrollWidth,client:el.modelList.clientWidth,navVisible:getComputedStyle(nav).display!=="none",navTop:nr.top,navBottom:nr.bottom,composerBottom:composer.bottom};
                }""", renderer)
                assert not picker["first"] and picker["remaining"],picker
                assert picker["left"]>=0 and picker["right"]<=width+1 and picker["bottom"]<=801,picker
                assert picker["scroll"]<=picker["client"]+1,picker
                assert picker["navVisible"] == (width<=860),picker
                if width<=860:
                    assert picker["composerBottom"]<=picker["navTop"]+1 and picker["navBottom"]<=801,picker
                page.locator("#model-popover").evaluate("(e)=>e.hidden=true")
                notices = page.evaluate("""() => {
                  const warning=document.getElementById('composer-warning');
                  const voice=document.getElementById('dp-voice-note');
                  const hidden=getComputedStyle(warning).display;
                  warning.hidden=false;
                  warning.textContent='Длинное предупреждение '+ 'тест'.repeat(120);
                  voice.hidden=false;
                  voice.classList.add('bad');
                  voice.textContent='Ошибка голосового ввода';
                  const read=e=>{const s=getComputedStyle(e);return {
                    radius:s.borderTopLeftRadius,weight:s.fontWeight,
                    accent:s.borderInlineStartColor,color:s.color,
                    background:s.backgroundColor,width:e.clientWidth,scroll:e.scrollWidth};};
                  const data={hidden,warning:read(warning),voice:read(voice),
                    pageWidth:document.documentElement.scrollWidth};
                  warning.hidden=true;voice.hidden=true;
                  return data;
                }""")
                assert notices["hidden"]=="none",notices
                for key in ("warning","voice"):
                    assert notices[key]["radius"]=="10px",notices
                    assert notices[key]["weight"]=="400",notices
                    assert notices[key]["scroll"]<=notices[key]["width"]+1,notices
                assert notices["warning"]["accent"]!=notices["voice"]["accent"],notices
                assert notices["pageWidth"]<=width,notices
                if width>=861:
                    assert result["leftRight"]<=result["rightLeft"]+2,result
                if width in (320,390,861,1440):
                    page.screenshot(path=str(CAPTURES/f"ai-chat-header-{width}-{mode}.png"),
                                    animations="disabled")
        _check_mobile_keyboard(browser, html)
        browser.close()
    print("PASS standalone AI Chat: floating translucent controls and scroll-under on "
          "9 phone/tablet/desktop widths, both themes; Soft palette and disclosure controls; no horizontal overflow; keyboard viewport and dismissal")


if __name__=="__main__":
    main()
