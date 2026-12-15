"""Visual-only repair retains every original MP3 and refuses new speech."""
import hashlib
import io
import json

from PIL import Image

import pytest
from sqlalchemy import select
from app.api import whiteboard as api

from app.content.whiteboard.jobs import records, owner_task, job_directory, resume_job, digest
from app.content.whiteboard.repair import queue_visual_repair
from app.content.whiteboard.runtime import ReadinessError, DEFAULT_IMAGE_MODEL, GPT_IMAGE_MODEL
from app.content.whiteboard.worker import run_whiteboard_once
from app.models.domain import Task,TaskStatus
from test_whiteboard_jobs import environment,new_job,approve,ready,fake_factory,client
from test_whiteboard_visual_review import issue,review,decision


@pytest.mark.asyncio
async def test_visual_only_repair_generates_new_images_without_story_or_tts_and_preserves_audio(environment):
    factory,settings,product,_=environment
    source_id=new_job(environment,maximum=25);approve(environment,source_id)
    await run_whiteboard_once(factory,settings,factory=fake_factory,readiness=ready)
    original=job_directory(settings.products_root,product,source_id)/'stages'
    original_hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in original.glob('*speech.data')}
    with factory() as db:
        repair_id=queue_visual_repair(db,settings,product,source_id,image_model=GPT_IMAGE_MODEL).id
        _,state,approval,payload=records(db,owner_task(db,product,repair_id))
        assert payload.visual_repair_from==source_id and payload.inherited_calls==13
        assert payload.repair_regenerate_images and payload.max_api_calls==13
        assert json.loads(state.content)['calls']==0 and approval.status=='pending'
        assert json.loads(state.content)['attempts_started']==0
        assert payload.models.image == GPT_IMAGE_MODEL
        assert queue_visual_repair(db,settings,product,source_id,image_model=GPT_IMAGE_MODEL).id==repair_id
    with client() as browser:
        page=browser.get(f'/studio/products/{product}/whiteboard/{repair_id}')
        assert 'Новая озвучка запрещена' in page.text and 'В исходном задании было 13 API-вызовов' in page.text
    approve(environment,repair_id)
    seen=[]
    report=review(*(issue(i) for i in range(3)))

    def visibly_changed(png, marker):
        image = Image.open(io.BytesIO(png)).convert('RGB')
        image.putpixel((1, 1), (0, 255, marker))
        output = io.BytesIO()
        image.save(output, format='PNG')
        return output.getvalue()
    def build(settings,payload,store):
        assert payload.models.image == GPT_IMAGE_MODEL
        p=fake_factory(settings,payload,store);p.visual_review=True;p.max_api_calls=payload.max_api_calls
        initial=p.images
        class Images:
            async def generate(self,*args):
                seen.append('new image')
                return visibly_changed(await initial.generate(*args), 15)
            async def revise(self,*args):
                seen.append('redraw')
                return visibly_changed(await initial.generate(*args[:2]), 30)
        class Planner:
            async def plan(self,*args):pytest.fail('Original spoken story must never be regenerated')
        class Speech:
            async def synthesize(self,*args,**kwargs):pytest.fail('TTS must never run in a visual repair')
        class Critic:
            async def review(self,*args):seen.append('critic');return report
        class Author:
            async def decide(self,*args):seen.append('author');return decision(report)
        renderer=p.renderer
        class Renderer:
            async def render(self,scenes,*args):
                actual=[hashlib.sha256(audio).hexdigest() for s in scenes for audio in s.narration_chunks]
                assert sorted(actual)==sorted(original_hashes.values())
                return await renderer.render(scenes,*args)
        p.images=Images();p.storyboard=Planner();p.speech=Speech();p.critic=Critic();p.visual_author=Author();p.renderer=Renderer()
        return p
    await run_whiteboard_once(factory,settings,factory=build,readiness=ready)
    assert seen==['new image','new image','new image','critic','author','redraw','redraw','redraw']
    new=job_directory(settings.products_root,product,repair_id)/'stages'
    assert {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in new.glob('*speech.data')}==original_hashes
    assert (new/'storyboard.data').read_bytes()==(original/'storyboard.data').read_bytes()
    for index in range(3):
        old_picture = original/f'scene-{index:02}-image.data'
        new_picture = new/f'scene-{index:02}-image.data'
        revised_picture = new/f'scene-{index:02}-image-revised.data'
        assert hashlib.sha256(new_picture.read_bytes()).digest() != hashlib.sha256(old_picture.read_bytes()).digest()
        assert hashlib.sha256(revised_picture.read_bytes()).digest() != hashlib.sha256(old_picture.read_bytes()).digest()
    with factory() as db:
        t=owner_task(db,product,repair_id);assert t.status==TaskStatus.COMPLETED
        assert json.loads(records(db,t)[1].content)['calls']==11  # 3 new + 3 regions + critic + author + 3 revisions
        next_repair=queue_visual_repair(db,settings,product,source_id)
        assert next_repair.id != repair_id and next_repair.status == TaskStatus.WAITING_APPROVAL
        with pytest.raises(ReadinessError):queue_visual_repair(db,settings,product,repair_id)
    assert len(original_hashes)==6


