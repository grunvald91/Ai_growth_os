"""Owner/API -> persistent worker -> real synthetic MP4; no live provider calls."""
import asyncio
import hashlib
import io
import json
import subprocess
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api import whiteboard as api
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import (CallLedger, approve_job, cancel_job, digest,
    job_directory, owner_task, queue_job, records, resume_job)
from app.content.whiteboard.pipeline import WhiteboardPipeline
from app.content.whiteboard.render import MarkerSweepRenderer
from app.content.whiteboard.runtime import ReadinessError, SingleCallStoryboardLLM, configured_models, preflight
from app.content.whiteboard.worker import recover_interrupted_jobs, run_whiteboard_once
from app.content.whiteboard.checkpoints import _Lock
from app.core.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.llm.schemas import LLMRequest, LLMMessage
from app.main import app
from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Product, Task, TaskStatus
from app.privacy import PrivacyGateway
from test_whiteboard import FakePlanner, FakeRegions, FakeSpeech, FakeRenderer


@pytest.fixture
def environment(tmp_path):
    engine = create_engine('sqlite+pysqlite:///' + str(tmp_path / 'jobs.db'), connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    settings = Settings(_env_file=None, products_root=tmp_path / 'products', app_env='production',
        studio_admin_username='owner', studio_admin_password='test-owner-password', studio_public_origin='https://studio.test',
        xai_api_key='text-test-key', openrouter_api_key='media-test-key',
        whiteboard_storyboard_model='kimi-2.7', whiteboard_image_model='google/image',
        whiteboard_speech_model='google/tts', whiteboard_regions_model='google/vision', whiteboard_voice='Kore')
    with factory() as db:
        product = Product(name='ServGo', slug='whiteboard-jobs')
        other = Product(name='Other company', slug='other-jobs')
        db.add_all([product, other]); db.commit()
    def dependency():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = dependency
    app.dependency_overrides[get_settings] = lambda: settings
    yield factory, settings, product.id, other.id
    app.dependency_overrides.clear()
    engine.dispose()


def client():
    browser = TestClient(app, headers={'Origin': 'https://studio.test'})
    browser.auth = ('owner', 'test-owner-password')
    return browser


def new_job(environment, *, maximum=14):
    factory, settings, product_id, _ = environment
    with factory() as db:
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='Kore'),
                         configured_models(settings), max_api_calls=maximum)
        return task.id


def approve(environment, task_id):
    factory, _, product_id, _ = environment
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        source, _, _, _ = records(db, task)
        approve_job(db, product_id, task_id, request_digest=digest(source.content), confirmed=True, decided_by='owner')


async def ready(*args):
    return {'ready': True}


def fake_factory(settings, payload, store):
    class ImageProvider:
        async def generate(self, *args):
            image = Image.new('RGB', (180, 320), 'white'); draw = ImageDraw.Draw(image)
            draw.rectangle((4, 8, 71, 127), fill='red'); draw.rectangle((92, 8, 161, 143), fill='blue')
            output = io.BytesIO(); image.save(output, format='PNG'); return output.getvalue()
    return WhiteboardPipeline(storyboard=FakePlanner(), images=ImageProvider(), speech=FakeSpeech(),
                              regions=FakeRegions(), renderer=FakeRenderer(), sanitizer=PrivacyGateway(), checkpoints=store)


def test_simple_video_creation_uses_servgo_ui_without_changing_payload_contract():
    # No paid provider calls and no database are needed to render the creation UI.
    html = api.creation_form(uuid4(), fields={
        'topic': '<Тема & видео>', 'source_script': 'Мой сценарий', 'duration_seconds': '60',
        'visual_review': 'once', 'max_api_calls': 'auto'
    }, durations={})
    assert 'class="sg-surface wb-create wb-screen"' in html
    assert 'id="wb-create-title">Простое видео' in html
    assert 'id="wb-create-form"' in html and 'id="wb-suggest-btn"' in html
    assert '<Тема & видео>' not in html and '&lt;Тема &amp; видео&gt;' in html
    assert 'name="duration_seconds"' in html and '<option value="60" selected>' in html
    assert html.index('wb-create-question') < html.index('wb-more-grid')
    assert 'class="wb-topic-top"' in html
    assert 'class="wb-specs wb-pipeline"' in html and 'wb-duration-more' in html
    for name in ('topic', 'source_script', 'background_notes', 'reference_materials',
                 'science_mode', 'duration_seconds', 'call_to_action', 'profile',
                 'visual_review', 'max_api_calls', 'wb_topic_choice',
                 'wb_paid_start', 'wb_paid_consent'):
        assert f'name="{name}"' in html, name
    assert 'id="wb-topic-dialog"' in html
    assert 'Продолжить к подтверждению' in html
    assert 'Без платного запуска до вашего согласия.' in html
    assert 'value="robust"' in html and 'Автозавершение' in html


@pytest.mark.parametrize(('style', 'label'), [('whiteboard_marker', 'Простое видео'),
                                           ('motion_lite', 'Анимационное видео')])
def test_video_result_prioritizes_player_and_preserves_downloads(style, label):
    task_id = uuid4()
    product_id = uuid4()
    state = {
        'task_id': str(task_id), 'status': 'completed',
        'request': {'topic': 'Физика в жизни', 'scenes': 3, 'visual_style': style}, 'calls': 14,
        'max_api_calls': 19, 'progress_total': 14, 'progress_done': 14,
        'stage': 'completed',
    }
    html = api.job_html(state, product_id)
    base = f'/studio/products/{product_id}/whiteboard/{task_id}'
    assert 'class="sg-surface wb-job wb-result"' in html
    assert 'class="wb-result-player"' in html
    assert '<video controls' in html and f'{base}/files/video.mp4' in html
    assert f'{base}/files/video.vtt' in html
    assert html.index('wb-result-player') < html.index('wb-result-technical')
    assert 'class="wb-downloads"' in html
    assert f'<p class="wb-eyebrow">{label}</p>' in html
    assert f'href="{base}/files/video.mp4?download=true" download>Скачать MP4</a>' in html
    assert 'class="wb-result-meta"' in html
    assert html.index('wb-result-meta') < html.index('wb-result-player')
    for name in ('video.mp4', 'video.srt', 'video.png', 'video.json'):
        assert f'{base}/files/{name}?download=true' in html
    assert 'Завершено этапов: 14 из 14' in html
    assert f'action="{base}/repair"' in html
    assert f'href="/studio/products/{product_id}/whiteboard"' in html
    # A completed result must not trigger paid generation without a separate approval.
    assert f'action="{base}/approve"' not in html


def test_queue_immutable_review_dedupes_and_cannot_approve_stale_digest(environment):
    factory, settings, product_id, _ = environment
    first = new_job(environment); second = new_job(environment)
    assert first == second
    with factory() as db:
        task = owner_task(db, product_id, first)
        assert task.status == TaskStatus.WAITING_APPROVAL
        with pytest.raises(ReadinessError):
            approve_job(db, product_id, first, request_digest='0' * 64, confirmed=True, decided_by='owner')
        assert records(db, task)[2].status == 'pending'
        source = records(db, task)[0]; source.content = source.content.replace('онлайн-запись', 'онлайн-оплата')
        db.commit()
        with pytest.raises(ReadinessError):
            records(db, task)


@pytest.mark.asyncio
async def test_approved_job_models_are_scoped_and_do_not_change_shared_settings(environment):
    factory, settings, product_id, _ = environment
    original = configured_models(settings)
    chosen = original.model_copy(update={'image': 'black-forest-labs/flux.2-pro',
        'speech': 'x-ai/grok-voice-tts-1.0', 'regions': 'qwen/qwen3-vl-30b-a3b-instruct'})
    with factory() as db:
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='eve'), chosen)
        task_id = task.id
    approve(environment, task_id)
    async def check(scoped, models, voice):
        assert scoped is not settings and configured_models(scoped) == chosen == models
        assert scoped.whiteboard_voice == voice == 'eve'
        assert scoped.openrouter_api_key == settings.openrouter_api_key
        return {'ready': True}
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=check) == 1
    assert configured_models(settings) == original and settings.whiteboard_voice == 'Kore'
    with factory() as db:
        assert db.get(Task, task_id).status == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_worker_never_picks_unapproved_request(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment)
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready) == 0
    with factory() as db:
        assert owner_task(db, product_id, task_id).status == TaskStatus.WAITING_APPROVAL
        assert list(db.scalars(select(AgentRun))) == []


@pytest.mark.asyncio
async def test_worker_checks_persisted_approval_even_if_task_was_queued(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment)
    with factory() as db:
        db.get(Task, task_id).status = TaskStatus.QUEUED; db.commit()
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        assert task.status == TaskStatus.FAILED
        assert json.loads(records(db, task)[1].content)['calls'] == 0


@pytest.mark.asyncio
async def test_security_policy_preflight_blocks_before_any_model(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment); approve(environment, task_id)
    async def denied(*args): raise ReadinessError('openrouter_security_policy')
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=denied) == 1
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        state = json.loads(records(db, task)[1].content)
        assert task.status == TaskStatus.FAILED and state['calls'] == 0
        assert state['error'] == 'openrouter_security_policy'
        assert list(db.scalars(select(AgentRun))) == []


