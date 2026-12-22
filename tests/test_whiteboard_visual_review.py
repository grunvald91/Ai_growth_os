"""One-pass advice, author authority, immutable approval, billing and cache safety."""
import json
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.api import whiteboard as api
from app.content.whiteboard.checkpoints import CheckpointStore, CheckpointError
from app.content.whiteboard.jobs import queue_job, records, owner_task
from app.content.whiteboard.review import VisualIssue, VisualReview, VisualDecision, IssueDecision, OpenRouterVisualCritic, LLMVisualAuthor
from app.content.whiteboard.runtime import configured_models, ReadinessError
from app.content.whiteboard.worker import run_whiteboard_once
from app.content.whiteboard.__main__ import render_checkpoint
from app.llm.schemas import LLMResponse
from app.models.domain import AgentRun, Task, TaskStatus
from test_whiteboard import storyboard, request, PNG
from test_whiteboard_checkpoints import MODELS
from test_whiteboard_jobs import environment, client, fake_factory, approve, ready
from test_whiteboard_render import tone


def issue(index=0, *, severity='major', category='mechanics', confidence='high'):
    return VisualIssue(id=f's{index}-hook', scene_index=index, beat_index=0,
        severity=severity, confidence=confidence, category=category,
        evidence='Крюк нарисован под носом самолёта вместо хвостовой части.',
        correction='Показать крюк под задней частью самолёта, направленный к тросу.')


def review(*issues):
    return VisualReview(checked_scenes=[0, 1, 2], issues=list(issues))


def decision(report, *, accept=True):
    return VisualDecision(decisions=[IssueDecision(issue_id=i.id, accept=accept and i.eligible,
        reason='Это существенное несоответствие исходной механике.' if accept and i.eligible
        else 'Совет не требуется для исходной задачи и не принят.') for i in report.issues])


def grouped_author_response():
    return {'review': {'accepted': [{'issue_id':'s0-hook', 'scene_index':0, 'beat_index':0,
        'reason':'Исправить подтверждённое расположение крюка.',
        'correction':'Показать крюк под хвостом самолёта.'}], 'rejected':[
        {'issue_id':'s1-hook', 'scene_index':1, 'beat_index':0,
         'reason':'Стилистическое изменение не требуется.'}]}}


def test_author_grouped_endpoint_response_preserves_explicit_decisions():
    report = review(issue(), issue(1, category='style'))
    value = VisualDecision.from_author_json(json.dumps(grouped_author_response()), report)
    assert [(d.issue_id,d.accept) for d in value.decisions] == [('s0-hook',True),('s1-hook',False)]
    assert value.accepted(report,0) == (report.issues[0],)


@pytest.mark.parametrize('change',['unknown','duplicate','missing','wrong_scene','extra','accept_style'])
def test_author_grouped_response_cannot_expand_or_ambiguously_change_decisions(change):
    report=review(issue(),issue(1,category='style'));body=grouped_author_response()
    accepted=body['review']['accepted'];rejected=body['review']['rejected']
    if change=='unknown':accepted[0]['issue_id']='s2-other'
    if change=='duplicate':accepted.append(dict(accepted[0]))
    if change=='missing':rejected.clear()
    if change=='wrong_scene':accepted[0]['scene_index']=2
    if change=='extra':accepted[0]['new_narration']='Change the entire story'
    if change=='accept_style':accepted.extend(rejected);rejected.clear()
    with pytest.raises(ValueError):VisualDecision.from_author_json(json.dumps(body),report)