@pytest.mark.asyncio
async def test_missing_original_audio_blocks_before_any_new_provider(environment):
    factory,settings,product,_=environment;source=new_job(environment,maximum=25);approve(environment,source)
    await run_whiteboard_once(factory,settings,factory=fake_factory,readiness=ready)
    with factory() as db:repair=queue_visual_repair(db,settings,product,source).id
    approve(environment,repair)
    path=job_directory(settings.products_root,product,source)/'stages/scene-00-beat-00-speech.data'
    path.write_bytes(b'corrupt')
    def never(*args):pytest.fail('Corrupt audio must block before constructing any media provider')
    await run_whiteboard_once(factory,settings,factory=never,readiness=ready)
    with factory() as db:
        t=owner_task(db,product,repair);assert t.status==TaskStatus.FAILED
        assert json.loads(records(db,t)[1].content)['calls']==0


@pytest.mark.asyncio
async def test_repair_endpoint_is_owner_scoped_and_creates_only_one_pending_approval(environment):
    factory,settings,product,other=environment;source=new_job(environment,maximum=25);approve(environment,source)
    await run_whiteboard_once(factory,settings,factory=fake_factory,readiness=ready)
    with client() as browser:
        assert browser.post(f'/studio/products/{other}/whiteboard/{source}/repair').status_code==404
        path=f'/studio/products/{product}/whiteboard/{source}/repair'
        a=browser.post(path,follow_redirects=False);b=browser.post(path,follow_redirects=False)
        assert a.status_code==b.status_code==303 and a.headers['location']==b.headers['location']
        repair_page=browser.get(a.headers['location'])
        assert repair_page.status_code==200
        assert 'Задание на перерисовку создано' in repair_page.text
        assert 'Подтвердить перерисовку' in repair_page.text
        assert 'Новая озвучка запрещена' in repair_page.text
        jobs=browser.get(f'/studio/products/{product}/whiteboard/jobs.json').json()
        repair_job=next(item for item in jobs if item.get('visual_repair_from'))
        assert repair_job['repair_regenerate_images'] is True
        assert repair_job['status']=='waiting_approval' and repair_job['calls']==0
        index=browser.get(f'/studio/products/{product}/whiteboard')
        assert 'Перерисовка ·' in index.text and 'Подтвердить перерисовку' in index.text
    with factory() as db:
        tasks=list(db.scalars(select(Task)));assert len(tasks)==2
        pending=next(t for t in tasks if t.id!=source)
        assert pending.status==TaskStatus.WAITING_APPROVAL
        assert records(db,pending)[2].status=='pending'