@pytest.mark.asyncio
async def test_full_owner_interface_worker_and_real_mp4(environment, tmp_path, monkeypatch):
    factory, settings, product_id, other_id = environment
    monkeypatch.setattr(api, 'preflight', ready)
    audio = tmp_path / 'tone.mp3'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-codec:a', 'libmp3lame', str(audio)], check=True)
    def real_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        from app.content.whiteboard.adapters import with_call_to_action
        class Plan(FakePlanner):
            async def plan(self, request):
                return with_call_to_action(await super().plan(request), request)
        pipeline.storyboard = Plan()
        class Speech:
            async def synthesize(self, *args, **kwargs): return audio.read_bytes()
        pipeline.speech = Speech()
        pipeline.renderer = MarkerSweepRenderer(width=180, height=320, fps=8)
        return pipeline
    with client() as browser:
        index = browser.get(f'/studio/products/{product_id}/whiteboard')
        assert index.status_code == 200 and 'Продолжить к подтверждению' in index.text
        response = browser.post(f'/studio/products/{product_id}/whiteboard',
                                data={'topic': 'Как работает онлайн-запись', 'max_api_calls': '14'}, follow_redirects=False)
        assert response.status_code == 303
        url = response.headers['location']; task_id = UUID(url.split('/')[-1])
        review = browser.get(url)
        assert 'Подтвердить и сгенерировать' in review.text
        with factory() as db:
            source = records(db, owner_task(db, product_id, task_id))[0]
            fingerprint = digest(source.content)
        for _ in range(2):
            response = browser.post(url + '/approve', data={'confirmed': 'yes', 'request_digest': fingerprint}, follow_redirects=False)
            assert response.status_code == 303
        assert await run_whiteboard_once(factory, settings, factory=real_factory, readiness=ready) == 1
        assert await run_whiteboard_once(factory, settings, factory=real_factory, readiness=ready) == 0
        page = browser.get(url)
        assert page.status_code == 200 and '<video controls' in page.text
        assert 'class="wb-result-player"' in page.text
        assert 'class="wb-downloads"' in page.text
        assert page.text.index('wb-result-player') < page.text.index('wb-result-technical')
        assert '14 из 14' in page.text and 'Скачать MP4' in page.text
        assert 'Завершено этапов: 15 из 15' in page.text
        assert '/files/video.vtt' in page.text
        download = browser.get(url + '/files/video.mp4')
        assert download.status_code == 200 and b'ftyp' in download.content[:32]
        attachment = browser.get(url + '/files/video.mp4?download=true')
        assert attachment.content == download.content
        assert attachment.headers['content-disposition'] == 'attachment; filename="video.mp4"'
        seek = browser.get(url + '/files/video.mp4', headers={'Range': 'bytes=0-31'})
        assert seek.status_code == 206 and seek.content == download.content[:32]
        subtitles = browser.get(url + '/files/video.vtt')
        assert subtitles.status_code == 200 and subtitles.text.startswith('WEBVTT\n\n')
        assert '00:00:00.000 --> ' in subtitles.text and 'text/vtt' in subtitles.headers['content-type']
        assert browser.get(f'/studio/products/{other_id}/whiteboard/{task_id}/files/video.vtt').status_code == 404
        index = browser.get(f'/studio/products/{product_id}/whiteboard')
        assert 'Видео готово' in index.text and 'Посмотреть видео' in index.text
        assert '/files/video.mp4?download=true' in index.text
        assert browser.get(url + '/files/video.srt').status_code == 200
        assert browser.get(url + '/files/stages').status_code == 404
        assert browser.get(f'/studio/products/{other_id}/whiteboard/{task_id}/files/video.mp4').status_code == 404
        meta = browser.get(url + '/files/video.json').json()
        assert abs(meta['duration_seconds'] - 30) < .1
        assert meta['video_sha256'] == hashlib.sha256(download.content).hexdigest()
        assert meta['content_guard']['status'] == 'passed'
        assert meta['content_guard']['media']['caption_count'] == 7
        redirect = browser.get(f'/studio/products/{product_id}/tasks/{task_id}', follow_redirects=False)
        assert redirect.status_code == 303 and redirect.headers['location'] == url
    with factory() as db:
        assert len(list(db.scalars(select(AgentRun)))) == 14
        assert db.get(Task, task_id).status == TaskStatus.COMPLETED
        assert len(list(db.scalars(select(Artifact).where(Artifact.kind == 'whiteboard_video')))) == 1


@pytest.mark.asyncio
async def test_failed_paid_stage_is_not_retried_when_auto_resume_disabled(environment):
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 0})
    task_id = new_job(environment); approve(environment, task_id)
    calls = []
    def broken_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        class Speech:
            async def synthesize(self, *args, **kwargs):
                calls.append(1); raise TimeoutError('private provider error must not be stored')
        pipeline.speech = Speech(); return pipeline
    await run_whiteboard_once(factory, settings, factory=broken_factory, readiness=ready)
    assert await run_whiteboard_once(factory, settings, factory=broken_factory, readiness=ready) == 0
    assert len(calls) == 1
    with factory() as db:
        task = owner_task(db, product_id, task_id); state = json.loads(records(db, task)[1].content)
        assert task.status == TaskStatus.FAILED and state['calls'] == 4
        assert 'private provider error' not in json.dumps(state)
    manifest = json.loads((job_directory(settings.products_root, product_id, task_id) / 'stages/manifest.json').read_text())
    assert manifest['stages']['scene-00-beat-00-speech']['status'] == 'interrupted_or_failed'


def test_call_ledger_caps_requests_and_cancellation_blocks_next_call(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment); approve(environment, task_id)
    with factory() as db:
        db.get(Task, task_id).status = TaskStatus.RUNNING; db.commit()
    ledger = CallLedger(factory, product_id, task_id)
    for _ in range(14): ledger.finish(ledger.begin('speech'))
    with pytest.raises(ReadinessError, match='call_limit'): ledger.begin('speech')
    with factory() as db: cancel_job(db, product_id, task_id)
    with pytest.raises(ReadinessError, match='cancelled'): ledger.begin('image')


def test_crashed_running_job_is_failed_without_requeue_when_auto_resume_disabled(environment):
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 0})
    task_id = new_job(environment); approve(environment, task_id)
    with factory() as db:
        task = db.get(Task, task_id); task.status = TaskStatus.RUNNING
        task.updated_at = datetime.now(timezone.utc) - timedelta(minutes=3); db.commit()
    recover_interrupted_jobs(factory, settings)
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        assert task.status == TaskStatus.FAILED
        assert json.loads(records(db, task)[1].content)['error'] == 'interrupted'


def test_authenticated_api_cannot_cross_company_or_cross_origin(environment, monkeypatch):
    factory, settings, product_id, other_id = environment
    monkeypatch.setattr(api, 'preflight', ready)
    path = f'/products/{product_id}/whiteboard/jobs'
    with client() as browser:
        assert browser.post(path, json={'topic': 'Тема обучающего ролика'}, headers={'Origin': 'https://evil.test'}).status_code == 403
        created = browser.post(path, json={'topic': 'Тема обучающего ролика'})
        assert created.status_code == 201 and created.json()['status'] == 'waiting_approval'
        task_id = created.json()['task_id']
        assert browser.get(f'/products/{other_id}/whiteboard/jobs/{task_id}').status_code == 404
        bad = browser.post(path + '/' + task_id + '/approve', json={'confirmed': True, 'request_digest': '0' * 64})
        assert bad.status_code == 409
    with TestClient(app) as stranger:
        assert stranger.get(path).status_code == 401
        assert stranger.post(path, json={'topic': 'Тема обучающего ролика'}).status_code == 401


def test_security_policy_visible_in_interface_and_keeps_review_pending(environment, monkeypatch):
    factory, settings, product_id, _ = environment
    async def blocked(*args): raise ReadinessError('openrouter_security_policy')
    monkeypatch.setattr(api, 'preflight', blocked)
    with client() as browser:
        created = browser.post(f'/products/{product_id}/whiteboard/jobs', json={'topic': 'Тема обучающего ролика'}).json()
        url = f'/studio/products/{product_id}/whiteboard/{created["task_id"]}'
        response = browser.post(url + '/approve', data={'confirmed': 'yes', 'request_digest': created['request_digest']})
        assert response.status_code == 503 and 'Access denied by security policy' in response.text
        state = browser.get(f'/products/{product_id}/whiteboard/jobs/{created["task_id"]}').json()
        assert state['calls'] == 0 and state['approval_status'] == 'pending'
        assert settings.openrouter_api_key not in response.text and settings.xai_api_key not in response.text


@pytest.mark.asyncio
async def test_preflight_uses_documented_catalogue_and_rejects_unavailable_voice(environment):
    _, settings, _, _ = environment
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if request.url.path.endswith('/key'): return httpx.Response(200, json={'data': {}})
        return httpx.Response(200, json={'data': [
            {'id': 'google/image'}, {'id': 'google/tts', 'supported_voices': ['Kore']}, {'id': 'google/vision'}]})
    async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', transport=httpx.MockTransport(handler)) as connection:
        assert (await preflight(settings, configured_models(settings), 'Kore', client=connection))['ready']
    assert any('output_modalities=speech' in url for url in seen)
    assert len(seen) == 4


@pytest.mark.asyncio
async def test_preflight_security_policy_sends_only_one_get(environment):
    _, settings, _, _ = environment
    calls = []
    def handler(request):
        calls.append(request); return httpx.Response(403, json={'success': False, 'error': 'Access denied by security policy.'})
    async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', transport=httpx.MockTransport(handler)) as connection:
        with pytest.raises(ReadinessError, match='openrouter_security_policy'):
            await preflight(settings, configured_models(settings), 'Kore', client=connection)
    assert len(calls) == 1 and calls[0].method == 'GET'


@pytest.mark.asyncio
async def test_storyboard_provider_never_repeats_a_post_to_the_same_model(environment):
    _, settings, _, _ = environment
    calls = []
    def handler(request):
        calls.append(json.loads(request.content)['model']); return httpx.Response(500, json={'error': 'temporary'})
    async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/', transport=httpx.MockTransport(handler)) as connection:
        provider = SingleCallStoryboardLLM(settings, client=connection)
        with pytest.raises(httpx.HTTPStatusError):
            await provider.generate(LLMRequest(model='kimi-2.7', messages=[LLMMessage(role='user', content='test')], response_schema={}))
    # One POST per model: the chosen one, then each configured replacement once.
    assert calls == ['kimi-2.7', 'kimi-k3', 'grok-4.7', 'claude-sonnet-5-5']


def test_customer_account_is_limited_to_its_company(environment, tmp_path):
    _, settings, product_id, other_id = environment
    salt = bytes.fromhex('1f' * 16)
    value = hashlib.pbkdf2_hmac('sha256', b'customer-password', salt, 600000).hex()
    accounts = tmp_path / 'accounts.json'
    accounts.write_text(json.dumps({'customer': {'password_hash': 'pbkdf2_sha256$600000$' + salt.hex() + '$' + value,
                                               'product_ids': [str(product_id)]}}))
    settings.studio_users_file = accounts
    with TestClient(app, headers={'Origin': 'https://studio.test'}) as browser:
        browser.auth = ('customer', 'customer-password')
        assert browser.get(f'/products/{product_id}/whiteboard/jobs').status_code == 200
        assert browser.get(f'/products/{other_id}/whiteboard/jobs').status_code == 404
        assert browser.post(f'/products/{other_id}/whiteboard/jobs', json={'topic': 'Объясняющее видео'}).status_code == 404


