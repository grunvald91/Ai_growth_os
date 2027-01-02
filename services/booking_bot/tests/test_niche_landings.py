"""Каждый лендинг ниши рендерится: YAML-данные согласованы с шаблоном niche.html."""
import os
os.environ.setdefault('BOT_TOKEN', '123:test')
os.environ.setdefault('DATABASE_URL', 'sqlite+aiosqlite:///:memory:')

import unittest
from aiohttp.test_utils import TestClient, TestServer

from webapp.server import create_webapp
from webapp.niches import list_niches


class NicheLandingsRenderTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_niche_renders(self):
        async with TestClient(TestServer(create_webapp())) as client:
            for slug in list_niches():
                res = await client.get(f'/{slug}')
                self.assertEqual(res.status, 200, f'/{slug}')

    async def test_offer_is_single_source_for_prices(self):
        """Цены берутся из _offer.yaml: старые 9 900 ₽ нигде не остаются."""
        async with TestClient(TestServer(create_webapp())) as client:
            for slug in list_niches():
                html = await (await client.get(f'/{slug}')).text()
                self.assertNotIn('9 900', html, slug)
                self.assertNotIn('[[', html, slug)
                self.assertIn('990', html, slug)
                self.assertIn('Свободно 3 из 3', html, slug)

    async def test_no_overclaimed_promises(self):
        async with TestClient(TestServer(create_webapp())) as client:
            for slug in list_niches():
                html = await (await client.get(f'/{slug}')).text()
                self.assertNotIn('нескольких соцсет', html, slug)
                self.assertNotIn('обхода блокировок', html, slug)

    async def test_forbidden_words_absent(self):
        banned = ('no-show', 'b17', 'yclients', 'dikidi', 'remonline')
        async with TestClient(TestServer(create_webapp())) as client:
            for path in ['/'] + [f'/{s}' for s in list_niches()] + ['/roadmap']:
                html = (await (await client.get(path)).text()).lower()
                for word in banned:
                    self.assertNotIn(word, html, f'{word} on {path}')

    async def test_root_landing_has_new_offer_and_calculator(self):
        async with TestClient(TestServer(create_webapp())) as client:
            res = await client.get('/')
            self.assertEqual(res.status, 200)
            html = await res.text()
            self.assertIn('Ваша клиентская база стоит', html)
            self.assertIn('data-base-calc', html)
            self.assertNotIn('9 900', html)
            self.assertNotIn('1 490', html)
            self.assertIn('2\u00a0990', html)

    async def test_promo_two_versions_and_campaign_navigation(self):
        from html import unescape
        from urllib.parse import urlsplit, parse_qs
        import re
        headers = {"Host": "promo.servgo.ru"}
        async with TestClient(TestServer(create_webapp())) as client:
            response = await client.get("/?utm_source=fixture&exp=test&secret=ignore", headers=headers)
            self.assertEqual(response.status, 200)
            html = await response.text()
            self.assertIn('Ваш бизнес. <em>На новый уровень.</em>', html)
            self.assertIn('data-connect-form', html)
            def link(markup, marker):
                return unescape(re.search(marker + r' href="([^"]+)"', markup).group(1))
            story_url = link(html, 'data-promo-version="presentation"')
            self.assertEqual(urlsplit(story_url).path, "/presentation")
            self.assertEqual(parse_qs(urlsplit(story_url).query), {"utm_source": ["fixture"], "exp": ["test"]})
            story = await client.get(story_url, headers=headers)
            self.assertEqual(story.status, 200)
            story_html = await story.text()
            self.assertIn('У роста<br>есть <em>адрес.</em>', story_html)
            self.assertIn('/static/promo-story-v1/chapters.js', story_html)
            self.assertIn('rel="canonical" href="https://promo.servgo.ru/presentation"', story_html)
            self.assertNotIn('platform-request.html', story_html)
            self.assertNotIn('/lead.js', story_html)
            detail = link(story_html, 'data-promo-version="details"')
            connect = link(story_html, 'data-promo-connect')
            self.assertEqual(urlsplit(detail).path, "/")
            self.assertEqual(parse_qs(urlsplit(detail).query), {"utm_source": ["fixture"], "exp": ["test"]})
            self.assertEqual(urlsplit(connect).fragment, "launch")
            self.assertEqual(parse_qs(urlsplit(connect).query)["promo_connect"], ["1"])
            detail_html = await (await client.get(connect, headers=headers)).text()
            self.assertIn('data-promo-open-connect', detail_html)
            self.assertIn('data-connect-form', detail_html)
            self.assertEqual((await client.get("/presentation")).status, 404)
            generic_html = await (await client.get("/?promo_connect=1")).text()
            self.assertNotIn('data-promo-version="presentation"', generic_html)
            self.assertNotIn('data-promo-open-connect', generic_html)
            for asset, mime in (
                ("beat-m-0.webp", "image/webp"),
                ("beat-m-01.mp4", "video/mp4"),
                ("beat-d-01.mp4", "video/mp4"),
                ("onest-cyr.woff2", "font/woff2"),
            ):
                asset_response = await client.get("/static/promo-story-v1/assets/" + asset, headers=headers)
                self.assertEqual(asset_response.status, 200, asset)
                self.assertEqual(asset_response.content_type, mime, asset)
                self.assertTrue(await asset_response.read(), asset)

    async def test_premium_home_preserves_functional_contracts(self):
        async with TestClient(TestServer(create_webapp())) as client:
            response = await client.get('/')
            self.assertEqual(response.status, 200)
            html = await response.text()
            for marker in (
                'class="promo-premium"', 'class="premium-hero"',
                'data-story-voice-act', 'class="story-voice-board"',
                'id="growth"', 'class="growth-orbit"', 'AI-команда',
                'Ваш бизнес. <em>На новый уровень.</em>',
                'id="studio"', 'id="management"', 'Концептуальная схема платформы',
                '/static/vendor/scrollcraft/scrollcraft.js',
                '/static/js/promo-scroll-story.js',
                'data-open-connect-form', 'data-connect-intent="free_seat"',
                'data-connect-form', 'data-base-calc-total',
                'data-base-calc-formula', 'id="segments"', 'id="offer"',
                'id="today"', 'href="/roadmap"',
                'rel="canonical" href="https://promo.servgo.ru/"',
            ):
                self.assertIn(marker, html)
            self.assertEqual(html.count('/static/promo/voice-booking.mp4'), 1)
            self.assertLess(html.index('id="growth"'), html.index('id="studio"'))
            self.assertLess(html.index('id="studio"'), html.index('id="how"'))
            self.assertIn('регулярный режим дорабатывается', html)
            css = await client.get('/static/css/promo-premium.css')
            self.assertEqual(css.status, 200)
            self.assertEqual(css.content_type, 'text/css')
            self.assertIn('prefers-color-scheme:dark', await css.text())
            for slug in list_niches():
                niche_html = await (await client.get(f'/{slug}')).text()
                self.assertNotIn('/static/css/promo-premium.css', niche_html, slug)

    async def test_voice_booking_promo_scope_and_playback(self):
        async with TestClient(TestServer(create_webapp())) as client:
            for path in ['/'] + [f'/{s}' for s in list_niches()]:
                res = await client.get(path)
                self.assertEqual(res.status, 200, path)
                html = await res.text()
                enabled = path in ('/', '/beauty')
                self.assertEqual('/static/promo/voice-booking.mp4' in html, enabled, path)
                self.assertEqual('/static/css/voice-booking-promo.css' in html, enabled, path)
                if enabled:
                    self.assertIn('controls playsinline preload="none"', html)
                    self.assertIn('poster="/static/promo/voice-booking.webp"', html)
                    self.assertEqual(html.count('/static/promo/voice-booking.mp4'), 1)

    async def test_voice_booking_media_is_available(self):
        async with TestClient(TestServer(create_webapp())) as client:
            for path, mime in [
                ('/static/promo/voice-booking.mp4', 'video/mp4'),
                ('/static/promo/voice-booking.webp', 'image/webp'),
            ]:
                res = await client.get(path)
                self.assertEqual(res.status, 200, path)
                self.assertEqual(res.content_type, mime, path)
                self.assertGreater(len(await res.read()), 0, path)

    async def test_roadmap_page_renders_with_counts(self):
        async with TestClient(TestServer(create_webapp())) as client:
            res = await client.get('/roadmap')
            self.assertEqual(res.status, 200)
            html = await res.text()
            self.assertIn('Куда движется ServGo', html)
            self.assertEqual(html.count('class="card"'), 24)
            self.assertIn('Работает', html)

    async def test_roadmap_in_sitemap(self):
        async with TestClient(TestServer(create_webapp())) as client:
            xml = await (await client.get('/sitemap.xml')).text()
            self.assertIn('https://promo.servgo.ru/roadmap', xml)