@pytest.mark.asyncio
async def test_visual_repair_has_a_new_separately_approved_budget_despite_spent_source_attempts(environment):
    factory,settings,product,_=environment
    source=new_job(environment,maximum=25)
    approve(environment,source)
    await run_whiteboard_once(factory,settings,factory=fake_factory,readiness=ready)
    with factory() as db:
        task=owner_task(db,product,source)
        _,state,_,_=records(db,task)
        value=json.loads(state.content)
        assert value['calls']==13
        # Simulate extra begun provider calls that received HTTP 502,
        # then were refunded only by the historical logical ledger.
        value['attempts_started']=23
        state.content=json.dumps(value)
        db.commit()
        fresh=queue_visual_repair(db,settings,product,source)
        assert fresh.status==TaskStatus.WAITING_APPROVAL
        _,state,approval,payload=records(db,fresh)
        assert payload.inherited_calls==13 and payload.max_api_calls==13
        assert json.loads(state.content)['attempts_started']==0
        assert approval.status=='pending'


@pytest.mark.asyncio
async def test_failed_new_repair_is_reopened_from_saved_checkpoints_instead_of_requeued(environment):
    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        repair = queue_visual_repair(db, settings, product, source).id
    approve(environment, repair)
    with factory() as db:
        task = owner_task(db, product, repair)
        _, state, _, payload = records(db, task)
        assert payload.repair_regenerate_images
        value = json.loads(state.content)
        value.update(calls=1, attempts_started=1, error='provider_server_error',
                     stage='image', failed_stage='image')
        state.content = json.dumps(value)
        task.status = TaskStatus.FAILED
        db.commit()
        assert queue_visual_repair(db, settings, product, source).id == repair
        resumed = resume_job(db, product, repair, confirmed=True, decided_by='owner')
        assert resumed.status == TaskStatus.QUEUED
        assert json.loads(records(db, resumed)[1].content)['calls'] == 1


@pytest.mark.asyncio
async def test_html_approval_shows_queued_repair_without_starting_paid_calls(environment, monkeypatch):
    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        repair = queue_visual_repair(db, settings, product, source).id
        _, state, _, payload = records(db, owner_task(db, product, repair))
        request_digest = json.loads(state.content)['request_digest']
        assert payload.repair_regenerate_images
    observed = []
    async def fake_preflight(*args, **kwargs):
        observed.append(kwargs.get('skip_speech'))
        return {'ready': True}
    monkeypatch.setattr(api, 'preflight', fake_preflight)
    with client() as browser:
        response = browser.post(
            f'/studio/products/{product}/whiteboard/{repair}/approve',
            data={'request_digest': request_digest, 'confirmed': 'yes'},
            follow_redirects=False)
        assert response.status_code == 303
        page = browser.get(response.headers['location'])
        assert page.status_code == 200
        assert 'В очереди' in page.text and 'Перерисовка изображений' in page.text
    assert observed == [True]
    with factory() as db:
        task = owner_task(db, product, repair)
        assert task.status == TaskStatus.QUEUED
        _, state, approval, _ = records(db, task)
        assert approval.status == 'approved'
        assert json.loads(state.content)['calls'] == 0