def test_recovery_does_not_interrupt_a_live_worker_lock(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment); approve(environment, task_id)
    with factory() as db:
        task = db.get(Task, task_id); task.status = TaskStatus.RUNNING
        task.updated_at = datetime.now(timezone.utc) - timedelta(minutes=3); db.commit()
    directory = job_directory(settings.products_root, product_id, task_id)
    directory.mkdir(parents=True)
    with _Lock(directory / 'job.lock'):
        recover_interrupted_jobs(factory, settings)
    with factory() as db:
        assert db.get(Task, task_id).status == TaskStatus.RUNNING


@pytest.mark.asyncio
async def test_cancel_during_one_call_prevents_all_following_calls(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment); approve(environment, task_id)
    def cancel_during_image(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        original = pipeline.images
        class Images:
            async def generate(self, *args):
                with factory() as db: cancel_job(db, product_id, task_id)
                return await original.generate(*args)
        pipeline.images = Images(); return pipeline
    await run_whiteboard_once(factory, settings, factory=cancel_during_image, readiness=ready)
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        assert task.status == TaskStatus.CANCELLED
        state = json.loads(records(db, task)[1].content)
        assert state['calls'] == 2 and state['error'] == 'cancelled'


@pytest.mark.asyncio
async def test_readiness_and_media_use_the_explicit_proxy_with_tls_validation(environment, monkeypatch):
    from app.content.whiteboard.adapters import OpenRouterSpeechProvider
    _, settings, _, _ = environment
    settings.whiteboard_proxy_url = 'http://trusted-proxy.test:8891'
    client_options = []
    actual_client = httpx.AsyncClient
    def handler(request):
        if request.method == 'POST': return httpx.Response(200, content=b'ID3' + b'x' * 200)
        if request.url.path.endswith('/key'): return httpx.Response(200, json={'data': {}})
        return httpx.Response(200, json={'data': [
            {'id': 'google/image'}, {'id': 'google/tts', 'supported_voices': ['Kore']}, {'id': 'google/vision'}]})
    def connection(**kwargs):
        client_options.append(kwargs)
        assert kwargs.pop('proxy') == settings.whiteboard_proxy_url
        assert kwargs.get('verify', True) is True
        return actual_client(**kwargs, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, 'AsyncClient', connection)
    await preflight(settings, configured_models(settings), 'Kore')
    audio = await OpenRouterSpeechProvider(api_key=settings.openrouter_api_key, model='google/tts',
        proxy_url=settings.whiteboard_proxy_url).synthesize('Пример короткой фразы', language='ru', voice='Kore')
    assert audio.startswith(b'ID3') and len(client_options) == 2
    assert all(options['trust_env'] is False and options['follow_redirects'] is False for options in client_options)


@pytest.mark.asyncio
async def test_owner_resumes_failed_job_without_paying_for_completed_stages(environment, monkeypatch):
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 0})
    task_id = new_job(environment, maximum=19); approve(environment, task_id)
    attempts = []
    def flaky_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        working = pipeline.images
        class Images:
            async def generate(self, *args, **kwargs):
                attempts.append(1)
                if len(attempts) == 2:
                    request = httpx.Request('POST', 'https://api.claudehub.fun/v1/images/generations')
                    raise httpx.HTTPStatusError('bad gateway', request=request,
                                                response=httpx.Response(502, request=request, json={'error': {'type': 'api_error'}}))
                return await working.generate(*args, **kwargs)
        pipeline.images = Images(); return pipeline
    await run_whiteboard_once(factory, settings, factory=flaky_factory, readiness=ready)
    url = f'/studio/products/{product_id}/whiteboard/{task_id}'
    with client() as browser:
        page = browser.get(url)
        assert 'HTTP 5xx' in page.text and 'Продолжить с места остановки' in page.text
        assert browser.post(url + '/resume', data={'confirmed': 'no'}, follow_redirects=False).status_code == 409
        assert browser.post(url + '/resume', data={'confirmed': 'yes'}, follow_redirects=False).status_code == 303
        # A second click while queued is rejected: one confirmation, one continuation.
        assert browser.post(url + '/resume', data={'confirmed': 'yes'}, follow_redirects=False).status_code == 409
    assert await run_whiteboard_once(factory, settings, factory=flaky_factory, readiness=ready) == 1
    with factory() as db:
        assert db.get(Task, task_id).status == TaskStatus.COMPLETED
        runs = [r.agent_name for r in db.scalars(select(AgentRun).where(AgentRun.task_id == task_id))]
        assert runs.count('whiteboard_storyboard') == 1
        assert runs.count('whiteboard_image') == 4  # one ready image reused, failed one called again
        resumes = list(db.scalars(select(Approval).where(Approval.action_type == 'whiteboard_resume')))
        assert len(resumes) == 1 and resumes[0].status == 'approved'
        state = json.loads(records(db, owner_task(db, product_id, task_id))[1].content)
        assert 'resume_requested' not in state and state['resumes'] == 1


def _state(factory, product_id, task_id):
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        return task.status, json.loads(records(db, task)[1].content)


def _expire_pause(factory, product_id, task_id):
    with factory() as db:
        _, saved, _, _ = records(db, owner_task(db, product_id, task_id))
        value = json.loads(saved.content)
        value['retry_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        saved.content = json.dumps(value); db.commit()


@pytest.mark.asyncio
async def test_transient_failure_resumes_automatically_after_pause_and_finishes(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment, maximum=19); approve(environment, task_id)
    attempts = []
    def flaky_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        working = pipeline.speech
        class Speech:
            async def synthesize(self, *args, **kwargs):
                attempts.append(1)
                if len(attempts) == 1:
                    raise TimeoutError('private provider error must not be stored')
                return await working.synthesize(*args, **kwargs)
        pipeline.speech = Speech(); return pipeline
    await run_whiteboard_once(factory, settings, factory=flaky_factory, readiness=ready)
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.QUEUED and state['stage'] == 'retry_wait' and state['auto_resumes'] == 1
    assert state['last_error'] == 'generation_failed' and state['errors'][0]['stage'] == 'speech'
    assert state['errors'][0]['exception_type'] == 'TimeoutError'
    assert 'private provider error' not in json.dumps(state)
    log = job_directory(settings.products_root, product_id, task_id) / 'errors.jsonl'
    entry = json.loads(log.read_text().splitlines()[0])
    assert entry['code'] == 'generation_failed' and entry['auto_resume']
    url = f'/studio/products/{product_id}/whiteboard/{task_id}'
    with client() as browser:
        page = browser.get(url).text
        assert 'Автоматическое продолжение 1 из 12' in page and 'Журнал ошибок (1)' in page
    # The pause is respected: nothing runs before retry_at.
    assert await run_whiteboard_once(factory, settings, factory=flaky_factory, readiness=ready) == 0
    assert len(attempts) == 1
    _expire_pause(factory, product_id, task_id)
    assert await run_whiteboard_once(factory, settings, factory=flaky_factory, readiness=ready) == 1
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.COMPLETED and len(state['errors']) == 1 and 'retry_at' not in state
    with factory() as db:
        runs = [r.agent_name for r in db.scalars(select(AgentRun).where(AgentRun.task_id == task_id))]
        assert runs.count('whiteboard_storyboard') == 1  # completed stages are reused, not paid again
        audit = list(db.scalars(select(Approval).where(Approval.action_type == 'whiteboard_auto_resume')))
        assert len(audit) == 1 and audit[0].decided_by == 'policy:auto_resume'


@pytest.mark.asyncio
async def test_auto_resume_stops_after_attempt_limit_and_keeps_every_error(environment):
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 2})
    task_id = new_job(environment, maximum=25); approve(environment, task_id)
    def broken_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        class Speech:
            async def synthesize(self, *args, **kwargs):
                raise TimeoutError('provider timeout')
        pipeline.speech = Speech(); return pipeline
    for _ in range(3):
        _expire_pause(factory, product_id, task_id)
        assert await run_whiteboard_once(factory, settings, factory=broken_factory, readiness=ready) == 1
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.FAILED and state['auto_resumes'] == 2 and len(state['errors']) == 3
    assert state['error'] == 'generation_failed' and state['calls'] == 6
    lines = (job_directory(settings.products_root, product_id, task_id) / 'errors.jsonl').read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[-1])['auto_resume'] is None
    # The owner can still continue manually, which starts a fresh automatic series.
    with factory() as db:
        resume_job(db, product_id, task_id, confirmed=True, decided_by='owner')
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.QUEUED and state['auto_resumes'] == 0


@pytest.mark.asyncio
async def test_spent_calls_need_owner_top_up_and_then_video_finishes(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment, maximum=14); approve(environment, task_id)
    with factory() as db:
        db.get(Task, task_id).status = TaskStatus.RUNNING; db.commit()
    ledger = CallLedger(factory, product_id, task_id)
    for _ in range(14): ledger.finish(ledger.begin('speech'))
    with factory() as db:
        task = owner_task(db, product_id, task_id); task.status = TaskStatus.FAILED
        _, saved, _, _ = records(db, task)
        value = json.loads(saved.content); value.update(stage='failed', error='call_limit', failed_stage='speech')
        saved.content = json.dumps(value); db.commit()
    url = f'/studio/products/{product_id}/whiteboard/{task_id}'
    with client() as browser:
        page = browser.get(url).text
        assert 'Добавить вызовы и доделать видео' in page and 'Продолжить с места остановки' not in page
        assert browser.post(url + '/resume', data={'confirmed': 'yes', 'extra_calls': '99'},
                            follow_redirects=False).status_code == 409
        assert browser.post(url + '/resume', data={'confirmed': 'yes', 'extra_calls': '10'},
                            follow_redirects=False).status_code == 303
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.QUEUED and state['extra_calls'] == 10
    with factory() as db:
        reasons = [a.reason for a in db.scalars(select(Approval).where(Approval.action_type == 'whiteboard_resume'))]
        assert reasons and reasons[0].endswith('+10 calls')
    with factory() as db:
        db.get(Task, task_id).status = TaskStatus.RUNNING; db.commit()
    for _ in range(10): ledger.finish(ledger.begin('speech'))
    with pytest.raises(ReadinessError, match='call_limit'): ledger.begin('speech')



