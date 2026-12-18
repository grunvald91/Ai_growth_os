"""Exercise the live UI locally against an isolated SQLite fixture, no external APIs.

Requires playwright and Chromium. Run: python scripts/check_growth_live.py --browser /usr/bin/chromium
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn
from playwright.sync_api import sync_playwright, expect
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.main import app
from app.core.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.models.domain import Product, Task


def check_studio_polling_keeps_mobile_menus(browser, origin, db, root):
    from app.api.content_studio_company import ACTOR, _JOBS
    from app.intake.service import CompanyIntakeService
    from app.models.domain import TaskStatus

    company = Product(name="Проверка фоновых обновлений", slug="mobile-polling-fixture")
    db.add(company)
    db.commit()
    service = CompanyIntakeService(db, products_root=root, model="fixture")
    service.start(company.id, actor=ACTOR)
    task = service.active(company.id, ACTOR)
    key = str(task.id)
    job = {"running": True, "stage": "Собираю профиль", "started": time.time(),
           "error": None, "notes": []}
    _JOBS[key] = job
    phone = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    phone.clock.install()
    phone.add_init_script('document.documentElement.dataset.pwaMode="installed"')
    base = f"{origin}/studio/products/{company.id}"
    try:
        # Use the actual authenticated-equivalent HTML and JSON endpoint.
        phone.goto(base + "/profile")
        phone.evaluate("window.testNavigationMarker = 1")
        more = phone.locator("nav.mobile-nav details summary")
        notify = phone.locator("[data-sg-notifications] summary")
        more.click()
        expect(more.locator("..")).to_have_attribute("open", "")
        job["stage"] = "Читаю материалы"
        phone.clock.run_for(5100)
        expect(phone.locator("[data-sg-profile-stage]")).to_have_text("Читаю материалы…")
        expect(more.locator("..")).to_have_attribute("open", "")
        more.click()
        notify.click()
        job["running"] = False
        phone.clock.run_for(5100)
        expect(phone.locator("[data-sg-profile-stage]")).to_have_text("Обработка завершена")
        expect(notify.locator("..")).to_have_attribute("open", "")
        assert phone.evaluate("window.testNavigationMarker") == 1

        work = Task(product_id=company.id, title="Проверка обновления задания",
                    assigned_agent="business_insights", status=TaskStatus.RUNNING)
        db.add(work)
        db.commit()
        path = base + f"/tasks/{work.id}"
        phone.goto(path)
        phone.evaluate("window.testNavigationMarker = 2")
        phone.locator("[data-sg-notifications] summary").click()
        with Session(db.get_bind()) as writer:
            writer.get(Task, work.id).status = TaskStatus.COMPLETED
            writer.commit()
        phone.clock.run_for(20100)
        expect(phone.get_by_role("link", name="Обновить задание")).to_be_visible()
        expect(phone.locator("[data-sg-notifications]")).to_have_attribute("open", "")
        assert phone.evaluate("window.testNavigationMarker") == 2
        assert phone.url == path
    finally:
        _JOBS.pop(key, None)
        phone.close()


def check_create_permission_hint(browser, base):
    # Real dispatcher, deferred mock permission; no recording or paid calls.
    phone = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    phone.clock.install()
    phone.add_init_script("""(() => {
      window.__permissionRequests = 0;
      window.__permissionTrackStops = 0;
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true, value: {
          getUserMedia: () => new Promise((resolve, reject) => {
            window.__permissionRequests++;
            window.__permit = () => resolve({getTracks: () => [{
              stop: () => {window.__permissionTrackStops++;}
            }]});
            window.__deny = () => reject(new DOMException('Denied', 'NotAllowedError'));
          })
        }
      });
      // Arm/close a context without using physical audio devices.
      window.AudioContext = class {
        constructor(){this.state='suspended';}
        resume(){this.state='running';return Promise.resolve();}
        close(){this.state='closed';return Promise.resolve();}
      };
    })();""")
    try:
        phone.goto(base + "/create?design=v4")
        phone.locator('[data-sg-format="whiteboard"]').click()
        note = phone.locator('#dp-voice-note')
        hitbox = phone.locator('#dp-voice-hitbox')

        assert phone.evaluate("window.__permissionRequests") == 0
        assert not phone.locator('#dp-form').evaluate(
            "e=>e.classList.contains('voice-unavailable')")
        def release_pending_permission(pointer_id):
            before = phone.evaluate("window.__permissionRequests")
            hitbox.dispatch_event('pointerdown', {
                'bubbles': True, 'cancelable': True, 'pointerType': 'touch',
                'pointerId': pointer_id, 'button': 0, 'clientX': 100, 'clientY': 220})
            phone.clock.run_for(150)
            phone.wait_for_function(
                "before => window.__permissionRequests === before + 1", arg=before, timeout=3000)
            phone.evaluate("""id => document.dispatchEvent(new PointerEvent('pointerup', {
                bubbles: true, pointerType: 'touch', pointerId: id, button: 0
            }))""", pointer_id)
            expect(note).to_contain_text('После разрешения микрофона')

        release_pending_permission(91)
        # Permission remains pending longer than the initial transient note.
        phone.clock.run_for(5200)
        expect(note).to_be_hidden()
        phone.evaluate("window.__permit()")
        expect(note).to_contain_text('Микрофон готов')
        assert phone.evaluate("window.__permissionTrackStops") == 1
        phone.clock.run_for(4000)
        expect(note).to_be_visible()
        phone.clock.run_for(1200)
        expect(note).to_be_hidden()
        release_pending_permission(92)
        phone.evaluate("window.__deny()")
        expect(note).to_contain_text('Нет доступа к микрофону')
        phone.clock.run_for(6000)
        expect(note).to_be_visible()
        expect(note).to_contain_text('Нет доступа к микрофону')
        # A cancelled hold must neither record nor show a retry hint on grant.
        hitbox.dispatch_event('pointerdown', {
            'bubbles': True, 'cancelable': True, 'pointerType': 'touch',
            'pointerId': 93, 'button': 0, 'clientX': 100, 'clientY': 220})
        phone.clock.run_for(150)
        phone.wait_for_function("() => window.__permissionRequests === 3", timeout=3000)
        phone.evaluate("""() => document.dispatchEvent(new PointerEvent('pointercancel', {
            bubbles: true, pointerType: 'touch', pointerId: 93, button: 0
        }))""")
        phone.evaluate("window.__permit()")
        phone.wait_for_function("() => window.__permissionTrackStops === 2", timeout=3000)
        expect(note).to_be_hidden()
    finally:
        phone.close()



def check_reported_mobile_layouts(browser, origin, db, screenshot_dir):
    """Real connected VK state and both video formats; no tokens or publishing."""
    import json
    from app.models.domain import Artifact, ArtifactStatus

    company = Product(name='Визуальная проверка', slug='mobile-layout-fixture')
    db.add(company)
    db.flush()
    connection = Artifact(product_id=company.id, kind='vk_publish_connection',
        title='Проверка сообщества', status=ArtifactStatus.APPROVED,
        content=json.dumps({'group_id': '123456789', 'auth_type': 'community_token'}))
    post = Artifact(product_id=company.id, kind='channel_text',
        title='Что важно уточнить перед выбором подходящей услуги',
        status=ArtifactStatus.APPROVED,
        content=json.dumps({'channel': 'vk', 'body': 'Вымышленный пост для проверки интерфейса.'}))
    db.add_all([connection, post])
    db.commit()
    base = origin + f'/studio/products/{company.id}'
    phone = browser.new_page(viewport={'width':390,'height':844}, is_mobile=True, has_touch=True)
    try:
        # A mobile layout viewport can expand to fit overflow, even if its own
        # scrollWidth looks valid. Compare with the requested device width.
        for mode in ('whiteboard', 'motion_lite'):
            for width in (320, 360, 390, 430):
                phone.set_viewport_size({'width':width,'height':844})
                phone.goto(base+'/create?design=v4')
                expect(phone.locator('#dp-send')).to_be_visible()
                target=phone.locator(f'[data-sg-format="{mode}"]')
                if not target.is_visible():
                    phone.locator('#sg-create-all-formats').click()
                target.click()
                expect(target).to_have_attribute('aria-pressed','true')
                expect(phone.locator('#sg-create-duration-switch')).to_be_visible()
                phone.locator('[data-video-length="60"]').click()
                expect(phone.locator('#sg-create-video-length')).to_have_value('60')
                phone.locator('#sg-create-video-image').select_option('gpt-image-2.6')
                for theme in ('light','dark'):
                    phone.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                    metrics=phone.evaluate("""() => {
                      const group=document.querySelector('#sg-create-video-settings').getBoundingClientRect();
                      const duration=document.querySelector('.sg-create-duration-label');
                      const model=document.querySelector('.sg-create-model-line>span');
                      const toggle=document.querySelector('#sg-create-duration-switch');
                      const select=document.querySelector('#sg-create-video-image');
                      const a=duration.getBoundingClientRect(), b=model.getBoundingClientRect();
                      const c=toggle.getBoundingClientRect(), d=select.getBoundingClientRect();
                      const style=getComputedStyle(select), canvas=document.createElement('canvas').getContext('2d');
                      canvas.font=style.font;
                      const available=select.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
                      return {width:innerWidth, scroll:document.documentElement.scrollWidth,
                        left:[a.left-group.left,b.left-group.left],
                        right:[group.right-c.right,group.right-d.right],
                        top:c.top-group.top,bottom:group.bottom-d.bottom,
                        durationCenter:Math.abs((a.top+a.bottom-c.top-c.bottom)/2),
                        modelCenter:Math.abs((b.top+b.bottom-d.top-d.bottom)/2),
                        equalTypography:['fontSize','fontWeight','lineHeight'].every(k=>getComputedStyle(duration)[k]===getComputedStyle(model)[k]),
                        fullNames:[...select.options].every(o=>canvas.measureText(o.text).width<=available+1),
                        height:d.height};
                    }""")
                    assert metrics['width']<=width+1 and metrics['scroll']<=width+1, (width,mode,theme,metrics)
                    assert all(abs(n-12)<=1 for n in metrics['left']+metrics['right']), (width,mode,theme,metrics)
                    assert metrics['top']>=3 and metrics['bottom']>=3, (width,mode,theme,metrics)
                    assert metrics['durationCenter']<=1 and (width<=340 or metrics['modelCenter']<=1), (width,mode,theme,metrics)
                    assert metrics['equalTypography'] and metrics['fullNames'] and metrics['height']>=44, (width,mode,theme,metrics)
                    if width==390:
                        phone.screenshot(path=str(screenshot_dir/f'reported-create-{mode}-{theme}.png'),animations='disabled')

        for name in (None, 'ДлинноеНазваниеБезПробелов' * 4):
            connection.content=json.dumps({'group_id':'123456789','auth_type':'community_token','name':name})
            db.commit()
            for width in ((320,360,390,430,768,1280) if name is None else (320,390)):
                phone.set_viewport_size({'width':width,'height':844})
                response=phone.goto(base+'/vk?design=v4&done=scheduled')
                assert response.status==200, response.status
                expect(phone.locator('.sg-channel-line')).to_be_visible()
                expect(phone.locator('.sg-channel-status')).to_have_text('Ключ сообщества · можно проверить текстовую публикацию')
                expect(phone.get_by_text('Публикация поставлена в очередь.', exact=True)).to_be_visible()
                for theme in ('light','dark'):
                    phone.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                    metrics=phone.evaluate("""() => {
                      const row=document.querySelector('.sg-channel-line');
                      const card=row.closest('.sg-surface'), rect=card.getBoundingClientRect();
                      const info=row.querySelector('div').getBoundingClientRect();
                      const status=row.querySelector('.sg-channel-status');
                      const line=status.getBoundingClientRect();
                      const luminance=color=>{
                        const values=color.match(/[0-9.]+/g).slice(0,3).map(n=>Number(n)/255);
                        return values.map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4)
                          .reduce((sum,n,i)=>sum+n*[.2126,.7152,.0722][i],0);
                      };
                      const bg=luminance(getComputedStyle(card).backgroundColor);
                      const elements=[row,row.querySelector('b'),row.querySelector('small'),status];
                      return {width:innerWidth,scroll:document.documentElement.scrollWidth,
                        cardRight:rect.right,cardLeft:rect.left,
                        statusBelow:line.top>=info.bottom-1,
                        statusAligned:Math.abs(line.left-info.left)<=1,
                        inside:elements.every(e=>{
                          const r=e.getBoundingClientRect();
                          return r.left>=rect.left-1 && r.right<=rect.right+1 && e.scrollWidth<=e.clientWidth+1;
                        }),
                        contrast:elements.slice(1).map(e=>{
                          const fg=luminance(getComputedStyle(e).color);
                          return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
                        })};
                    }""")
                    assert metrics['width']<=width+1 and metrics['scroll']<=width+1 and metrics['cardRight']<=width+1 and metrics['cardLeft']>=-1, (width,theme,metrics)
                    assert metrics['inside'] and metrics['statusBelow'] and metrics['statusAligned'], (width,theme,metrics)
                    assert min(metrics['contrast'])>=4.5, (width,theme,metrics)
                    if width==390 and name is None:
                        phone.screenshot(path=str(screenshot_dir/f'reported-vk-connected-{theme}.png'),animations='disabled',full_page=True)
    finally:
        phone.close()


def check_vk_video_access_screen(browser, origin, db, screenshot_dir):
    """Missing grant is actionable before scheduling, including on mobile."""
    import json
    from app.models.domain import Artifact, ArtifactStatus, Publication
    from app.content.render import asset_path
    from app.social_vk import connect_community, VKStore

    company = Product(name='Проверка прав VK', slug='vk-video-access-fixture')
    db.add(company)
    db.flush()
    connection = Artifact(product_id=company.id, kind='vk_publish_connection',
        title='Проверка сообщества', status=ArtifactStatus.APPROVED,
        content=json.dumps({'group_id': '123456789', 'auth_type': 'community_token'}))
    script = Artifact(product_id=company.id, kind='short_video_script',
        title='Сценарий проверки', status=ArtifactStatus.APPROVED, content='{}')
    db.add_all([connection, script]); db.flush()
    video = Artifact(product_id=company.id, kind='video_render',
        title='Видео для проверки', status=ArtifactStatus.APPROVED,
        content=json.dumps({'script_id': str(script.id)}))
    db.add(video); db.flush()
    failed = Publication(product_id=company.id, artifact_id=video.id,
        channel='vk', status='failed_before_send')
    db.add(failed); db.flush()
    db.add(Artifact(product_id=company.id, kind='vk_publish_issue', status=ArtifactStatus.APPROVED,
        title='VK upload '+str(failed.id),
        content=json.dumps({'publication_id': str(failed.id),
                            'reason': 'Для видео подключите пользовательский доступ ВКонтакте.'})))
    db.commit()
    settings = Settings(app_env='development', _env_file=None)
    secondary = connect_community(db, settings, company.id, "987654321", "fixture-community",
                                  additional=True)
    grant = Artifact(product_id=company.id, kind='vk_photo_upload_connection', status=ArtifactStatus.APPROVED,
        title='Проверка разрешения', content=json.dumps({'group_id': '987654321'}))
    db.add(grant); db.flush()
    store = VKStore(settings.products_root)
    store.save_token(grant.id, "fixture-user")
    db.commit()
    path = asset_path(settings.products_root,
                      company.id, script.id, 'video.mp4')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes.fromhex('000000186674797069736f6d') + b'fixture-video')
    base = origin + f'/studio/products/{company.id}'
    phone = browser.new_page(viewport={'width':390,'height':844}, is_mobile=True, has_touch=True)
    try:
        for width in (320, 390, 430, 768):
            phone.set_viewport_size({'width':width,'height':844})
            phone.goto(base+f'/vk/publish/{video.id}?design=v4')
            expect(phone.get_by_role('status').filter(has_text='Для видео подключите пользовательский доступ')).to_be_visible()
            expect(phone.get_by_role('button',name='Опубликовать сейчас')).to_be_disabled()
            expect(phone.get_by_role('button',name='Запланировать')).to_be_disabled()
            expect(phone.get_by_role('button',name='Настроить пользовательский доступ VK')).to_be_enabled()
            for theme in ('light', 'dark'):
                phone.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                size = phone.evaluate('() => [innerWidth, document.documentElement.scrollWidth]')
                assert max(size)<=width+1, (width,theme,size)
                if width==390:
                    # CTA is next to the status, before caption/scheduling.
                    bounds = phone.get_by_role('button',name='Настроить пользовательский доступ VK').bounding_box()
                    assert bounds and bounds['y']+bounds['height'] <= 844-65, bounds
                    phone.screenshot(path=str(screenshot_dir/f'reported-vk-video-access-{theme}.png'),
                                     animations='disabled',full_page=True)
        phone.set_viewport_size({'width':390,'height':844})
        destination = phone.locator('select[name="connection_id"]')
        destination.select_option(str(secondary.id))
        expect(phone.get_by_role('button',name='Опубликовать сейчас')).to_be_enabled()
        expect(phone.locator('[data-sg-vk-video-status]')).to_be_hidden()
        destination.select_option(str(connection.id))
        expect(phone.get_by_role('button',name='Опубликовать сейчас')).to_be_disabled()
        expect(phone.locator('[data-sg-vk-video-status]')).to_be_visible()
        phone.locator('[data-sg-notifications] summary').click()
        expect(phone.locator('[data-sg-notify-list]').get_by_text(
            'ВКонтакте: Для видео подключите пользовательский доступ ВКонтакте.', exact=False)).to_be_visible()
        phone.locator('[data-sg-notifications] summary').click()
        phone.locator('textarea[name="message"]').fill('Подпись сохранена при подключении')
        phone.locator('input[name="when"]').fill('2026-12-25T18:00')
        phone.locator('input[name="confirmed"]').check()
        phone.get_by_role('button',name='Настроить пользовательский доступ VK').click()
        expect(phone.get_by_role('heading',name='Доступ к фотографиям и видео')).to_be_visible()
        assert 'connection_id='+str(connection.id) in phone.url and 'source_id='+str(video.id) in phone.url, phone.url
        phone.get_by_role('link',name='К видео',exact=True).click()
        expect(phone.locator('select[name="connection_id"]')).to_have_value(str(connection.id))
        expect(phone.locator('textarea[name="message"]')).to_have_value('Подпись сохранена при подключении')
        expect(phone.locator('input[name="when"]')).to_have_value('2026-12-25T18:00')
        expect(phone.locator('input[name="confirmed"]')).not_to_be_checked()
    finally:
        phone.close()
        path.unlink(missing_ok=True)
        store.forget(grant.id)
        store.forget(secondary.id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser')
    args = parser.parse_args()
    database_dir = tempfile.TemporaryDirectory(prefix='servgo-growth-live-smoke-')
    database_path = Path(database_dir.name) / 'growth.sqlite3'
    engine = create_engine('sqlite+pysqlite:///' + str(database_path),
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    original = dict(app.dependency_overrides)
    with Session(engine, expire_on_commit=False) as db:
        product = Product(name='Проверка интерфейса', slug='servgo')
        db.add(product)
        db.commit()
        def session():
            # Never share one SQLAlchemy Session/SQLite connection across the
            # fixture thread, AnyIO request workers and the background poller.
            with Session(engine) as request_db:
                yield request_db
        app.dependency_overrides[get_db] = session
        app.dependency_overrides[get_settings] = lambda: Settings(app_env='development', _env_file=None)
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic()+15
            while not server.started:
                if time.monotonic()>deadline:
                    raise RuntimeError('Local fixture did not start')
                time.sleep(.05)
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=args.browser)
                page = browser.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(page.url.split('?')[0]+': '+str(e)))
                base = origin+f'/studio/products/{product.id}'
                page.goto(base)
                page.get_by_text('Новый дизайн', exact=True).click()
                expect(page.locator('.topbar')).to_be_visible()
                # Responsive floating-header smoke on real Studio routes:
                # mobile, tablet, desktop, both themes, no full-width strip.
                screenshot_dir=Path('/tmp/servgo-growth-voice-ui')
                screenshot_dir.mkdir(parents=True,exist_ok=True)
                for width in (320, 360, 390, 412, 768, 781, 1024, 1440):
                    page.set_viewport_size({'width':width,'height':844})
                    for suffix in ('', '/create', '/work', '/seo', '/materials'):
                        page.goto(base+suffix)
                        for theme in ('light', 'dark'):
                            page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                            correct=page.evaluate("""() => {
                              const header=document.querySelector('.workspace > .topbar');
                              const rect=header.getBoundingClientRect();
                              const left=header.querySelector('.crumbs').getBoundingClientRect();
                              const right=header.querySelector('.top-actions').getBoundingClientRect();
                              const main=document.querySelector('#main');
                              const control=header.querySelector('.biz-switch');
                              const style=getComputedStyle(header);
                              const surface=getComputedStyle(control);
                              const create=document.querySelector('.sg-create-screen');
                              return rect.height<=2 &&
                                     style.backgroundColor==='rgba(0, 0, 0, 0)' &&
                                     style.pointerEvents==='none' &&
                                     left.left>=0 && right.right<=innerWidth+1 &&
                                     left.right<=right.left+1 &&
                                     (() => {
                                       const pad=parseFloat(getComputedStyle(main).paddingTop);
                                       const liveChat=!document.body.classList.contains('home-empty') &&
                                         !!document.querySelector('.dp-home.has-feed');
                                       if (liveChat) {
                                         const feed=document.querySelector('.dp-feed');
                                         const viewport=feed.getBoundingClientRect();
                                         const dock=document.querySelector('.command-dock').getBoundingClientRect();
                                         if (innerWidth<=780) return main.getBoundingClientRect().top<=3 &&
                                           viewport.top>=Math.max(left.bottom,right.bottom)-1 &&
                                           viewport.bottom<=dock.top+1 && viewport.height>0 &&
                                           ['auto','scroll'].includes(getComputedStyle(feed).overflowY);
                                         return main.getBoundingClientRect().top<=3 && pad<2 &&
                                           parseFloat(getComputedStyle(feed).paddingTop)>=70;
                                       }
                                       if (create) return main.getBoundingClientRect().top<=3 &&
                                         pad<2 &&
                                         document.querySelector('.sg-create-scroll').getBoundingClientRect().top>=Math.max(left.bottom,right.bottom)-1;
                                       return pad>=62;
                                     })() &&
                                     surface.backgroundColor!=='rgba(0, 0, 0, 0)' &&
                                     surface.opacity==='1' &&
                                     (!create || document.querySelector('.sg-create-scroll').firstElementChild?.getBoundingClientRect().top>=Math.min(left.bottom,right.bottom)-1) &&
                                     document.documentElement.scrollWidth<=innerWidth;
                            }""")
                            if not correct:
                                page.screenshot(path=str(screenshot_dir/f'floating-header-error-{theme}-{width}.png'),animations='disabled')
                                diagnostic=page.evaluate("""() => {
                                  const h=document.querySelector('.workspace > .topbar'),
                                    l=h.querySelector('.crumbs').getBoundingClientRect(),
                                    r=h.querySelector('.top-actions').getBoundingClientRect(),
                                    m=document.querySelector('#main'),
                                    c=h.querySelector('.biz-switch'),
                                    create=document.querySelector('.sg-create-screen');
                                  return {headerHeight:h.getBoundingClientRect().height,
                                    background:getComputedStyle(h).backgroundColor,
                                    pointerEvents:getComputedStyle(h).pointerEvents,
                                    crumbLeft:l.left,crumbRight:l.right,
                                    actionsLeft:r.left,actionsRight:r.right,
                                    viewport:innerWidth,paddingTop:getComputedStyle(m).paddingTop,
                                    marginTop:getComputedStyle(m).marginTop,
                                    controlBackground:getComputedStyle(c).backgroundColor,
                                    controlOpacity:getComputedStyle(c).opacity,
                                    createTop:create?.getBoundingClientRect().top,
                                    minBottom:Math.min(l.bottom,r.bottom),
                                    documentWidth:document.documentElement.scrollWidth};
                                }""")
                                raise AssertionError((width,suffix,theme,'floating-header-geometry',diagnostic))
                            palette = page.evaluate("""() => {
                              const style=getComputedStyle(document.body);
                              return {background:style.backgroundColor,chevron:style.getPropertyValue('--sg-chevron-size').trim(),opacity:style.getPropertyValue('--sg-chevron-opacity').trim()};
                            }""")
                            assert palette == {'background': 'rgb(242, 242, 247)' if theme == 'light' else 'rgb(16, 22, 32)', 'chevron': '14px', 'opacity': '.65'}, (width,suffix,theme,palette)
                            if suffix == '/seo':
                                disclosure = page.locator('.seo-process-overview>summary')
                                expect(disclosure).to_be_visible()
                                shape = disclosure.evaluate("""e=>{const s=getComputedStyle(e,'::after');return {width:s.width,height:s.height,opacity:s.opacity,mask:s.maskImage};}""")
                                assert shape['width']=='14px' and shape['height']=='14px' and shape['opacity']=='0.65' and shape['mask']!='none', shape
                            if suffix == '/create':
                                assert page.evaluate("""() => {
                                  const viewport=document.querySelector('.sg-create-scroll').getBoundingClientRect();
                                  const buttons=document.querySelector('.topbar .top-actions').getBoundingClientRect();
                                  const main=document.querySelector('#main').getBoundingClientRect();
                                  const scroll=document.querySelector('.sg-create-scroll');
                                  const first=scroll.firstElementChild?.getBoundingClientRect();
                                  const logo=document.querySelector('.topbar .crumbs').getBoundingClientRect();
                                  const controlsBottom=Math.max(logo.bottom,buttons.bottom);
                                  return main.top<=3 && viewport.top>=controlsBottom-1 &&
                                    (first===undefined || first.top>=viewport.top);
                                }"""), (width,theme,'create-clear-scroll-viewport')
                            if suffix == '':
                                page.evaluate("""() => {
                                  document.body.classList.remove('home-empty');
                                  const home=document.querySelector('.dp-home');
                                  home.classList.add('has-feed');
                                  const feed=document.querySelector('#dp-feed');
                                  for(let i=0;i<24;i++){
                                    const msg=document.createElement('div');
                                    msg.className='dp-msg bot';
                                    msg.textContent='Сквозная проверка прокрутки сообщения '+i;
                                    feed.appendChild(msg);
                                  }
                                  feed.scrollTop=0;
                                }""")
                                underlay=page.evaluate("""() => {
                                  const feed=document.querySelector('#dp-feed');
                                  const box=feed.getBoundingClientRect();
                                  const controls=document.querySelector('.topbar .top-actions').getBoundingClientRect();
                                  const crumbs=document.querySelector('.topbar .crumbs').getBoundingClientRect();
                                  const dock=document.querySelector('.command-dock').getBoundingClientRect();
                                  const controlsBottom=Math.max(controls.bottom,crumbs.bottom);
                                  // The dispatcher may auto-scroll on a pending frame.
                                  // Measure both positions synchronously after resetting scroll.
                                  feed.scrollTop=0;
                                  const first=feed.querySelector('.dp-msg');
                                  const initial=first.getBoundingClientRect().top;
                                  feed.scrollTop=70;
                                  const scrolled=first.getBoundingClientRect();
                                  // A scrolled child's DOM bounds may extend above the scrollport.
                                  // Probe that section to ensure it is actually clipped, not painted/hittable.
                                  const probeTop=Math.max(0,scrolled.top);
                                  const probeBottom=Math.min(box.top,scrolled.bottom);
                                  const x=(scrolled.left+scrolled.right)/2;
                                  const y=(probeTop+probeBottom)/2;
                                  const clipped=probeBottom>probeTop+1 &&
                                    !first.contains(document.elementFromPoint(x,y));
                                  const output={
                                    feedTop:box.top,feedBottom:box.bottom,dockTop:dock.top,
                                    controlsBottom,clipped,
                                    initial,scrollTop:feed.scrollTop,
                                    scrolledTop:scrolled.top,firstBottom:scrolled.bottom,
                                    fill: getComputedStyle(feed).paddingTop,
                                    mainTop:document.querySelector('#main').getBoundingClientRect().top,
                                    bodyClass:document.body.className,
                                    rootClass:document.querySelector('.dp-home').className,
                                    headerBg:getComputedStyle(document.querySelector('.topbar')).backgroundColor
                                  };
                                  const moved=feed.scrollTop>=65 &&
                                    Math.abs(initial-scrolled.top-feed.scrollTop)<=2;
                                  if (innerWidth<=780) {
                                    output.passes=box.top>=controlsBottom-1 &&
                                      box.bottom<=dock.top+1 && box.height>0 &&
                                      initial>=box.top-1 && moved && clipped &&
                                      ['auto','scroll'].includes(getComputedStyle(feed).overflowY);
                                  } else {
                                    output.passes=box.top<5 && box.top<controls.bottom &&
                                      moved && initial>=controls.bottom-1 &&
                                      scrolled.top<controls.bottom-20 && scrolled.top>=box.top-5;
                                  }
                                  output.passes=output.passes && output.headerBg==='rgba(0, 0, 0, 0)';
                                  return output;
                                }""")
                                assert underlay['passes'], (width,theme,'mobile-chat-clipped-scrollport' if width<=780 else 'desktop-chat-scroll-underlay',underlay)
                            if width in (320,390,781,1440) and suffix in ('','/create'):
                                shot=suffix.removeprefix('/') or 'home'
                                page.screenshot(path=str(screenshot_dir/f'floating-header-{shot}-{theme}-{width}.png'),animations='disabled')
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                for width in (320, 360, 390, 430, 768, 1280, 1440):
                    page.set_viewport_size({'width':width,'height':844})
                    for suffix in ('','/create','/work','/materials','/review','/channels',
                                   '/calendar','/analytics','/whiteboard','/seo','/campaigns','/profile','/accounts','/plan','/comments','/speed'):
                        result = page.goto(base+suffix)
                        assert result.status == 200, (suffix, result.status)
                        expect(page.locator('.topbar')).to_be_visible()
                        for theme in ('light','dark'):
                            page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                            route_geometry = page.evaluate("""() => {
                              const head=document.querySelector('#main > .route-page-head');
                              const headRect=head?.getBoundingClientRect();
                              const buttons=headRect?.width>2 && headRect?.height>2
                                ? [...head.querySelectorAll('.route-actions :is(a.btn,button.btn)')].filter(e=>{
                                  const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                                  return r.width>0 && r.height>0 && s.visibility==='visible';
                                }).map(e=>{const r=e.getBoundingClientRect();return {left:r.left,right:r.right,width:r.width,height:r.height};}) : [];
                              return {width:document.documentElement.scrollWidth,viewport:innerWidth,theme:document.documentElement.dataset.theme,buttons};
                            }""")
                            assert route_geometry['width']<=width and route_geometry['theme']==theme, (width,suffix,theme,route_geometry)
                            assert all(b['left']>=-1 and b['right']<=width+1 for b in route_geometry['buttons']), (width,suffix,theme,route_geometry)
                            if width<=780:
                                assert all(b['height']>=43.5 and b['width']>=43.5 for b in route_geometry['buttons']), (width,suffix,theme,route_geometry)
                            if suffix == '/materials':
                                search_geometry = page.evaluate("""() => {
                                  const form=document.querySelector('.library-controls');
                                  const field=form.querySelector('input[type="search"]');
                                  const label=field.parentElement;
                                  const button=form.querySelector('button[type="submit"]');
                                  const tabs=form.querySelector('.tabs');
                                  const r=field.getBoundingClientRect(),b=button.getBoundingClientRect();
                                  const t=tabs.getBoundingClientRect(),s=getComputedStyle(field);
                                  const glyph=getComputedStyle(label,'::before');
                                  return {fieldHeight:r.height,buttonHeight:b.height,
                                    separated:r.right<=b.left && Math.abs(r.top-b.top)<=4,
                                    tabsBelow:t.top>=Math.max(r.bottom,b.bottom),
                                    tabsInside:t.right<=innerWidth+1,
                                    iconSpace:parseFloat(s.paddingLeft)-parseFloat(glyph.left)-parseFloat(glyph.width),
                                    iconPassive:glyph.pointerEvents==='none'};
                                }""")
                                assert search_geometry['fieldHeight']>=44 and search_geometry['buttonHeight']>=44, (width,theme,search_geometry)
                                assert search_geometry['separated'] and search_geometry['tabsBelow'] and search_geometry['tabsInside'], (width,theme,search_geometry)
                                assert search_geometry['iconSpace']>=6 and search_geometry['iconPassive'], (width,theme,search_geometry)
                            if suffix == '' and width <= 780:
                                hint_geometry = page.evaluate("""() => {
                                  const field=document.querySelector('#dp-input');
                                  const form=document.querySelector('#dp-form');
                                  if (!field.matches(':placeholder-shown') || form.classList.contains('voice-unavailable')) return null;
                                  const style=getComputedStyle(field),hint=getComputedStyle(field,'::placeholder');
                                  const probe=document.createElement('div');
                                  const pad=parseFloat(style.paddingTop)+parseFloat(style.paddingBottom);
                                  Object.assign(probe.style,{position:'fixed',visibility:'hidden',
                                    pointerEvents:'none',boxSizing:'content-box',padding:'0',border:'0',
                                    width:(field.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight))+'px',
                                    fontFamily:hint.fontFamily,fontSize:hint.fontSize,fontWeight:hint.fontWeight,
                                    letterSpacing:hint.letterSpacing,lineHeight:style.lineHeight,
                                    whiteSpace:'pre-wrap',overflowWrap:'break-word'});
                                  probe.textContent=field.placeholder;
                                  document.body.appendChild(probe);
                                  const required=probe.getBoundingClientRect().height;
                                  probe.remove();
                                  return {required,available:field.clientHeight-pad,
                                    composerHeight:form.getBoundingClientRect().height};
                                }""")
                                if hint_geometry is not None:
                                    assert hint_geometry['required']<=hint_geometry['available']+1, (width,theme,hint_geometry)
                                    assert hint_geometry['composerHeight']<=70, (width,theme,hint_geometry)
                            if theme == 'dark' and width >= 1280 and suffix == '/analytics':
                                # Clear hover inherited from earlier interactions.
                                page.mouse.move(width-2, 1)
                                nav = page.locator('#leftNav .nav-btn:not(.active):visible').first
                                expect(nav).to_have_css('color', 'rgb(174, 185, 202)')
                                expect(nav.locator('span').first).to_have_css('color', 'rgb(174, 185, 202)')
                                expect(page.locator('.rail .rail-head h2')).to_have_css('color', 'rgb(247, 247, 250)')
                                nav.hover()
                                expect(nav).to_have_css('color', 'rgb(145, 191, 255)')
                                page.mouse.move(width-2, 1)
                                expect(nav).to_have_css('color', 'rgb(174, 185, 202)')
                            if suffix == '/channels':
                                muted = 'rgb(174, 185, 202)' if theme == 'dark' else 'rgb(86, 93, 107)'
                                neutral = 'rgb(41, 51, 66)' if theme == 'dark' else 'rgb(233, 233, 239)'
                                expect(page.locator('.sg-channel-list .sg-muted')).to_have_css('color',muted)
                                count = page.locator('.sg-layout-two .sg-section-head .sg-count').first
                                expect(count).to_have_css('color',muted)
                                expect(count).to_have_css('background-color',neutral)
                            if theme == 'dark' and suffix in ('/analytics','/comments'):
                                selectors = ('.analytics-grid .kpi', '.analytics-statuses .empty') if suffix == '/analytics' else ('#comments-app .c-tabs','#comments-app .c-notice','#comments-app .c-filters select')
                                for selector in selectors:
                                    nodes = page.locator(selector)
                                    assert nodes.count() > 0, (suffix, selector)
                                    for node in nodes.all():
                                        expected_bg = 'rgba(0, 0, 0, 0)' if selector == '.analytics-statuses .empty' else 'rgb(41, 51, 66)'
                                        expect(node).to_have_css('background-color', expected_bg)
                            if width in (390,1280):
                                primary = 'rgb(68, 139, 245)' if theme == 'dark' else 'rgb(23, 100, 213)'
                                neutral = 'rgb(41, 51, 66)' if theme == 'dark' else 'rgb(233, 233, 239)'
                                page.mouse.move(width-2, 1)
                                if suffix in ('/plan','/channels'):
                                    cta = page.locator('.route-actions .btn.primary.sg-route-primary-shortcut')
                                    expect(cta).to_have_css('background-color', primary)
                                secondary_selectors = {'/calendar': '.panel-head .btn.secondary', '/materials': '.library-controls .btn.secondary',
                                    '/profile': '.sg-intake-section .btn.secondary', '/seo': '.seo-action-row .btn.secondary',
                                    '/channels': '.route-actions .btn.secondary'}
                                if suffix in secondary_selectors:
                                    button = page.locator(secondary_selectors[suffix]).first
                                    expect(button).to_have_css('background-color', neutral)
                                if suffix == '/analytics':
                                    expect(page.locator('.analytics-statuses .empty')).to_have_css('border-top-width', '0px')
                                    expect(page.locator('.analytics-statuses .empty')).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
                                    expect(page.locator('.analytics-grid .kpi-icon').first).to_have_css('background-color', 'rgb(54, 66, 83)' if theme == 'dark' else 'rgb(224, 226, 233)')
                                if width==1280 and suffix=='/analytics':
                                    expect(page.locator('#rail .rail-card')).to_have_count(0)
                                shot=suffix.strip('/') or 'home'
                                page.screenshot(path=str(screenshot_dir/f'soft-audit-{shot}-{theme}-{width}.png'),animations='disabled')
                        page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                        if width in (320, 390) and suffix in ('/plan', '/channels'):
                            target = '#plan-requirements' if suffix == '/plan' else '#telegram-channel-name'
                            shortcut = page.locator(f'.route-actions a[href="{target}"]')
                            assert shortcut.evaluate('''e => {
                              const r=e.getBoundingClientRect();
                              const nav=document.querySelector('#mobileNav').getBoundingClientRect();
                              return r.height >= 44 && r.top >= 0 && r.bottom <= nav.top && r.left >= 0 && r.right <= innerWidth;
                            }'''), (width,suffix,'primary action outside initial viewport')
                            shortcut.click()
                            assert page.url.endswith(target), (width,suffix,page.url)
                            expect(page.locator(target)).to_be_in_viewport()
                        if width == 390:
                            expect(page.locator('#mobileNav')).to_be_visible()
                            page.locator('#mobileNav summary').click()
                            expect(page.locator('.v4-more')).to_be_visible()
                            page.keyboard.press('Escape')
                # Exercise the shared classes using isolated test markup in the
                # real V4 stylesheet cascade; the route loop above tests live pages.
                for width in (320,390,768,1440):
                    page.set_viewport_size({'width':width,'height':844})
                    page.goto(base+'/plan')
                    for theme in ('light','dark'):
                        page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                        shared = page.evaluate("""() => {
                          const host=document.createElement('div');
                          host.className='route-content';
                          host.style.cssText='position:fixed;left:8px;top:8px;width:calc(100vw - 16px);visibility:hidden;pointer-events:none';
                          host.innerHTML='<div class="sg-surface">A<div class="panel" id="nested-panel">Nested<div class="card" id="nested-card">Inner<input type="text" id="nested-field"></div><div class="card" data-sg-soft-surface id="independent-card">Independent</div></div></div><div class="panel">B</div><div class="card">C</div><div class="section">D</div><div class="settings-card">E</div><div class="sg-fields"><label class="sg-field">Поле<input type="text"></label><label class="sg-choice"><input type="radio"><span class="sg-choice-copy">Выбор<small>Пояснение</small></span></label></div>';
                          document.body.append(host);
                          try {
                            const style=e=>getComputedStyle(e);
                            const q=s=>host.querySelector(s);
                            return {cards:[...host.children].slice(0,5).map(e=>[style(e).paddingLeft,style(e).borderTopLeftRadius,style(e).marginBlockEnd]),
                              nested:['#nested-panel','#nested-card'].map(s=>[style(q(s)).borderTopWidth,style(q(s)).backgroundColor,style(q(s)).paddingLeft,style(q(s)).boxShadow]),
                              fieldBorder:style(q('#nested-field')).borderTopWidth,independentBorder:style(q('#independent-card')).borderTopWidth,
                              fields:style(q('.sg-fields')).gap,field:style(q('.sg-field')).gap,
                              choiceHeight:q('.sg-choice').getBoundingClientRect().height,choicePadding:style(q('.sg-choice')).paddingLeft,
                              choiceGap:style(q('.sg-choice-copy')).gap};
                          } finally {host.remove();}
                        }""")
                        inset = '16px' if width<=780 else '20px'
                        assert all(c==[inset,'18px','16px'] for c in shared['cards']), (width,theme,shared)
                        assert all(x==['0px','rgba(0, 0, 0, 0)','0px','none'] for x in shared['nested']), (width,theme,shared)
                        assert shared['fieldBorder']=='1px' and shared['independentBorder']=='1px', (width,theme,shared)
                        assert shared['fields']=='16px' and shared['field']=='8px', (width,theme,shared)
                        assert shared['choiceHeight']>=44 and shared['choicePadding']=='12px' and shared['choiceGap']=='4px', (width,theme,shared)
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                for width in (320,390,1280):
                    page.set_viewport_size({'width':width,'height':844})
                    for destination in ('/studio/team','/studio/tune','/intelligence?product_id='+str(product.id)):
                        response=page.goto(origin+destination)
                        assert response.status==200, destination
                        expect(page.locator('.topbar')).to_be_visible()
                        for theme in ('light','dark'):
                            page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width,destination,theme,'overflow')
                            if destination=='/studio/team':
                                bg='rgb(16, 22, 32)' if theme=='dark' else 'rgb(242, 242, 247)'
                                surface='rgb(34, 43, 57)' if theme=='dark' else 'rgb(255, 255, 255)'
                                text='rgb(247, 247, 250)' if theme=='dark' else 'rgb(25, 27, 34)'
                                primary='rgb(68, 139, 245)' if theme=='dark' else 'rgb(23, 100, 213)'
                                expect(page.locator('body')).to_have_css('background-color',bg)
                                expect(page.locator('.top-settings')).to_have_css('background-color',surface)
                                expect(page.locator('#budget')).to_have_css('color',text)
                                expect(page.locator('#saveButton')).to_have_css('background-color',primary)
                                assert page.locator('#saveButton').bounding_box()['height']>=43.5
                            if theme == 'dark' and destination.startswith('/intelligence?'):
                                assert page.locator('.intel-card').first.evaluate("(el)=>getComputedStyle(el).backgroundColor") == 'rgb(34, 43, 57)'
                                assert page.locator('.intel-card label').first.evaluate("(el)=>getComputedStyle(el).color") == 'rgb(247, 247, 250)'
                            if destination.startswith('/intelligence?'):
                                expect(page.locator('.intel-card .intel-card').first).to_have_css('background-color','rgba(0, 0, 0, 0)')
                                expect(page.locator('.intel-card .intel-card').first).to_have_css('border-left-width','0px')
                            if destination=='/studio/tune':
                                tune_nav=page.locator('#main > header > nav')
                                expect(tune_nav.locator('a.on')).to_have_count(1)
                                assert all(link.bounding_box()['height']>=43.5 for link in tune_nav.locator('a').all())
                                expect(page.locator('#main table th').first).to_have_css('background-color','rgb(41, 51, 66)' if theme=='dark' else 'rgb(233, 233, 239)')
                            if width==390:
                                shot=destination.split('?')[0].strip('/').replace('/','-')
                                page.screenshot(path=str(screenshot_dir/f'soft-audit-{shot}-{theme}-{width}.png'),animations='disabled')
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                from app.models.domain import Artifact
                db.add_all([Artifact(product_id=product.id,kind='article',title='ARTICLE_FIXTURE',content='unique-query'),Artifact(product_id=product.id,kind='channel_text',title='POST_FIXTURE',content='other')])
                db.commit()
                page.set_viewport_size({'width':320,'height':844})
                page.goto(base+'/materials?kind=article')
                page.get_by_role('searchbox',name='Поиск материалов').fill('unique-query')
                page.locator('.library-controls button[type="submit"]').click()
                expect(page).to_have_url(__import__('re').compile(r'/materials\?kind=article&q=unique-query$'))
                expect(page.locator('.materials-grid .material-card')).to_have_count(1)
                expect(page.locator('.materials-grid')).to_contain_text('ARTICLE_FIXTURE')
                # Visual acceptance needs actual video cards, not only the empty library.
                videos = [
                    Artifact(product_id=product.id, kind='whiteboard_video',
                             title='Рисованное видео: Тест простого ролика', content='{}'),
                    Artifact(product_id=product.id, kind='whiteboard_video',
                             title='Анимационное видео: Тест анимации', content='{}'),
                    Artifact(product_id=product.id, kind='whiteboard_video',
                             title='Старый ролик без типа', content='{}'),
                ]
                db.add_all(videos)
                db.commit()
                try:
                    page.set_viewport_size({'width':390,'height':844})
                    page.goto(base+'/materials?kind=video')
                    expect(page.locator('.materials-grid .material-card')).to_have_count(3)
                    expect(page.locator('.library-controls .tab.active')).to_have_text('Видео и сценарии')
                    for theme in ('light','dark'):
                        page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                        muted = 'rgb(174, 185, 202)' if theme=='dark' else 'rgb(86, 93, 107)'
                        accent = 'rgb(145, 191, 255)' if theme=='dark' else 'rgb(23, 100, 213)'
                        text_color = 'rgb(247, 247, 250)' if theme=='dark' else 'rgb(25, 27, 34)'
                        surface = 'rgb(41, 51, 66)' if theme=='dark' else 'rgb(233, 233, 239)'
                        line = 'rgb(48, 59, 75)' if theme=='dark' else 'rgb(229, 229, 236)'
                        for topic, label in (('Тест простого ролика','Простое видео'),
                                             ('Тест анимации','Анимационное видео'),
                                             ('Старый ролик без типа','Видео')):
                            card = page.locator('.materials-grid .material-card').filter(
                                has=page.get_by_role('heading',name=topic,exact=True))
                            expect(card.locator('.material-kind')).to_have_text(label)
                            expect(card.locator('.material-kind')).to_have_css('color',text_color)
                            expect(card.locator('.material-kind')).to_have_css('background-color',surface)
                            expect(card.locator('.package-foot')).to_have_css('border-top-color',line)
                            expect(card.locator('.package-foot span').first).to_have_css('color',muted)
                            expect(card.locator('.package-foot span').last).to_have_css('color',accent)
                            expect(card.locator('.material-body p')).to_have_text(
                                'Готовый MP4 — просмотр и скачивание.')
                        page.screenshot(path=str(screenshot_dir/f'soft-audit-materials-populated-{theme}-390.png'),
                                        animations='disabled',full_page=True)
                finally:
                    for video in videos:
                        db.delete(video)
                    db.commit()
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                page.goto(origin+'/studio/tune/work')
                expect(page.get_by_role('link',name='Промпты агентов',exact=True)).to_be_visible()
                page.set_viewport_size({'width':390,'height':844})
                page.goto(base+'?design=v4')
                # Floating menus close on outside taps, but not inside.
                more = page.locator('#mobileNav details')
                more.locator('summary').click()
                expect(page.locator('.v4-more')).to_be_visible()
                page.mouse.click(6, 140)  # outside floating controls
                expect(more).not_to_have_attribute('open', '')
                notice = page.locator('[data-sg-notifications]')
                notice.locator('summary').click()
                expect(page.locator('.sg-notify-popover')).to_be_visible()
                page.locator('.sg-notify-head strong').click()
                expect(notice).to_have_attribute('open', '')
                page.mouse.click(6, 140)  # outside floating controls
                expect(notice).not_to_have_attribute('open', '')
                notice.locator('summary').click()
                page.keyboard.press('Escape')
                expect(notice).not_to_have_attribute('open', '')
                page.screenshot(path='/tmp/growth-v4-mobile.png',full_page=True)
                page.set_viewport_size({'width':1440,'height':900})
                page.screenshot(path='/tmp/growth-v4-desktop.png',full_page=True)
                page.emulate_media(reduced_motion='reduce')
                assert page.locator('.animate-in').first.evaluate("e=>getComputedStyle(e).animationName") == 'none'
                page.emulate_media(reduced_motion='no-preference')
                page.set_viewport_size({'width':390,'height':844})
                # Simulate a delayed/unavailable initializer: the first rendered
                # form must have the same field parents and selected defaults.
                delayed_scripts = ("**/studio/assets/create-studio.js?*", "**/studio/assets/dispatcher.js?*", "**/studio/assets/growth-live.js?*")
                for pattern in delayed_scripts:
                    page.route(pattern, lambda route: route.abort())
                page.goto(base+'/create')
                snapshot = """() => ({
                  parents: Object.fromEntries(['sg-create-platform-row','sg-create-video-settings',
                    'sg-create-advanced','sg-create-video-advanced','sg-create-vk-review-tip',
                    'sg-create-suggestions'].map(id=>[id,document.getElementById(id).parentElement.id])),
                  shell:document.body.classList.contains('home-empty'),
                  mainBounds:(()=>{const r=document.querySelector('#main').getBoundingClientRect();return [Math.round(r.top),Math.round(r.bottom)]})(),
                  scrollBounds:(()=>{const r=document.querySelector('.sg-create-scroll').getBoundingClientRect();return [Math.round(r.top),Math.round(r.bottom)]})(),
                  format:document.querySelector('.sg-create-dispatch').dataset.createFormat,
                  selected:document.querySelector('[data-sg-format][aria-pressed="true"]')?.dataset.sgFormat,
                  platform:document.querySelector('#sg-create-platform').value,
                  summary:document.querySelector('#sg-create-review-summary').textContent.trim()
                })"""
                before = page.evaluate(snapshot)
                assert not before['shell'], before
                assert before['mainBounds'][1] <= 780, before
                assert before['format'] == before['selected'] == 'post', before
                assert before['platform'] == 'telegram', before
                assert before['parents']['sg-create-platform-row'] == 'sg-create-platform-slot', before
                assert before['parents']['sg-create-advanced'] == 'sg-create-extra-settings-slot', before
                expect(page.locator('#dp-input')).to_be_visible()
                expect(page.locator('#sg-create-platform')).to_be_visible()
                page.screenshot(path='/tmp/growth-v4-create-layout-first-paint.png')
                for pattern in delayed_scripts:
                    page.unroute(pattern)
                page.reload()
                after = page.evaluate(snapshot)
                assert after == before, (before,after)
                def choose_create_format(kind):
                    target=page.locator(f'[data-sg-format="{kind}"]')
                    if not target.is_visible():
                        page.locator('#sg-create-all-formats').click()
                    target.click()
                # No home-only state on Create after format changes or feed updates.
                page.evaluate("""() => {
                  const root=document.querySelector('.sg-create-dispatch');
                  root.classList.add('has-feed');
                  root.classList.remove('has-feed');
                }""")
                assert not page.locator('body').evaluate("e=>e.classList.contains('home-empty')")
                page.screenshot(path='/tmp/growth-v4-create-layout-initialized.png')
                # The Create editor is task-first, including on a narrow screen.
                for width in (320, 390, 768, 1440):
                    page.set_viewport_size({'width':width,'height':844})
                    expect(page.locator('[data-sg-format="post"]')).to_have_attribute('aria-pressed', 'true')
                    expect(page.locator('#sg-create-platform')).to_be_visible()
                    expect(page.locator('#dp-input')).to_be_visible()
                    expect(page.locator('#dp-send')).to_be_visible()
                    geometry = page.evaluate("""() => {
                      const rect = selector => {
                        const r=document.querySelector(selector).getBoundingClientRect();
                        return {top:r.top,left:r.left,right:r.right,bottom:r.bottom};
                      };
                      return {format:rect('.sg-create-picks'),platform:rect('#sg-create-primary-platform'),
                        input:rect('#dp-input'),send:rect('#dp-send'),
                        main:rect('.sg-create-main'),aside:rect('.sg-create-aside'),
                        composerPosition:getComputedStyle(document.querySelector('.command-dock')).position,
                        availableWidth:document.querySelector('.sg-create-scroll').clientWidth,
                        pageOverflow:document.documentElement.scrollWidth>innerWidth};
                    }""")
                    assert geometry['format']['bottom'] < geometry['input']['top'], geometry
                    assert geometry['input']['bottom'] < geometry['platform']['top'], geometry
                    assert geometry['platform']['bottom'] <= geometry['send']['top'], geometry
                    # A topic field should not occupy a chat-sized card.
                    composer=page.evaluate("""() => {
                      const form=document.querySelector('#dp-form');
                      const input=document.querySelector('#dp-input');
                      const suggest=document.querySelector('.sg-create-suggest-row');
                      const extras=document.querySelector('#sg-create-extra-settings-slot');
                      const summary=document.querySelector('#sg-create-review-summary');
                      const action=document.querySelector('#dp-send');
                      const style=getComputedStyle(input);
                      const formStyle=getComputedStyle(form);
                      return {height:input.getBoundingClientRect().height,
                        inputPadding:parseFloat(style.paddingLeft),
                        inputFont:parseFloat(style.fontSize),
                        inputBackground:style.backgroundColor,
                        formBackground:formStyle.backgroundColor,
                        formBorderTop:parseFloat(formStyle.borderTopWidth),
                        contextVisible:!!document.querySelector('#sg-create-context').getClientRects().length,
                        actionOrder:input.compareDocumentPosition(suggest)&Node.DOCUMENT_POSITION_FOLLOWING,
                        optionsOrder:suggest.compareDocumentPosition(extras)&Node.DOCUMENT_POSITION_FOLLOWING,
                        summaryOrder:extras.compareDocumentPosition(summary)&Node.DOCUMENT_POSITION_FOLLOWING,
                        buttonOrder:summary.compareDocumentPosition(action)&Node.DOCUMENT_POSITION_FOLLOWING,
                        contextText:document.querySelector('#sg-create-context').textContent.trim(),
                        summaryText:summary.textContent.trim()};
                    }""")
                    assert 90<=composer['height']<=125, composer
                    assert composer['inputPadding']<=18 and composer['inputFont']>=16, composer
                    assert composer['formBorderTop']==0, composer
                    assert not composer['contextVisible'] and not composer['contextText'], composer
                    assert all(composer[k] for k in ('actionOrder','optionsOrder','summaryOrder','buttonOrder')), composer
                    assert 'Проверка и публикация' not in composer['summaryText'], composer
                    voice_hint=page.evaluate("""() => {
                      const input=document.querySelector('#dp-input');
                      const hint=document.querySelector('#sg-create-voice-hint');
                      const field=input.getBoundingClientRect();
                      const text=hint.getBoundingClientRect();
                      const style=getComputedStyle(hint);
                      return {inside: text.left>=field.left && text.right<=field.right &&
                        text.top>=field.top && text.bottom<=field.bottom,
                        visible:style.display!=='none' && style.visibility!=='hidden',
                        pointerEvents:style.pointerEvents,
                        opacity:parseFloat(style.opacity),description:hint.textContent.trim(),
                        voiceUnavailable:document.querySelector('#dp-form').classList.contains('voice-unavailable')};
                    }""")
                    assert voice_hint['pointerEvents']=='none', voice_hint
                    assert voice_hint['description']=='Удерживайте поле — голосом', voice_hint
                    assert .5<=voice_hint['opacity']<1, voice_hint
                    assert voice_hint['visible'] != voice_hint['voiceUnavailable'], voice_hint
                    if voice_hint['visible']:
                        assert voice_hint['inside'], voice_hint
                    assert geometry['composerPosition']=='static', geometry
                    assert not geometry['pageOverflow'], geometry
                    if width >= 1080:
                        assert page.locator('#rail').evaluate(
                            "e=>getComputedStyle(e).display") == 'none'
                    if geometry['availableWidth'] > 850 and width > 850:
                        assert geometry['aside']['left'] >= geometry['main']['right'], geometry
                    else:
                        assert geometry['aside']['top'] >= geometry['main']['bottom'], geometry
                    page.screenshot(path=f'/tmp/growth-v4-create-layout-{width}.png',full_page=True)
                page.set_viewport_size({'width':390,'height':844})
                page.locator('#dp-input').fill('Тема для поста')
                expect(page.locator('#sg-create-voice-hint')).to_be_hidden()
                page.locator('#dp-input').fill('')
                page.locator('#dp-input').evaluate('(el)=>el.blur()')
                if not page.locator('#dp-form').evaluate(
                    "el=>el.classList.contains('voice-unavailable')"):
                    expect(page.locator('#sg-create-voice-hint')).to_be_visible()
                for width in (390, 1440):
                    page.set_viewport_size({'width':width,'height':844})
                    page.evaluate("()=>window.ServGoTheme.setPreference('dark')")
                    expect(page.locator('body')).to_have_class(__import__('re').compile('dark'))
                    colors=page.evaluate("""() => {
                      const main=getComputedStyle(document.querySelector('.sg-create-main'));
                      const bar=getComputedStyle(document.querySelector('.sg-create-dispatch .command-bar'));
                      const input=getComputedStyle(document.querySelector('#dp-input'));
                      const placeholder=getComputedStyle(document.querySelector('#dp-input'),'::placeholder');
                      return {mainBg:main.backgroundColor,barBg:bar.backgroundColor,
                        inputBg:input.backgroundColor,mainText:getComputedStyle(document.querySelector('.sg-create-label')).color,
                        inputText:input.color,placeholderText:placeholder.color,
                        inputSize:parseFloat(input.fontSize),
                        selectSize:parseFloat(getComputedStyle(document.querySelector('#sg-create-platform')).fontSize),
                        barSurface:bar.getPropertyValue('--s-surface').trim(),
                        mainSurface:main.getPropertyValue('--s-surface').trim(),
                        barCard:bar.getPropertyValue('--card').trim(),
                        bodyClass:document.body.className,
                        bodyTheme:document.documentElement.dataset.theme,
                        inlineStyle:document.querySelector('.sg-create-dispatch .command-bar').getAttribute('style'),
                        themeAncestors:(() => {
                          let el=document.querySelector('.sg-create-dispatch .command-bar');
                          const themes=[];
                          while(el) {
                            if(el.hasAttribute && el.hasAttribute('data-theme'))
                              themes.push([el.tagName,el.getAttribute('data-theme')]);
                            el=el.parentElement;
                          }
                          return themes;
                        })(),
                        barSelectorMatches:!!document.querySelector('body[data-growth-design="v4"] .sg-create-screen .sg-create-dispatch .command-bar')};
                    }""")
                    # Create uses a transparent form container and a
                    # separate semantic surface for its compact textarea.
                    assert colors['barBg'] in ('rgba(0, 0, 0, 0)','transparent'), colors
                    assert colors['inputBg'] != colors['mainBg'], colors
                    assert colors['inputBg'] not in ('rgb(255, 255, 255)','rgba(0, 0, 0, 0)'), colors
                    assert colors['inputText']==colors['mainText'], colors
                    assert colors['placeholderText']!=colors['mainBg'], colors
                    assert colors['placeholderText']!=colors['inputBg'], colors
                    assert colors['inputSize']>=16 and colors['selectSize']>=16, colors
                    page.screenshot(path=f'/tmp/growth-v4-create-layout-dark-{width}.png',full_page=True)
                    page.locator('#sg-create-platform').select_option('vk')
                    expect(page.locator('#sg-create-vk-image-primary')).to_be_visible()
                    select_colors=page.evaluate("""() => ({
                      platform:getComputedStyle(document.querySelector('#sg-create-platform')).backgroundColor,
                      model:getComputedStyle(document.querySelector('#sg-create-vk-model-choice')).backgroundColor,
                      ratio:getComputedStyle(document.querySelector('#sg-create-vk-image-ratio')).backgroundColor,
                      summary:getComputedStyle(document.querySelector('#sg-create-review-summary')).backgroundColor
                    })""")
                    assert select_colors['platform']==select_colors['model']==select_colors['ratio'], select_colors
                    assert select_colors['summary'] in ('rgba(0, 0, 0, 0)','transparent'), select_colors
                    page.locator('#sg-create-platform').select_option('telegram')
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                page.set_viewport_size({'width':390,'height':844})
                # Every format uses the same composer and responsive layout, in both themes.
                for theme in ('light', 'dark'):
                    page.evaluate("(theme)=>window.ServGoTheme.setPreference(theme)", theme)
                    for width in (320, 390, 768, 1440):
                        page.set_viewport_size({'width':width,'height':844})
                        for kind in ('post','story','static_image','short_video','whiteboard','package'):
                            choose_create_format(kind)
                            expect(page.locator('#dp-input')).to_be_visible()
                            expect(page.locator('#dp-send')).to_be_visible()
                            expect(page.locator('[data-sg-format][aria-pressed="true"]')).to_have_count(1)
                            expect(page.locator('#sg-create-video-advanced')).to_be_visible() if kind == 'whiteboard' else expect(page.locator('#sg-create-video-advanced')).to_be_hidden()
                            assert page.evaluate("""() => {
                              const screen=document.querySelector('.sg-create-screen');
                              const form=document.querySelector('#dp-form');
                              const input=document.querySelector('#dp-input');
                              const inputRect=input.getBoundingClientRect();
                              const optionIds=['sg-create-primary-platform','sg-create-vk-image-primary',
                                'sg-create-format-options','sg-create-extra-settings-slot'];
                              const optionsBelowTopic=optionIds.every(id=>{
                                const element=document.getElementById(id);
                                return element.hidden || element.getBoundingClientRect().top>=inputRect.bottom;
                              });
                              return optionsBelowTopic && document.documentElement.scrollWidth<=innerWidth+1 &&
                                screen.scrollWidth<=screen.clientWidth+1 &&
                                form.querySelectorAll('button[type="submit"]').length===1 &&
                                document.querySelectorAll('#dp-input').length===1;
                            }"""), (theme,width,kind)
                            # Trial checks actual clickability without dispatching a request.
                            page.locator('#dp-send').evaluate("e=>e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
                            page.locator('#dp-send').click(trial=True)
                            assert page.evaluate("""() => {
                              const action=document.querySelector('#dp-send').getBoundingClientRect();
                              const scroll=document.querySelector('.sg-create-scroll').getBoundingClientRect();
                              return action.top>=scroll.top-1 && action.bottom<=scroll.bottom+1;
                            }"""), (theme,width,kind,'action-fully-visible')
                            if width in (390, 1440):
                                page.locator('.sg-create-picks').scroll_into_view_if_needed()
                                page.screenshot(path=f'/tmp/growth-v4-create-layout-{kind}-{theme}-{width}-top.png')
                                page.locator('#dp-send').scroll_into_view_if_needed()
                                page.screenshot(path=f'/tmp/growth-v4-create-layout-{kind}-{theme}-{width}-action.png')
                            if kind == 'whiteboard':
                                page.locator('#sg-create-sheet-trigger').click()
                                expect(page.locator('#sg-create-video-sheet')).to_be_visible()
                                toggle=page.locator('#sg-create-video-science')
                                expect(toggle).to_be_visible()
                                assert toggle.evaluate("""e=>{
                                  const box=e.getBoundingClientRect(), row=e.closest('label').getBoundingClientRect();
                                  return box.width>=22 && box.width<=48 && box.height<=30 &&
                                    row.height>=44 && box.right<=row.right+1;
                                }"""), (theme,width)
                                toggle.check()
                                expect(toggle).to_be_checked()
                                toggle.uncheck()
                                if width in (390, 1440):
                                    toggle.scroll_into_view_if_needed()
                                    page.screenshot(path=f'/tmp/growth-v4-create-layout-{kind}-{theme}-{width}-settings.png')
                                page.locator('#sg-create-sheet-done').click()
                                expect(page.locator('#sg-create-video-sheet')).to_be_hidden()
                            elif width in (390, 1440):
                                common=page.locator('#sg-create-advanced')
                                if not common.evaluate('e=>e.open'):
                                    common.locator('summary').click()
                                page.locator('#sg-create-audience').scroll_into_view_if_needed()
                                assert page.locator('#sg-create-brief').evaluate("""e=>{
                                  const style=getComputedStyle(e), placeholder=getComputedStyle(e,'::placeholder');
                                  return ['left','start'].includes(style.textAlign) &&
                                    ['left','start'].includes(placeholder.textAlign) &&
                                    parseFloat(style.fontSize)>=16;
                                }"""), (theme,width,kind,'brief-alignment')
                                page.screenshot(path=f'/tmp/growth-v4-create-layout-{kind}-{theme}-{width}-settings.png')
                                common.locator('summary').click()
                            if kind in ('story','static_image'):
                                expect(page.locator('#sg-create-model-row')).to_be_visible()
                            if kind == 'story':
                                expect(page.locator('#sg-create-count-row')).to_be_visible()
                            if kind == 'static_image':
                                expect(page.locator('#sg-create-aspect-row')).to_be_visible()
                        choose_create_format('post')
                page.evaluate("()=>window.ServGoTheme.setPreference('light')")
                page.set_viewport_size({'width':390,'height':844})
                # Format-specific controls must be next to the relevant action.
                page.locator('#sg-create-platform').select_option('vk')
                expect(page.locator('#sg-create-vk-image-primary')).to_be_visible()
                expect(page.locator('#sg-create-vk-model-choice')).to_have_value('auto')
                expect(page.locator('.sg-create-vk-image-choice')).to_be_visible()
                assert page.evaluate("""() => {
                  const control=document.querySelector('#sg-create-vk-model-choice');
                  const fields=new FormData(document.querySelector('#dp-form'));
                  return document.querySelectorAll('[name="vk_image_model"]').length===1 &&
                    control.form?.id==='dp-form' &&
                    fields.getAll('vk_image_model').length===1 &&
                    fields.get('vk_image_model')==='auto';
                }"""), 'duplicate-vk-model'
                page.locator('[name="vk_image_enabled"][value="no"]').check()
                expect(page.locator('#sg-create-vk-model-choice')).to_have_value('none')
                assert page.evaluate("new FormData(document.querySelector('#dp-form')).get('vk_image_model')") == 'none'
                expect(page.locator('#sg-create-vk-review-tip')).to_be_hidden()
                page.locator('[name="vk_image_enabled"][value="yes"]').check()
                expect(page.locator('#sg-create-vk-model-choice')).to_have_value('auto')
                expect(page.locator('#sg-create-vk-review-tip')).to_be_visible()
                page.locator('#sg-create-vk-model-choice').select_option('gemini')
                page.locator('[name="vk_image_enabled"][value="no"]').check()
                page.locator('[name="vk_image_enabled"][value="yes"]').check()
                expect(page.locator('#sg-create-vk-model-choice')).to_have_value('gemini')
                # Simulate overlapping topic lookups and a format switch.
                # The old response must not replace the newer one or reopen a hidden panel.
                suggestions_race=page.evaluate("""async () => {
                  const nativeFetch=window.fetch;
                  const pending=[];
                  const button=document.querySelector('[data-sg-suggest]');
                  const topics=document.querySelector('#sg-create-suggestions');
                  window.fetch=(url,options)=>{
                    if(String(url).includes('/create/topics.json?format=')){
                      return new Promise(resolve=>pending.push({resolve,signal:options?.signal}));
                    }
                    return nativeFetch(url,options);
                  };
                  const settle=()=>new Promise(resolve=>setTimeout(resolve,0));
                  try{
                    button.click();
                    button.click();
                    if(pending.length!==2 || !pending[0].signal.aborted)return false;
                    pending[1].resolve({ok:true,json:async()=>({topics:[{topic:'Новая тема'}]})});
                    await settle();
                    pending[0].resolve({ok:true,json:async()=>({topics:[{topic:'Устаревшая тема'}]})});
                    await settle();
                    const newestOnly=topics.textContent.includes('Новая тема') &&
                      !topics.textContent.includes('Устаревшая тема');
                    button.click();
                    document.querySelector('[data-sg-format="story"]').click();
                    if(pending.length!==3 || !pending[2].signal.aborted)return false;
                    pending[2].resolve({ok:true,json:async()=>({topics:[{topic:'Чужая тема'}]})});
                    await settle();
                    const switchClears=topics.hidden && !topics.textContent.includes('Чужая тема');
                    document.querySelector('[data-sg-format="post"]').click();
                    return newestOnly && switchClears;
                  }finally{
                    window.fetch=nativeFetch;
                  }
                }""")
                assert suggestions_race, 'stale-topic-suggestions'

                expect(page.locator('#sg-create-format-help')).to_contain_text('площадки')
                choose_create_format('story')
                expect(page.locator('#sg-create-count-row')).to_be_visible()
                expect(page.locator('#sg-create-model-row')).to_be_visible()
                expect(page.locator('#sg-create-extra-settings-slot')).to_be_visible()
                page.locator('#sg-create-advanced summary').click()
                expect(page.locator('#sg-create-audience')).to_be_visible()
                expect(page.locator('#sg-create-vk-image-primary')).to_be_hidden()
                choose_create_format('whiteboard')
                expect(page.locator('#sg-create-topic-label')).to_have_text('2. О чём материал?')
                expect(page.locator('#sg-create-advanced')).to_be_hidden()
                choose_create_format('post')
                expect(page.locator('#sg-create-topic-label')).to_have_text('2. О чём материал?')
                expect(page.locator('#sg-create-primary-platform')).to_be_visible()
                expect(page.locator('#sg-create-history')).to_have_count(0)
                choose_create_format('whiteboard')
                sheet = page.locator('#sg-create-video-sheet')
                grip = page.locator('#sg-create-video-grip')
                trigger = page.locator('#sg-create-sheet-trigger')
                page.locator('[data-video-length="60"]').click()
                expect(page.locator('[data-video-length="60"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#sg-create-video-length')).to_have_value('60')
                expect(page.locator('#sg-create-video-image')).to_have_value('gemini-3.1-flash-image')
                page.locator('#sg-create-video-image').select_option('gpt-image-2.5-sunburst')
                trigger.click()
                expect(sheet).to_be_visible()
                expect(sheet).to_have_attribute('data-snap','compact')
                page.locator('#sg-create-video-profile').select_option('configured')
                grip.click()
                expect(sheet).to_have_attribute('data-snap','full')
                grip.click()
                expect(sheet).to_have_attribute('data-snap','compact')
                # Drag the whole sheet, then settle to the expanded snap.
                grip.evaluate("""handle => {
                  handle.dispatchEvent(new PointerEvent('pointerdown',{
                    bubbles:true,pointerType:'touch',pointerId:91,clientY:300}));
                  handle.dispatchEvent(new PointerEvent('pointermove',{
                    bubbles:true,pointerType:'touch',pointerId:91,clientY:100}));
                  handle.dispatchEvent(new PointerEvent('pointerup',{
                    bubbles:true,pointerType:'touch',pointerId:91,clientY:100}));
                }""")
                expect(sheet).to_have_attribute('data-snap','full')
                page.keyboard.press('Escape')
                expect(sheet).to_be_hidden()
                expect(trigger).to_be_focused()
                expect(page.locator('[data-video-length="60"]')).to_be_visible()
                trigger.click()
                grip.evaluate("""handle => {
                  handle.dispatchEvent(new PointerEvent('pointerdown',{
                    bubbles:true,pointerType:'touch',pointerId:92,clientY:100}));
                  handle.dispatchEvent(new PointerEvent('pointermove',{
                    bubbles:true,pointerType:'touch',pointerId:92,clientY:250}));
                  handle.dispatchEvent(new PointerEvent('pointerup',{
                    bubbles:true,pointerType:'touch',pointerId:92,clientY:250}));
                }""")
                expect(sheet).to_be_hidden()
                # Switching formats and reloading must restore the matching
                # profile, not copy the other format or reset to server defaults.
                choose_create_format('post')
                choose_create_format('whiteboard')
                expect(page.locator('#sg-create-video-length')).to_have_value('60')
                expect(page.locator('#sg-create-video-image')).to_have_value('gpt-image-2.5-sunburst')
                expect(page.locator('#sg-create-video-profile')).to_have_value('configured')
                page.reload()
                expect(page.locator('[data-sg-format="whiteboard"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('[data-video-length="60"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#sg-create-video-image')).to_have_value('gpt-image-2.5-sunburst')
                expect(page.locator('#sg-create-video-profile')).to_have_value('configured')
                # Sample the actual renderable state on animation frames while
                # the Create initializer is deliberately delayed. A remembered
                # video must never expose the default post or default 30s/model.
                page.add_init_script("""(() => {
                  if (!sessionStorage.getItem('sg-test-first-paint')) return;
                  window.__createVisibleFrames = [];
                  function sample() {
                    const screen=document.querySelector('.sg-create-screen');
                    const root=screen?.querySelector('.sg-create-dispatch');
                    const submit=document.querySelector('#dp-send');
                    if(screen && root && submit) {
                      const style=getComputedStyle(screen);
                      if(style.visibility==='visible' && Number(style.opacity)>0 && screen.getClientRects().length) {
                        window.__createVisibleFrames.push({
                          format:root.dataset.createFormat,
                          selected:screen.querySelector('[data-sg-format][aria-pressed="true"]')?.dataset.sgFormat,
                          compact:screen.dataset.formatsExpanded==='false',
                          postHidden:screen.querySelector('[data-sg-format="post"]').hidden,
                          length:document.querySelector('#sg-create-video-length').value,
                          model:document.querySelector('#sg-create-video-image').value,
                          action:submit.getAttribute('aria-label')
                        });
                      }
                    }
                    if(window.__createVisibleFrames.length<8)requestAnimationFrame(sample);
                  }
                  requestAnimationFrame(sample);
                })()""")
                page.evaluate("sessionStorage.setItem('sg-test-first-paint','1')")
                slow_asset = "**/studio/assets/create-studio.js?*"
                delayed = []
                def delay_create_initializer(route):
                    delayed.append(route.request.url)
                    time.sleep(.5)
                    route.continue_()
                page.route(slow_asset, delay_create_initializer)
                try:
                    page.reload()
                    page.wait_for_function("() => window.__createVisibleFrames?.length>=3")
                    frames = page.evaluate("window.__createVisibleFrames")
                    assert delayed, 'Create initializer was not intercepted'
                    expected_frame = {'format':'whiteboard','selected':'whiteboard',
                                      'compact':True,'postHidden':True,'length':'60',
                                      'model':'gpt-image-2.5-sunburst','action':'Создать видео'}
                    assert all(frame==expected_frame for frame in frames), frames
                    assert page.locator('html').get_attribute('data-sg-create-boot') is None
                finally:
                    page.unroute(slow_asset, delay_create_initializer)
                    page.evaluate("sessionStorage.removeItem('sg-test-first-paint')")
                # A failed asset must release the gate and show the original
                # server form, without deleting the user's saved video profile.
                page.route(slow_asset, lambda route: route.abort())
                try:
                    page.reload()
                    expect(page.locator('.sg-create-screen')).to_be_visible()
                    expect(page.locator('[data-sg-format="post"]')).to_have_attribute('aria-pressed','true')
                    assert page.locator('html').get_attribute('data-sg-create-boot') is None
                finally:
                    page.unroute(slow_asset)
                page.reload()
                expect(page.locator('[data-sg-format="whiteboard"]')).to_have_attribute('aria-pressed','true')
                expect(page.locator('#sg-create-video-length')).to_have_value('60')
                expect(page.locator('#sg-create-video-image')).to_have_value('gpt-image-2.5-sunburst')
                if page.locator('[data-sg-format="motion_lite"]').count():
                    choose_create_format('motion_lite')
                    expect(page.locator('#sg-create-video-length')).to_have_value('30')
                    expect(page.locator('#sg-create-video-image')).to_have_value('gemini-3.1-flash-image')
                    choose_create_format('whiteboard')
                    expect(page.locator('#sg-create-video-length')).to_have_value('60')
                    expect(page.locator('#sg-create-video-image')).to_have_value('gpt-image-2.5-sunburst')
                # A new video must not silently reuse the previous script.
                expect(page.locator('#dp-send')).to_have_accessible_name('Создать видео')
                page.locator('#dp-input').fill('Тема для ролика')
                page.locator('#dp-input').press('Enter')
                expect(page.locator('#dp-input')).to_have_value('Тема для ролика\n')
                page.locator('#dp-input').fill('')
                script_trigger = page.locator('#sg-create-script-trigger')
                script_trigger.click()
                expect(sheet).to_have_attribute('data-mode','script')
                expect(sheet).to_have_attribute('data-snap','full')
                expect(page.locator('#sg-create-video-profile')).to_be_hidden()
                page.locator('#sg-create-video-script').fill('Сценарий предыдущего ролика')
                expect(page.locator('#sg-create-script-count')).to_have_text(f"{len('Сценарий предыдущего ролика')} / 12000")
                page.locator('#sg-create-sheet-done').click()
                expect(sheet).to_be_hidden()
                expect(script_trigger).to_be_focused()
                expect(page.locator('#sg-create-script-status')).to_have_text('Добавлен')
                script_trigger.click()
                expect(page.locator('#sg-create-video-script')).to_have_value('Сценарий предыдущего ролика')
                page.keyboard.press('Escape')
                expect(sheet).to_be_hidden()
                expect(script_trigger).to_be_focused()
                page.evaluate("""() => document.querySelector('.sg-create-dispatch')
                    .dispatchEvent(new CustomEvent('sg:create:new-topic'))""")
                expect(page.locator('#sg-create-video-script')).to_have_value('')
                expect(page.locator('#sg-create-script-status')).to_have_text('Добавить')
                expect(page.locator('[data-video-length="60"]')).to_have_attribute('aria-pressed','true')
                cta_trigger = page.locator('#sg-create-cta-trigger')
                cta_trigger.click()
                expect(sheet).to_have_attribute('data-mode','cta')
                page.locator('[data-cta-position="middle"]').click()
                page.locator('#sg-create-video-cta').fill('Посетите наш сайт')
                page.locator('#sg-create-sheet-done').click()
                expect(sheet).to_be_hidden()
                expect(cta_trigger).to_be_focused()
                expect(page.locator('#sg-create-cta-status')).to_have_text('В середине')
                page.reload()
                expect(page.locator('#sg-create-cta-status')).to_have_text('В середине')
                cta_trigger.click()
                expect(page.locator('#sg-create-video-cta')).to_have_value('Посетите наш сайт')
                page.locator('[data-cta-position="off"]').click()
                expect(page.locator('#sg-create-video-cta')).to_be_hidden()
                page.locator('[data-cta-position="end"]').click()
                expect(page.locator('#sg-create-video-cta')).to_have_value('Посетите наш сайт')
                page.locator('#sg-create-sheet-done').click()
                expect(sheet).to_be_hidden()
                logo_trigger = page.locator('#sg-create-logo-trigger')
                logo_trigger.click()
                expect(sheet).to_have_attribute('data-mode','logo')
                assert page.locator('#sg-create-brand-link').get_attribute('href').endswith('/brand-kit')
                page.locator('#sg-create-video-logo-position').select_option('end_card')
                page.locator('#sg-create-sheet-done').click()
                expect(sheet).to_be_hidden()
                expect(logo_trigger).to_be_focused()
                expect(page.locator('#sg-create-logo-status')).to_have_text('Заставка')
                page.reload()
                expect(page.locator('#sg-create-logo-status')).to_have_text('Заставка')
                logo_trigger.click()
                page.locator('#sg-create-video-logo-position').select_option('off')
                page.locator('#sg-create-sheet-done').click()
                expect(sheet).to_be_hidden()
                # Video-first format picker: no secondary cards in the compact
                # state, yet every original format remains reachable.
                for width,height in ((320,740),(360,800),(390,844),(412,915)):
                    page.set_viewport_size({'width':width,'height':height})
                    page.locator('.sg-create-scroll').evaluate("e=>e.scrollTop=0")
                    expect(page.locator('[data-sg-format="post"]')).to_be_hidden()
                    expect(page.locator('#sg-create-all-formats')).to_have_attribute('aria-expanded','false')
                    expect(page.locator('[data-video-length="60"]')).to_be_visible()
                    expect(page.locator('#sg-create-video-image')).to_be_visible()
                    expect(script_trigger).to_be_visible()
                    expect(page.locator('#sg-create-sheet-trigger')).to_have_text('Настройки')
                    if page.locator('[data-sg-format="motion_lite"]').count():
                        expect(page.locator('.sg-create-format-short')).to_be_visible()
                        expect(page.locator('.sg-create-format-full')).to_be_hidden()
                    expect(page.locator('#sg-create-context')).to_be_hidden()
                    expect(page.locator('#sg-create-video-image option[value="gpt-image-2.6"]')).to_have_text('GPT Image 2.6')
                    # A rotating 14px square temporarily has a larger axis-aligned
                    # bounding box. Wait for the closed state before measuring it.
                    page.wait_for_function("""() => {
                      const arrow=document.querySelector('#sg-create-all-formats svg');
                      const m=new DOMMatrix(getComputedStyle(arrow).transform);
                      return Math.abs(m.a-1)<.001 && Math.abs(m.b)<.001;
                    }""", timeout=3000)
                    soft = page.evaluate("""() => {
                      const more=document.querySelector('#sg-create-all-formats');
                      const arrow=more.querySelector('svg');
                      const a=arrow.getBoundingClientRect(), b=more.getBoundingClientRect();
                      const select=getComputedStyle(document.querySelector('#sg-create-video-image'));
                      const group=getComputedStyle(document.querySelector('#sg-create-video-settings'));
                      return {arrowWidth:parseFloat(getComputedStyle(arrow).width),arrowHeight:parseFloat(getComputedStyle(arrow).height),opacity:getComputedStyle(arrow).opacity,
                        x:Math.abs((a.left+a.right-b.left-b.right)/2),y:Math.abs((a.top+a.bottom-b.top-b.bottom)/2),
                        selectAppearance:select.appearance,selectImage:select.backgroundImage,groupRadius:group.borderTopLeftRadius};
                    }""")
                    assert soft['arrowWidth']==14 and soft['arrowHeight']==14 and soft['opacity']=='0.65' and soft['x']<=1 and soft['y']<=1, (width,soft)
                    assert soft['selectAppearance']=='none' and soft['selectImage']!='none' and soft['groupRadius']=='18px', soft
                    for theme in ('light', 'dark'):
                        page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                        picker_style = page.locator('#sg-create-video-image').evaluate("""e=>{
                          const s=getComputedStyle(e);
                          return {image:s.backgroundImage,size:s.backgroundSize,repeat:s.backgroundRepeat};
                        }""")
                        assert picker_style['image']!='none' and picker_style['size']=='14px 14px' and picker_style['repeat']=='no-repeat', (width,theme,picker_style)
                        insets = page.evaluate("""() => {
                          const group=document.querySelector('#sg-create-video-settings').getBoundingClientRect();
                          return [...document.querySelectorAll('.sg-create-duration-label,.sg-create-model-line>span')].map(e=>e.getBoundingClientRect().left-group.left);
                        }""")
                        approved_inset = 12
                        assert len(insets)==2 and all(abs(v-approved_inset)<=1 for v in insets), (width,theme,insets)
                        # Generic route card and button polish must not alter
                        # the owner-approved Create geometry in either theme.
                        assert not page.evaluate("""() => document.body.matches('body[data-growth-design="v4"]:where(:not(:has(.sg-create-screen)))')""")
                    assert page.evaluate("""() => {
                      const picks=document.querySelector('#sg-create-format-picks').getBoundingClientRect();
                      const more=document.querySelector('#sg-create-all-formats').getBoundingClientRect();
                      const model=document.querySelector('#sg-create-video-image');
                      const canvas=document.createElement('canvas').getContext('2d');
                      const style=getComputedStyle(model);
                      canvas.font=style.font;
                      const available=model.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
                      return more.left>=picks.right && Math.abs(more.top-picks.top)<=3 &&
                        [...model.options].every(o=>canvas.measureText(o.text).width<=available+1);
                    }"""), (width,height,'one-line format selector and full model labels')
                    # ResizeObserver and requestAnimationFrame settle the measured
                    # free space. Wait for the layout condition, not a fixed delay.
                    page.wait_for_function("""() => {
                      const action=document.querySelector('#dp-send').getBoundingClientRect();
                      const viewport=document.querySelector('.sg-create-scroll').getBoundingClientRect();
                      return action.top>=viewport.top-1 && action.bottom<=viewport.bottom+1 &&
                        viewport.bottom-action.bottom<=32;
                    }""", timeout=5000)
                    geometry = page.evaluate("""() => {
                      const action=document.querySelector('#dp-send').getBoundingClientRect();
                      const viewport=document.querySelector('.sg-create-scroll').getBoundingClientRect();
                      return {top:action.top,bottom:action.bottom,viewportTop:viewport.top,viewportBottom:viewport.bottom,
                        layoutHeight:document.querySelector('.sg-create-layout').getBoundingClientRect().height,
                        formHeight:document.querySelector('#dp-form').getBoundingClientRect().height};
                    }""")
                    page.screenshot(path=f'/tmp/v4-video-polish-{width}.png')
                    assert geometry['top'] >= geometry['viewportTop']-1 and geometry['bottom'] <= geometry['viewportBottom']+1 and geometry['viewportBottom']-geometry['bottom'] <= 32, (width,height,geometry)
                    page.locator('#sg-create-video-image').focus()
                    assert page.locator('#sg-create-video-image').evaluate("e=>getComputedStyle(e).backgroundImage")!='none'
                    page.locator('#sg-create-video-image').blur()
                    page.locator('#dp-input').focus()
                    expect(page.locator('#dp-input')).to_have_attribute('placeholder','О чём будет видео?')
                    page.locator('#dp-input').blur()
                    expect(page.locator('#dp-input')).to_have_attribute('placeholder','О чём будет видео?')
                    page.locator('#sg-create-all-formats').click()
                    expect(page.locator('[data-sg-format="post"]')).to_be_visible()
                    density = page.locator('#sg-create-format-picks .sg-create-format').evaluate_all("""cards=>cards.filter(e=>!e.hidden).map(e=>{
                      const r=e.getBoundingClientRect(), small=e.querySelector('small');
                      return {height:r.height,width:r.width,descriptionHidden:getComputedStyle(small).display==='none',fits:e.scrollHeight<=e.clientHeight+1 && e.scrollWidth<=e.clientWidth+1};
                    })""")
                    assert len(density)>=6 and all(d['height']>=69.5 and d['width']>=44 and not d['descriptionHidden'] and d['fits'] for d in density), (width,density)
                    page.wait_for_function("""() => {
                      const s=getComputedStyle(document.querySelector('#sg-create-all-formats svg'));
                      return Math.abs(new DOMMatrix(s.transform).a+1)<.01;
                    }""", timeout=3000)
                    if page.locator('[data-sg-format="motion_lite"]').count():
                        expect(page.locator('.sg-create-format-full')).to_be_visible()
                        expect(page.locator('.sg-create-format-short')).to_be_hidden()
                    page.locator('#sg-create-all-formats').click()
                    expect(page.locator('[data-sg-format="post"]')).to_be_hidden()
                page.set_viewport_size({'width':390,'height':844})
                # Native select retains a keyboard focus cue without a thick ring.
                page.locator('#sg-create-video-image').focus()
                focus_style = page.locator('#sg-create-video-image').evaluate("""e => {
                  const s=getComputedStyle(e);
                  return {shadow:s.boxShadow,outline:parseFloat(s.outlineWidth),border:parseFloat(s.borderTopWidth)};
                }""")
                assert focus_style['shadow']=='none' and focus_style['outline']<=1 and focus_style['border']<=1, focus_style
                page.locator('#sg-create-video-image').blur()
                # Current confirmation stays inline and focuses without history.
                page.evaluate("""() => {
                  const root=document.querySelector('.sg-create-dispatch');
                  const msg=document.createElement('div');
                  msg.className='dp-msg bot';
                  const confirm=document.createElement('div');
                  confirm.className='dp-confirm';
                  const actions=document.createElement('div');
                  actions.className='dp-confirm-actions';
                  confirm.append(actions);
                  msg.append(confirm);
                  document.getElementById('dp-feed').appendChild(msg);
                  root.classList.add('has-feed');
                  root.dispatchEvent(new CustomEvent('sg:dispatcher:response'));
                }""")
                expect(page.locator('.dp-confirm:last-child')).to_be_focused(timeout=3500)
                expect(page.locator('#sg-create-result')).to_be_visible()
                page.screenshot(path='/tmp/growth-v4-create.png',full_page=True)
                # The v4 page uses the dispatcher composer; the legacy POST path
                # is exercised via its own real classic form rather than a selector
                # that does not exist in the v4 document.
                page.goto(base+'/create?design=classic')
                # The classic mobile navigation must also dismiss by outside tap.
                classic_more = page.locator('[data-m-more]')
                classic_more.locator('summary').click()
                expect(classic_more).to_have_attribute('open', '')
                page.evaluate("""() => {
                  const outside=document.querySelector('.sg-mobile-shell-head') ||
                    document.querySelector('main');
                  outside.dispatchEvent(new PointerEvent('pointerdown',{
                    bubbles:true,pointerType:'touch',pointerId:33}));
                }""")
                expect(classic_more).not_to_have_attribute('open', '')
                classic_more.locator('summary').click()
                expect(classic_more).to_have_attribute('open', '')
                # Native backdrop of this <details> resolves to the menu element.
                classic_more.evaluate("""menu => menu.dispatchEvent(
                  new PointerEvent('pointerdown',{bubbles:true,pointerType:'touch'}))""")
                expect(classic_more).not_to_have_attribute('open', '')
                page.locator('[name="topic"]').fill('Тест реальной очереди')
                page.locator('form button[type="submit"]').click()
                page.wait_for_url('**/tasks/*')
                assert len(list(db.scalars(select(Task)))) == 1
                page.goto(page.url.split('?')[0]+'?design=v4')
                expect(page.locator('.topbar')).to_be_visible()
                # Real route, real scripts: never replace the server's task
                # board with the deprecated unfiltered async board.
                legacy_requests = []
                def observe_tasks_request(request):
                    if '/v4/data' in request.url:
                        legacy_requests.append(request.url)
                page.on('request', observe_tasks_request)
                try:
                    for width in (320, 360, 390, 1440):
                        page.set_viewport_size({'width':width,'height':844})
                        page.goto(base+'/work?tab=active&q='+quote('Тест реальной очереди'))
                        page.wait_for_load_state('networkidle')
                        board = page.locator('.sg-task-compact[data-sg-work-board]')
                        expect(board).to_be_visible()
                        expect(board.locator('.sg-work-item')).to_have_count(1)
                        expect(board.locator('.sg-work-item')).to_contain_text('Тест реальной очереди')
                        expect(board.locator('input[name="q"]')).to_have_value('Тест реальной очереди')
                        expect(board.locator('.sg-task-filters summary')).to_be_visible()
                        expect(board.locator('.sg-work-toolbar h1')).to_have_text('Задания')
                        expect(board.locator('.sg-work-search input[type="search"]')).to_be_visible()
                        expect(board.locator('.sg-task-search-icon')).to_be_visible()
                        expect(board.locator('.sg-work-tabs a')).to_have_count(4)
                        expect(page.locator('.v4-records,.board-card')).to_have_count(0)
                        for theme in ('light', 'dark'):
                            page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',theme)
                            board.locator('.sg-task-filters summary').click()
                            sheet = board.locator('.sg-task-filter-panel')
                            expect(sheet).to_be_visible()
                            expect(board.locator('dialog.sg-task-modal[open]')).to_be_visible()
                            page.wait_for_function("""() => {
                                const s=document.querySelector('.sg-task-filter-panel');
                                return Math.abs(new DOMMatrixReadOnly(getComputedStyle(s).transform).m42)<1;
                            }""")
                            expect(sheet.locator('select')).to_have_count(0)
                            geometry = sheet.evaluate("""el => {
                                const rect=n=>{const r=n.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,height:r.height}};
                                const options=[...el.querySelectorAll('.sg-task-option span')].map(n=>({ ...rect(n),font:getComputedStyle(n).fontSize }));
                                const period=[...el.querySelectorAll('label:has(input[name=period]) span')].map(rect);
                                return {sheet:rect(el),head:rect(el.querySelector('.sg-task-sheet-head')),handle:rect(el.querySelector('.sg-task-filter-close span')),
                                        footer:rect(el.querySelector('.sg-task-filter-actions')),options,period,viewport:innerHeight,width:innerWidth};
                            }""")
                            assert geometry['sheet']['y'] >= -1, geometry
                            assert geometry['head']['y'] >= geometry['sheet']['y'] - 1, geometry
                            assert geometry['handle']['height'] == 4, geometry
                            assert geometry['footer']['bottom'] <= geometry['viewport'] + 1, geometry
                            assert all(39 <= opt['height'] <= 41 and opt['font'] == '14px' for opt in geometry['options']), geometry
                            assert all(opt['x'] >= -1 and opt['right'] <= width + 1 for opt in geometry['options']), geometry
                            if width >= 360:
                                assert len({round(opt['y']) for opt in geometry['period']}) == 1, geometry
                            expect(sheet.locator('fieldset')).to_have_count(3)
                            expect(board.locator('.sg-task-filter-backdrop')).to_be_visible()
                            video = sheet.locator('label:has(input[name="kind"][value="video"]) span')
                            video.click()
                            expect(sheet.locator('input[name="kind"][value="video"]')).to_be_checked()
                            page.screenshot(path=str(screenshot_dir/f'tasks-reference-sheet-{theme}-{width}.png'),animations='disabled')
                            page.keyboard.press('Escape')
                            expect(sheet).not_to_be_visible()
                            expect(sheet.locator('input[name="kind"][value="all"]')).to_be_checked()
                            page.screenshot(path=str(screenshot_dir/f'tasks-reference-list-{theme}-{width}.png'),animations='disabled')
                        board.locator('.sg-task-filters summary').click()
                        sheet = board.locator('.sg-task-filter-panel')
                        sheet.locator('label:has(input[name="state"][value="queued"]) span').click()
                        sheet.get_by_role('button',name='Показать',exact=True).click()
                        page.wait_for_load_state('networkidle')
                        assert 'state=queued' in page.url
                        expect(board.locator('.sg-work-item')).to_have_count(1)
                        assert board.evaluate("(el)=>!el.closest('details')"), 'task board must not be collapsed'
                        page.reload()
                        page.wait_for_load_state('networkidle')
                        expect(board).to_be_visible()
                        expect(board.locator('.sg-work-item')).to_have_count(1)
                    assert not legacy_requests, 'obsolete tasks data request'
                finally:
                    page.remove_listener('request', observe_tasks_request)
                page.goto(base)
                # Deterministic dispatcher chip uses the real authenticated endpoint.
                chip = page.get_by_role('button', name='Что в работе', exact=True)
                with page.expect_response(lambda r: '/dispatch/messages' in r.url) as response:
                    chip.click()
                assert response.value.status == 200
                expect(page.locator('.dp-msg.bot').first).to_be_visible()
                page.set_viewport_size({'width':390,'height':844})
                page.screenshot(path='/tmp/growth-v4-conversation.png',full_page=True)
                page.evaluate("window.ServGoTheme.setPreference('light')")
                page.locator('#mobileNav summary').click()
                page.locator('#mobileNav [data-sg-theme]').click()
                page.keyboard.press('Escape')
                assert page.locator('body').evaluate("e=>e.classList.contains('dark')")
                page.reload()
                assert page.locator('body').evaluate("e=>e.classList.contains('dark')")
                assert page.get_by_text('Старый дизайн', exact=True).count() == 0
                assert page.locator('#openSearch').count() == 0
                page.goto(base+'?design=classic')
                expect(page.locator('[data-growth-design]')).to_have_count(0)
                expect(page.get_by_text('Новый дизайн', exact=True)).to_be_visible()
                # A populated paid-video approval, without running any provider.
                from app.content.whiteboard.contracts import WhiteboardRequest
                from app.content.whiteboard.runtime import configured_models
                from app.content.whiteboard.jobs import queue_job
                video=queue_job(db,WhiteboardRequest(product_id=product.id,
                    topic='Почему сенсорный экран телефона перестаёт слушаться пальцев, когда руки мокрые',
                    duration_seconds=60,scenes=6,call_to_action='Подпишитесь на канал'),
                    configured_models(Settings(_env_file=None,whiteboard_storyboard_model="fixture/story",whiteboard_image_model="gemini-3.1-flash-image",whiteboard_speech_model="fixture/speech",whiteboard_regions_model="fixture/regions")),max_api_calls=34,visual_review=True,image_provider='claudehub')
                page.evaluate("localStorage.setItem('servgo-desktop-theme','light')")
                # ServGo Air creation: real form, company-scoped picker, safe mobile layout.
                for width in (360,390,430,1440):
                    page.set_viewport_size({'width':width,'height':844})
                    response=page.goto(base+'/whiteboard?design=v4')
                    assert response.status==200
                    expect(page.locator('.wb-create-head')).to_be_visible()
                    expect(page.locator('#main>.route-page-head')).to_be_hidden()
                    warning=page.locator('.wb-create .sg-warning')
                    if warning.count():
                        contrast=warning.evaluate("""e=>{
                          const values=s=>(s.match(/[\\d.]+/g)||[]).slice(0,3).map(x=>Number(x)/255);
                          const lum=s=>values(s).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
                            .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
                          const fg=lum(getComputedStyle(e).color),bg=lum(getComputedStyle(e).backgroundColor);
                          return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
                        }""")
                        assert contrast>=4.5,contrast
                    expect(page.locator('#wb-create-form [name="topic"]')).to_be_visible()
                    expect(page.locator('#wb-create-form [name="duration_seconds"]')).to_be_visible()
                    expect(page.locator('#wb-create-form button[type="submit"]')).to_be_visible()
                    if width <= 780:
                        page.locator('#wb-suggest-btn').click()
                        picker = page.locator('#wb-topic-dialog')
                        expect(picker).to_be_visible()
                        close_button=page.locator('#wb-topic-close')
                        assert close_button.evaluate("e=>getComputedStyle(e).whiteSpace")=='nowrap'
                        assert close_button.evaluate("e=>e.scrollHeight<=e.clientHeight+1")
                        rect = picker.bounding_box()
                        assert rect and rect['x']>=0 and rect['x']+rect['width']<=width+1,(width,rect)
                        page.screenshot(path=f'/tmp/v4-simple-video-topic-{width}.png',full_page=True,animations='disabled')
                        page.locator('#wb-topic-close').click()
                        expect(picker).to_be_hidden()
                        page.evaluate('scrollTo(0,0)')
                        action=page.locator('#wb-create-form button[type="submit"]').bounding_box()
                        mobile_nav=page.locator('#mobileNav').bounding_box()
                        assert action and mobile_nav and action['y']+action['height']<=mobile_nav['y']+1,(width,action,mobile_nav)
                        assert page.locator('.wb-more-grid summary').count()==2
                        duration=page.locator('.wb-create-settings>.sg-field').nth(0).bounding_box()
                        cta=page.locator('.wb-create-settings>.sg-field').nth(1).bounding_box()
                        assert duration and cta and abs(duration['y']-cta['y'])<8,(width,duration,cta)
                        assert cta['x']>duration['x']+duration['width']-2,(width,duration,cta)
                        history=page.locator('.wb-library-head').bounding_box()
                        assert history and history['y']<mobile_nav['y'],(width,history,mobile_nav)
                    page.screenshot(path=f'/tmp/v4-simple-video-create-{width}.png',
                                    full_page=True,animations='disabled')
                    overflow=page.evaluate("""() => ({
                      width: innerWidth, scroll: document.documentElement.scrollWidth,
                      offenders: [...document.querySelectorAll('body *')].filter(el => {
                        const r=el.getBoundingClientRect();
                        return r.width>0 && (r.right>innerWidth+1 || r.left< -1) &&
                          getComputedStyle(el).position !== 'fixed';
                      }).slice(0,16).map(el => ({
                        tag:el.tagName,class:el.className?.baseVal||el.className,
                        width:Math.round(el.getBoundingClientRect().width),
                        right:Math.round(el.getBoundingClientRect().right)
                      }))
                    })""")
                    assert overflow['scroll']<=overflow['width'],overflow
                page.set_viewport_size({'width':390,'height':844})
                page.goto(base+'/whiteboard?design=v4')
                page.evaluate("window.ServGoTheme.setPreference('dark')")
                theme_colors=page.locator('.wb-create-actions>.btn.primary').evaluate("""button=>{
                  const probe=document.createElement('span');
                  probe.style.color='var(--s-accent-ink)';
                  button.append(probe);
                  const expected=getComputedStyle(probe).color;
                  probe.remove();
                  return {actual:getComputedStyle(button).color,expected};
                }""")
                assert theme_colors['actual']==theme_colors['expected'],theme_colors
                page.evaluate("window.ServGoTheme.setPreference('light')")
                for width in (360,390,1440):
                    page.set_viewport_size({'width':width,'height':844})
                    page.goto(base+'/whiteboard/'+str(video.id)+'?design=v4')
                    expect(page.locator('.wb-approval')).to_be_visible()
                    consent=page.locator('input[name="confirmed"]')
                    expect(consent).not_to_be_checked()
                    assert consent.evaluate('e=>e.required')
                    box=consent.bounding_box()
                    assert box['width']<=24 and box['height']<=24,box
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    expect(page.locator('.wb-cost')).to_contain_text('Точная стоимость')
                    nav=page.locator('#mobileNav').bounding_box()
                    before=page.locator('.wb-actions .btn.primary').bounding_box()
                    if width <= 780:
                        assert before and before['y']+before['height']<=nav['y']+1,(width,before,nav)
                    page.locator('.wb-actions .btn.primary').scroll_into_view_if_needed()
                    bounds=page.locator('.wb-actions .btn.primary').bounding_box()
                    if nav: assert bounds['y']+bounds['height']<=nav['y'],(bounds,nav)
                    consent.check()
                    expect(consent).to_be_checked()
                    page.evaluate('scrollTo(0,0)')
                    page.screenshot(path=f'/tmp/v4-video-approval-{width}.png',full_page=True,animations='disabled')
                page.set_viewport_size({'width':390,'height':844})
                page.evaluate("window.ServGoTheme.setPreference('dark')")
                assert page.locator('body').evaluate("e=>e.classList.contains('dark')")
                assert page.locator('.wb-heading h2').evaluate(
                    "e=>{const c=getComputedStyle(e).color;return c!=='rgb(27, 45, 66)' && c!=='rgb(0, 0, 0)' }")
                page.screenshot(path='/tmp/v4-video-approval-dark.png',full_page=True,animations='disabled')
                from app.models.domain import TaskStatus
                page.set_viewport_size({'width':390,'height':844})
                for status in (TaskStatus.QUEUED,TaskStatus.RUNNING,TaskStatus.FAILED,TaskStatus.CANCELLED,TaskStatus.COMPLETED):
                    video.status=status;db.commit()
                    page.goto(base+'/whiteboard/'+str(video.id))
                    expect(page.locator('.wb-job')).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),status
                    if status == TaskStatus.COMPLETED:
                        expect(page.locator('.wb-result-player video')).to_be_visible()
                        expect(page.locator('.wb-downloads a')).to_have_count(4)
                        expect(page.locator('.wb-result-technical')).to_be_visible()
                        expect(page.locator('.sg-task-return')).to_have_text('К заданиям')
                        assert page.locator('.sg-task-return').evaluate('e=>e.href') == base+'/work'
                        mp4=page.locator('.wb-downloads a.primary')
                        expect(mp4).to_have_text('Скачать MP4')
                        expect(mp4).to_have_attribute('download','')
                        assert mp4.evaluate('e=>e.href') == base+'/whiteboard/'+str(video.id)+'/files/video.mp4?download=true'
                        player=page.locator('.wb-result-player').bounding_box()
                        downloads=page.locator('.wb-downloads').bounding_box()
                        nav=page.locator('#mobileNav').bounding_box()
                        if nav:
                            assert player and player['y']+player['height']<nav['y'],(player,nav)
                            assert downloads and downloads['y']+downloads['height']<nav['y'],(downloads,nav)
                        page.screenshot(path='/tmp/v4-simple-video-result-390.png',
                                        full_page=True,animations='disabled')
                    page.screenshot(path=f'/tmp/v4-video-{status.value}.png',full_page=True,animations='disabled')
                # Regression for the reported motion-video result, using an isolated
                # completed fixture (no provider calls or paid generation).
                motion=queue_job(db,WhiteboardRequest(product_id=product.id,
                    topic='Почему на проводах есть ферритовый фильтр',
                    duration_seconds=60,scenes=6,visual_style='motion_lite'),
                    configured_models(Settings(_env_file=None,whiteboard_storyboard_model="fixture/story",whiteboard_image_model="gemini-3.1-flash-image",whiteboard_speech_model="fixture/speech",whiteboard_regions_model="fixture/regions")),max_api_calls=34,visual_review=True,image_provider='claudehub')
                motion.status=TaskStatus.COMPLETED
                db.commit()
                motion_url=base+'/whiteboard/'+str(motion.id)
                for mode in ('dark','light'):
                    for width in (360,390,1440):
                        page.set_viewport_size({'width':width,'height':844})
                        page.goto(motion_url+'?design=v4')
                        page.evaluate('(mode)=>window.ServGoTheme.setPreference(mode)',mode)
                        expect(page.locator('.wb-eyebrow')).to_have_text('Анимационное видео')
                        back=page.locator('.sg-task-return')
                        download=page.locator('.wb-downloads a.primary')
                        expect(back).to_have_text('К заданиям')
                        assert back.evaluate('e=>e.href') == base+'/work'
                        expect(download).to_have_text('Скачать MP4')
                        assert download.evaluate('e=>e.href') == motion_url+'/files/video.mp4?download=true'
                        expect(download).to_have_attribute('download','')
                        for control in (back,download):
                            assert control.evaluate("e=>['none','normal','\"\"'].includes(getComputedStyle(e,'::after').content)")
                            assert control.bounding_box()['height']>=44
                        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                        if width == 390:
                            page.screenshot(path=f'/tmp/v4-video-motion-result-{mode}.png',full_page=True,animations='disabled')
                        technical=page.locator('.wb-result-technical')
                        technical.locator('summary').click()
                        expect(technical).to_have_attribute('open','')
                        technical.locator('summary').click()
                        expect(technical).not_to_have_attribute('open','')
                page.locator('.sg-task-return').click()
                expect(page).to_have_url(re.compile(re.escape(base+'/work')+r'(?:\?.*)?$'))
                # Persist a long history, matching the populated production screen.
                from app.dispatcher import service
                conversation=service.open_conversation(db,product.id,'local-owner')
                for i in range(30):
                    service._add(db,conversation,role='assistant',text='Проверка длинной истории',blocks=[
                        {'type':'text','text':f'Результат {i+1}. Проверка длинного диалога.'},
                        {'type':'links','items':[{'label':'Не удалось подготовить материал — проверьте задание','href':f'/studio/products/{product.id}/work'} for _ in range(5)]}])
                db.commit()
                page.evaluate("localStorage.setItem('servgo-desktop-theme','light')")
                for width,height in [(320,640),(360,740),(390,780),(412,820),(390,400),(1440,900)]:
                    page.set_viewport_size({'width':width,'height':height})
                    page.goto(base+'?design=v4')
                    expect(page.locator('.dp-msg').last).to_be_visible()
                    page.locator('#dp-input').fill('Черновик сохраняется при изменении окна')
                    page.wait_for_function("()=>{const e=document.querySelector('#dp-feed');return e.scrollHeight-e.clientHeight-e.scrollTop<3}")
                    page.screenshot(path=f'/tmp/v4-history-{width}-{height}.png',animations='disabled')
                    metrics=page.evaluate("""()=>{
                      const rect=s=>document.querySelector(s).getBoundingClientRect();
                      const feed=rect('#dp-feed'),form=rect('#dp-form'),dock=rect('.command-dock'),nav=rect('#mobileNav'),top=rect('.topbar'),crumbs=rect('.topbar .crumbs'),actions=rect('.topbar .top-actions');
                      const el=document.querySelector('#dp-feed');
                      return {feedTop:feed.top,feedBottom:feed.bottom,formTop:form.top,dockBottom:dock.bottom,navTop:nav.height?nav.top:innerHeight,
                        mainStyle:getComputedStyle(document.querySelector('#main')).padding,rootStyle:getComputedStyle(document.querySelector('.dp-home')).padding,rootMargin:getComputedStyle(document.querySelector('.dp-home')).margin,headerBottom:top.bottom,floatingBottom:Math.max(crumbs.bottom,actions.bottom),overflow:document.documentElement.scrollWidth>innerWidth,scrollable:el.scrollHeight>el.clientHeight};
                    }""")
                    assert metrics['scrollable'] and not metrics['overflow'],metrics
                    if width <= 780:
                        assert metrics['feedTop']>=metrics['floatingBottom']-1,metrics
                        assert metrics['feedBottom']<=metrics['formTop']+1,metrics
                        assert metrics['feedBottom']>metrics['feedTop'],metrics
                    else:
                        assert 0<=metrics['feedTop']<=metrics['floatingBottom']-32,metrics
                        assert metrics['feedBottom']<=metrics['dockBottom']+1,metrics
                    assert metrics['formTop']>=metrics['feedTop'],metrics
                    assert metrics['dockBottom']<=metrics['navTop']+1,metrics
                    page.locator('#dp-feed').evaluate('e=>e.scrollTop=0')
                    assert page.locator('#dp-feed').evaluate('e=>e.scrollTop')==0
                    expect(page.locator('#dp-input')).to_have_value('Черновик сохраняется при изменении окна')
                assert not errors, errors
                check_reported_mobile_layouts(browser, origin, db, screenshot_dir)
                check_vk_video_access_screen(browser, origin, db, screenshot_dir)
                check_create_permission_hint(browser, base)
                check_studio_polling_keeps_mobile_menus(browser, origin, db, Path(database_dir.name))
                browser.close()
                print('PASS: 32 live page layouts + 3 global pages, queue creation, real dispatcher, theme persistence, legacy entry and new UI without migration/search controls, 30-message history at 6 viewport sizes; no JS errors')
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            sock.close()
            app.dependency_overrides.clear()
            app.dependency_overrides.update(original)
    engine.dispose()
    database_dir.cleanup()


if __name__ == '__main__':
    main()
