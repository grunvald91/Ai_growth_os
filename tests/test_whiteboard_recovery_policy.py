"""Fault injection through the real immutable approval, queue and worker."""
import json
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest
from sqlalchemy import select
from app.api import whiteboard as api
from app.content.whiteboard import recovery_policy as recovery
from app.content.whiteboard.checkpoints import CheckpointStore
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import (CallLedger, JobRequest, call_limit, owner_task, records, queue_job,
    upgrade_recovery_job, schedule_auto_resume, started_attempts, record_error, can_resume, digest)
from app.content.whiteboard.runtime import ReadinessError, configured_models, preflight
from app.content.whiteboard.worker import run_whiteboard_once
from app.models.domain import AgentRun, Approval, Product, TaskStatus
from test_whiteboard_jobs import environment, approve, client, _state, _expire_pause, fake_factory, ready


def owner_job(env, *, speech=True, science=False):
    factory,settings,pid,_=env
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        req=WhiteboardRequest(product_id=pid,topic='Как работает онлайн-запись',voice='eve',
            science_mode='scientific' if science else 'general',science_policy_version=2,content_guard_version=1)
        models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8',
            'speech':'x-ai/grok-voice-tts-1.0'})
        task=queue_job(db,req,models,max_api_calls=50,image_provider='claudehub',
            storyboard_reserves=['kimi-k3','grok-4.7','claude-sonnet-5-5'],science_repair=science,
            recovery_policy_version=1,speech_reserves=[{'model':'fish/s2.1-pro-free','voice':'default'}] if speech else [])
        tid=task.id
    approve(env,tid)
    return tid


def fail(env,tid,stage,code,**extra):
    factory,_,pid,_=env
    with factory() as db:
        t=owner_task(db,pid,tid,lock=True);source,state,_,payload=records(db,t,lock=True)
        t.status=TaskStatus.FAILED
        val=json.loads(state.content);val.update(failed_stage=stage,stage='failed',error=code,**extra)
        record_error(val,code)
        result=schedule_auto_resume(db,t,source,val,payload,code,attempts=12)
        state.content=json.dumps(val);db.commit();return result,val


def test_reserves_advance_and_hard_cap_never_credits(environment):
    tid=owner_job(environment)
    ok,val=fail(environment,tid,'image','provider_server_error',scene_index=0,attempts_started=3,calls=1)
    assert ok and val['active_image_model']=='gpt-image-2.6'
    assert val['recovery_reset']=='image_reserve'
    ok,val=fail(environment,tid,'speech','speechify_quota',scene_index=0,beat_index=1)
    assert ok and val['recovery_speech_model']=='fish/s2.1-pro-free'
    ok,val=fail(environment,tid,'science_review','science_unsupported')
    assert ok and recovery.family(val['recovery_science_model'])!='kimi'
    ok,val=fail(environment,tid,'storyboard','storyboard_truncated')
    assert ok and val['active_storyboard_model']=='kimi-k3'
    ok,val=fail(environment,tid,'image','provider_server_error',attempts_started=50,calls=1,image_recovery_failures=105)
    assert not ok
    factory,_,pid,_=environment
    with factory() as db:
        t=owner_task(db,pid,tid); _,_,_,payload=records(db,t)
        assert call_limit(val,payload)==50 and started_attempts(val)==50
        t.status=TaskStatus.RUNNING;db.commit()
    with pytest.raises(ReadinessError,match='call_limit'):
        CallLedger(factory,pid,tid).begin('image')


def test_provider_wait_uses_no_paid_reservations(environment):
    tid=owner_job(environment)
    for _ in range(20):
        ok,val=fail(environment,tid,'preflight','claudehub_image_unavailable')
        assert ok and val['retry_at'] and val['attempts_started']==0
    assert val.get('recovery_count',0)==0


def test_recovery_upgrade_preserves_source_digest_and_restores_button(environment):
    factory,settings,pid,other=environment
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        models=configured_models(settings).model_copy(update={'image':'gpt-image-2.6','regions':'gemini-flash-3.8'})
        req=WhiteboardRequest(product_id=pid,topic='Почему возникает радуга?',science_mode='scientific',science_policy_version=2,content_guard_version=1)
        tid=queue_job(db,req,models,max_api_calls=45,image_provider='claudehub',storyboard_reserves=['grok-4.7']).id
    approve(environment,tid)
    with factory() as db:
        t=owner_task(db,pid,tid);source,state,approval,payload=records(db,t)
        original=source.content;original_reason=approval.reason;t.status=TaskStatus.FAILED
        val=json.loads(state.content);val.update(stage='failed',failed_stage='science_review',error='science_unsupported',calls=4,attempts_started=6)
        state.content=json.dumps(val);db.commit()
    with client() as browser:
        page=browser.get(f'/studio/products/{pid}/whiteboard/{tid}').text
        assert 'Продолжить создание' in page
        response=browser.post(f'/studio/products/{pid}/whiteboard/{tid}/recover', data={'confirmed':'yes','request_digest':digest(original)},follow_redirects=False)
        assert response.status_code==303
    with factory() as db:
        t=owner_task(db,pid,tid);source,state,approval,payload=records(db,t)
        assert source.content==original and approval.reason==original_reason
        assert t.status==TaskStatus.QUEUED and payload.recovery_policy_version==1 and payload.max_api_calls==70
        val=json.loads(state.content);assert val['attempts_started']==6
        assert val['recovery_reset']=='science_review_only'
        assert val['recovery_science_model']!='gemini-flash-3.8'
        assert len(list(db.scalars(select(Approval).where(Approval.action_type=='whiteboard_recovery_v1'))))==1
        with pytest.raises(ReadinessError): upgrade_recovery_job(db,pid,tid,settings,decided_by='owner',confirmed=True,request_digest=digest(original))