@pytest.mark.parametrize(('extra', 'options', 'default'), [(18, (3, 5, 7), 5), (23, (2,), 2)])
def test_top_up_form_only_offers_remaining_approved_capacity(environment, extra, options, default):
    factory, _, product_id, _ = environment
    task_id = new_job(environment, maximum=14); approve(environment, task_id)
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        task.status = TaskStatus.FAILED
        _, saved, _, _ = records(db, task)
        value = json.loads(saved.content)
        value.update(stage='failed', error='call_limit', failed_stage='regions',
                     extra_calls=extra, calls=14 + extra, attempts_started=14 + extra)
        saved.content = json.dumps(value)
        db.commit()
    url = f'/studio/products/{product_id}/whiteboard/{task_id}'
    with client() as browser:
        page = browser.get(url).text.split('<select name="extra_calls">', 1)[1].split('</select>', 1)[0]
        assert page == ''.join(f'<option value="{n}"{" selected" if n == default else ""}>{n}</option>'
                               for n in options)
        result = browser.post(url + '/resume', data={'confirmed': 'yes', 'extra_calls': str(max(options))},
                              follow_redirects=False)
        assert result.status_code == 303
    _, state = _state(factory, product_id, task_id)
    assert state['extra_calls'] == 25


def test_crashed_running_job_is_requeued_after_pause(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment); approve(environment, task_id)
    with factory() as db:
        task = db.get(Task, task_id); task.status = TaskStatus.RUNNING
        task.updated_at = datetime.now(timezone.utc) - timedelta(minutes=3); db.commit()
    recover_interrupted_jobs(factory, settings)
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.QUEUED and state['last_error'] == 'interrupted' and state['errors'][0]['code'] == 'interrupted'


@pytest.mark.asyncio
async def test_calls_the_provider_never_answered_do_not_use_up_the_confirmed_limit(environment):
    import httpx
    factory, settings, product_id, _ = environment
    task_id = new_job(environment, maximum=19); approve(environment, task_id)
    def outage_factory(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        class Speech:
            async def synthesize(self, *args, **kwargs):
                request = httpx.Request('POST', 'https://provider.example/v1/chat/completions')
                raise httpx.HTTPStatusError('bad gateway', request=request, response=httpx.Response(502, request=request))
        pipeline.speech = Speech(); return pipeline
    await run_whiteboard_once(factory, settings, factory=outage_factory, readiness=ready)
    _, first = _state(factory, product_id, task_id)
    assert first['errors'][0]['http_status'] == 502 and first['errors'][0]['refunded'] is True
    before = first['calls']
    _expire_pause(factory, product_id, task_id)
    await run_whiteboard_once(factory, settings, factory=outage_factory, readiness=ready)
    _, second = _state(factory, product_id, task_id)
    # Every outage attempt gives its call back: the counter does not creep up with each one.
    assert second['calls'] == before and [e['refunded'] for e in second['errors']] == [True, True]


def test_refund_is_applied_once_to_old_failures_and_never_to_billable_ones():
    from app.content.whiteboard.jobs import refund_unanswered
    value = {'calls': 5, 'errors': [
        {'http_status': 502}, {'code': 'storyboard_truncated'}, {'http_status': 502}, {'http_status': 504},
        {'exception_type': 'ReadTimeout'}, {'exception_type': 'ConnectError'}]}
    assert refund_unanswered(value) == 3 and value['calls'] == 2
    assert refund_unanswered(value) == 0 and value['calls'] == 2
    assert refund_unanswered({'calls': 0, 'errors': [{'http_status': 502}]}) == 0



@pytest.mark.asyncio
async def test_catalogue_outage_is_checked_unattended_after_retry_window(environment):
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 2})
    task_id = new_job(environment, maximum=14)
    approve(environment, task_id)
    async def down(*args):
        raise ReadinessError('claudehub_unavailable')
    for attempt in range(4):
        assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=down) == 1
        status, state = _state(factory, product_id, task_id)
        assert status == TaskStatus.QUEUED
        assert state['auto_resumes'] == attempt + 1
        assert state['calls'] == 0
        assert state['retry_at']
        assert state['stage'] == 'retry_wait'
        if attempt >= 2:
            assert state['auto_resume_limit'] == 2
            due = datetime.fromisoformat(state['retry_at'])
            logged = datetime.fromisoformat(state['errors'][-1]['at'])
            assert (due - logged).total_seconds() >= 1799
        _expire_pause(factory, product_id, task_id)
    with client() as browser:
        html = browser.get(f'/studio/products/{product_id}/whiteboard/{task_id}').text
        assert 'Ожидаем восстановления доступа к моделям' in html
        assert 'Проверка не выполняет платных вызовов' in html
    with factory() as db:
        assert not list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id)))
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready) == 1
    status, state = _state(factory, product_id, task_id)
    # The synthetic planner in these tests uses six narration beats (13 calls total).
    assert status == TaskStatus.COMPLETED and state['calls'] == 13
    assert len(state['errors']) == 4


@pytest.mark.asyncio
async def test_permanent_claudehub_access_failure_is_not_retried(environment):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment)
    approve(environment, task_id)
    async def rejected(*args):
        raise ReadinessError('claudehub_rejected')
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=rejected) == 1
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.FAILED and state['error'] == 'claudehub_rejected'
    assert state['calls'] == 0 and not state.get('retry_at')



def test_unattended_headroom_is_explicitly_approved_at_creation(environment):
    factory, settings, product_id, _ = environment
    with factory() as db:
        product = db.get(Product, product_id)
        minimum = api._queue(db, product, api.CreateJob(
            topic='Как работает онлайн-запись', visual_review=False), settings)
        robust = api._queue(db, product, api.CreateJob(
            topic='Как работает онлайн-запись', visual_review=False,
            recovery_budget=True), settings)
        assert minimum.id != robust.id
        _, _, approval_min, request_min = records(db, minimum)
        _, _, approval_robust, request_robust = records(db, robust)
        assert request_min.max_api_calls == 15
        assert request_min.request.quality_policy_version == 2
        assert request_robust.max_api_calls == 20
        assert minimum.status == TaskStatus.WAITING_APPROVAL
        assert robust.status == TaskStatus.WAITING_APPROVAL
        assert approval_min.status == approval_robust.status == 'pending'
    with client() as browser:
        params = {'topic': 'Как работает онлайн-запись', 'duration_seconds': '30',
                  'visual_review': 'off', 'max_api_calls': 'robust'}
        quote = browser.get(f'/studio/products/{product_id}/whiteboard/quote.json',
                            params=params)
        assert quote.status_code == 200
        assert quote.json()['required_calls'] == 15
        assert quote.json()['limit'] == 20


@pytest.mark.asyncio
async def test_due_job_after_twenty_delayed_jobs_is_not_starved(environment):
    factory, settings, product_id, _ = environment
    delayed_ids = []
    for index in range(23):
        with factory() as db:
            task = queue_job(db, WhiteboardRequest(
                product_id=product_id, topic=f'Видео в очереди номер {index}: пример записи',
                voice='Kore'), configured_models(settings), max_api_calls=14)
            source, saved, _, _ = records(db, task)
            approve_job(db, product_id, task.id,
                        request_digest=digest(source.content),
                        confirmed=True, decided_by='owner')
            value = json.loads(saved.content)
            value.update(stage='retry_wait',
                         retry_at=(datetime.now(timezone.utc) + timedelta(hours=4)).isoformat())
            saved.content = json.dumps(value)
            db.commit()
            delayed_ids.append(task.id)
    due_id = new_job(environment)
    approve(environment, due_id)
    assert await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready) == 1
    status, state = _state(factory, product_id, due_id)
    assert status == TaskStatus.COMPLETED, state
    for delayed_id in delayed_ids:
        delayed_status, delayed_state = _state(factory, product_id, delayed_id)
        assert delayed_status == TaskStatus.QUEUED
        assert delayed_state['stage'] == 'retry_wait'


@pytest.mark.asyncio
async def test_fact_check_outage_switches_once_with_separate_ledger_entries(environment, monkeypatch):
    from app.content.whiteboard import worker

    factory, settings, product_id, _ = environment
    with factory() as db:
        task_id = queue_job(
            db, WhiteboardRequest(product_id=product_id, topic='Почему шины накачивают азотом',
                                  science_mode='scientific', voice='Kore'),
            configured_models(settings), max_api_calls=27,
        ).id
    approve(environment, task_id)
    chosen = []

    class Reviewer:
        async def review(self):
            response = httpx.Response(502, request=httpx.Request('POST', 'https://provider.test/completions'))
            response.raise_for_status()

    class Pipeline:
        storyboard = images = speech = regions = None
        science_reviewer = Reviewer()

        async def produce(self, *_args, **_kwargs):
            await self.science_reviewer.review()

    def fake_build(_settings, _payload, _store, *, critic_model, science_model):
        chosen.append(science_model)
        return Pipeline()

    monkeypatch.setattr(worker, 'build_pipeline', fake_build)
    assert await run_whiteboard_once(factory, settings, readiness=ready) == 1
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        _, state, _, payload = records(db, task)
        value = json.loads(state.content)
        assert task.status == TaskStatus.QUEUED
        assert value['errors'][-1]['model'] == payload.models.regions
        value['retry_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        state.content = json.dumps(value)
        db.commit()

    assert await run_whiteboard_once(factory, settings, readiness=ready) == 1
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        _, state, _, payload = records(db, task)
        value = json.loads(state.content)
        assert task.status == TaskStatus.FAILED
        assert value['errors'][-1]['model'] == payload.models.storyboard
        assert value['errors'][-1]['auto_resume'] is None
        assert chosen == [payload.models.regions, payload.models.storyboard]
        runs = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id).order_by(AgentRun.started_at)))
        assert [run.model for run in runs] == chosen
        assert [run.agent_name for run in runs] == ['whiteboard_science_review'] * 2
        assert value['attempts_started'] == 2  # A gateway 502 does not prove no billing.
    assert await run_whiteboard_once(factory, settings, readiness=ready) == 0


