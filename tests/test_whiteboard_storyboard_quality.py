"""Regression coverage for one advisory pass, not another production loop."""
import json

import pytest
from sqlalchemy import select

from app.api import whiteboard as api
from app.content.whiteboard.contracts import ShortsPackaging
from app.content.whiteboard.jobs import required_calls, records, with_storyboard_quality
from app.content.whiteboard.worker import run_whiteboard_once
from app.models.domain import AgentRun, Product, Task, TaskStatus
from test_whiteboard import request, storyboard
from test_whiteboard_jobs import environment, approve, fake_factory, ready


def test_one_pass_budget_is_explicit_and_legacy_requests_do_not_change():
    legacy = request(cta_position='off')
    assert 'quality_policy_version' not in legacy.model_dump()
    assert required_calls(legacy) == 13
    enabled = with_storyboard_quality(legacy, visual_review=False)
    assert enabled.quality_policy_version == 2
    assert required_calls(legacy.model_copy(update={'quality_policy_version': 1})) == 14
    assert required_calls(enabled) == 14
    assert with_storyboard_quality(legacy, visual_review=False, explicit_limit=13) == legacy
    assert with_storyboard_quality(legacy, visual_review=True, explicit_limit=18) == legacy


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['accepted', 'revised', 'provider_unavailable', 'invalid_reply',
                                     'missing_packaging', 'missing_roles', 'missing_ending'])
async def test_worker_checks_logic_once_and_always_continues_to_media(environment, outcome, monkeypatch):
    # This historic budget/editor test deliberately uses fake ID3/MP4 bytes.
    # Real media readiness is independently exercised by protected renderer tests.
    from app.content.whiteboard import media_validation
    monkeypatch.setattr(media_validation, 'validate_speech_clip', lambda *_: {})
    monkeypatch.setattr(media_validation, 'validate_media_readiness', lambda *_: {})
    factory, settings, product_id, _ = environment
    with factory() as db:
        task = api._queue(db, db.get(Product, product_id), api.CreateJob(
            topic='Почему в разных странах разные стороны движения',
            cta_position='off', visual_review=False), settings)
        task_id = task.id
        assert records(db, task)[3].max_api_calls == 14
    approve(environment, task_id)
    events = []
    original = storyboard()
    if outcome.startswith('missing_'):
        original = original.model_copy(update={'packaging': ShortsPackaging(
            formula='F08',
            central_question='Почему в странах разные стороны движения?',
            central_answer='Правила движения складывались исторически.',
            visual_payoff='Сравнение двух дорог с разными правилами.',
            youtube_title='Почему стороны движения разные?',
            roles=['HOOK', 'CLUE', 'CLUE', 'MECHANISM', 'MECHANISM', 'REVEAL'],
            ending='demonstration',
        )})
    corrected = original.model_copy(deep=True)
    corrected.scenes[0].beats[0].narration = (
        'Сторона движения зависит от исторически сложившихся дорожных правил.')

    def build(settings, payload, store):
        pipe = fake_factory(settings, payload, store)
        original_images = pipe.images

        class Planner:
            async def plan(self, req):
                events.append('draft')
                return original

            async def review(self, draft, req):
                pytest.fail('A v2 author cannot review its own story')

        class Editor:
            async def review(self, draft, req):
                assert draft == original
                events.append('review')
                if outcome == 'provider_unavailable':
                    raise TimeoutError('advisory request timed out')
                if outcome == 'invalid_reply':
                    return corrected.model_copy(update={'scenes': corrected.scenes[:2]})
                if outcome == 'missing_packaging':
                    return corrected.model_copy(update={'packaging': None})
                if outcome in ('missing_roles', 'missing_ending'):
                    field = outcome.removeprefix('missing_')
                    return corrected.model_copy(update={'packaging':
                        corrected.packaging.model_copy(update={field: None})})
                return corrected if outcome == 'revised' else draft

        class Images:
            async def generate(self, scene, req):
                events.append(('image', scene.beats[0].narration))
                return await original_images.generate(scene, req)

        pipe.storyboard = Planner()
        pipe.quality_reviewer = Editor()
        pipe.images = Images()
        return pipe

    await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
    assert events[:2] == ['draft', 'review']
    assert events.count('review') == 1
    expected = corrected if outcome == 'revised' else original
    assert events[2] == ('image', expected.scenes[0].beats[0].narration)
    with factory() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.COMPLETED
        _, saved, _, _ = records(db, task)
        state = json.loads(saved.content)
        assert state['calls'] == 14
        audit = state['storyboard_quality_result']
        assert audit['status'] == (outcome if outcome in ('accepted', 'revised') else 'unavailable')
        if outcome.startswith('missing_'):
            assert audit['reason'] == 'invalid_reply'
            assert state['suggested_youtube_title'] == original.suggested_title()
        assert audit['second_pass'] is False
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == task_id, AgentRun.agent_name == 'whiteboard_storyboard_quality')))
        assert len(runs) == 1
        assert runs[0].model == audit['reviewer_model'] == 'gemini-flash-3.8'
        assert audit['author_model'] == 'kimi-2.7' and audit['independent_model_selected']
        assert runs[0].status == ('failed' if outcome == 'provider_unavailable' else 'completed')