@pytest.mark.asyncio
async def test_unapproved_legacy_repair_does_not_hide_new_regeneration(environment):
    """An old pending repair may not intercept the new image-generation button."""
    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        old_id = queue_visual_repair(db, settings, product, source).id
        old_task = owner_task(db, product, old_id)
        old_request, old_state, old_approval, old_payload = records(db, old_task)
        _, _, _, source_payload = records(db, owner_task(db, product, source))
        old_request.content = old_payload.model_copy(update={
            'repair_regenerate_images': False,
            'vision_fallback': False,
            'max_api_calls': 25,
            'models': old_payload.models.model_copy(
                update={'regions': source_payload.models.regions}),
        }).model_dump_json()
        old_approval.reason = 'sha256:' + digest(old_request.content)
        old_task.title = 'WHITEBOARD-VISUAL-REPAIR: ' + str(source)
        db.commit()

        created = queue_visual_repair(db, settings, product, source)
        assert created.id != old_id
        assert created.status == TaskStatus.WAITING_APPROVAL
        _, state, approval, request = records(db, created)
        assert request.repair_regenerate_images is True
        assert approval.status == 'pending'
        assert json.loads(state.content)['calls'] == 0

        old_task = owner_task(db, product, old_id)
        _, old_state, old_approval, _ = records(db, old_task)
        assert old_task.status == TaskStatus.CANCELLED
        assert old_approval.status == 'rejected'
        assert json.loads(old_state.content)['superseded_by_new_repair'] is True
        # Further clicks must return the pending new request, never the legacy one.
        assert queue_visual_repair(db, settings, product, source).id == created.id


@pytest.mark.asyncio
async def test_source_with_approved_extra_calls_can_still_regenerate_images(environment):
    factory, settings, product, _ = environment
    source = new_job(environment, maximum=60)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        task = owner_task(db, product, source)
        _, state, _, _ = records(db, task)
        value = json.loads(state.content)
        # A legitimate source may have used up to 60 + 25 confirmed calls.
        value.update(calls=61, attempts_started=61, extra_calls=5)
        state.content = json.dumps(value)
        db.commit()

        repair = queue_visual_repair(db, settings, product, source)
        _, repair_state, approval, payload = records(db, repair)
        assert payload.inherited_calls == 61
        assert payload.max_api_calls == 13
        assert approval.status == 'pending'
        assert json.loads(repair_state.content)['calls'] == 0


@pytest.mark.asyncio
async def test_repair_model_selection_replaces_only_unapproved_draft(environment):
    factory,settings,product,_=environment
    source=new_job(environment,maximum=25);approve(environment,source)
    await run_whiteboard_once(factory,settings,factory=fake_factory,readiness=ready)
    base=f'/studio/products/{product}/whiteboard/{source}'
    with client() as browser:
        page=browser.get(base)
        assert 'name="image_model"' in page.text
        assert DEFAULT_IMAGE_MODEL in page.text and GPT_IMAGE_MODEL in page.text
        old=browser.post(base+'/repair',data={'image_model':DEFAULT_IMAGE_MODEL},follow_redirects=False)
        assert old.status_code==303
        new=browser.post(base+'/repair',data={'image_model':GPT_IMAGE_MODEL},follow_redirects=False)
        assert new.status_code==303 and old.headers['location']!=new.headers['location']
        repeat=browser.post(base+'/repair',data={'image_model':GPT_IMAGE_MODEL},follow_redirects=False)
        assert repeat.headers['location']==new.headers['location']
        assert GPT_IMAGE_MODEL in browser.get(new.headers['location']).text
        assert browser.post(base+'/repair',data={'image_model':'unknown'}).status_code==409
    from uuid import UUID
    old_id=UUID(old.headers['location'].rsplit('/',1)[-1])
    new_id=UUID(new.headers['location'].rsplit('/',1)[-1])
    with factory() as db:
        prior=owner_task(db,product,old_id)
        assert prior.status==TaskStatus.CANCELLED
        assert records(db,prior)[2].status=='rejected'
        task=owner_task(db,product,new_id)
        _,state,approval,payload=records(db,task)
        assert task.status==TaskStatus.WAITING_APPROVAL
        assert payload.models.image==GPT_IMAGE_MODEL and approval.status=='pending'
        assert json.loads(state.content)['calls']==0
    approve(environment,new_id)
    with client() as browser:
        busy=browser.post(base+'/repair',data={'image_model':DEFAULT_IMAGE_MODEL})
        assert busy.status_code==409
    with factory() as db:
        task=owner_task(db,product,new_id)
        assert task.status==TaskStatus.QUEUED
        assert records(db,task)[3].models.image==GPT_IMAGE_MODEL