@pytest.mark.asyncio
async def test_image_readiness_selects_available_reserve(environment):
    _,settings,_,_=environment
    models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8','speech':'fish/s2.1-pro-free'})
    from app.content.whiteboard.runtime import scoped_settings
    settings=scoped_settings(settings.model_copy(update={'xai_base_url':'https://api.claudehub.fun/v1','fish_api_key':'test-key'}),models,'default')
    def respond(r):
        return httpx.Response(200,json={'data':[{'id':'gpt-image-2.6'},{'id':'gemini-flash-3.8'}]})
    async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/',transport=httpx.MockTransport(respond)) as media, httpx.AsyncClient(base_url='https://api.fish.audio/',transport=httpx.MockTransport(lambda r:httpx.Response(200,json={}))) as fish:
        result=await preflight(settings,models,'default',claudehub_client=media,fish_client=fish,image_candidates=recovery.image_chain(models.image))
    assert result['image_model']=='gpt-image-2.6'


@pytest.mark.asyncio
async def test_corrupted_clip_rebuilt_without_buying_other_checkpoints(tmp_path,environment):
    _,settings,pid,_=environment
    req=WhiteboardRequest(product_id=pid,topic='Как работает онлайн-запись')
    store=CheckpointStore(tmp_path/'stages',req,models=configured_models(settings).model_dump())
    async def bytes_(value):return value
    await store.bytes_stage('scene-00-image',lambda:bytes_(b'good image'))
    await store.bytes_stage('scene-00-beat-00-speech',lambda:bytes_(b'voice0'))
    await store.bytes_stage('scene-00-beat-01-speech',lambda:bytes_(b'voice1'))
    (store.directory/'scene-00-beat-00-speech.data').write_bytes(b'damaged')
    assert store.recover_integrity()==['scene-00-beat-00-speech']
    assert store.load('scene-00-image')==b'good image' and store.load('scene-00-beat-01-speech')==b'voice1'
    assert await store.bytes_stage('scene-00-beat-00-speech',lambda:bytes_(b'new valid audio'))==b'new valid audio'


def test_token_budget_stops_even_with_calls_remaining(environment):
    tid=owner_job(environment);factory,_,pid,_=environment
    with factory() as db:
        t=owner_task(db,pid,tid);t.status=TaskStatus.RUNNING;db.commit()
    ledger=CallLedger(factory,pid,tid)
    run=ledger.begin('storyboard');ledger.finish(run,trace=[{'kind':'whiteboard_provider_attempt','http_status':200,'total_tokens':500000}])
    with pytest.raises(ReadinessError,match='token_limit'):
        ledger.begin('storyboard')
    status,val=_state(factory,pid,tid)
    assert val['provider_tokens']==500000 and val['attempts_started']==1