@pytest.mark.parametrize('author,regions,expected', [
    ('kimi-2.7', 'gemini-flash-3.8', 'gemini-flash-3.8'),
    ('gemini-flash-3.8', 'gemini-flash-3.8', 'grok-4.6'),
    ('gemini-pro-test', 'gemini-flash-3.8', 'grok-4.6'),
    ('grok-4.6', 'grok-4.6', 'gemini-flash-3.8'),
    ('kimi-2.7', 'google/vision', 'gemini-flash-3.8'),
])
def test_versioned_quality_model_selection(author, regions, expected):
    from app.content.whiteboard.runtime import WhiteboardModels, storyboard_quality_model
    models = WhiteboardModels(storyboard=author, image='image-test', speech='speech-test', regions=regions)
    assert storyboard_quality_model(models, 0) is None
    assert storyboard_quality_model(models, 1) == author
    assert storyboard_quality_model(models, 2) == expected
    assert author != expected


@pytest.mark.parametrize('motion', [False, True])
def test_production_factory_constructs_separate_editor_without_provider_calls(environment, tmp_path, motion):
    from types import SimpleNamespace
    from app.content.whiteboard.worker import build_pipeline
    factory, settings, product_id, _ = environment
    settings = settings.model_copy(update={'motion_lite_enabled': True})
    with factory() as db:
        task = api._queue(db, db.get(Product, product_id), api.CreateJob(
            topic='Проверка логики причин и следствий', visual_review=False,
            video_format='motion_lite' if motion else 'whiteboard_marker'), settings)
        _, _, _, payload = records(db, task)
    pipeline = build_pipeline(settings, payload, SimpleNamespace(directory=tmp_path))
    assert pipeline.storyboard is not pipeline.quality_reviewer
    assert type(pipeline.storyboard) is type(pipeline.quality_reviewer)
    assert pipeline.storyboard.model == payload.models.storyboard == 'kimi-2.7'
    assert pipeline.quality_reviewer.model == 'gemini-flash-3.8'
    assert required_calls(payload.request) == payload.max_api_calls
    legacy = payload.model_copy(update={'request': payload.request.model_copy(update={'quality_policy_version': 1})})
    assert build_pipeline(settings, legacy, SimpleNamespace(directory=tmp_path)).quality_reviewer is None


@pytest.mark.asyncio
async def test_v2_never_substitutes_author_for_missing_independent_editor(environment, monkeypatch):
    # This historic budget/editor test deliberately uses fake ID3/MP4 bytes.
    # Real media readiness is independently exercised by protected renderer tests.
    from app.content.whiteboard import media_validation
    monkeypatch.setattr(media_validation, 'validate_speech_clip', lambda *_: {})
    monkeypatch.setattr(media_validation, 'validate_media_readiness', lambda *_: {})
    factory, settings, product_id, _ = environment
    with factory() as db:
        task = api._queue(db, db.get(Product, product_id), api.CreateJob(
            topic='Проверка независимости редактора', cta_position='off', visual_review=False), settings)
        task_id = task.id
    approve(environment, task_id)

    def build(settings, payload, store):
        pipe = fake_factory(settings, payload, store)

        class Author:
            async def plan(self, req):
                return storyboard()

            async def review(self, draft, req):
                pytest.fail('A v2 author must not review its own story')

        pipe.storyboard = Author()
        pipe.quality_reviewer = pipe.storyboard
        return pipe

    await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
    with factory() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.COMPLETED
        _, saved, _, _ = records(db, task)
        state = json.loads(saved.content)
        assert state['calls'] == 13
        assert state['storyboard_quality_result']['status'] == 'unavailable'
        assert state['storyboard_quality_result']['reason'] == 'reviewer_missing'
        assert not list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == task_id, AgentRun.agent_name == 'whiteboard_storyboard_quality')))


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['regressed', 'unresolved', 'fixed', 'advisory', 'duplicate_cta', 'question'])
async def test_v2_literal_gate_and_advisory_fallback_before_media(tmp_path, case):
    from app.content.whiteboard.adapters import with_call_to_action, closing_beat
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.content.whiteboard.runtime import ReadinessError
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakeSpeech, FakeRegions, FakeRenderer
    from test_whiteboard_length_and_cta import story

    req = request(quality_policy_version=2, cta_position='middle', request_generation=True)
    raw = story(3)
    answer = 'Это точный финальный ответ.'
    raw.packaging = ShortsPackaging(formula='F01', central_question='Зачем нужен тестовый объект?',
        central_answer=answer, visual_payoff='Схема тестового объекта.', youtube_title='Зачем нужен объект?',
        roles=['HOOK', 'CLUE', 'TENSION', 'MECHANISM', 'MECHANISM', 'REVEAL'], ending='demonstration')
    raw.scenes[-1].beats[-1].narration = answer
    if case in ('unresolved', 'fixed'):
        raw.scenes[0].beats[0].narration = answer
    if case == 'duplicate_cta':
        raw.scenes[0].beats[0].narration = closing_beat(req).narration
    if case == 'question':
        raw.scenes[0].beats[0].narration = answer.rstrip('.') + '?'
    if case == 'advisory':
        raw.packaging.roles = ['HOOK', 'REVEAL', 'TENSION', 'MECHANISM', 'MECHANISM', 'REVEAL']
    draft = with_call_to_action(raw, req)
    candidate = draft.model_copy(deep=True)
    if case == 'regressed':
        candidate.scenes[0].beats[0].narration = answer
    elif case == 'fixed':
        candidate.scenes[0].beats[0].narration = 'Посмотрим на исходный объект.'
    calls, progress = [], []

    class MediaStarted(Exception):
        pass

    class Author:
        async def plan(self, req):
            calls.append('draft')
            return draft

    class Editor:
        async def review(self, draft, req):
            calls.append('review')
            return candidate

    class Images:
        async def generate(self, scene, req):
            calls.append('image')
            assert scene == (draft if case == 'regressed' else candidate).scenes[0]
            raise MediaStarted()

    pipe = WhiteboardPipeline(storyboard=Author(), quality_reviewer=Editor(), images=Images(),
        speech=FakeSpeech(), regions=FakeRegions(), renderer=FakeRenderer(), sanitizer=PrivacyGateway(),
        progress=progress.append)
    blocked = case in ('unresolved', 'duplicate_cta')
    if blocked:
        with pytest.raises(ReadinessError, match='storyboard_unresolved'):
            await pipe.produce(req, tmp_path/'video.mp4', approval_verified=True)
        assert calls == ['draft', 'review']
    else:
        with pytest.raises(MediaStarted):
            await pipe.produce(req, tmp_path/'video.mp4', approval_verified=True)
        assert calls == ['draft', 'review', 'image']
    audit = next(item['storyboard_quality_result'] for item in progress if 'storyboard_quality_result' in item)
    assert audit['media_blocked'] is blocked
    if case == 'regressed':
        assert audit['status'] == 'unavailable' and audit['reason'] == 'regressed'
    if case == 'unresolved':
        assert audit['blocking_story_issues'] == ['REPEATED_ANSWER_ACROSS_CTA']
    if case == 'duplicate_cta':
        assert audit['blocking_story_issues'] == ['DUPLICATE_CTA']
    if case == 'advisory':
        assert 'EARLY_REVEAL' in audit['advisory_story_issues'] and not audit['blocking_story_issues']