def pipeline_factory(seen, report, *, fail=False, selected=True):
    def build(settings, payload, store):
        p = fake_factory(settings, payload, store)
        p.visual_review = True; p.max_api_calls = payload.max_api_calls
        original = p.images
        class Images:
            async def generate(self, *args):
                seen.append('image'); return await original.generate(*args)
            async def revise(self, scene, req, corrections):
                seen.append(('revise', corrections[0].scene_index))
                assert all(i.eligible for i in corrections)
                assert scene == storyboard().scenes[corrections[0].scene_index]
                # Distinct valid PNG: only the chosen scene changes.
                from PIL import Image
                import io
                image = Image.new('RGB', (180, 320), '#ddd')
                output = io.BytesIO(); image.save(output, format='PNG'); return output.getvalue()
        class Critic:
            async def review(self, story, images):
                seen.append('critic'); assert len(images) == 3 and seen[:3] == ['image'] * 3
                if fail: raise TimeoutError('billing unknown')
                return report
        class Author:
            async def decide(self, story, advice):
                seen.append('author'); return decision(advice, accept=selected)
        original_regions = p.regions
        class Regions:
            async def detect(self, scene, image):
                seen.append(('regions', image))
                return await original_regions.detect(scene, image)
        p.images = Images(); p.critic = Critic(); p.visual_author = Author(); p.regions = Regions()
        return p
    return build


def reviewed_job(environment, maximum=19):
    factory, settings, product, _ = environment
    with factory() as db:
        task = queue_job(db, request(product_id=product), configured_models(settings),
                         max_api_calls=maximum, visual_review=True)
        return task.id


@pytest.mark.asyncio
async def test_worker_reviews_all_scenes_once_author_selects_one_and_detects_final_images(environment):
    factory, settings, product, _ = environment
    task = reviewed_job(environment); approve(environment, task)
    seen=[]
    report = review(issue(), issue(1, category='style'), issue(2, confidence='uncertain'))
    build = pipeline_factory(seen, report)
    assert await run_whiteboard_once(factory, settings, factory=build, readiness=ready) == 1
    assert seen.count('critic') == seen.count('author') == 1
    assert [x for x in seen if isinstance(x, tuple) and x[0]=='revise'] == [('revise',0)]
    regions = [x[1] for x in seen if isinstance(x, tuple) and x[0]=='regions']
    assert regions[0] != regions[1] == regions[2]
    with factory() as db:
        saved_task = db.get(Task, task)
        assert saved_task.status == TaskStatus.COMPLETED
        state = json.loads(records(db, saved_task)[1].content)
        assert state['calls'] == 16  # 13 base + critic + author + one redraw
        assert state['progress_done'] == state['progress_total'] == 17
        audit = state['visual_review_result']
        assert audit['critic_passes']==1 and audit['redrawn_scenes']==[0]
        assert not audit['revised_images_reviewed_again'] and audit['human_review_required']
        for index, hashes in enumerate(audit['images']):
            assert (hashes['original_sha256'] != hashes['final_sha256']) == (index==0)
        runs=list(db.scalars(select(AgentRun)))
        assert sum(r.agent_name=='whiteboard_image_revision' for r in runs)==1
        assert sum(r.agent_name=='whiteboard_visual_review' for r in runs)==1
        assert sum(r.agent_name=='whiteboard_visual_decision' for r in runs)==1
        directory=store_path(settings, product, task)
        _,_,_,payload=records(db,saved_task)
    before=list(seen)
    store=CheckpointStore(directory,payload.request,models=payload.models.model_dump(),visual_review=True)
    replay=build(settings,payload,store)
    await replay.produce(payload.request,directory.parent/'replay.mp4',approval_verified=True)
    assert seen==before  # No repeated paid review or redraw, even on an offline replay.
    with client() as browser:
        page=browser.get(f'/studio/products/{product}/whiteboard/{task}')
        assert 'Крюк нарисован' in page.text and 'Решение автора' in page.text
        assert 'Второго прохода критика' in page.text


def store_path(settings, product, task):
    from app.content.whiteboard.jobs import job_directory
    return job_directory(settings.products_root,product,task)/'stages'