def test_legacy_fact_check_gateway_failure_uses_reserve_but_factual_block_does_not(environment):
    from types import SimpleNamespace
    from app.content.whiteboard.jobs import science_review_model

    models = configured_models(environment[1])
    payload = SimpleNamespace(models=models)
    assert models.regions != models.storyboard
    assert science_review_model({'errors': [{'stage': 'image', 'http_status': 502}]}, payload) == models.regions
    assert science_review_model({'errors': [{'stage': 'science_review', 'code': 'science_unsupported'}]}, payload) == models.regions
    assert science_review_model({'errors': [{'stage': 'science_review', 'http_status': 504}]}, payload) == models.storyboard


@pytest.mark.asyncio
@pytest.mark.parametrize('slug', ['servgo', 'another-company'])
async def test_gateway_outages_do_not_use_servgo_generation_pool(environment, slug):
    from app.content.whiteboard.jobs import GuardedStage, budgeted_attempts, outage_attempts, started_attempts

    from app.content.whiteboard.provider_trace import traced_post

    factory, _, product_id, _ = environment
    task_id = new_job(environment)
    approve(environment, task_id)
    with factory() as db:
        db.get(Product, product_id).slug = slug
        owner_task(db, product_id, task_id).status = TaskStatus.RUNNING
        db.commit()

    ledger = CallLedger(factory, product_id, task_id)
    baseline = 11
    for _ in range(baseline):
        ledger.finish(ledger.begin('storyboard'))

    class Provider:
        async def generate(self, code):
            transport = httpx.MockTransport(lambda request: httpx.Response(
                code, headers={'x-request-id': f'req-{code}-test'}))
            async with httpx.AsyncClient(base_url='https://provider.test', transport=transport) as client:
                response = await traced_post(client, '/v1/images')
                response.raise_for_status()

    guarded = GuardedStage(Provider(), 'image', ledger)
    for code in (502, 503, 504):
        with pytest.raises(httpx.HTTPStatusError):
            await guarded.generate(code)

    with factory() as db:
        task = owner_task(db, product_id, task_id)
        value = json.loads(records(db, task)[1].content)
        failure = db.scalar(select(AgentRun).where(AgentRun.task_id == task_id,
                                                  AgentRun.status == 'failed').limit(1))
        assert started_attempts(value) == 14
        assert outage_attempts(value) == (3 if slug == 'servgo' else 0)
        assert budgeted_attempts(value) == (11 if slug == 'servgo' else 14)
        trace = failure.output_references[0]
        assert trace['kind'] == 'whiteboard_provider_attempt'
        assert trace['response_ids'] == {'x-request-id': f"req-{trace['http_status']}-test"}
        failed_id = failure.id
    ledger.finish(failed_id, error='duplicate', outage_status=502)
    if slug != 'servgo':
        with pytest.raises(ReadinessError, match='call_limit'):
            ledger.begin('speech')
        return
    for _ in range(3):
        ledger.finish(ledger.begin('speech'))
    with pytest.raises(ReadinessError, match='call_limit'):
        ledger.begin('speech')


def test_whiteboard_outage_pool_is_bounded_and_not_for_model_output_errors(environment):
    from app.content.whiteboard.jobs import budgeted_attempts, outage_attempts, OUTAGE_ATTEMPT_LIMIT

    factory, _, product_id, _ = environment
    task_id = new_job(environment)
    approve(environment, task_id)
    with factory() as db:
        db.get(Product, product_id).slug = 'servgo'
        owner_task(db, product_id, task_id).status = TaskStatus.RUNNING
        db.commit()
    ledger = CallLedger(factory, product_id, task_id)
    for _ in range(OUTAGE_ATTEMPT_LIMIT + 1):
        ledger.finish(ledger.begin('image'), error='HTTPStatusError', outage_status=502)
    ledger.finish(ledger.begin('storyboard'), error='invalid_output')
    ledger.finish(ledger.begin('image'), error='HTTPStatusError', outage_status=403)
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        value = json.loads(records(db, task)[1].content)
    assert outage_attempts(value) == OUTAGE_ATTEMPT_LIMIT
    assert budgeted_attempts(value) == 3


@pytest.mark.asyncio
async def test_servgo_video_finishes_after_image_gateway_recovers_without_topup(environment):
    from app.content.whiteboard.jobs import budgeted_attempts, outage_attempts, started_attempts

    factory, settings, product_id, _ = environment
    task_id = new_job(environment)
    approve(environment, task_id)
    with factory() as db:
        db.get(Product, product_id).slug = 'servgo'
        db.commit()

    attempts = 0

    def flaky_images(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        good = pipeline.images

        class TemporaryOutage:
            async def generate(self, *args, **kwargs):
                nonlocal attempts
                attempts += 1
                if attempts <= 3:
                    response = httpx.Response((502, 503, 504)[attempts - 1], request=httpx.Request(
                        'POST', 'https://provider.test/v1/images'))
                    response.raise_for_status()
                return await good.generate(*args, **kwargs)

        pipeline.images = TemporaryOutage()
        return pipeline

    for expected in range(1, 4):
        assert await run_whiteboard_once(factory, settings, factory=flaky_images, readiness=ready) == 1
        with factory() as db:
            task = owner_task(db, product_id, task_id)
            _, state, _, payload = records(db, task)
            value = json.loads(state.content)
            assert task.status == TaskStatus.QUEUED
            assert outage_attempts(value) == expected
            value['retry_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            state.content = json.dumps(value)
            db.commit()

    assert await run_whiteboard_once(factory, settings, factory=flaky_images, readiness=ready) == 1
    with factory() as db:
        task = owner_task(db, product_id, task_id)
        _, state, _, payload = records(db, task)
        value = json.loads(state.content)
        assert task.status == TaskStatus.COMPLETED
        assert started_attempts(value) == budgeted_attempts(value) + 3 > payload.max_api_calls
        assert not value.get('extra_calls')
    assert (job_directory(settings.products_root, product_id, task_id) / 'output/video.mp4').is_file()


def test_confirmation_receipt_recovers_only_exact_approved_video_task(environment, monkeypatch):
    from app.dispatcher import service
    from app.dispatcher.models import DispatcherMessage
    from app.dispatcher.outcome import Context

    factory, settings, product_id, other_id = environment
    task_id = new_job(environment)
    with factory() as db:
        ctx = Context(db=db, product=db.get(Product, product_id), settings=settings, account="owner")
        conversation = service.open_conversation(db, product_id, "owner")
        source, _, _, _ = records(db, owner_task(db, product_id, task_id))
        fingerprint = digest(source.content)
        card = DispatcherMessage(
            conversation_id=conversation.id, product_id=product_id, seq=1,
            role="assistant", text="Подтверждение", capability="whiteboard_video",
            confirmation_id="video-recovery-card", confirmation_state="confirmed",
            params={"task_id": str(task_id), "request_digest": fingerprint})
        db.add(card)
        db.commit()

    browser = client()
    url = f"/studio/products/{product_id}/dispatch/confirmation-receipt"
    params = {"confirmation_id": "video-recovery-card"}
    assert "task_receipt" not in browser.get(url, params=params).json()
    approve(environment, task_id)
    async def forbidden(*args, **kwargs):
        raise AssertionError("Recovery must never call a provider or approve")
    monkeypatch.setattr(api, "_approve", forbidden)
    response = browser.get(url, params=params)
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["decision"] == "confirmed"
    assert receipt["result_saved"] is False
    assert receipt["task_receipt"] == {"task_id": str(task_id), "status": "queued",
        "href": f"/studio/products/{product_id}/whiteboard/{task_id}"}
    assert browser.get(url, params=params).json() == receipt
    assert browser.get(f"/studio/products/{other_id}/dispatch/confirmation-receipt",
                       params=params).status_code == 404

    with factory() as db:
        card = db.scalar(select(DispatcherMessage).where(
            DispatcherMessage.confirmation_id == params["confirmation_id"]))
        card.params = {**card.params, "request_digest": "0" * 64}
        db.commit()
    assert "task_receipt" not in browser.get(url, params=params).json()
    with factory() as db:
        assert len(list(db.scalars(select(Task)))) == 1
        assert list(db.scalars(select(AgentRun))) == []


@pytest.mark.asyncio
async def test_storyboard_reserve_uses_separately_ledgered_attempts_and_completes(environment):
    factory, settings, product_id, _ = environment
    # Non-pilot company: every failed gateway attempt consumes the original hard budget.
    with factory() as db:
        models = configured_models(settings).model_copy(update={'image': 'gpt-image-2.6'})
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='Kore'),
                         models, max_api_calls=25, image_provider='claudehub', storyboard_reserves=['kimi-k3'])
        task_id = task.id
    approve(environment, task_id)
    models_used = []
    def make(settings, payload, store):
        pipeline = fake_factory(settings, payload, store)
        models_used.append(payload.models.storyboard)
        if payload.models.storyboard == 'kimi-2.7':
            class Broken:
                async def plan(self, *args):
                    request = httpx.Request('POST', 'https://api.claudehub.fun/v1/chat/completions')
                    raise httpx.HTTPStatusError('gateway', request=request, response=httpx.Response(502, request=request))
            pipeline.storyboard = Broken()
        return pipeline
    for _ in range(3):
        _expire_pause(factory, product_id, task_id)
        assert await run_whiteboard_once(factory, settings, factory=make, readiness=ready) == 1
    status, state = _state(factory, product_id, task_id)
    assert status == TaskStatus.COMPLETED
    assert models_used == ['kimi-2.7', 'kimi-2.7', 'kimi-k3']
    assert state['active_storyboard_model'] == 'kimi-k3'
    with factory() as db:
        _, _, _, payload = records(db, owner_task(db, product_id, task_id))
        assert payload.models.storyboard == 'kimi-2.7' and payload.storyboard_reserves == ['kimi-k3']
        rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id,
            AgentRun.agent_name == 'whiteboard_storyboard').order_by(AgentRun.started_at, AgentRun.id)))
        assert [(row.model, row.status) for row in rows] == [('kimi-2.7', 'failed'), ('kimi-2.7', 'failed'), ('kimi-k3', 'completed')]
        assert len(list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id)))) == state['attempts_started']


@pytest.mark.parametrize('status', [401, 402, 403, 429, 500, None])
def test_storyboard_reserve_does_not_switch_for_billing_security_or_unknown_outcome(environment, status):
    from app.content.whiteboard.jobs import storyboard_retry_model
    factory, settings, product_id, _ = environment
    with factory() as db:
        models = configured_models(settings).model_copy(update={'image': 'gpt-image-2.6'})
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='Kore'),
                         models, max_api_calls=25, image_provider='claudehub', storyboard_reserves=['kimi-k3'])
        _, _, _, payload = records(db, task)
        assert storyboard_retry_model({'failed_stage':'storyboard', 'diagnostic':{'http_status':status}}, payload) is None