@pytest.mark.asyncio
async def test_interrupted_v2_editor_uses_cached_draft_without_repeat(tmp_path):
    from app.content.whiteboard.checkpoints import CheckpointStore, CheckpointError
    from app.content.whiteboard.contracts import WhiteboardStoryboard
    from app.content.whiteboard.quality import QualityReviewResult
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.privacy import PrivacyGateway
    from test_whiteboard import FakeSpeech, FakeRegions, FakeRenderer

    req = request(quality_policy_version=2, cta_position='off', request_generation=True)
    draft = storyboard()
    models = dict(storyboard='writer', image='image', speech='speech', regions='editor')
    store = CheckpointStore(tmp_path/'stages', req, models=models)
    async def save_draft():
        return draft
    async def interrupted():
        raise TimeoutError('simulated interruption after paid stage began')

    await store.json_stage('storyboard-draft', save_draft, WhiteboardStoryboard)
    with pytest.raises(TimeoutError):
        await store.json_stage('storyboard-quality', interrupted, QualityReviewResult)
    assert store.reset_unfinished() == []
    with pytest.raises(CheckpointError):
        store.load('storyboard-quality')

    progress = []
    class MediaStarted(Exception):
        pass
    class Author:
        async def plan(self, req):
            pytest.fail('A finished draft must never be regenerated')
    class Editor:
        async def review(self, draft, req):
            pytest.fail('An interrupted advisory review must never be repeated')
    class Images:
        async def generate(self, scene, req):
            assert scene == draft.scenes[0]
            raise MediaStarted()

    pipe = WhiteboardPipeline(storyboard=Author(), quality_reviewer=Editor(), images=Images(),
        speech=FakeSpeech(), regions=FakeRegions(), renderer=FakeRenderer(), sanitizer=PrivacyGateway(),
        progress=progress.append, checkpoints=store)
    with pytest.raises(MediaStarted):
        await pipe.produce(req, tmp_path/'video.mp4', approval_verified=True)
    saved = QualityReviewResult.model_validate_json(store.load('storyboard-quality'))
    assert saved.status == 'unavailable' and saved.reason == 'already_attempted'
    assert saved.storyboard == draft.model_dump()
    manifest = json.loads((store.directory/'manifest.json').read_text())
    stage = manifest['stages']['storyboard-quality']
    assert stage['recovered_without_provider'] is True and stage['billing_status'] == 'unknown'
    audit = next(item['storyboard_quality_result'] for item in progress if 'storyboard_quality_result' in item)
    assert audit['reason'] == 'already_attempted' and not audit['media_blocked']
    # Unfinished mandatory stages retain the previous protection.
    with pytest.raises(CheckpointError):
        await store.json_stage('storyboard', save_draft, WhiteboardStoryboard, interrupted_value=draft)