@pytest.mark.asyncio
@pytest.mark.parametrize('report', [review(), review(issue(severity='minor')), review(issue(category='style')), review(issue(confidence='uncertain'))])
async def test_no_essential_advice_skips_author_and_all_redraws(environment, report):
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task)
    seen=[]
    await run_whiteboard_once(factory,settings,factory=pipeline_factory(seen,report),readiness=ready)
    assert seen.count('critic')==1 and 'author' not in seen
    assert not any(isinstance(x,tuple) and x[0]=='revise' for x in seen)
    with factory() as db:
        t=db.get(Task,task);assert t.status==TaskStatus.COMPLETED
        assert json.loads(records(db,t)[1].content)['calls']==14


@pytest.mark.asyncio
async def test_author_can_reject_major_advice_without_redrawing(environment):
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task);seen=[]
    await run_whiteboard_once(factory,settings,factory=pipeline_factory(seen,review(issue()),selected=False),readiness=ready)
    assert seen.count('author')==1 and not any(isinstance(x,tuple) and x[0]=='revise' for x in seen)
    with factory() as db:
        assert json.loads(records(db,db.get(Task,task))[1].content)['calls']==15


@pytest.mark.asyncio
async def test_all_three_redraws_are_bounded_and_charged_once(environment):
    factory,settings,product,_=environment;task=reviewed_job(environment,maximum=19);approve(environment,task);seen=[]
    await run_whiteboard_once(factory,settings,factory=pipeline_factory(seen,review(*(issue(i) for i in range(3)))),readiness=ready)
    assert seen.count('critic')==1 and seen.count('author')==1
    assert len([x for x in seen if isinstance(x,tuple) and x[0]=='revise'])==3
    with factory() as db:
        t=db.get(Task,task);assert t.status==TaskStatus.COMPLETED
        assert json.loads(records(db,t)[1].content)['calls']==18


@pytest.mark.asyncio
async def test_failed_critic_keeps_originals_and_completes_without_retry(environment):
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task);seen=[]
    settings=settings.model_copy(update={'whiteboard_auto_resume_attempts':0})
    build=pipeline_factory(seen,review(),fail=True)
    await run_whiteboard_once(factory,settings,factory=build,readiness=ready)
    assert await run_whiteboard_once(factory,settings,factory=build,readiness=ready)==0
    assert seen.count('critic') == 1 and 'author' not in seen
    assert len([x for x in seen if isinstance(x, tuple) and x[0] == 'regions']) == 3
    with factory() as db:
        t=db.get(Task,task);state=json.loads(records(db,t)[1].content)
        assert t.status==TaskStatus.COMPLETED and state['calls']==14
        audit=state['visual_review_result']
        assert audit['critic_unavailable_reason']=='provider_unavailable'
        assert audit['review']['checked_scenes']==[] and audit['redrawn_scenes']==[]


@pytest.mark.asyncio
@pytest.mark.parametrize('interrupted', [False, True])
async def test_optional_redraw_failure_or_interruption_keeps_original_without_second_charge(environment, interrupted):
    import asyncio
    from app.content.whiteboard.jobs import resume_job

    factory, settings, product, _ = environment
    settings = settings.model_copy(update={'whiteboard_auto_resume_attempts': 0})
    task = reviewed_job(environment)
    approve(environment, task)
    seen = []
    base = pipeline_factory(seen, review(issue()))

    def build(settings, payload, store):
        pipe = base(settings, payload, store)
        original = pipe.images

        class Images:
            async def generate(self, *args):
                return await original.generate(*args)

            async def revise(self, scene, req, corrections):
                seen.append(('revise', corrections[0].scene_index))
                if interrupted:
                    raise asyncio.CancelledError()
                raise TimeoutError('optional redraw outcome unknown')

        pipe.images = Images()
        return pipe

    if interrupted:
        with pytest.raises(asyncio.CancelledError):
            await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
        with factory() as db:
            assert db.get(Task, task).status == TaskStatus.FAILED
            resume_job(db, product, task, confirmed=True, decided_by='owner')
    await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
    assert seen.count(('revise', 0)) == 1
    assert seen.count('critic') == seen.count('author') == 1
    with factory() as db:
        saved = db.get(Task, task)
        assert saved.status == TaskStatus.COMPLETED
        state = json.loads(records(db, saved)[1].content)
        assert state['calls'] == 16
        assert state['advisory_revision_attempts'] == [0]
        audit = state['visual_review_result']
        assert audit['redrawn_scenes'] == []
        assert audit['redraw_not_changed_scenes'] == [0]
        assert all(item['original_sha256'] == item['final_sha256'] for item in audit['images'])
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == task, AgentRun.agent_name == 'whiteboard_image_revision')))
        assert len(runs) == 1