@pytest.mark.asyncio
async def test_storyboard_catalogue_skips_unavailable_primary_without_post(environment):
    from app.content.whiteboard.runtime import scoped_settings
    _, settings, _, _ = environment
    models = configured_models(settings).model_copy(update={'image': 'gpt-image-2.6'})
    settings = scoped_settings(settings.model_copy(update={'xai_base_url':'https://api.claudehub.fun/v1'}), models, 'Kore')
    requests = []
    def claudehub(request):
        requests.append(request)
        return httpx.Response(200, json={'data':[{'id':'gpt-image-2.6'},
                                  {'id':'kimi-2.7','available':False}, {'id':'kimi-k3'}]})
    def openrouter(request):
        requests.append(request)
        if request.url.path.endswith('/key'):
            return httpx.Response(200, json={'data':{}})
        return httpx.Response(200, json={'data':[{'id':'google/tts','supported_voices':['Kore']},{'id':'google/vision'}]})
    async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/', transport=httpx.MockTransport(claudehub)) as hub:
        async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', transport=httpx.MockTransport(openrouter)) as router:
            verdict = await preflight(settings, models, 'Kore', client=router, claudehub_client=hub,
                                      storyboard_candidates=['kimi-2.7','kimi-k3'])
            assert verdict['storyboard_model'] == 'kimi-k3'
            with pytest.raises(ReadinessError, match='claudehub_storyboard_unavailable'):
                await preflight(settings, models, 'Kore', client=router, claudehub_client=hub,
                                storyboard_candidates=['kimi-2.7'])
    assert all(request.method == 'GET' for request in requests)


@pytest.mark.asyncio
async def test_storyboard_catalogue_selection_persists_before_first_paid_attempt(environment, monkeypatch):
    from app.content.whiteboard import worker
    factory, settings, product_id, _ = environment
    with factory() as db:
        models = configured_models(settings).model_copy(update={'image':'gpt-image-2.6'})
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='Kore'),
                         models, max_api_calls=25, image_provider='claudehub', storyboard_reserves=['kimi-k3'])
        task_id = task.id
    approve(environment, task_id)
    async def probe(settings, models, voice, **kwargs):
        assert kwargs['storyboard_candidates'] == ['kimi-2.7','kimi-k3']
        with factory() as db:
            assert list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id))) == []
        return {'storyboard_model':'kimi-k3'}
    def make(settings, payload, store):
        assert payload.models.storyboard == 'kimi-k3'
        return fake_factory(settings, payload, store)
    monkeypatch.setattr(worker, 'preflight', probe)
    assert await run_whiteboard_once(factory, settings, factory=make) == 1
    assert _state(factory, product_id, task_id)[0] == TaskStatus.COMPLETED
    with factory() as db:
        rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id,
                        AgentRun.agent_name == 'whiteboard_storyboard')))
        assert [row.model for row in rows] == ['kimi-k3']


def test_storyboard_reserve_is_frozen_in_chat_confirmation_and_revised_draft(environment):
    from app.dispatcher.executors import whiteboard_confirmation
    from app.dispatcher.video_draft_edit import revised_video
    factory, settings, product_id, _ = environment
    with factory() as db:
        product = db.get(Product, product_id)
        task = api._queue(db, product, api.CreateJob(topic='Как работает онлайн-запись'), settings)
        state = api.job_state(db, product_id, task.id)
        assert state['storyboard_reserves'] == ['kimi-k3','grok-4.7','claude-sonnet-5-5']
        card = whiteboard_confirmation(task.id, state)
        assert any('kimi-k3' in line for line in card.details)
        _, _, _, payload = records(db, task)
        edited = revised_video(payload, settings, {'topic':'Другой вопрос'})
        assert edited.storyboard_reserves == payload.storyboard_reserves
        assert edited.models.storyboard == payload.models.storyboard


def test_storyboard_reserve_advances_on_404_and_stops_at_end_of_approved_chain(environment):
    from app.content.whiteboard.jobs import storyboard_retry_model
    factory, settings, product_id, _ = environment
    with factory() as db:
        models = configured_models(settings).model_copy(update={'image':'gpt-image-2.6'})
        task = queue_job(db, WhiteboardRequest(product_id=product_id, topic='Как работает онлайн-запись', voice='Kore'),
                         models, max_api_calls=25, image_provider='claudehub', storyboard_reserves=['kimi-k3'])
        _, _, _, payload = records(db, task)
        state = {'failed_stage':'storyboard', 'diagnostic':{'http_status':404}}
        assert storyboard_retry_model(state, payload) == 'kimi-k3'
        state['active_storyboard_model'] = 'kimi-k3'
        assert storyboard_retry_model(state, payload) is None
        state['diagnostic']['http_status'] = 504
        state['errors'] = [{'stage':'storyboard','model':'kimi-k3','http_status':504}]
        assert storyboard_retry_model(state, payload) == 'kimi-k3'
        state['errors'].append({'stage':'storyboard','model':'kimi-k3','http_status':504})
        assert storyboard_retry_model(state, payload) is None


def _seed_legacy_pair(environment, *, long_second=False, audited=False):
    from app.content.whiteboard.jobs import LEGACY_RESUME_MARKER, LEGACY_START, RESUME_ACTION
    factory, settings, product_id, _ = environment
    ids, originals = [], {}
    with factory() as db:
        db.get(Product, product_id).slug = "servgo"
        db.commit()
    for index in range(2):
        with factory() as db:
            models = configured_models(settings).model_copy(update={"image":"gpt-image-2.6"})
            seconds = 'auto' if audited else 60 if index == 1 and long_second else 30
            req = WhiteboardRequest(product_id=product_id,topic=f"Тестовый ролик номер {index+1}",voice="Kore",
                                     duration_seconds=seconds,scenes=6 if seconds in (60,'auto') else 3,
                                     science_mode='scientific' if audited else 'general', quality_policy_version=2 if audited else 0,
                                     science_policy_version=2 if audited else 0)
            task = queue_job(db,req,models,max_api_calls=36,image_provider="claudehub",visual_review=audited)
            task.created_at = LEGACY_START + timedelta(hours=index+1)
            db.commit()
            ids.append(task.id)
        approve(environment,task.id)
        with factory() as db:
            task=owner_task(db,product_id,task.id)
            source,state,approval,payload=records(db,task)
            originals[task.id]=(source.content,approval.reason)
            db.add(Approval(product_id=product_id,artifact_id=source.id,action_type=RESUME_ACTION,
                            risk_level="YELLOW",status="approved",requested_by="owner",decided_by=LEGACY_RESUME_MARKER))
            task.status=TaskStatus.FAILED
            value=json.loads(state.content)
            value.update(stage="failed",failed_stage="storyboard",error="provider_server_error",
                         diagnostic={"http_status":502},calls=14,attempts_started=26,provider_outage_attempts=12)
            state.content=json.dumps(value)
            for _ in range(26):
                db.add(AgentRun(task_id=task.id,agent_name="whiteboard_storyboard",provider="configured_text",
                                model="kimi-2.7",status="failed",started_at=datetime.now(timezone.utc)))
            db.commit()
    return ids, originals


@pytest.mark.asyncio
async def test_owner_legacy_reserve_grant_is_append_only_atomic_and_runs_same_job(environment):
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    from app.content.whiteboard.jobs import LEGACY_RESERVE_MARKER, LEGACY_RESERVE_CANDIDATES, RESUME_ACTION
    factory,settings,product_id,_=environment
    ids,originals=_seed_legacy_pair(environment)
    with factory() as db:
        _,eligible=grant_two(db,settings,apply=True)
        assert eligible
    with factory() as db:
        for tid in ids:
            task=owner_task(db,product_id,tid)
            source,state,approval,payload=records(db,task)
            assert (source.content,approval.reason)==originals[tid]
            assert payload.storyboard_reserves==list(LEGACY_RESERVE_CANDIDATES)
            value=json.loads(state.content)
            assert value["active_storyboard_model"]=="kimi-k3"
            assert value["owner_chat_paid_attempt_cap"]["max_additional"]==22
            assert task.status==TaskStatus.QUEUED
        assert grant_two(db,settings,apply=True)[1]
        grants=list(db.scalars(select(Approval).where(Approval.action_type==RESUME_ACTION,Approval.decided_by==LEGACY_RESERVE_MARKER)))
        assert len(grants)==2
    def make(settings,payload,store):
        assert payload.models.storyboard=="kimi-k3"
        return fake_factory(settings,payload,store)
    assert await run_whiteboard_once(factory,settings,factory=make,readiness=ready)==1
    assert await run_whiteboard_once(factory,settings,factory=make,readiness=ready)==1
    with factory() as db:
        assert len(list(db.scalars(select(Task))))==2
        for tid in ids:
            task=owner_task(db,product_id,tid)
            source,state,approval,payload=records(db,task)
            assert task.status==TaskStatus.COMPLETED
            assert (source.content,approval.reason)==originals[tid]


def test_owner_legacy_reserve_blocks_both_when_one_original_budget_insufficient(environment):
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    from app.content.whiteboard.jobs import LEGACY_RESERVE_MARKER
    factory,settings,product_id,_=environment
    ids,_=_seed_legacy_pair(environment,long_second=True)
    with factory() as db:
        assert not grant_two(db,settings,apply=True)[1]
        assert list(db.scalars(select(Approval).where(Approval.decided_by==LEGACY_RESERVE_MARKER)))==[]
        assert all(owner_task(db,product_id,tid).status==TaskStatus.FAILED for tid in ids)


def test_owner_legacy_reserve_runtime_rejects_tampered_grant_cap(environment):
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    factory,settings,product_id,_=environment
    ids,_=_seed_legacy_pair(environment)
    with factory() as db:
        assert grant_two(db,settings,apply=True)[1]
        task=owner_task(db,product_id,ids[0])
        _,state,_,_=records(db,task)
        value=json.loads(state.content)
        value["owner_chat_paid_attempt_cap"]["max_additional"]+=1
        state.content=json.dumps(value)
        db.commit()
        with pytest.raises(ReadinessError,match="approval_invalid"):
            records(db,task)


