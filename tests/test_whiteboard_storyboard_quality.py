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
    assert enabled.quality_policy_version == 1
    assert required_calls(enabled) == 14
    assert with_storyboard_quality(legacy, visual_review=False, explicit_limit=13) == legacy
    assert with_storyboard_quality(legacy, visual_review=True, explicit_limit=18) == legacy


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['accepted', 'revised', 'provider_unavailable', 'invalid_reply',
                                     'missing_packaging', 'missing_roles', 'missing_ending'])
async def test_worker_checks_logic_once_and_always_continues_to_media(environment, outcome):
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
        assert runs[0].status == ('failed' if outcome == 'provider_unavailable' else 'completed')