@pytest.mark.asyncio
@pytest.mark.parametrize('primary_failure', ['502', '429', 'timeout', 'malformed'])
@pytest.mark.parametrize('reserve_succeeds', [True, False])
async def test_redraw_uses_one_catalogue_selected_reserve_and_keeps_budget(
        environment, monkeypatch, primary_failure, reserve_succeeds):
    import httpx
    from app.content.whiteboard import worker
    from app.content.whiteboard.review import InvalidVisualReview, VisualReview
    from app.content.whiteboard.runtime import CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE
    from app.models.domain import AgentRun

    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        repair = queue_visual_repair(db, settings, product, source).id
    approve(environment, repair)
    calls = []

    async def preflight(_settings, models, _voice, **kwargs):
        assert kwargs['vision_fallback']
        return {'critic_model': CLAUDEHUB_VISION_RESERVE if kwargs['prefer_vision_reserve'] else models.regions,
                'regions_model': models.regions}

    def pipeline(settings, payload, checkpoints, *, critic_model):
        result = fake_factory(settings, payload, checkpoints)
        result.visual_review = True

        class Critic:
            async def review(self, storyboard, images):
                calls.append(critic_model)
                request = httpx.Request('POST', 'https://api.claudehub.fun/v1/chat/completions')
                if critic_model == CLAUDEHUB_VISION_MODEL:
                    if primary_failure == 'timeout':
                        raise httpx.ReadTimeout('test timeout', request=request)
                    if primary_failure == 'malformed':
                        raise InvalidVisualReview('test invalid critic payload')
                    response = httpx.Response(int(primary_failure), request=request)
                    raise httpx.HTTPStatusError('test primary', request=request, response=response)
                if not reserve_succeeds:
                    response = httpx.Response(502, request=request)
                    raise httpx.HTTPStatusError('test reserve', request=request, response=response)
                return VisualReview(checked_scenes=list(range(len(images))), issues=[])

        result.critic = Critic()
        return result

    monkeypatch.setattr(worker, 'preflight', preflight)
    monkeypatch.setattr(worker, 'build_pipeline', pipeline)
    configured = settings.model_copy(update={'whiteboard_auto_resume_attempts': 30})
    await run_whiteboard_once(factory, configured)
    with factory() as db:
        task = owner_task(db, product, repair)
        _, state, _, payload = records(db, task)
        value = json.loads(state.content)
        assert task.status == TaskStatus.QUEUED and value['attempts_started'] == 4
        value['retry_at'] = None
        state.content = json.dumps(value)
        db.commit()
    await run_whiteboard_once(factory, configured)
    with factory() as db:
        task = owner_task(db, product, repair)
        _, state, _, payload = records(db, task)
        value = json.loads(state.content)
        assert task.status == (TaskStatus.COMPLETED if reserve_succeeds else TaskStatus.FAILED)
        assert not value.get('retry_at') and value['attempts_started'] <= payload.max_api_calls
        runs = list(db.scalars(select(AgentRun).where(AgentRun.task_id == repair,
                    AgentRun.agent_name == 'whiteboard_visual_review').order_by(AgentRun.started_at)))
        assert [r.model for r in runs] == calls == [CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE]
        images = list(db.scalars(select(AgentRun).where(AgentRun.task_id == repair,
                    AgentRun.agent_name == 'whiteboard_image')))
        assert len(images) == 3