def test_review_is_immutable_and_insufficient_budget_is_rejected_before_queue(environment):
    factory,settings,product,_=environment
    with client() as browser:
        index=browser.get(f'/studio/products/{product}/whiteboard')
        assert 'value="once" selected' in index.text and 'value="auto" selected' in index.text
        rejected=browser.post(f'/products/{product}/whiteboard/jobs',json={'topic':'Почему самолёт садится на авианосец','max_api_calls':13,'visual_review':True})
        assert rejected.status_code==422
    with factory() as db:assert list(db.scalars(select(Task)))==[]
    task=reviewed_job(environment)
    with factory() as db:
        t=owner_task(db,product,task);source,_,_,payload=records(db,t)
        assert payload.visual_review
        source.content=source.content.replace('"visual_review":true','"visual_review":false');db.commit()
        with pytest.raises(ReadinessError,match='approval_invalid'):records(db,t)


def test_policy_change_cannot_reuse_old_approved_media(tmp_path):
    req=request();CheckpointStore(tmp_path/'old',req,models=MODELS)
    with pytest.raises(CheckpointError):CheckpointStore(tmp_path/'old',req,models=MODELS,visual_review=True)


def test_author_cannot_accept_minor_or_unknown_advice():
    for item in [issue(severity='minor'),issue(category='style'),issue(confidence='uncertain')]:
        result=VisualDecision(decisions=[IssueDecision(issue_id=item.id,accept=True,reason='Неверное решение в тесте должно быть остановлено.')])
        with pytest.raises(ValueError):result.check_for(review(item))
    with pytest.raises(ValueError):VisualDecision(decisions=[]).check_for(review(issue()))
    with pytest.raises(ValidationError):review(issue(),issue())


def test_substantial_issues_are_not_limited_to_three_or_twelve():
    report=review(*[issue().model_copy(update={'id':f's0-hook-{i}'}) for i in range(15)])
    result=decision(report)
    assert len(result.accepted(report,0))==15


@pytest.mark.asyncio
async def test_vision_adapter_sends_three_images_in_one_request_and_rejects_incomplete_reply():
    seen=[]
    def handler(req):
        data=json.loads(req.content);seen.append(data)
        assert sum(x['type']=='image_url' for x in data['messages'][0]['content'])==3
        return httpx.Response(200,json={'choices':[{'message':{'content':review(issue()).model_dump_json()}}]})
    async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/',transport=httpx.MockTransport(handler)) as c:
        got=await OpenRouterVisualCritic(api_key='test',model='vision',client=c).review(storyboard(),(PNG,)*3)
        assert got.issues[0].category=='mechanics'
    assert len(seen)==1


@pytest.mark.asyncio
async def test_primary_author_uses_own_model_and_cannot_rewrite_story():
    seen=[]
    class Provider:
        async def generate(self, req):
            seen.append(req)
            return LLMResponse(model=req.model,content=decision(review(issue())).model_dump_json())
    author=LLMVisualAuthor(Provider(),model='primary-author')
    got=await author.decide(storyboard(),review(issue()))
    assert got.accepted(review(issue()),0) and seen[0].model=='primary-author'
    assert 'storyboard' in json.loads(seen[0].messages[0].content)