def test_exact_owner_topup_preserves_original_usage_and_bounds_all_begun_calls(environment):
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    from app.content.whiteboard.jobs import LEGACY_TOPUP_MARKER, LEGACY_TOPUP_AUTHORIZATION, budgeted_attempts, call_limit
    factory,settings,product_id,_=environment
    ids,originals=_seed_legacy_pair(environment,audited=True)
    with factory() as db:
        assert not grant_two(db,settings,apply=False)[1]
        assert grant_two(db,settings,apply=True,topup=True)[1]
        assert grant_two(db,settings,apply=True,topup=True)[1]
        grants=list(db.scalars(select(Approval).where(Approval.decided_by==LEGACY_TOPUP_MARKER)))
        assert len(grants)==2
        for tid in ids:
            task=owner_task(db,product_id,tid)
            source,state,approval,payload=records(db,task)
            assert (source.content,approval.reason)==originals[tid]
            value=json.loads(state.content)
            assert budgeted_attempts(value)==14 and call_limit(value,payload)==57
            assert value['attempts_started']==26 and value['owner_chat_paid_attempt_cap']['max_additional']==43
            grant=next(g for g in grants if g.artifact_id==source.id)
            assert json.loads(grant.reason)['authorization']==LEGACY_TOPUP_AUTHORIZATION
        task=owner_task(db,product_id,ids[0])
        task.status=TaskStatus.RUNNING
        db.commit()
    ledger=CallLedger(factory,product_id,ids[0])
    for _ in range(43):
        run=ledger.begin('storyboard')
        ledger.finish(run,error='synthetic gateway error',outage_status=502)
    with pytest.raises(ReadinessError,match='call_limit'):
        ledger.begin('storyboard')
    with factory() as db:
        task=owner_task(db,product_id,ids[0])
        _,state,_,payload=records(db,task)
        value=json.loads(state.content)
        assert budgeted_attempts(value)==57 and value['provider_outage_attempts']==12
        assert value['attempts_started']==69
        assert len(list(db.scalars(select(Task))))==2


def test_owner_topup_rejects_nonmatching_original_parameters(environment):
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    from app.content.whiteboard.jobs import LEGACY_TOPUP_MARKER
    factory,settings,product_id,_=environment
    ids,_=_seed_legacy_pair(environment)
    with factory() as db:
        assert not grant_two(db,settings,apply=True,topup=True)[1]
        assert list(db.scalars(select(Approval).where(Approval.decided_by==LEGACY_TOPUP_MARKER)))==[]
        assert all(owner_task(db,product_id,tid).status==TaskStatus.FAILED for tid in ids)


@pytest.mark.asyncio
@pytest.mark.parametrize('repair', [False, True])
async def test_exact_legacy_science_recovery_requeues_only_failed_job_without_new_run(environment, repair):
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.science import FactReview, ScienceSources, factual_narrations
    from app.content.whiteboard.quality import QualityReviewResult
    from app.content.whiteboard.jobs import budgeted_attempts, legacy_grant_remaining, call_limit, LEGACY_SCIENCE_REPAIR_MARKER
    from scripts.operations.whiteboard_legacy_reserve import grant_two
    from scripts.operations.whiteboard_legacy_science_recover import recover, MARKER
    from test_whiteboard import storyboard
    factory, settings, product_id, _ = environment
    ids, originals = _seed_legacy_pair(environment,audited=True)
    other_id, failed_id=ids
    with factory() as db:
        assert grant_two(db,settings,apply=True,topup=True)[1]
        failed=owner_task(db,product_id,failed_id)
        _,state,_,payload=records(db,failed)
        val=json.loads(state.content)
        val.update(stage='failed',failed_stage='science_review',error='generation_failed',
                   diagnostic={'exception_type':'ValidationError','validation_types':['string_too_long']},
                   attempts_started=29,calls=17)
        state.content=json.dumps(val)
        failed.status=TaskStatus.FAILED
        now=datetime.now(timezone.utc)
        for stage,model,status in [('whiteboard_storyboard','kimi-k3','completed'),
                                   ('whiteboard_storyboard_quality','gemini-flash-3.8','completed'),
                                   ('whiteboard_science_review','gemini-flash-3.8','failed')]:
            science=stage=='whiteboard_science_review'
            db.add(AgentRun(task_id=failed_id,agent_name=stage,model=model,status=status,
                started_at=now+timedelta(seconds=1 if science else 0),
                finished_at=now+timedelta(seconds=15),
                error='provider_call_failed_billing_unknown:ValidationError' if science else None,
                output_references=[{'kind':'whiteboard_provider_attempt','requested_model':model,'http_status':200}] if science else []))
        # Keep timestamps ordered after the historical failed starts.
        db.flush()
        new=list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id).order_by(AgentRun.started_at,AgentRun.id)))[26:]
        for index,row in enumerate(new):
            if row.agent_name=='whiteboard_storyboard': row.started_at=now-timedelta(seconds=3)
            elif row.agent_name=='whiteboard_storyboard_quality': row.started_at=now-timedelta(seconds=2)
            else: row.started_at=now-timedelta(seconds=1)
        # Exact ordering and scope are fixed; historical records predate new starts.
        previous=list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id,AgentRun.model=='kimi-2.7')))
        for row in previous: row.started_at=now-timedelta(minutes=2)
        other=owner_task(db,product_id,other_id)
        _,other_state,_,_=records(db,other)
        other_value=json.loads(other_state.content)
        other_value.update(stage='completed',artifact_id=str(uuid4()))
        other_state.content=json.dumps(other_value)
        other.status=TaskStatus.COMPLETED
        output=job_directory(settings.products_root,product_id,other_id)/'output'/'video.mp4'
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_bytes(b'original-completed-mp4')
        db.commit()
    directory=job_directory(settings.products_root,product_id,failed_id)/'stages'
    store=CheckpointStore(directory,payload.request,models=payload.models.model_dump(),visual_review=True,image_provider='claudehub')
    story=storyboard()
    if repair:
        story=story.model_copy(update={'scenes':[scene.model_copy(update={'beats':[beat.model_copy(update={'narration':f'Проверяемая реплика номер {i*2+j+1}.'}) for j,beat in enumerate(scene.beats)]}) for i,scene in enumerate(story.scenes)]})
    async def story_cb(): return story
    async def source_cb(): return ScienceSources(sources=[])
    async def quality_cb(): return QualityReviewResult(status='revised',reason='none',storyboard=story.model_dump())
    async def fail(): raise ValueError('synthetic annotation failure')
    await store.json_stage('storyboard-draft',story_cb,type(story))
    await store.json_stage('storyboard-quality',quality_cb,QualityReviewResult)
    await store.json_stage('storyboard',story_cb,type(story))
    await store.json_stage('science-sources',source_cb,ScienceSources)
    with pytest.raises(ValueError): await store.json_stage('science-review',fail,FactReview)
    findings=[{'claim':claim,'verdict':'unverified','explanation':'Достаточное пояснение.',
               'reference_id':None,'evidence_quote':None} for claim in factual_narrations(story,payload.request)]
    if repair:
        findings[0]['verdict']='contradicted'
    data={'status':'blocked','summary':'Недостаточно научных подтверждений.','findings':findings}
    data['findings'][3]['explanation']+='a'*(4621-len(json.dumps(data)))
    content=json.dumps(data)
    assert len(content)==4621
    capture=directory/'storyboard-response-test.json'
    capture.write_text(json.dumps({'http_status':200,'body':json.dumps({'model':'gemini-flash-3.8',
        'choices':[{'finish_reason':'stop','message':{'content':content}}]})}))
    original_capture=capture.read_bytes()
    with factory() as db:
        assert recover(db,settings,apply=False,repair=repair)==(failed_id,True)
        assert owner_task(db,product_id,failed_id).status==TaskStatus.FAILED
        assert recover(db,settings,apply=True,repair=repair)==(failed_id,True)
        assert recover(db,settings,apply=True,repair=repair)==(failed_id,True)
        failed=owner_task(db,product_id,failed_id)
        source,state,approval,payload=records(db,failed)
        val=json.loads(state.content)
        assert failed.status==TaskStatus.QUEUED
        assert (source.content,approval.reason)==originals[failed_id]
        assert budgeted_attempts(val)==17 and legacy_grant_remaining(val)==40 and call_limit(val,payload)==57
        resume_marker=LEGACY_SCIENCE_REPAIR_MARKER+'-resume' if repair else MARKER
        assert len(list(db.scalars(select(Approval).where(Approval.decided_by==resume_marker))))==1
        assert payload.science_repair==repair
        if repair:
            assert len(list(db.scalars(select(Approval).where(Approval.decided_by==LEGACY_SCIENCE_REPAIR_MARKER))))==1
        assert len(list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id))))==29
        assert owner_task(db,product_id,other_id).status==TaskStatus.COMPLETED
    async def forbidden():
        pytest.fail('A recovered checkpoint must not call the science reviewer')
    assert (await store.json_stage('science-review',forbidden,FactReview)).status=='blocked'
    assert capture.read_bytes()==original_capture
    assert output.read_bytes()==b'original-completed-mp4'
    if repair:
        with factory() as db:
            owner_task(db,product_id,failed_id).status=TaskStatus.RUNNING
            db.commit()
        ledger=CallLedger(factory,product_id,failed_id)
        for stage in ('science_correction','science_corrected_review'):
            call=ledger.begin(stage)
            ledger.finish(call,error='synthetic failure')
            with pytest.raises(ReadinessError,match='science_repair_used'):
                ledger.begin(stage)
        with factory() as db:
            rows=list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id,AgentRun.agent_name.in_(['whiteboard_science_correction','whiteboard_science_corrected_review'])).order_by(AgentRun.started_at)))
            assert [(r.agent_name,r.model) for r in rows]==[('whiteboard_science_correction','kimi-k3'),('whiteboard_science_corrected_review','gemini-flash-3.8')]
        from scripts.operations.whiteboard_legacy_science_recover import recover_corrected, CORRECTED_MARKER
        import os
        from app.content.whiteboard.science import parse_fact_review
        # The author and the independent reviewer have each already sent one
        # request. Only the reviewer envelope was invalid, not the content.
        corrected=story.model_copy(update={'scenes':[story.scenes[0].model_copy(update={
            'beats':[story.scenes[0].beats[0].model_copy(update={'narration':'Уточнённая проверяемая реплика.'}),
                     *story.scenes[0].beats[1:]]}),*story.scenes[1:]]})
        async def corrected_cb(): return corrected
        await store.json_stage('science-corrected-sources',source_cb,ScienceSources)
        await store.json_stage('science-corrected-storyboard',corrected_cb,type(corrected))
        store.record_science_correction('science-corrected-storyboard')
        with pytest.raises(ValueError): await store.json_stage('science-corrected-review',fail,FactReview)
        with factory() as db:
            failed=owner_task(db,product_id,failed_id)
            _,state,_,payload=records(db,failed)
            val=json.loads(state.content)
            assert budgeted_attempts(val)==19 and legacy_grant_remaining(val)==38
            val.update(stage='failed',failed_stage='science_corrected_review',error='generation_failed',
                       diagnostic={'exception_type':'ValidationError','validation_types':['literal_error']})
            state.content=json.dumps(val)
            failed.status=TaskStatus.FAILED
            corrected_runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id,
                AgentRun.agent_name.in_(['whiteboard_science_correction','whiteboard_science_corrected_review']))))
            now=datetime.now(timezone.utc)
            for row in corrected_runs:
                row.started_at=now-timedelta(seconds=2 if row.agent_name=='whiteboard_science_correction' else 1)
                row.finished_at=now+timedelta(seconds=10)
                row.output_references=[{'kind':'whiteboard_provider_attempt','requested_model':row.model,'http_status':200}]
                row.error=None if row.agent_name=='whiteboard_science_correction' else 'provider_call_failed_billing_unknown:ValidationError'
                row.status='completed' if row.agent_name=='whiteboard_science_correction' else 'failed'
            for row in db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id,
                    AgentRun.model!='kimi-2.7',
                    AgentRun.agent_name.in_(['whiteboard_storyboard','whiteboard_storyboard_quality','whiteboard_science_review']))):
                row.started_at=now-timedelta(seconds={'whiteboard_storyboard':60,'whiteboard_storyboard_quality':50,'whiteboard_science_review':40}[row.agent_name])
                row.finished_at=row.started_at+timedelta(seconds=5)
            db.commit()
        os.utime(capture,(now.timestamp()-37,now.timestamp()-37))
        corrected_findings=[{'claim':claim,'verdict':'unverified','explanation':'Достаточное пояснение.',
               'reference_id':None,'evidence_quote':None} for claim in factual_narrations(corrected,payload.request)]
        corrected_findings[0]['verdict']='contradicted'
        def write_corrected_capture():
            data={'status':'partially_supported','summary':'Независимая проверка ответа.', 'findings':corrected_findings}
            data['findings'][3]['explanation']='Достаточное пояснение.'
            data['findings'][3]['explanation']+='a'*(4488-len(json.dumps(data)))
            content=json.dumps(data)
            assert len(content)==4488
            assert parse_fact_review(content).status=='blocked'
            path=directory/'storyboard-response-corrected-test.json'
            path.write_text(json.dumps({'http_status':200,'body':json.dumps({'model':'gemini-flash-3.8',
                'choices':[{'finish_reason':'stop','message':{'content':content}}]})}))
            return path
        write_corrected_capture()
        with factory() as db:
            assert recover_corrected(db,settings,apply=False)==(failed_id,False)
            assert owner_task(db,product_id,failed_id).status==TaskStatus.FAILED
        corrected_findings[0]['verdict']='unverified'
        corrected_capture=write_corrected_capture()
        original_corrected_capture=corrected_capture.read_bytes()
        with factory() as db:
            assert recover_corrected(db,settings,apply=False)==(failed_id,True)
            assert recover_corrected(db,settings,apply=True)==(failed_id,True)
            assert recover_corrected(db,settings,apply=True)==(failed_id,True)
            failed=owner_task(db,product_id,failed_id)
            source,state,approval,payload=records(db,failed)
            val=json.loads(state.content)
            assert failed.status==TaskStatus.QUEUED
            assert (source.content,approval.reason)==originals[failed_id]
            assert budgeted_attempts(val)==19 and legacy_grant_remaining(val)==38 and call_limit(val,payload)==57
            assert len(list(db.scalars(select(Approval).where(Approval.decided_by==CORRECTED_MARKER))))==1
            assert len(list(db.scalars(select(AgentRun).where(AgentRun.task_id==failed_id))))==31
            assert owner_task(db,product_id,other_id).status==TaskStatus.COMPLETED
        assert (await store.json_stage('science-corrected-review',forbidden,FactReview)).status=='blocked'
        store.record_science_correction('science-corrected-review')
        assert corrected_capture.read_bytes()==original_corrected_capture
        assert output.read_bytes()==b'original-completed-mp4'


