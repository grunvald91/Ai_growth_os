"""Exercise the owner reference UI and touch drawer against isolated local data.

Run with Playwright installed: python scripts/check_studio_reference_ui.py --browser PATH
No model calls, publications or production data are used.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
import socket
import sys
import threading
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uvicorn
from playwright.sync_api import sync_playwright, expect
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.main import app
from app.core.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.dispatcher.models import DispatcherConversation, DispatcherMessage
from app.models.domain import Product, Artifact, ArtifactStatus


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser')
    parser.add_argument('--screenshots', default='/tmp/studio-reference-ui')
    args = parser.parse_args()
    captures = Path(args.screenshots)
    captures.mkdir(parents=True, exist_ok=True)
    database_dir = tempfile.TemporaryDirectory(prefix='servgo-studio-smoke-')
    database_path = Path(database_dir.name) / 'studio.sqlite3'
    engine = create_engine('sqlite+pysqlite:///' + str(database_path), connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = f'http://127.0.0.1:{sock.getsockname()[1]}'
    overrides = dict(app.dependency_overrides)
    with Session(engine, expire_on_commit=False) as db:
        product = Product(name='Авто точка', slug='servgo')
        db.add(product)
        db.flush()
        conversation = DispatcherConversation(product_id=product.id, account='local-owner')
        db.add(conversation)
        db.flush()
        base = f'/studio/products/{product.id}'
        task_id = str(uuid4())
        edited_id = str(uuid4())
        for seq in range(1, 9):
            text = f'Сообщение {seq}. Команда готовит материалы для бизнеса.'
            blocks = [{'type':'text','text':text}]
            if seq == 7:
                blocks.append({'type':'resource_list','items':[
                    {'kind':'task','title':'Проверка ссылки на задание','href':base+'/work',
                     'status':'Готово'}]})
                blocks.extend([
                    {'type':'task','task_id':task_id,'title':'Подготовить публикацию',
                     'status':'running','href':base+'/tasks/'+task_id},
                    {'type':'material','artifact_id':edited_id,'kind':'Пост','version':2,
                     'title':'Отредактированный пост','status':'Ждёт вашего решения',
                     'body':'Начало полной версии публикации.','truncated':True,
                     'href':base+'/materials/'+edited_id},
                ])
            if seq == 8:
                text = 'Запустил простое видео. Оно появится в ленте, когда будет готово.'
                blocks = [{'type':'text','text':text}, {'type':'links','items':[
                    {'label':'Ход создания','href':base+'/work'}]}]
            db.add(DispatcherMessage(conversation_id=conversation.id, product_id=product.id,
                seq=seq, role='assistant', text=text, blocks=blocks))
        subject = 'Что быстрее упадёт — тяжёлый молоток или лёгкое перо'
        video = base + '/whiteboard/' + str(uuid4())
        material = {'type':'material','artifact_id':str(uuid4()),'kind':'Рисованное видео',
            'title':'Рисованное видео: '+subject,'status':'Ждёт вашего решения',
            'excerpt':'','href':video}
        db.add(DispatcherMessage(conversation_id=conversation.id, product_id=product.id,
            seq=9, role='assistant', text='Готово: Видео: '+subject+'.', blocks=[
                {'type':'text','text':'Готово: Видео: '+subject+'.'}, material,
                {'type':'links','items':[{'label':'Открыть полностью','href':video}]}]))
        motion_subject = 'Как движется планета вокруг Солнца'
        motion_video = base + '/whiteboard/' + str(uuid4())
        # Older completion cards could store the simple kind even for motion videos.
        motion_material = {'type':'material','artifact_id':str(uuid4()),'kind':'Простое видео',
            'title':'Анимационное видео: Анимационное видео: '+motion_subject,
            'status':'Ждёт вашего решения','excerpt':'','href':motion_video}
        db.add(DispatcherMessage(conversation_id=conversation.id, product_id=product.id,
            seq=10, role='assistant', text='Готово: 0123456789abcdef01234567.', blocks=[
                {'type':'text','text':'Готово: 0123456789abcdef01234567.'}, motion_material,
                {'type':'resource_list','items':[{'kind':'video','video_format':'motion_lite',
                    'title':motion_subject,'status':'Готово · проверить','href':motion_video}]}]))
        title = 'ИИ для продвижения бизнеса: задачи, ограничения и критерии выбора'
        for kind, channel in [('article','own_site'), ('channel_text','telegram')]:
            db.add(Artifact(product_id=product.id, kind=kind, title=title,
                status=ArtifactStatus.AWAITING_APPROVAL,
                content=json.dumps({'platform':channel,'body':'# '+title+'\n\n'+
                    'Владелец небольшого сервисного бизнеса тратит часы на переписку и планирование записей. '*8})))
        db.commit()
        def request_session():
            # Separate sessions/connections for concurrent HTTP requests and pollers.
            # Sharing the fixture Session across AnyIO threads corrupts SQLite usage.
            with Session(engine) as request_db:
                yield request_db
        app.dependency_overrides[get_db] = request_session
        app.dependency_overrides[get_settings] = lambda: Settings(app_env='development', _env_file=None)
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if time.monotonic() > deadline:
                    raise RuntimeError('Fixture server failed to start')
                time.sleep(.05)
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=args.browser)
                context = browser.new_context(viewport={'width':390,'height':844}, has_touch=True)
                page = context.new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                # A genuine PNG response tests the preview presentation, without a render job.
                from PIL import Image
                import io
                cover = io.BytesIO()
                Image.new('RGB', (180, 320), '#273a53').save(cover, format='PNG')
                page.route('**/files/video.png', lambda route: route.fulfill(
                    status=200, content_type='image/png', body=cover.getvalue()))
                page.goto(origin + base + '?design=v4')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','false')
                page.locator('#sgDailyClose').click()
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('inert','')
                page.goto(origin + '/studio')
                assert page.url == origin + base
                assert page.get_by_text('Ваши компании',exact=True).count() == 0
                page.goto(origin + '/studio?choose=1')
                expect(page.locator('#sgOrgMenu')).to_be_visible()
                expect(page.locator('#sgOrgMenu .sg-org-option')).to_have_count(1)
                page.locator('#bizBtn').click()
                assert page.locator('#openSearch,#themeTop').count() == 0
                assert page.get_by_text('Старый дизайн',exact=True).count() == 0
                assert page.locator('#dp-mic').count() == 0
                assert page.locator('#vgKnob').count() == 1
                dispatcher_src = page.locator('script[src*="/studio/assets/dispatcher.js?v="]').get_attribute('src')
                from app.api.growth_v4 import DISPATCHER_ASSET_URL
                assert dispatcher_src == DISPATCHER_ASSET_URL, dispatcher_src
                assert page.locator('.dp-material--video').count() == 2
                simple_card = page.locator('.dp-material--video').filter(has_text=subject)
                motion_card = page.locator('.dp-material--video').filter(has_text=motion_subject)
                for card, label, title_text in ((simple_card,'Простое видео',subject),
                                                (motion_card,'Анимационное видео',motion_subject)):
                    expect(card.locator('.dp-material-kind')).to_have_text(label)
                    expect(card.locator('.dp-material-status')).to_have_text('На проверке')
                    expect(card.locator('.dp-material-title')).to_have_text(title_text)
                    expect(card.locator('.dp-material-status')).to_have_attribute('data-state','review')
                    expect(card.locator('..').locator('.sg-resource-details,.sg-resource-sdk')).to_have_count(0)
                task = page.locator(f'[data-task-id="{task_id}"]')
                expect(task.locator('.dp-task-status')).to_have_text('При создании: Готовится')
                expect(task.locator('.dp-task')).to_have_attribute('href',base+'/tasks/'+task_id)
                expect(task.locator('.sg-resource-details,.sg-resource-sdk')).to_have_count(0)
                edited = page.locator(f'.dp-material[data-artifact-id="{edited_id}"]')
                expect(edited.locator('.dp-material-kind')).to_have_text('Пост · версия 2')
                expect(edited.locator('.dp-post-preview-hint')).to_contain_text('Перед утверждением')
                expect(edited.locator('.dp-link')).to_have_attribute('href',base+'/materials/'+edited_id)
                expect(edited.locator('..').locator('.sg-resource-details,.sg-resource-sdk')).to_have_count(0)
                assert page.get_by_text('Готово: 0123456789abcdef01234567.',exact=True).count() == 0
                motion_resource = page.locator('.dp-resource--video').filter(has_text=motion_subject)
                expect(motion_resource.locator('.dp-resource-kind')).to_have_text('Анимационное видео')
                expect(motion_resource.locator('.dp-resource-status')).to_have_text('На проверке')
                assert page.get_by_text('Готово: Видео: '+subject+'.',exact=True).count() == 0
                assert page.get_by_text('Открыть полностью',exact=True).count() == 0
                expect(page.locator('.dp-msg--progress .dp-text')).to_have_text('Простое видео создаётся')
                assert page.get_by_role('link',name='Ход создания',exact=True).get_attribute('href') == base+'/work'
                expect(simple_card.locator('.dp-video-preview img')).to_be_visible()
                expect(motion_card.locator('.dp-video-preview img')).to_be_visible()
                expect(simple_card.locator('.dp-link')).to_have_text('Посмотреть видео')
                expect(motion_card.locator('.dp-link')).to_have_text('Посмотреть видео')
                resource = page.locator('.dp-resource').filter(has_text='Проверка ссылки на задание')
                expect(resource).to_have_count(1)
                expect(resource).to_have_attribute('href', base+'/work')
                expect(resource.locator('.dp-resource-arrow')).to_have_count(0)
                for control in (simple_card.locator('.dp-link'), motion_card.locator('.dp-link'),
                                page.get_by_role('link', name='Ход создания', exact=True)):
                    assert control.evaluate("e=>['none','normal','\"\"'].includes(getComputedStyle(e,'::after').content)")
                    assert control.evaluate("e=>getComputedStyle(e).textDecorationLine") == 'none'
                for mode in ('dark','light'):
                    page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)', mode)
                    for width in (320,360,390,412,430,1440):
                        page.set_viewport_size({'width':width,'height':844})
                        page.locator('#dp-feed').evaluate('(el)=>el.scrollTop=el.scrollHeight')
                        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), (mode,width,'overflow')
                        bar = page.locator('#dp-form')
                        assert bar.evaluate('(el)=>getComputedStyle(el).borderTopWidth') == '1px'
                        assert bar.evaluate('(el)=>getComputedStyle(el).boxShadow') != 'none'
                        assert bar.evaluate('(el)=>getComputedStyle(el).backgroundColor') == page.locator('body').evaluate('(el)=>getComputedStyle(el).backgroundColor')
                        expect(page.locator('body')).to_have_css('background-color', 'rgb(16, 22, 32)' if mode == 'dark' else 'rgb(242, 242, 247)')
                        if width <= 780:
                            expect(page.locator('#mobileNav')).to_have_css('background-color', 'rgb(16, 22, 32)' if mode == 'dark' else 'rgb(242, 242, 247)')
                        assert bar.evaluate('(el)=>getComputedStyle(el).backgroundColor') != 'rgba(0, 0, 0, 0)'
                        if width <= 780:
                            expect(page.locator('.topbar .mobile-brand')).to_be_visible()
                            expect(page.locator('#crumbTitle')).to_be_hidden()
                        bounds = page.evaluate("""() => ({
                          feed:document.querySelector('#dp-feed').getBoundingClientRect().bottom,
                          feedTop:document.querySelector('#dp-feed').getBoundingClientRect().top,
                          headerBottom:Math.max(...Array.from(document.querySelectorAll('.topbar .crumbs,.topbar .top-actions'),e=>e.getBoundingClientRect().bottom)),
                          navTop:document.querySelector('#mobileNav').getBoundingClientRect().top,
                          last:document.querySelector('#dp-feed').lastElementChild.getBoundingClientRect().bottom,
                          dock:document.querySelector('.command-dock').getBoundingClientRect().top,
                          dockBottom:document.querySelector('.command-dock').getBoundingClientRect().bottom,
                          tab:document.querySelector('.sg-daily-tab').getBoundingClientRect().right,
                          card:document.querySelector('.dp-material').getBoundingClientRect().left
                        })""")
                        if width <= 780:
                            assert bounds['feedTop'] >= bounds['headerBottom']-1, (mode,width,bounds)
                            assert bounds['feed'] <= bounds['dock']+1, (mode,width,bounds)
                            assert bounds['last'] <= bounds['feed']+1, (mode,width,bounds)
                            assert bounds['dockBottom'] <= bounds['navTop']+1, (mode,width,bounds)
                            page.locator('#dp-feed').evaluate('(el)=>el.scrollTop=0')
                            assert page.locator('#dp-feed').evaluate('e=>e.firstElementChild.getBoundingClientRect().top>=e.getBoundingClientRect().top-1')
                            page.locator('#dp-feed').evaluate('(el)=>el.scrollTop=el.scrollHeight')
                        else:
                            assert bounds['feed'] >= bounds['dockBottom']-1, (mode,width,bounds)
                        assert bounds['tab'] < bounds['card'], (mode,width,bounds)
                        for card, target in ((simple_card,video),(motion_card,motion_video)):
                            assert card.get_attribute('href') == target
                            assert card.locator('a').count() == 0
                            expect(card.locator('.dp-link')).to_have_text('Посмотреть видео')
                            assert card.locator('.dp-link').evaluate(
                                "e=>getComputedStyle(e).textDecorationLine") == 'none'
                            thumb=card.locator('.dp-video-preview').bounding_box()
                            assert abs(thumb['width']/thumb['height']-9/16)<.01, thumb
                            assert card.evaluate("""e => {
                              const b=e.getBoundingClientRect();
                              return ['.dp-material-kind','.dp-material-status','.dp-material-title'].every(sel=>{
                                const r=e.querySelector(sel).getBoundingClientRect();
                                return r.left>=b.left-.5 && r.right<=b.right+.5;
                              });
                            }"""), (mode,width,'video meta overflow')
                        assert page.locator('#dp-send').evaluate('(el)=>getComputedStyle(el).borderRadius') == '12px'
                        assert page.locator('#dp-new').bounding_box()['y'] < bar.bounding_box()['y']
                        assert page.locator('#dp-chips').bounding_box()['y'] >= bar.bounding_box()['y'] + bar.bounding_box()['height']
                        if width == 390:
                            page.screenshot(path=str(captures / f'home-{mode}-390.png'))
                page.set_viewport_size({'width':390,'height':844})
                page.evaluate("window.ServGoTheme.setPreference('dark')")
                # Android resize-visual: layout remains 844px while the visible
                # viewport shrinks. A normal Playwright viewport resize misses this.
                page.locator('#dp-input').focus()
                page.locator('#dp-input').fill('Первая строка\nВторая строка')
                page.evaluate("""() => {
                  window.testVisibleHeight=410;window.testVisibleOffset=0;
                  Object.defineProperty(visualViewport,'height',{configurable:true,get:()=>window.testVisibleHeight});
                  Object.defineProperty(visualViewport,'offsetTop',{configurable:true,get:()=>window.testVisibleOffset});
                  visualViewport.dispatchEvent(new Event('resize'));
                }""")
                expect(page.locator('body')).to_have_class(__import__('re').compile('sg-keyboard-open'))
                expect(page.locator('#mobileNav')).to_be_hidden()
                expect(page.locator('#sgDailyHandle')).to_be_hidden()
                for offset in (0,35):
                    page.evaluate('(offset)=>{window.testVisibleOffset=offset;visualViewport.dispatchEvent(new Event("scroll"))}', offset)
                    bounds=page.evaluate("""() => {
                      const box=s=>document.querySelector(s).getBoundingClientRect().toJSON();
                      return {dock:box('.command-dock'),form:box('#dp-form'),input:box('#dp-input'),
                        chips:box('#dp-chips'),feed:box('#dp-feed'),header:box('.topbar'),height:innerHeight,
                        headerBottom:Math.max(box('.topbar .crumbs').bottom,box('.topbar .top-actions').bottom)};
                    }""")
                    assert bounds['height']==844, bounds
                    assert bounds['header']['width']==390, bounds
                    assert 410+offset-14 <= bounds['dock']['bottom'] <= 410+offset, bounds
                    assert bounds['feed']['top'] >= bounds['headerBottom']-1, bounds
                    assert bounds['feed']['bottom'] <= bounds['dock']['top']+1, bounds
                    assert bounds['feed']['height'] > 0, bounds
                    assert bounds['form']['x']>=12 and bounds['form']['right']<=378, bounds
                    assert bounds['input']['x']-bounds['form']['x']>=10, bounds
                    assert bounds['input']['top']-bounds['form']['top']>=5, bounds
                    assert bounds['chips']['bottom']<=410+offset-4, bounds
                page.screenshot(path=str(captures / 'keyboard-dark-390.png'))
                page.evaluate("""() => {
                  delete visualViewport.height;delete visualViewport.offsetTop;
                  visualViewport.dispatchEvent(new Event('resize'));
                  document.activeElement.blur();
                }""")
                expect(page.locator('#mobileNav')).to_be_visible()
                assert page.locator('#dp-input').input_value()=='Первая строка\nВторая строка'
                page.locator('#dp-input').fill('')
                # Exercise real Chromium touch events, including native scroll arbitration.
                cdp = context.new_cdp_session(page)
                def touch(kind,x=None,y=None):
                    cdp.send('Input.dispatchTouchEvent', {'type':kind,'touchPoints':[] if x is None else [
                        {'x':x,'y':y,'id':1}], 'modifiers':0})
                page.locator('#dp-feed').evaluate('(el)=>el.scrollTop=0')
                # Content widgets may hydrate links between point selection and
                # CDP touchStart. Keep the gesture target stable and noninteractive
                # inside #main, rather than accidentally swiping on a real link.
                page.evaluate("""() => {
                  const target=document.createElement('div');
                  target.id='sg-daily-swipe-test-surface';
                  target.setAttribute('aria-hidden','true');
                  target.style.cssText='position:fixed;left:82px;top:374px;' +
                    'width:160px;height:55px;z-index:50;' +
                    'background:transparent;pointer-events:auto;touch-action:pan-y pinch-zoom';
                  document.querySelector('#main').appendChild(target);
                }""")
                assert page.evaluate("""() =>
                  document.elementFromPoint(90,400)?.id==='sg-daily-swipe-test-surface'
                """), 'Stable noninteractive swipe surface must receive the touch'
                # An earlier widget may now occupy the old fixed (100,400) test
                # point. The real touch gesture intentionally ignores buttons
                # and links, so choose a noninteractive area inside #main rather
                # than assuming arbitrary pixel coordinates stay empty.
                start = page.evaluate("""() => {
                  const forbidden = 'a,button,input,textarea,select,summary,video,' +
                    '[contenteditable],.command-dock,.dp-tablewrap,.command-hints,' +
                    '.v4-more,[role="dialog"]:not(.sg-daily-drawer)';
                  const height = visualViewport?.height ?? innerHeight;
                  const width = document.documentElement.clientWidth;
                  for (const y of [400,375,425,350,450,325,475,300,500,250,225]) {
                    for (const x of [90,100,110,120]) {
                      if (x <= width * .18 || x >= width * .82 ||
                          y <= height * .22 || y >= height * .78) continue;
                      const target = document.elementFromPoint(x,y);
                      if (target?.closest('#main') && !target.closest(forbidden))
                        return {x,y};
                    }
                  }
                  throw Error('No unobstructed swipe start in the content area');
                }""")
                # CDP dispatchTouchEvent can coalesce back-to-back synthetic
                # moves into a native scroll. Synchronize the initial touch
                # with the page's event loop before testing drag lock/position.
                page.evaluate("""() => {
                  document.body.dataset.sgTouchEvents = '0';
                  document.addEventListener('touchstart', () => {
                    document.body.dataset.sgTouchEvents = '1';
                  }, {capture:true,once:true});
                }""")
                page.evaluate("""() => {
                  window.__sgSwipeTrace=[];
                  for (const type of ['touchstart','touchmove','touchend','touchcancel']) {
                    document.addEventListener(type, event => {
                      window.__sgSwipeTrace.push({
                        type, cancelable:event.cancelable,
                        target:event.target?.tagName,
                        x:event.touches[0]?.clientX,y:event.touches[0]?.clientY,
                        visualHeight:visualViewport?.height,
                        className:document.body.className
                      });
                    }, {capture:true,passive:true});
                  }
                }""")
                touch('touchStart',start['x'],start['y'])
                page.wait_for_function("document.body.dataset.sgTouchEvents === '1'")
                page.evaluate("()=>new Promise(resolve=>requestAnimationFrame(resolve))")
                touch('touchMove',start['x']+60,start['y'])
                if not page.locator('body').evaluate("el=>el.classList.contains('sg-daily-dragging')"):
                    raise AssertionError(('daily-swipe-not-locked', start,
                        page.evaluate("window.__sgSwipeTrace"),
                        page.evaluate("""({x,y}) => {
                          const target=document.elementFromPoint(x,y);
                          return {target:target?.outerHTML?.slice(0,350),
                            touchAction:target&&getComputedStyle(target).touchAction,
                            mainTouch:getComputedStyle(document.querySelector('#main')).touchAction,
                            visualHeight:visualViewport?.height,
                            yScroll:window.scrollY};
                        }""", start)))
                first = page.locator('#sgDailyDrawer').bounding_box()['x']
                touch('touchMove',start['x']+130,start['y'])
                second = page.locator('#sgDailyDrawer').bounding_box()['x']
                assert 65 < second-first < 75, ('finger synchronization', first, second)
                touch('touchMove',start['x']+200,start['y'])
                touch('touchEnd')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','false')
                assert page.locator('.shell').evaluate('(el)=>el.inert')
                # Cancelled touch on an open drawer restores its existing state.
                touch('touchStart',180,300)
                touch('touchMove',140,300)
                touch('touchCancel')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','false')
                page.evaluate("document.getElementById('sg-daily-swipe-test-surface')?.remove()")
                page.screenshot(path=str(captures / 'daily-dark-390.png'))
                touch('touchStart',320,500); touch('touchMove',40,500); touch('touchEnd')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                assert not page.locator('.shell').evaluate('(el)=>el.inert')
                # A short drag returns the drawer; edge and vertical gestures do not open it.
                touch('touchStart',100,400); touch('touchMove',125,400); touch('touchEnd')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                touch('touchStart',5,250); touch('touchMove',200,250); touch('touchEnd')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                touch('touchStart',180,350); touch('touchMove',182,250); touch('touchEnd')
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                page.locator('#sgDailyHandle').click()
                expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','false')
                page.locator('#sgDailyClose').click()
                # Closing must start on the actual clickable stats/buttons too,
                # not only on an empty part of the drawer.
                for selector in ('.sg-daily-stat:nth-child(2)', '#sgDailyClose'):
                    page.locator('#sgDailyHandle').click()
                    page.wait_for_function('Math.abs(document.querySelector("#sgDailyDrawer").getBoundingClientRect().x-16)<1')
                    rect=page.locator(selector).bounding_box()
                    x=rect['x']+rect['width']/2;y=rect['y']+rect['height']/2
                    touch('touchStart',x,y);touch('touchMove',x-100,y);touch('touchEnd')
                    expect(page.locator('#sgDailyDrawer')).to_have_attribute('aria-hidden','true')
                    assert page.url == origin + base + '?companies=1'
                page.locator('#sgDailyHandle').click()
                page.locator('.sg-daily-stat').nth(1).click()
                page.wait_for_url('**/review')
                for mode in ('dark','light'):
                    page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',mode)
                    for width in (320,390,430):
                        page.set_viewport_size({'width':width,'height':844})
                        assert page.locator('.sg-review-item').count()==2
                        item=page.locator('.sg-review-item').first
                        # Review cards now expose one action to open the full material.
                        # The former two-button layout is no longer rendered here.
                        actions=item.locator('.sg-inline-actions .btn')
                        assert actions.count() == 1
                        wrapper=item.locator('..')
                        expect(wrapper).to_have_css('border-top-width','0px')
                        expect(wrapper).to_have_css('padding-top','12px')
                        expect(item).to_have_css('background-color','rgba(0, 0, 0, 0)')
                        expect(item).to_have_css('padding-top','0px')
                        trigger=wrapper.locator('.sg-resource-details>summary,.sg-resource-trigger')
                        expect(trigger).to_have_text('Что проверить')
                        expect(trigger).to_have_css('border-top-width','0px')
                        expect(trigger).to_have_css('background-color','rgba(0, 0, 0, 0)')
                        assert trigger.bounding_box()['height']>=44
                        trigger.click()
                        expect(wrapper.locator('.sg-resource-note')).to_be_visible()
                        expect(wrapper.locator('.sg-resource-note')).to_contain_text('провер')
                        expect(wrapper.locator('.sg-resource-details-body')).to_have_css('border-top-width','0px')
                        trigger.click()
                        expect(wrapper.locator('.sg-resource-note')).to_be_hidden()
                        action=actions.first.bounding_box()
                        assert abs(action['width']-item.locator('.sg-inline-actions').bounding_box()['width'])<=1
                        assert 44<=action['height']<=64,(width,action)  # Text may wrap at 320px; min touch target stays 44px
                        assert action['x']>=0 and action['x']+action['width']<=width,(width,action)
                        assert item.locator('p').bounding_box()['height']<=130, (width, item.locator('p').bounding_box())
                        assert not item.locator('p').inner_text().startswith('#')
                        assert page.locator('.sg-filters').bounding_box()['height']<=44
                        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                        if width==390: page.screenshot(path=str(captures / f'review-{mode}-390.png'))
                page.set_viewport_size({'width':390,'height':844})
                page.evaluate("window.ServGoTheme.setPreference('dark')")
                page.goto(origin + base)
                # Theme remains available in More; navigation still opens real pages.
                page.locator('#mobileNav summary').click()
                page.locator('#mobileNav [data-sg-theme]').click()
                expect(page.locator('html')).to_have_attribute('data-theme','light')
                page.keyboard.press('Escape')
                # Failed thumbnails leave the material readable and actionable.
                page.unroute('**/files/video.png')
                page.route('**/files/video.png', lambda route: route.fulfill(status=404))
                page.reload()
                for card,target,title_text in ((simple_card,video,subject),
                                               (motion_card,motion_video,motion_subject)):
                    card.scroll_into_view_if_needed()
                    expect(card.locator('.dp-video-preview')).to_have_count(0)
                    assert 'dp-material--no-preview' in card.get_attribute('class')
                    assert card.get_attribute('href') == target
                    expect(card.locator('.dp-material-title')).to_have_text(title_text)
                # Canonical dropdown expands the list through the existing
                # JWT/ticket contract, including a company not yet connected.
                page.route('**/organizations.json', lambda route: route.fulfill(json={
                    'items':[{'id':str(product.id),'name':product.name}], 'can_add':False,
                    'unified_user_id':7,'linked_business_ids':[12], 'current_business_ids':[12],
                    'business_product_ids':{'12':str(product.id)},
                    'current_product_id':str(product.id), 'platform_product':None}))
                page.route('**/api/studio/businesses', lambda route: route.fulfill(json=[
                    {'id':12,'name':'Авто точка'},{'id':13,'name':'Новая организация'}]))
                page.evaluate("localStorage.setItem('token','fixture.'+btoa(JSON.stringify({sub:7}))+'.fixture')")
                page.locator('#bizBtn').click()
                expect(page.locator('#sgOrgMenu button')).to_have_count(2)
                expect(page.locator('#sgOrgMenu .sg-org-option')).to_have_count(2)
                expect(page.locator('#sgOrgMenu [aria-current="true"]')).to_have_text('Авто точка')
                assert page.locator('#sgOrgMenu .sg-company-choice').count()==0
                assert page.locator('#sgOrgMenu').bounding_box()['height']<230
                page.screenshot(path=str(captures / 'company-dropdown-dark-390.png'))
                issued=[]
                def ticket(route):
                    issued.append(route.request.post_data_json)
                    route.fulfill(json={'url':origin+'/studio/sso?t=fixture'})
                page.route('**/api/studio/ticket', ticket)
                page.route('**/studio/sso?t=fixture', lambda route: route.fulfill(
                    content_type='text/html',body='<main>Fixture SSO entry</main>'))
                page.locator('#sgOrgMenu button').filter(has_text='Новая организация').click()
                page.wait_for_url('**/studio/sso?t=fixture')
                assert issued==[{'business_id':13}]
                for suffix in ('/create','/work','/materials','/calendar','/profile','/seo'):
                    response = page.goto(origin + base + suffix)
                    assert response.status == 200, suffix
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), suffix
                    if suffix == '/create':
                        expect(page.locator('script[src*="/studio/assets/dispatcher.js?v="]')).to_have_attribute('src', dispatcher_src)
                    if suffix == '/materials':
                        library = page.locator('.materials-grid > .sg-resource-widget').first
                        trigger = library.locator('.sg-resource-details>summary,.sg-resource-trigger')
                        expect(trigger).to_have_css('border-top-width','0px')
                        expect(trigger).to_have_css('background-color','rgba(0, 0, 0, 0)')
                        trigger.click()
                        expect(library.locator('.sg-resource-note')).to_be_visible()
                        trigger.click()
                        expect(library.locator('.sg-resource-note')).to_be_hidden()
                response=page.goto(origin + '/studio/new')
                assert response.status==200
                page.locator('#bizBtn').click()
                expect(page.locator('#sgOrgMenu button')).to_have_count(2)
                assert not errors, errors
                browser.close()
                print('PASS: reference surfaces, root resume/dropdown, resize-visual keyboard with offset, compact review actions in both themes, drawer swipe closing on links/buttons, previews, touch cancellation, edge/vertical scroll and 6 routes')
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            app.dependency_overrides.clear()
            app.dependency_overrides.update(overrides)
    engine.dispose()
    database_dir.cleanup()


if __name__ == '__main__':
    main()