@pytest.mark.asyncio
@pytest.mark.parametrize('category', ['mechanics', 'spoiler'])
async def test_real_mp4_and_offline_rerender_keep_the_selected_redraw(environment, tmp_path, tone, category):
    from PIL import Image
    from app.content.whiteboard.render import MarkerSweepRenderer
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task);seen=[]
    base=pipeline_factory(seen,review(issue(category=category)))
    def build(settings,payload,store):
        p=base(settings,payload,store)
        class Speech:
            async def synthesize(self,*args,**kwargs):return tone
        p.speech=Speech();p.renderer=MarkerSweepRenderer(width=180,height=320,fps=5)
        return p
    await run_whiteboard_once(factory,settings,factory=build,readiness=ready)
    directory=store_path(settings,product,task)
    with factory() as db:
        t=db.get(Task,task);assert t.status==TaskStatus.COMPLETED
    meta=json.loads((directory.parent/'output/video.json').read_text())
    assert meta['visual_review']['redrawn_scenes']==[0]
    if category == 'spoiler':
        assert meta['visual_review']['semantic_visual_findings'] == [
            {'id':'s0-hook', 'scene_index':0, 'category':'spoiler', 'resolution':'redrawn_not_rechecked'}]
    else:
        assert 'semantic_visual_findings' not in meta['visual_review']
    before=list(seen)
    replay=render_checkpoint(directory,tmp_path/'replay.mp4',width=180,height=320,fps=5)
    assert replay['provider_calls']==0 and seen==before
    assert json.loads((tmp_path/'replay.json').read_text())['visual_review']==meta['visual_review']
    with (Image.open(tmp_path/'replay.png') as cover,
          Image.open(directory.parent/'output/video.png') as original_cover):
        # Both routes must retain the selected redraw and render the same
        # spoiler-free opening composition, not the full gray scene.
        replay_rgb = cover.convert('RGB')
        assert replay_rgb.tobytes() == original_cover.convert('RGB').tobytes()
        gray = sum(pixel == (221,221,221) for pixel in replay_rgb.getdata())
        assert 100 < gray < replay_rgb.width * replay_rgb.height * .8


@pytest.mark.asyncio
async def test_cancel_during_critic_prevents_primary_decision_and_redraw(environment):
    from app.content.whiteboard.jobs import cancel_job
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task);seen=[]
    base=pipeline_factory(seen,review(issue()))
    def build(settings,payload,store):
        p=base(settings,payload,store);original=p.critic
        class Critic:
            async def review(self,*args):
                result=await original.review(*args)
                with factory() as db:cancel_job(db,product,task)
                return result
        p.critic=Critic();return p
    await run_whiteboard_once(factory,settings,factory=build,readiness=ready)
    assert seen==['image','image','image','critic']
    with factory() as db:
        t=db.get(Task,task);assert t.status==TaskStatus.CANCELLED
        assert json.loads(records(db,t)[1].content)['calls']==5


@pytest.mark.asyncio
async def test_adversarial_author_cannot_expand_scope_into_stylistic_redraws(environment):
    factory,settings,product,_=environment;task=reviewed_job(environment);approve(environment,task);seen=[]
    settings=settings.model_copy(update={'whiteboard_auto_resume_attempts':0})
    report=review(issue(),issue(1,category='style'))
    base=pipeline_factory(seen,report)
    def build(settings,payload,store):
        p=base(settings,payload,store)
        class Author:
            async def decide(self,*args):
                seen.append('author')
                return VisualDecision(decisions=[IssueDecision(issue_id=i.id,accept=True,
                    reason='Попытка принять всё должна остановить платную перерисовку.') for i in report.issues])
        p.visual_author=Author();return p
    await run_whiteboard_once(factory,settings,factory=build,readiness=ready)
    assert seen.count('author')==1 and not any(isinstance(x,tuple) and x[0]=='revise' for x in seen)
    with factory() as db:
        t=db.get(Task,task);assert t.status==TaskStatus.COMPLETED
        state=json.loads(records(db,t)[1].content)
        assert state['calls']==15 and state['visual_review_result']['author_decision_fallback']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['invalid_reply', 'provider_unavailable'])