@pytest.mark.asyncio
async def test_worker_end_to_end_recovers_author_image_speech_and_bad_render(environment,monkeypatch):
    from app.content.whiteboard import media_validation
    from app.content.whiteboard.media_validation import MediaReadinessError
    from test_whiteboard_content_guard_integration import story
    from test_whiteboard import FakeSpeech,FakeRenderer
    factory,settings,pid,_=environment
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        req=WhiteboardRequest(product_id=pid,topic='Почему меняется видимый размер предмета?',cta_position='off',
            voice='eve',duration_seconds=30,scenes=3,science_policy_version=2,content_guard_version=1)
        models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8','speech':'x-ai/grok-voice-tts-1.0'})
        tid=queue_job(db,req,models,max_api_calls=50,image_provider='claudehub',storyboard_reserves=['grok-4.7'],
              recovery_policy_version=1,speech_reserves=[{'model':'fish/s2.1-pro-free','voice':'default'}]).id
    approve(environment,tid)
    observed={'author':[],'image':[],'speech':[],'renders':0}
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    def media(*_):
        observed['renders']+=1
        if observed['renders']==1:raise MediaReadinessError('media_bundle_invalid')
        return {'duration_seconds':30}
    monkeypatch.setattr(media_validation,'validate_media_readiness',media)
    def make(settings,payload,store):
        p=fake_factory(settings,payload,store);working=p.images;working_speech=p.speech
        class Author:
            async def plan(self,request):
                observed['author'].append(payload.models.storyboard)
                return story(3,invalid=len(observed['author'])==1)
        class Images:
            async def generate(self,*a,**kw):
                observed['image'].append(payload.models.image)
                if len(observed['image'])==1:
                    response=httpx.Response(502,request=httpx.Request('POST','https://api.claudehub.fun/v1/images/generations'))
                    raise httpx.HTTPStatusError('transient',request=response.request,response=response)
                return await working.generate(*a)
        class Speech:
            async def synthesize(self,*a,**kw):
                observed['speech'].append(payload.models.speech)
                if len(observed['speech'])==1:
                    response=httpx.Response(402,request=httpx.Request('POST','https://openrouter.ai/api/v1/audio/speech'))
                    raise httpx.HTTPStatusError('quota',request=response.request,response=response)
                return await working_speech.synthesize(*a,**kw)
        p.storyboard=Author();p.images=Images();p.speech=Speech();return p
    for _ in range(5):
        _expire_pause(factory,pid,tid)
        assert await run_whiteboard_once(factory,settings,factory=make,readiness=ready)==1
        status,val=_state(factory,pid,tid)
        if status==TaskStatus.COMPLETED:break
        assert status==TaskStatus.QUEUED, val
    assert status==TaskStatus.COMPLETED,val
    assert observed['author']==['kimi-2.7','grok-4.7']
    assert observed['image']==['gemini-3.1-flash-image']+['gpt-image-2.6']*3
    assert observed['speech']==['x-ai/grok-voice-tts-1.0']+['fish/s2.1-pro-free']*6
    assert observed['renders']==2
    assert val['attempts_started']<50 and val['recovery_count']==4
    from app.content.whiteboard.jobs import job_directory
    directory=job_directory(settings.products_root,pid,tid)
    assert (directory/'output/video.mp4').is_file() and len(list((directory/'failed-renders').glob('*/video.mp4')))==1


@pytest.mark.asyncio
async def test_no_sources_fallback_keeps_explicit_warning_and_real_claim_coverage(tmp_path,monkeypatch):
    from app.content.whiteboard import media_validation
    from app.content.whiteboard.science import ScienceSources
    from test_whiteboard_content_guard_integration import req,story,Planner,Images,pipeline,MODELS
    from test_whiteboard import FakeSpeech, FakeRenderer
    request=req(science_mode='scientific',science_policy_version=2)
    class Unavailable:
        async def prepare_sources(self,*a,**kw):return ScienceSources(sources=[])
        async def review(self,*a):raise ValueError('invalid review')
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    monkeypatch.setattr(media_validation,'validate_media_readiness',lambda *_:{'duration_seconds':30})
    p=pipeline(Planner(story(3)),Images(),FakeSpeech(),FakeRenderer(),science_reviewer=Unavailable())
    p.recovery_enabled=True;p.science_no_source_fallback_allowed=True
    output=await p.produce(request,tmp_path/'video.mp4',approval_verified=True)
    assert output.science_review['status']=='editorial_fallback'
    assert 'не найдено' in output.science_review['warning'].lower()
    assert output.science_review['source_ids']==[]
    assert len(output.science_review['findings'])==6


@pytest.mark.asyncio
async def test_final_visual_critic_repairs_only_blocking_scene_with_reserve(environment,monkeypatch):
    from app.content.whiteboard import media_validation
    from app.content.whiteboard.review import VisualIssue,VisualReview,VisualDecision
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.privacy import PrivacyGateway
    from test_whiteboard_content_guard_integration import story,Planner
    from test_whiteboard import FakeImages,FakeRegions,FakeSpeech,FakeRenderer
    factory,settings,pid,_=environment
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        req=WhiteboardRequest(product_id=pid,topic='Почему меняется видимый размер предмета?',cta_position='off',
            voice='eve',duration_seconds=30,scenes=3,science_policy_version=2,content_guard_version=1)
        models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8'})
        tid=queue_job(db,req,models,max_api_calls=50,image_provider='claudehub',visual_review=True,
            storyboard_reserves=['grok-4.7'],recovery_policy_version=1).id
    approve(environment,tid)
    observed={'original':0,'review':0,'recheck':0,'revised':[]}
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    monkeypatch.setattr(media_validation,'validate_media_readiness',lambda *_:{'duration_seconds':30})
    issue=VisualIssue(id='s1-wrong-angle',scene_index=1,beat_index=0,severity='blocking',confidence='high',category='mechanics',
        evidence='Направление лучей на схеме неверное.',correction='Покажи два луча, направленных к глазу наблюдателя.')
    class Critic:
        async def review(self,*a,**kw):
            observed['review']+=1
            return VisualReview(checked_scenes=[0,1,2],issues=[])
    class FinalCritic:
        async def review(self,*a,**kw):
            observed['recheck']+=1
            return VisualReview(checked_scenes=[0,1,2],issues=[issue] if observed['recheck']==1 else [])
    class Author:
        async def decide(self,*a,**kw):return VisualDecision(decisions=[])
    def make(settings,payload,store):
        class Images(FakeImages):
            async def generate(self,*a,**kw):
                observed['original']+=1;return await super().generate(*a)
            async def revise(self,scene,request,corrections,**kw):
                observed['revised'].append((payload.models.image,tuple(i.scene_index for i in corrections)))
                return await FakeImages().generate(scene,request)
        p=WhiteboardPipeline(storyboard=Planner(story(3)),images=Images(),speech=FakeSpeech(),regions=FakeRegions(),
            renderer=FakeRenderer(),sanitizer=PrivacyGateway(),checkpoints=store,visual_review=True,critic=Critic(),visual_author=Author(),max_api_calls=50)
        p.final_critic=FinalCritic();return p
    for _ in range(2):
        _expire_pause(factory,pid,tid)
        await run_whiteboard_once(factory,settings,factory=make,readiness=ready)
    status,val=_state(factory,pid,tid)
    assert status==TaskStatus.COMPLETED,val
    assert observed=={'original':3,'review':1,'recheck':2,'revised':[('gpt-image-2.6',(1,))]}
    assert val['visual_review_result']['revised_images_reviewed_again'] is True