class LandingLeadTagTest(unittest.TestCase):
    def test_free_seat_and_niche_reach_the_message(self):
        from webapp.server import (
            format_landing_request_message, landing_request_tag, validate_landing_request_payload,
        )
        payload = validate_landing_request_payload({
            'name': 'Анна', 'phone': '+7 900 000-00-00', 'niche': 'beauty', 'intent': 'free_seat',
        })
        self.assertEqual(payload['niche'], 'Салоны красоты')
        self.assertEqual(landing_request_tag(payload), '[Бесплатное место · Салоны красоты]')
        message = format_landing_request_message(payload)
        self.assertIn('занять бесплатное место', message)
        self.assertIn('Ниша: Салоны красоты', message)

    def test_unknown_niche_and_intent_are_dropped(self):
        from webapp.server import landing_request_tag, validate_landing_request_payload
        payload = validate_landing_request_payload({
            'name': 'Анна', 'email': 'a@b.ru', 'niche': '../etc', 'intent': 'hack',
        })
        self.assertEqual(payload['niche'], '')
        self.assertEqual(payload['intent'], '')
        self.assertEqual(landing_request_tag(payload), '')

    def test_other_niche(self):
        from webapp.server import validate_landing_request_payload
        payload = validate_landing_request_payload({'name': 'Анна', 'email': 'a@b.ru', 'niche': 'other'})
        self.assertEqual(payload['niche'], 'Другое')


class OfferLoaderTest(unittest.TestCase):
    def test_money_formatting_and_counters(self):
        from webapp.niches import get_offer
        offer = get_offer('beauty')
        self.assertEqual(offer['entry_price_text'], '990\u00a0₽')
        self.assertEqual(offer['studio_price_text'], '2\u00a0990\u00a0₽')
        self.assertEqual(offer['seats_left'], 3)
        self.assertEqual(offer['studio_free_left'], 1)


if __name__ == '__main__':
    unittest.main()