async def test_author_falls_back_without_repeating_paid_calls(environment, kind):
    import httpx
    factory, settings, product_id, _ = environment
    task_id = reviewed_job(environment)
    approve(environment, task_id)
    attempts = []
    def build(settings, payload, store):
        pipeline = pipeline_factory([], review(issue()))(settings, payload, store)
        class MalformedAuthor:
            async def decide(self, storyboard, advice):
                attempts.append(1)
                if kind == 'provider_unavailable':
                    request = httpx.Request('POST', 'https://api.claudehub.fun/v1/chat/completions')
                    response = httpx.Response(502, request=request)
                    raise httpx.HTTPStatusError('test upstream', request=request, response=response)
                # Reproduces the production Pydantic ValidationError after a
                # paid author decision response, not a transport outage.
                return VisualDecision.model_validate({
                    'decisions': [{'issue_id': 's0-hook', 'accept': 'not-a-boolean',
                                   'reason': 'This value cannot be validated'}]})
        pipeline.visual_author = MalformedAuthor()
        return pipeline
    assert await run_whiteboard_once(factory, settings, factory=build, readiness=ready) == 1
    with factory() as db:
        task = db.get(Task, task_id)
        assert task.status == TaskStatus.COMPLETED
        state = json.loads(records(db, task)[1].content)
        assert state['calls'] == 15  # base 13 + critic + one failed author call
        assert state['visual_review_result']['author_decision_fallback'] is True
        assert state['visual_review_result']['author_decision_fallback_kind'] == kind
        assert state['visual_review_result']['human_review_required'] is True
        assert state['visual_review_result']['redrawn_scenes'] == []
        assert not state.get('errors')
        assert len(attempts) == 1
        assert sum(run.agent_name == 'whiteboard_visual_decision' for run in db.scalars(
            select(AgentRun).where(AgentRun.task_id == task_id))) == 1
    with client() as browser:
        html = browser.get(f'/studio/products/{product_id}/whiteboard/{task_id}').text
        assert 'Исходные рисунки сохранены без перерисовки' in html
    manifest = json.loads((store_path(settings, product_id, task_id) / 'manifest.json').read_text())
    assert manifest['stages']['visual-decision']['status'] == 'complete'


@pytest.mark.asyncio
async def test_invalid_visual_author_json_has_specific_non_transient_error():
    from types import SimpleNamespace
    from app.content.whiteboard.review import InvalidAuthorDecision
    class Service:
        async def generate(self, request):
            return SimpleNamespace(content='invalid JSON')
    author = LLMVisualAuthor(Service(), model='test')
    with pytest.raises(InvalidAuthorDecision):
        await author.decide(storyboard(), review(issue()))


def test_critic_normalizes_safe_wrappers_aliases_and_keeps_good_findings():
    finding = {'scene': '0', 'beat': 0, 'priority': 'critical', 'confidence': 'certain',
               'type': 'mechanics', 'observation': 'Крюк виден под носом, а не сзади.',
               'suggested_fix': 'Перенести крюк к хвостовой части схемы.'}
    content = 'Review below:\n```json\n' + json.dumps({'review': {
        'scenes_checked': ['0', '1', '2'], 'findings': [
            finding, {**finding, 'beat': 5}, {**finding, 'scene_index': 1},
        ],
    }}) + '\n```'
    report = VisualReview.from_critic_reply([{'type': 'text', 'text': content}], storyboard())
    assert report.checked_scenes == [0, 1, 2]
    assert len(report.issues) == 1 and report.issues[0].eligible
    assert report.omitted_issue_count == 2
    assert report.issues[0].scene_index == 0
    assert VisualReview.model_validate_json(report.model_dump_json()) == report
    with pytest.raises(ValueError):
        VisualReview.from_critic_reply('looks good', storyboard())