@pytest.mark.asyncio
@pytest.mark.parametrize('first_failure', ['malformed', 'transient'])
async def test_redraw_recovers_author_and_uses_local_regions_at_cap(environment, first_failure, monkeypatch, tmp_path):
    import httpx
    from app.content.whiteboard.review import InvalidAuthorDecision
    from app.models.domain import AgentRun

    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    with factory() as db:
        repair = queue_visual_repair(db, settings, product, source).id
    approve(environment, repair)
    # Model previously spent billed/unknown attempts while retaining this job.
    # Three fresh images, critic, author+recovery and one revision fill the rest.
    with factory() as db:
        _, saved, _, payload = records(db, owner_task(db, product, repair))
        assert payload.max_api_calls == 13
        value = json.loads(saved.content)
        value['attempts_started'] = 6
        saved.content = json.dumps(value)
        db.commit()

    report = review(issue())
    seen = []
    def build(settings, payload, checkpoints):
        p = fake_factory(settings, payload, checkpoints)
        p.visual_review = True
        old_images = p.images
        class Images:
            async def generate(self, *args):
                return await old_images.generate(*args)
            async def revise(self, scene, request, corrections):
                assert corrections == (report.issues[0],)
                seen.append('revision')
                # Simulate a genuinely changed image, not a byte-identical response.
                import io
                from PIL import Image, ImageDraw
                with Image.open(io.BytesIO(await old_images.generate(scene, request))) as original:
                    revised = original.convert('RGB')
                ImageDraw.Draw(revised).rectangle((5, 9, 15, 20), fill='black')
                buffer = io.BytesIO()
                revised.save(buffer, format='PNG')
                return buffer.getvalue()
        class Critic:
            async def review(self, *args):
                seen.append('critic')
                return report
        class Author:
            async def decide(self, *args):
                seen.append('author')
                if first_failure == 'transient':
                    request = httpx.Request('POST', 'https://api.claudehub.fun/v1/chat/completions')
                    raise httpx.ReadTimeout('fixture timeout', request=request)
                raise InvalidAuthorDecision('fixture invalid decision')
            async def recover(self, *args):
                seen.append('recovery')
                return decision(report)
        class Regions:
            async def detect(self, *args):
                pytest.fail('A region request must not reach the provider at cap')
        p.images, p.critic, p.visual_author, p.regions = Images(), Critic(), Author(), Regions()
        return p

    await run_whiteboard_once(factory, settings, factory=build, readiness=ready)
    with factory() as db:
        task = owner_task(db, product, repair)
        _, saved, _, payload = records(db, task)
        value = json.loads(saved.content)
        audit = value['visual_review_result']
        assert task.status == TaskStatus.COMPLETED
        assert value['attempts_started'] == payload.max_api_calls
        assert audit['author_decision_recovery'] == 'valid_decision'
        assert audit['redrawn_scenes'] == [0]
        assert [x['reason'] for x in audit['region_layout']] == ['vision_budget_local_layout'] * 3
        assert all(x['attempted_provider_calls'] == 0 for x in audit['region_layout'])
        names = list(db.scalars(select(AgentRun.agent_name).where(AgentRun.task_id == repair)))
        assert names.count('whiteboard_visual_decision_recovery') == 1
        assert 'whiteboard_regions' not in names
    checkpoints = job_directory(settings.products_root, product, repair) / 'stages'
    assert seen == ['critic', 'author', 'recovery', 'revision']
    assert (checkpoints / 'visual-decision.data').is_file()
    assert (checkpoints / 'visual-decision-recovery.data').is_file()

    from app.content.whiteboard import __main__ as offline
    output = tmp_path / 'offline-recovery.mp4'
    class OfflineRenderer:
        def __init__(self, **kwargs):
            pass
        def render_sync(self, scenes, destination, request):
            destination.write_bytes(b'fixture-video')
            destination.with_suffix('.json').write_text('{}')
            return 30
    monkeypatch.setattr(offline, 'MarkerSweepRenderer', OfflineRenderer)
    assert offline.render_checkpoint(checkpoints, output)['provider_calls'] == 0
    assert json.loads(output.with_suffix('.json').read_text())['visual_review'] == audit