def test_scientific_notice_is_separate_visible_band():
    from PIL import Image
    from app.content.whiteboard.render import MarkerSweepRenderer
    r=MarkerSweepRenderer(width=360,height=640)
    art=Image.new('RGB',(360,640),'red')
    assert r.science_notice_frame(art) is art
    r.science_notice='Научные источники не найдены'
    shown=r.science_notice_frame(art)
    assert shown.size==art.size and shown.getpixel((0,0))==(18,35,54)
    assert shown.getpixel((180,639))==(255,0,0)


@pytest.mark.asyncio
async def test_completed_render_inputs_do_not_require_unavailable_api(environment):
    from app.content.whiteboard.runtime import scoped_settings
    _,settings,_,_=environment
    models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8','speech':'fish/s2.1-pro-free'})
    # All media already present, and no credentials needed for local render.
    settings=scoped_settings(settings.model_copy(update={'xai_api_key':None,'fish_api_key':None,'openrouter_api_key':None}),models,'default')
    result=await preflight(settings,models,'default',skip_images=True,skip_vision=True,skip_speech=True)
    assert result['ready']


def test_two_unavailable_critics_allow_only_unverified_local_completion(environment):
    tid=owner_job(environment)
    audit={'review':{'checked_scenes':[0,1,2],'issues':[]}}
    ok,val=fail(environment,tid,'visual_recheck','provider_server_error',visual_review_result=audit,attempts_started=16,
                recovery_recheck_switched=True,recovery_visual_critic_model='grok-4.6')
    assert ok and val['recovery_visual_critic_model']=='claude-haiku-4.5' and not val.get('recovery_visual_advisory_only')
    selected=[]
    for _ in range(7):
        selected.append(val['recovery_visual_critic_model'])
        ok,val=fail(environment,tid,'visual_recheck','provider_server_error')
        assert ok
        if val.get('recovery_visual_advisory_only'):break
    assert len(set(selected))==len(selected) and set(selected)==set(recovery.VISION_MODELS)-{'gemini-flash-3.8','grok-4.6'}
    assert val['recovery_visual_advisory_only'] and val['recovery_reset']=='visual_recheck_only'
    assert val['attempts_started']==16
    assert not recovery.safe_advisory_completion({'recovery_visual_targets':[{'scene_index':0}],'visual_review_result':audit})
    assert not recovery.safe_advisory_completion({'visual_review_result':{'review':{'issues':[{'severity':'blocking','confidence':'high','category':'mechanics'}]}}})
    # A model outage is not a reason to bypass a known blocking defect.
    val['visual_review_result']={'review':{'issues':[{'severity':'blocking','confidence':'high','category':'mechanics'}]}}
    assert not recovery.safe_advisory_completion(val)