def test_compact_recovery_requires_unique_exact_eligible_critic_ids():
    report = review(issue(), issue(1, category='style'))
    valid = VisualDecision.from_author_json(
        json.dumps({'accepted_ids': ['s0-hook']}), report, allow_compact=True)
    assert [(item.issue_id, item.accept) for item in valid.decisions] == [
        ('s0-hook', True), ('s1-hook', False)]
    for bad in (['s0-hook', 's0-hook'], ['s1-hook'], ['nonexistent']):
        with pytest.raises(ValueError):
            VisualDecision.from_author_json(json.dumps({'accepted_ids': bad}), report, allow_compact=True)


@pytest.mark.asyncio
async def test_initial_author_accepts_exact_compact_ids_without_requesting_a_retry():
    from types import SimpleNamespace
    calls = []
    class Service:
        async def generate(self, request):
            calls.append(request)
            return SimpleNamespace(content=json.dumps({'accepted_ids': ['s0-hook']}))
    author = LLMVisualAuthor(Service(), model='test')
    report = review(issue(), issue(1, category='style'))
    result = await author.decide(storyboard(), report)
    assert result.accepted(report, 0) == (report.issues[0],)
    assert not result.accepted(report, 1)
    assert len(calls) == 1


@pytest.mark.parametrize('position', ['start','middle','end','off'])
@pytest.mark.parametrize('count', [1,2,3,6])
@pytest.mark.parametrize('style', ['whiteboard_marker','motion_lite'])
def test_visual_phase_map_matches_selected_storyboard(position, count, style):
    from app.content.whiteboard.adapters import with_call_to_action
    from app.content.whiteboard.contracts import ShortsPackaging
    from app.content.whiteboard.visual_context import visual_story_context
    from test_whiteboard_length_and_cta import story, long_request

    req = long_request(duration_seconds='auto', cta_position=position, visual_style=style,
                       topic='Почему у колы фигурное дно?', call_to_action='Подпишитесь на наш канал!')
    raw = story(count)
    roles = ['HOOK'] + ['CLUE'] * (2 * count - 2) + ['REVEAL']
    raw.packaging = ShortsPackaging(formula='F01', central_question=req.topic,
        central_answer='Контрольный ответ о механизме.', visual_payoff='Контрольная демонстрация механизма.',
        youtube_title=req.topic, roles=roles, ending='demonstration')
    result = with_call_to_action(raw, req)
    context = visual_story_context(result, req)
    assert context['topic'] == req.topic and context['cta_position_verified']
    assert context['central_question'] == req.topic
    assert context['central_answer'] == raw.packaging.central_answer
    flat = [b for scene in context['scenes'] for b in scene['beats']]
    assert [b['role'] for b in flat if b['phase'] != 'cta'] == roles
    assert sum(b['last_authored_beat'] for b in flat) == 1
    assert [b['role'] for b in flat if b['last_authored_beat']] == ['REVEAL']
    if position == 'off':
        assert [b['phase'] for b in flat] == ['uninterrupted'] * (2 * count)
    else:
        cut = {'start':1, 'middle':count, 'end':2*count}[position]
        assert [b['phase'] for b in flat] == ['before_cta'] * cut + ['cta'] + ['after_cta'] * (2*count-cut)
        assert flat[cut]['role'] is None
        unknown = visual_story_context(raw, req)
        assert not unknown['cta_position_verified']
        assert all(b['phase'] == 'unknown' and b['role'] is None
                   for scene in unknown['scenes'] for b in scene['beats'])
    for i, scene in enumerate(context['scenes']):
        assert scene['scene_index'] == i
        assert [b['beat_index'] for b in scene['beats']] == list(range(len(result.scenes[i].beats)))
        assert raw.packaging.central_answer not in json.dumps(scene, ensure_ascii=False)
        assert raw.packaging.visual_payoff not in json.dumps(scene, ensure_ascii=False)