@pytest.mark.asyncio
async def test_budget_denial_before_recovery_does_not_create_permanent_checkpoint(environment, tmp_path):
    from app.content.whiteboard.checkpoints import CheckpointError, CheckpointStore
    from app.content.whiteboard.review import VisualDecision

    factory, settings, product, request = environment
    source = new_job(environment, maximum=25)
    with factory() as db:
        _, _, _, payload = records(db, owner_task(db, product, source))
    checkpoint_dir = tmp_path / 'checkpoint-guard'
    store = CheckpointStore(checkpoint_dir, payload.request, models=payload.models.model_dump())
    async def recover():
        return VisualDecision(decisions=[])
    def deny():
        raise ReadinessError('call_limit')
    with pytest.raises(ReadinessError):
        await store.json_stage('visual-decision-recovery', recover, VisualDecision, before_start=deny)
    assert 'visual-decision-recovery' not in json.loads((checkpoint_dir / 'manifest.json').read_text())['stages']
    assert await store.json_stage('visual-decision-recovery', recover, VisualDecision) == VisualDecision(decisions=[])

    async def local_stage():
        return b'fixture'
    for index in range(39):
        await store.bytes_stage(f'fixture-{index}', local_stage)
    with pytest.raises(CheckpointError, match='Stage count limit exceeded'):
        await store.bytes_stage('unrelated-stage', local_stage)
    for index in range(6):
        assert await store.bytes_stage(f'scene-0{index}-recovered-regions', local_stage) == b'fixture'
    assert await store.bytes_stage('visual-layout-audit-recovered', local_stage) == b'fixture'


@pytest.mark.asyncio
async def test_studio_repair_defaults_to_bounded_budget_without_changing_approved_jobs(environment):
    from uuid import UUID
    from app.content.whiteboard.jobs import call_limit

    factory, settings, product, _ = environment
    source = new_job(environment, maximum=25)
    approve(environment, source)
    await run_whiteboard_once(factory, settings, factory=fake_factory, readiness=ready)
    base = f'/studio/products/{product}/whiteboard/{source}'
    fields = {'image_model': GPT_IMAGE_MODEL}
    with client() as browser:
        assert '<option value="bounded" selected>' in browser.get(base).text
        old = browser.post(base + '/repair', data=fields, follow_redirects=False)
        assert old.status_code == 303 and '105 дополнительных' in browser.get(old.headers['location']).text
        assert browser.post(base + '/repair', data={**fields, 'retry_budget': 'unknown'}).status_code == 409
        bounded_fields = {**fields, 'retry_budget': 'bounded'}
        new = browser.post(base + '/repair', data=bounded_fields, follow_redirects=False)
        assert new.status_code == 303 and new.headers['location'] != old.headers['location']
        repeat = browser.post(base + '/repair', data=bounded_fields, follow_redirects=False)
        assert repeat.headers['location'] == new.headers['location']
        assert '105 дополнительных' not in browser.get(new.headers['location']).text

    old_id = UUID(old.headers['location'].rsplit('/', 1)[-1])
    new_id = UUID(new.headers['location'].rsplit('/', 1)[-1])
    with factory() as db:
        cancelled = owner_task(db, product, old_id)
        assert cancelled.status == TaskStatus.CANCELLED
        assert records(db, cancelled)[2].status == 'rejected'
        task = owner_task(db, product, new_id)
        _, saved, approval, payload = records(db, task)
        assert approval.status == 'pending' and not payload.image_recovery and payload.vision_fallback
        assert call_limit(json.loads(saved.content), payload) == payload.max_api_calls == 13

    approve(environment, new_id)
    with client() as browser:
        assert browser.post(base + '/repair', data={**fields, 'retry_budget': 'extended'}).status_code == 409
    with factory() as db:
        task = owner_task(db, product, new_id)
        assert task.status == TaskStatus.QUEUED
        assert records(db, task)[2].status == 'approved'
        assert records(db, task)[3].image_recovery is False