@pytest.mark.parametrize('case', ['owner_auto','owner_robust','owner_explicit','other_auto','owner_no_reserve','owner_explicit_tight'])
def test_owner_default_video_call_limit_covers_bounded_storyboard_reserve(environment, case, monkeypatch):
    from app.content.whiteboard.jobs import required_calls
    factory,settings,product_id,other_id=environment
    with factory() as db:
        owner=db.get(Product,product_id)
        owner.slug='servgo'
        db.commit()
        product=owner if case.startswith('owner') else db.get(Product,other_id)
        if case=='owner_no_reserve':
            monkeypatch.setattr(SingleCallStoryboardLLM,'fallback_models',lambda self,model: [])
        body=api.CreateJob(topic='Как работает онлайн-запись',duration_seconds='auto',visual_review=True,
                           science_mode='scientific',max_api_calls=45 if case=='owner_explicit' else 36 if case=='owner_explicit_tight' else None,
                           recovery_budget=case=='owner_robust')
        task=api._queue(db,product,body,settings)
        _,_,_,payload=records(db,task)
        repair=case not in {'other_auto','owner_explicit_tight'}
        assert payload.science_repair==repair
        needed=required_calls(payload.request,visual_review=payload.visual_review,science_repair=payload.science_repair)
        assert needed==(38 if repair else 36)
        expected={'owner_auto':70,'owner_robust':70,'owner_explicit':45,'other_auto':36,'owner_no_reserve':70,'owner_explicit_tight':36}
        assert payload.max_api_calls==expected[case]
        assert len(payload.storyboard_reserves)==(0 if case=='owner_no_reserve' else 3)
        approval_html=api.approval_card(api.job_state(db,product.id,task.id),product.id)
        assert ('одна точечная правка' in approval_html)==repair
        html=api.creation_form(product.id,owner_default=product.slug=='servgo')
        assert ('Автоматически, с резервом восстановления' in html)==(product.slug=='servgo')


def test_owner_topic_quote_and_actual_api_creation_share_auto_limit(environment):
    factory,settings,product_id,other_id=environment
    with factory() as db:
        db.get(Product,product_id).slug='servgo'
        db.commit()
    with client() as browser:
        for pid,expected in ((product_id,70),(other_id,36)):
            query={'topic':'Почему возникает радуга?', 'duration_seconds':'auto',
                   'science_mode':'scientific','visual_review':'once','max_api_calls':'auto'}
            quote=browser.get(f'/studio/products/{pid}/whiteboard/quote.json',params=query)
            assert quote.status_code==200 and quote.json()['limit']==expected
            response=browser.post(f'/products/{pid}/whiteboard/jobs',json={
                'topic':query['topic'],'duration_seconds':'auto','science_mode':'scientific','visual_review':True})
            assert response.status_code==201
            assert response.json()['max_api_calls']==expected
            assert response.json()['status']=='waiting_approval'


def test_owner_topic_click_auto_start_uses_same_reserved_cap(environment, monkeypatch):
    factory,settings,product_id,_=environment
    topic='Почему возникает радуга?'
    with factory() as db:
        db.get(Product,product_id).slug='servgo'
        db.commit()
    monkeypatch.setattr(api,'preflight',ready)
    monkeypatch.setattr(api,'suggest_company_video_topics',lambda *_: {'topics':[{'topic':topic}]})
    with client() as browser:
        response=browser.post(f'/studio/products/{product_id}/whiteboard',data={
            'topic':topic,'duration_seconds':'auto','science_mode':'scientific','visual_review':'once',
            'max_api_calls':'auto','wb_paid_start':'yes','wb_paid_consent':'yes','wb_topic_choice':topic},
            follow_redirects=False)
        assert response.status_code==303
    with factory() as db:
        task=db.scalar(select(Task).where(Task.product_id==product_id))
        assert task.status==TaskStatus.QUEUED
        assert records(db,task)[3].max_api_calls==70 and records(db,task)[3].science_repair


@pytest.mark.asyncio
async def test_owner_dispatcher_shared_executor_freezes_same_reserve_cap(environment):
    from app.dispatcher.executors import whiteboard_video
    from app.dispatcher.outcome import Context
    from app.dispatcher.registry import VideoParams
    factory,settings,product_id,_=environment
    with factory() as db:
        product=db.get(Product,product_id)
        product.slug='servgo'
        db.commit()
        ctx=Context(db=db,product=product,settings=settings,account='owner')
        outcome=await whiteboard_video(ctx,VideoParams(topic='Почему возникает радуга?',length='auto',
                                        science_mode='scientific',visual_review=True))
        assert outcome.ok and outcome.confirmation.paid
        task=owner_task(db,product_id,outcome.task_id)
        assert records(db,task)[3].max_api_calls==70 and records(db,task)[3].science_repair
        assert task.status==TaskStatus.WAITING_APPROVAL
        assert any('70 обращений' in line for line in outcome.confirmation.details)


@pytest.mark.parametrize('explicit_limit,expected_repair', [(None,True),(36,False)])
def test_owner_pending_video_science_revision_keeps_original_ceiling(environment, explicit_limit, expected_repair):
    from app.dispatcher.video_draft_edit import revised_video
    factory,settings,product_id,_=environment
    with factory() as db:
        product=db.get(Product,product_id)
        product.slug='servgo'
        db.commit()
        task=api._queue(db,product,api.CreateJob(topic='Почему возникает радуга?',duration_seconds='auto',
                            science_mode='general',visual_review=True,max_api_calls=explicit_limit),settings)
        _,_,_,payload=records(db,task)
        assert not payload.science_repair
        updated=revised_video(payload,settings,{'science_mode':'scientific'},owner_workspace=True)
        assert updated.max_api_calls==payload.max_api_calls
        assert updated.science_repair==expected_repair