@pytest.mark.asyncio
async def test_worker_finishes_after_all_optional_final_critics_return_502(environment,monkeypatch):
    from app.content.whiteboard import media_validation
    from app.content.whiteboard.review import VisualReview,VisualDecision
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.privacy import PrivacyGateway
    from test_whiteboard_content_guard_integration import story,Planner
    from test_whiteboard import FakeImages,FakeRegions,FakeSpeech,FakeRenderer
    factory,settings,pid,_=environment
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        req=WhiteboardRequest(product_id=pid,topic='Почему меняется видимый размер предмета?',cta_position='off',
            voice='eve',duration_seconds=30,scenes=3,science_policy_version=2,content_guard_version=1)
        models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gemini-flash-3.8'})
        tid=queue_job(db,req,models,max_api_calls=50,image_provider='claudehub',visual_review=True,
            storyboard_reserves=['grok-4.7'],recovery_policy_version=1).id
    approve(environment,tid)
    observed={'images':0,'review':0,'recheck':0,'regions':0}
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    monkeypatch.setattr(media_validation,'validate_media_readiness',lambda *_:{'duration_seconds':30})
    class Critic:
        async def review(self,*a,**kw):
            observed['review']+=1
            return VisualReview(checked_scenes=[0,1,2],issues=[])
    class FinalCritic:
        async def review(self,*a,**kw):
            observed['recheck']+=1
            r=httpx.Response(502,request=httpx.Request('POST','https://api.claudehub.fun/v1/chat/completions'))
            raise httpx.HTTPStatusError('gateway',request=r.request,response=r)
    class Author:
        async def decide(self,*a,**kw):return VisualDecision(decisions=[])
    class Images(FakeImages):
        async def generate(self,*a,**kw):
            observed['images']+=1;return await super().generate(*a)
    class Regions(FakeRegions):
        async def detect(self,*a,**kw):
            observed['regions']+=1;return await super().detect(*a)
    def make(settings,payload,store):
        p=WhiteboardPipeline(storyboard=Planner(story(3)),images=Images(),speech=FakeSpeech(),regions=Regions(),
            renderer=FakeRenderer(),sanitizer=PrivacyGateway(),checkpoints=store,visual_review=True,critic=Critic(),visual_author=Author(),max_api_calls=50)
        p.final_critic=FinalCritic();return p
    for _ in range(len(recovery.VISION_MODELS)+2):
        _expire_pause(factory,pid,tid)
        await run_whiteboard_once(factory,settings,factory=make,readiness=ready)
        status,val=_state(factory,pid,tid)
        if status==TaskStatus.COMPLETED:break
    assert status==TaskStatus.COMPLETED,val
    assert observed['images']==3 and observed['review']==1 and observed['recheck']<=len(recovery.VISION_MODELS)+1 and observed['regions']==0
    audit=val['visual_review_result']
    assert audit['final_review_unavailable_reason']=='provider_unavailable' and audit['revised_images_reviewed_again'] is False
    assert val['content_guard_result']['status']=='passed'
    with client() as browser:
        page=browser.get(f'/studio/products/{pid}/whiteboard/{tid}').text
        assert 'Повторная визуальная проверка не завершена' in page


@pytest.mark.asyncio
async def test_vision_catalog_selects_authenticated_available_capable_reserve(environment):
    from app.content.whiteboard.runtime import scoped_settings
    _,settings,_,_=environment
    models=configured_models(settings).model_copy(update={'image':'gpt-image-2.6','regions':'gemini-flash-3.8','speech':'fish/s2.1-pro-free'})
    settings=scoped_settings(settings.model_copy(update={'xai_base_url':'https://api.claudehub.fun/v1','fish_api_key':'test-key'}),models,'default')
    entries=[{'id':'gpt-image-2.6','supports_vision':False},{'id':'claude-haiku-4.5','available':False,'vision':True},
             {'id':'gemini-3.7-flash','vision':False},{'id':'qwen3-8-flash','supports_images':True},{'id':'gemini-flash-3.8','vision':True}]
    async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/',transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'data':entries}))) as media:
        result=await preflight(settings,models,'default',claudehub_client=media,skip_speech=True,skip_images=True,
            recheck_candidates=['claude-haiku-4.5','gemini-3.7-flash','qwen3-8-flash'],region_candidates=['gemini-flash-3.8'])
    assert result['recheck_model']=='qwen3-8-flash' and result['regions_model']=='gemini-flash-3.8'


@pytest.mark.asyncio
async def test_compact_claudehub_review_copies_preserve_source_and_aspect_ratio():
    import io
    from PIL import Image,ImageDraw
    from app.content.whiteboard.review import CompactClaudeHubVisualCritic
    image=Image.new('RGB',(1024,1792),'white');ImageDraw.Draw(image).text((100,100),'test label',fill='black')
    buf=io.BytesIO();image.save(buf,'PNG');original=buf.getvalue()
    model=CompactClaudeHubVisualCritic(api_key='test',base_url='https://api.claudehub.fun/v1',model='claude-haiku-4.5')
    copies=await model.review_images((original,original,original))
    assert len(copies)==3 and all(mime=='image/jpeg' and len(data)<=450000 for mime,data in copies)
    out=Image.open(io.BytesIO(copies[0][1]));assert out.height==1600 and abs(out.width/out.height-1024/1792)<.002
    assert buf.getvalue()==original


