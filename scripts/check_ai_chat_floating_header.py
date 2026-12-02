"""Regression: standalone AI Chat content scrolls behind floating controls.

Uses real HTML+CSS without provider requests, credentials, or data mutations.
CI: python scripts/check_ai_chat_floating_header.py
"""
from __future__ import annotations

from pathlib import Path
import re

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "app/api/ai_chat_assets/chat.html"
STYLES = ROOT / "app/api/ai_chat_assets/ai-chat.css"
TOKENS = ROOT / "app/api/assets/servgo-air-tokens.css"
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
        "<style>" + STYLES.read_text(encoding="utf-8") + "</style></head>"
    ), 1)


def main() -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 800})
        page.emulate_media(reduced_motion="reduce")
        html = _static_html()
        for width in (320, 360, 390, 768, 860, 861, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 800})
            for mode in ("light", "dark"):
                page.set_content(html, wait_until="domcontentloaded")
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
                    viewportHeight:innerHeight};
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
                # Exercise the actual catalog renderer with deterministic mixed access rows.
                js = (ROOT / "app/api/ai_chat_assets/ai-chat.js").read_text(encoding="utf-8")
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
        # Installed Android-like viewport, actual layout and real viewport
        # controller with a controlled occlusion fixture; no real OS keyboard.
        native = browser.new_context(viewport={"width":360,"height":780}, is_mobile=True, has_touch=True)
        native.add_init_script("""() => {
          const match=window.matchMedia.bind(window);
          window.matchMedia=q=>q==="(display-mode: standalone)"?{matches:true}:match(q);
          const vv=new EventTarget();
          Object.assign(vv,{height:780,offsetTop:0,scale:1});
          Object.defineProperty(window,"visualViewport",{value:vv});
          window.testViewport=vv;
        }""")
        phone=native.new_page()
        # Navigate so the init script runs, then serve the actual template.
        phone.route("https://servgo.test/studio/chat",lambda route:route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html))
        phone.goto("https://servgo.test/studio/chat")
        phone.evaluate("""() => {
          document.documentElement.dataset.pwaMode="installed";
          document.documentElement.dataset.sgKeyboard="open";
        }""")
        js=(ROOT / "app/api/ai_chat_assets/ai-chat.js").read_text(encoding="utf-8")
        viewport=js.split("  function setupNativeViewport() {",1)[1].split("  async function init()",1)[0]
        phone.evaluate("""body=>{ const el={app:document.getElementById("app")}; eval("function setupNativeViewport(){"+body+"; setupNativeViewport();"); }""",viewport)
        nav=phone.locator(".ai-mobile-nav")
        assert nav.is_visible()
        assert nav.bounding_box()["y"]+nav.bounding_box()["height"]<=781
        assert phone.locator(".ai-composer-shell").bounding_box()["y"]+phone.locator(".ai-composer-shell").bounding_box()["height"]<=nav.bounding_box()["y"]+1
        phone.locator("#ai-nav-more summary").click()
        assert phone.get_by_role("link",name="Установка и обновления").last.is_visible()
        phone.locator("#ai-nav-more summary").click()
        phone.locator("#composer-input").focus()
        phone.evaluate("testViewport.height=460;testViewport.dispatchEvent(new Event('resize'))")
        phone.wait_for_function("document.getElementById('app').classList.contains('is-keyboard-open')")
        assert not nav.is_visible()
        assert phone.locator(".ai-main").bounding_box()["height"]<=461
        phone.evaluate("testViewport.height=780;testViewport.dispatchEvent(new Event('resize'))")
        phone.wait_for_function("!document.getElementById('app').classList.contains('is-keyboard-open')")
        assert nav.is_visible()
        phone.locator("#composer-input").blur()
        phone.screenshot(path=str(CAPTURES/"ai-chat-installed-360.png"),animations="disabled")
        native.close()
        browser.close()
    print("PASS standalone AI Chat: floating translucent controls and scroll-under on "
          "8 phone/tablet/desktop widths, both themes; no horizontal overflow")


if __name__=="__main__":
    main()