@pytest.mark.asyncio
async def test_visual_adapters_receive_phase_metadata_without_extra_requests():
    import base64
    from app.content.whiteboard.adapters import OpenRouterImageProvider, with_call_to_action
    from app.content.whiteboard.visual_context import visual_story_context
    from test_whiteboard_length_and_cta import story, long_request

    req = long_request(duration_seconds=30, scenes=3, cta_position='middle',
                       topic='Почему у колы фигурное дно?')
    draft = with_call_to_action(story(3), req)
    context = visual_story_context(draft, req)
    seen = []
    finding = issue(category='spoiler')

    def handler(http_request):
        body = json.loads(http_request.content)
        seen.append(body)
        if 'prompt' in body:
            return httpx.Response(200, json={'data':[{'b64_json':base64.b64encode(PNG).decode()}]})
        return httpx.Response(200, json={'choices':[{'message':{'content':review(finding).model_dump_json()}}]})

    async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', transport=httpx.MockTransport(handler)) as c:
        images = OpenRouterImageProvider(api_key='test', model='fixture', client=c)
        await images.generate(draft.scenes[0], req, scene_context=context['scenes'][0])
        await images.revise(draft.scenes[0], req, (finding,), scene_context=context['scenes'][0])
        critic = OpenRouterVisualCritic(api_key='test', model='vision', client=c)
        report = await critic.review(draft, (PNG,)*3, visual_context=context)
    assert len(seen) == 3 and report.issues[0].category == 'spoiler'
    for body in seen[:2]:
        assert req.topic in body['prompt'] and '"phase": "before_cta"' in body['prompt']
        assert 'explicit quantity' in body['prompt']
        assert 'exactly that number' in body['prompt']
        assert 'count those elements and correct any mismatch' in body['prompt']
    prompt = next(x['text'] for x in seen[2]['messages'][0]['content'] if x['type']=='text')
    assert req.topic in prompt and 'A later panel existing on the same static canvas is expected' in prompt
    assert 'Do not claim to have inspected rendered timestamps' in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize('selected', [True, False])
async def test_semantic_visual_audit_never_claims_redraw_verified(environment, selected):
    factory, settings, product, _ = environment
    task = reviewed_job(environment)
    approve(environment, task)
    seen = []
    report = review(issue(0, category='spoiler'), issue(1, category='subject', confidence='uncertain'),
                    issue(2, category='payoff'))
    await run_whiteboard_once(factory, settings, factory=pipeline_factory(seen, report, selected=selected), readiness=ready)
    with factory() as db:
        saved = db.get(Task, task)
        assert saved.status == TaskStatus.COMPLETED
        state = json.loads(records(db, saved)[1].content)
        audit = state['visual_review_result']
        expected = 'redrawn_not_rechecked' if selected else 'not_corrected'
        assert [(x['scene_index'], x['category'], x['resolution']) for x in audit['semantic_visual_findings']] == [
            (0, 'spoiler', expected), (2, 'payoff', expected)]
        assert state['calls'] == (17 if selected else 15)
        assert not audit['revised_images_reviewed_again']
    assert seen.count('critic') == seen.count('author') == 1


def test_semantic_findings_distinguish_unchanged_redraw_and_rejected_advice():
    from app.content.whiteboard.review import semantic_visual_findings

    report = review(issue(0, category='subject'), issue(1, category='spoiler'), issue(2, category='payoff'))
    accepted = decision(report)
    accepted.decisions[2].accept = False
    assert [f['resolution'] for f in semantic_visual_findings(report, accepted, [0,2])] == [
        'redrawn_not_rechecked', 'not_corrected', 'not_corrected']
    assert semantic_visual_findings(review(issue()), decision(review(issue())), [0]) == []