def test_owner_entry_point_freezes_v2_vision_and_old_approval_unchanged(environment):
    from uuid import UUID
    factory, settings, pid, other = environment
    old_tid = owner_job(environment)
    with factory() as db:
        source, _, approval, old = records(db, owner_task(db, pid, old_tid))
        old_content, old_reason = source.content, approval.reason
        assert 'vision_policy_version' not in old_content
        assert 'vision_policy_version' not in old.model_dump_json()
        assert recovery.vision_candidates(old, {}, 'initial') == list(recovery.VISION_MODELS)
    with client() as browser:
        state = browser.post(f'/products/{pid}/whiteboard/jobs', json={
            'topic':'Новая тема о зимней дороге', 'visual_review':True}).json()
        quote = browser.get(f'/studio/products/{pid}/whiteboard/quote.json',
            params={'topic':'Новая тема о зимней дороге','max_api_calls':'auto'}).json()
        other_state = browser.post(f'/products/{other}/whiteboard/jobs',json={'topic':'Другая тема'}).json()
        lower = browser.post(f'/products/{pid}/whiteboard/jobs',json={'topic':'Ограниченный бюджет','max_api_calls':25}).json()
        page=browser.get(f'/studio/products/{pid}/whiteboard/{state["task_id"]}').text
    assert state['recovery_policy_version']==1 and state['vision_policy_version']==2
    assert state['models']['regions']=='gpt-6.2-sol'
    assert state['vision_models']['initial']==list(recovery.VISION_V2_INITIAL)
    assert state['vision_models']['final']==list(recovery.VISION_V2_FINAL)
    assert state['vision_models']['regions']==list(recovery.VISION_V2_INITIAL)
    assert quote['vision_policy_version']==2 and quote['vision_models']==state['vision_models']
    assert quote['limit']==state['max_api_calls']
    assert 'gpt-6.2-sol' in page and 'gemini-4-argon' in page
    assert 'vision_policy_version' not in other_state and other_state['models']['regions']=='gemini-flash-3.8'
    assert 'vision_policy_version' not in lower and lower['models']['regions']=='gemini-flash-3.8'
    with factory() as db:
        source, _, approval, old = records(db, owner_task(db,pid,old_tid))
        assert source.content==old_content and approval.reason==old_reason
        source2, _, approved2, new = records(db,owner_task(db,pid,UUID(state['task_id'])))
        assert json.loads(source2.content)['vision_policy_version']==2 and approved2.reason=='sha256:'+digest(source2.content)
        assert recovery.vision_candidates(old, {}, 'initial')==list(recovery.VISION_MODELS)
        bad = new.request.model_copy(update={'product_id':other})
        with pytest.raises(ValueError,match='not enabled'):
            queue_job(db,bad,new.models,max_api_calls=50,image_provider='claudehub',recovery_policy_version=1,
                      vision_policy_version=2)


def test_v2_vision_role_order_uses_actual_initial_and_never_switches_text_review_to_premium():
    from types import SimpleNamespace
    owner = SimpleNamespace(vision_policy_version=2,models=SimpleNamespace(regions='gpt-6.2-sol'),
        storyboard_reserves=['kimi-k3','grok-4.7'])
    assert recovery.vision_candidates(owner,{},'initial')==list(recovery.VISION_V2_INITIAL)
    assert recovery.vision_candidates(owner,{},'regions')==list(recovery.VISION_V2_INITIAL)
    first = recovery.vision_candidates(owner,{'critic_model':'gpt-6.2-sol'},'final')
    assert first[0]=='gemini-4-argon' and 'gpt-6.2-sol' not in first
    switched = recovery.vision_candidates(owner,{'critic_model':'gemini-4-argon'},'final')
    assert switched[0]=='gpt-6.2-sol' and 'gemini-4-argon' not in switched
    assert recovery.vision_candidates(owner,{},'final',defer_initial=True)==list(recovery.VISION_V2_FINAL)
    value={'critic_model':'gpt-6.2-sol'}
    assert recovery.next_vision(owner,value,'initial')=='gemini-4-argon'
    value['critic_model']='gemini-4-argon'
    assert recovery.next_vision(owner,value,'initial')=='gpt-6.2-astra'
    assert value['recovery_vision_failed_initial']==['gpt-6.2-sol','gemini-4-argon']
    assert recovery.reviewer_chain(owner,'kimi-2.7')[0]=='gemini-flash-3.8'
    assert 'gpt-6.2-sol' not in recovery.reviewer_chain(owner,'kimi-2.7')


@pytest.mark.asyncio
@pytest.mark.parametrize('sol_available, critic_model, final_model', [
    (True,'gpt-6.2-sol','gemini-4-argon'),(False,'gemini-4-argon','gpt-6.2-astra')])
async def test_v2_catalogue_picks_actual_distinct_vision_roles_without_post(environment,sol_available,critic_model,final_model):
    from app.content.whiteboard.runtime import generation_profile, scoped_settings
    _,settings,_,_=environment
    models,voice=generation_profile(settings,'gemini_ru')
    models=models.model_copy(update={'regions':'gpt-6.2-sol'})
    seen=[]
    def catalogue(request):
        seen.append((request.method,request.url.path))
        return httpx.Response(200,json={'data':[
            {'id':models.image}, {'id':'gpt-6.2-sol','vision':True,'enabled':sol_available},
            {'id':'gemini-4-argon','supports_vision':True}, {'id':'gpt-6.2-astra','supports_images':True},
            {'id':'gemini-4-neon','vision':False}]})
    async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/',transport=httpx.MockTransport(catalogue)) as hub:
        actual=await preflight(scoped_settings(settings,models,voice),models,voice,skip_speech=True,
            claudehub_client=hub,vision_candidates=recovery.VISION_V2_INITIAL,recheck_candidates=recovery.VISION_V2_FINAL,
            region_candidates=recovery.VISION_V2_INITIAL,distinct_vision_recheck=True,initial_vision_model='gpt-6.2-sol')
    assert seen==[('GET','/v1/models')]
    assert actual['critic_model']==actual['regions_model']==critic_model and actual['recheck_model']==final_model
    assert recovery.family(actual['critic_model'])!=recovery.family(actual['recheck_model'])


@pytest.mark.asyncio
@pytest.mark.parametrize('partial_resume',[False,True])
async def test_v2_worker_uses_catalogue_selection_and_ledgers_actual_independent_models(environment,monkeypatch,partial_resume):
    from app.content.whiteboard import media_validation, worker
    from app.content.whiteboard.review import VisualReview,VisualDecision
    from app.content.whiteboard.pipeline import WhiteboardPipeline
    from app.privacy import PrivacyGateway
    from test_whiteboard_content_guard_integration import story,Planner
    from test_whiteboard import FakeImages,FakeRegions,FakeSpeech,FakeRenderer
    factory,settings,pid,_=environment
    with factory() as db:
        db.get(Product,pid).slug='servgo';db.commit()
        req=WhiteboardRequest(product_id=pid,topic='Почему меняется видимый размер предмета?',cta_position='off',
            voice='eve',duration_seconds=30,scenes=3,science_policy_version=2,content_guard_version=1)
        models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gpt-6.2-sol',
            'speech':'x-ai/grok-voice-tts-1.0'})
        tid=queue_job(db,req,models,max_api_calls=50,image_provider='claudehub',visual_review=True,
            storyboard_reserves=['grok-4.7'],recovery_policy_version=1,vision_policy_version=2).id
    approve(environment,tid)
    if partial_resume:
        with factory() as db:
            _,state,_,payload=records(db,owner_task(db,pid,tid))
            value=json.loads(state.content)
            value['recovery_regions_model']='gpt-6.2-astra'
            state.content=json.dumps(value);db.commit()
    observed={'images':0,'review':0,'recheck':0,'regions':0}
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    monkeypatch.setattr(media_validation,'validate_media_readiness',lambda *_:{'duration_seconds':30})
    catalogue_calls=[]
    preflight_roles=[]
    def catalogue(request):
        catalogue_calls.append(request.method)
        return httpx.Response(200,json={'data':[
            {'id':models.image},{'id':models.storyboard}, {'id':'gpt-6.2-sol','vision':True,'available':False},
            {'id':'gemini-4-argon','vision':True},{'id':'gpt-6.2-astra','vision':True}, {'id':'grok-4.7','vision':True}]})
    async def actual_preflight(settings,models,voice,**kw):
        preflight_roles.append((bool(kw.get('vision_candidates')),bool(kw.get('recheck_candidates')),bool(kw.get('region_candidates'))))
        kw['skip_speech']=True
        async with httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/',transport=httpx.MockTransport(catalogue)) as hub:
            return await preflight(settings,models,voice,claudehub_client=hub,**kw)
    monkeypatch.setattr(worker,'preflight',actual_preflight)
    class Critic:
        async def review(self,*a,**kw):
            observed['review']+=1
            return VisualReview(checked_scenes=[0,1,2],issues=[])
    class FinalCritic:
        async def review(self,*a,**kw):
            observed['recheck']+=1
            if partial_resume and observed['recheck']==1:
                response=httpx.Response(502,request=httpx.Request('POST','https://api.claudehub.fun/v1/chat/completions'))
                raise httpx.HTTPStatusError('gateway',request=response.request,response=response)
            return VisualReview(checked_scenes=[0,1,2],issues=[])
    class Author:
        async def decide(self,*a,**kw): return VisualDecision(decisions=[])
    class Images(FakeImages):
        async def generate(self,*a,**kw):
            observed['images']+=1;return await super().generate(*a,**kw)
    class Regions(FakeRegions):
        async def detect(self,*a,**kw):
            observed['regions']+=1;return await super().detect(*a,**kw)
    def make(settings,payload,store):
        assert payload.models.regions==('gpt-6.2-astra' if partial_resume else 'gemini-4-argon')
        p=WhiteboardPipeline(storyboard=Planner(story(3)),images=Images(),speech=FakeSpeech(),regions=Regions(),
            renderer=FakeRenderer(),sanitizer=PrivacyGateway(),checkpoints=store,visual_review=True,critic=Critic(),visual_author=Author(),max_api_calls=50)
        p.final_critic=FinalCritic();return p
    await run_whiteboard_once(factory,settings,factory=make)
    if partial_resume:
        _expire_pause(factory,pid,tid)
        await run_whiteboard_once(factory,settings,factory=make)
    status,val=_state(factory,pid,tid)
    assert status==TaskStatus.COMPLETED,val
    assert catalogue_calls==['GET']*(2 if partial_resume else 1)
    assert preflight_roles==([(True,True,True),(False,True,True)] if partial_resume else [(True,True,True)])
    assert observed=={'images':3,'review':1,'recheck':2 if partial_resume else 1,'regions':3}
    with factory() as db:
        runs=list(db.scalars(select(AgentRun).where(AgentRun.task_id==tid)))
        assert {r.model for r in runs if r.agent_name=='whiteboard_regions'}==({'gpt-6.2-astra'} if partial_resume else {'gemini-4-argon'})
        assert {r.model for r in runs if r.agent_name=='whiteboard_visual_review'}=={'gemini-4-argon'}
        assert {r.model for r in runs if r.agent_name=='whiteboard_visual_recheck'}==({'gpt-6.2-astra','grok-4.7'} if partial_resume else {'gpt-6.2-astra'})
        source,_,approval,payload=records(db,owner_task(db,pid,tid))
        assert payload.models.regions=='gpt-6.2-sol' and json.loads(source.content)['vision_policy_version']==2
        assert approval.reason=='sha256:'+digest(source.content)

@pytest.mark.asyncio
async def test_v2_vision_readiness_excludes_only_completed_role_checkpoints(environment,tmp_path):
    from app.content.whiteboard.contracts import WhiteboardStoryboard
    from app.content.whiteboard.review import VisualReview
    from test_whiteboard_content_guard_integration import story
    _,settings,pid,_=environment
    request=WhiteboardRequest(product_id=pid,topic='Проверка этапов',duration_seconds=30,scenes=3,
        cta_position='off',voice='eve',science_policy_version=2,content_guard_version=1)
    models=configured_models(settings).model_copy(update={'image':'gemini-3.1-flash-image','regions':'gpt-6.2-sol'})
    store=CheckpointStore(tmp_path/'vision-stages',request,models=models.model_dump(),visual_review=True,image_provider='claudehub')
    assert store.vision_readiness_remaining()=={'initial':True,'final':True,'regions':True}
    async def storyboard(): return story(3)
    await store.json_stage('storyboard',storyboard,WhiteboardStoryboard)
    async def review():return VisualReview(checked_scenes=[0,1,2],issues=[])
    await store.json_stage('visual-review',review,VisualReview)
    assert store.vision_readiness_remaining()=={'initial':False,'final':True,'regions':True}
    await store.json_stage('visual-recheck',review,VisualReview)
    async def fake_regions(): return b"synthetic-checkpoint"
    for i in range(3):
        await store.bytes_stage(f'scene-{i:02}-regions',fake_regions)
    assert store.vision_readiness_remaining()=={'initial':False,'final':False,'regions':False}
    # A complete entry with a changed region file is no longer ready; normal
    # integrity recovery invalidates only that region and leaves both critics.
    (store.directory/'scene-01-regions.data').write_bytes(b'changed')
    assert store.vision_readiness_remaining()=={'initial':False,'final':False,'regions':True}
    assert store.recover_integrity()==['scene-01-regions']
    assert store.vision_readiness_remaining()=={'initial':False,'final':False,'regions':True}
    await store.bytes_stage('scene-01-regions',fake_regions)
    # A changed final review invalidates all visual review/region descendants
    # before preflight. Existing storyboard and untouched media are retained.
    (store.directory/'visual-recheck.data').write_bytes(b'changed')
    assert store.vision_readiness_remaining()=={'initial':False,'final':True,'regions':False}
    invalidated=store.recover_integrity()
    assert set(invalidated)=={'visual-review','visual-recheck',*(f'scene-{i:02}-regions' for i in range(3))}
    assert store.vision_readiness_remaining()=={'initial':True,'final':True,'regions':True}
    assert store.load('storyboard')

def test_v2_critic_exhaustion_remains_bounded_and_advisory_requires_safe_evidence():
    from types import SimpleNamespace
    owner=SimpleNamespace(vision_policy_version=2, models=SimpleNamespace(regions='gpt-6.2-sol',storyboard='kimi-k3'),
        storyboard_reserves=[],speech_reserves=[])
    # Eight actual initial critic failures cannot schedule a ninth call.
    value={'critic_model':recovery.VISION_V2_INITIAL[7],
           'recovery_vision_failed_initial':list(recovery.VISION_V2_INITIAL[:7])}
    assert recovery.next_vision(owner,value,'initial') is None
    final_pool=recovery.vision_candidates(owner,{'critic_model':'gpt-6.2-sol'},'final')
    assert len(final_pool)==8
    for unsafe in (False,True):
        state={'failed_stage':'visual_recheck','critic_model':'gpt-6.2-sol',
               'recovery_visual_critic_model':final_pool[-1],
               'recovery_vision_failed_final':final_pool[:-1],
               'recovery_by_stage':{'visual_recheck:-:-':7},
               'visual_review_result':{'review':{'issues':[{'severity':'blocking','confidence':'high','category':'mechanics'}] if unsafe else []}}}
        action=recovery.decide(owner,state,'provider_server_error')
        assert bool(action) is not unsafe
        assert bool(state.get('recovery_visual_advisory_only')) is not unsafe
