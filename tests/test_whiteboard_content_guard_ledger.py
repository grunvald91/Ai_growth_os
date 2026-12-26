"""Paid reserve authorization is bounded and requires a known returned response."""
import json
from datetime import datetime, timezone
import pytest
from sqlalchemy import select
from app.models.domain import AgentRun, Product, TaskStatus
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import (CallLedger, queue_job, records, owner_task, record_error,
                                        schedule_auto_resume)
from app.content.whiteboard.runtime import ReadinessError, configured_models
from test_whiteboard_jobs import environment, approve

@pytest.mark.parametrize('http_status,expected', [(200,True),(502,False),(None,False)])
def test_rejected_content_can_advance_only_once_after_http200(environment,http_status,expected):
    factory,settings,product_id,_=environment
    with factory() as db:
        models=configured_models(settings).model_copy(update={'image':'gpt-image-2.6'})
        request=WhiteboardRequest(product_id=product_id,topic='Почему свет преломляется?',content_guard_version=1)
        task=queue_job(db,request,models,max_api_calls=25,image_provider='claudehub',storyboard_reserves=['kimi-k3','grok-4.7'])
        task_id=task.id
    approve(environment,task_id)
    with factory() as db:
        task=owner_task(db,product_id,task_id)
        source,state,_,payload=records(db,task)
        task.status=TaskStatus.FAILED
        value=json.loads(state.content)
        value.update(stage='failed',failed_stage='storyboard',error='storyboard_content_invalid')
        record_error(value,'storyboard_content_invalid')
        db.add(AgentRun(task_id=task_id,agent_name='whiteboard_storyboard',model='kimi-2.7',
            status='completed',started_at=datetime.now(timezone.utc),
            output_references=[{'kind':'whiteboard_provider_attempt','http_status':http_status}]))
        db.flush()
        assert schedule_auto_resume(db,task,source,value,payload,'storyboard_content_invalid',attempts=4)==expected
        if expected:
            assert value['active_storyboard_model']=='kimi-k3' and task.status==TaskStatus.QUEUED
            task.status=TaskStatus.FAILED
            value.update(stage='failed',failed_stage='storyboard',error='storyboard_content_invalid')
            record_error(value,'storyboard_content_invalid')
            assert not schedule_auto_resume(db,task,source,value,payload,'storyboard_content_invalid',attempts=4)

def test_science_content_reserve_has_own_single_attempt_ledger(environment):
    factory,settings,product_id,_=environment
    with factory() as db:
        db.get(Product,product_id).slug='servgo'
        db.commit()
        models=configured_models(settings).model_copy(update={'image':'gpt-image-2.6'})
        request=WhiteboardRequest(product_id=product_id,topic='Почему свет преломляется?',content_guard_version=1,
            science_mode='scientific',science_policy_version=2)
        task=queue_job(db,request,models,max_api_calls=45,image_provider='claudehub',
            storyboard_reserves=['grok-4.7'],science_repair=True)
        task_id=task.id
    approve(environment,task_id)
    with factory() as db:
        owner_task(db,product_id,task_id).status=TaskStatus.RUNNING
        db.commit()
    ledger=CallLedger(factory,product_id,task_id)
    with pytest.raises(ReadinessError,match='approval_invalid'):
        ledger.begin('science_correction_reserve')
    first=ledger.begin('science_correction')
    ledger.finish(first,trace=[{'kind':'whiteboard_provider_attempt','http_status':200}])
    reserve=ledger.begin('science_correction_reserve')
    ledger.finish(reserve,trace=[{'kind':'whiteboard_provider_attempt','http_status':200}])
    with pytest.raises(ReadinessError,match='science_repair_used'):
        ledger.begin('science_correction_reserve')
    with factory() as db:
        run=db.get(AgentRun,reserve)
        assert run.agent_name=='whiteboard_science_correction_reserve' and run.model=='grok-4.7'
        assert len(list(db.scalars(select(AgentRun).where(AgentRun.task_id==task_id))))==2


def test_new_api_and_quote_protect_each_tenant_without_changing_cap(environment):
    from test_whiteboard_jobs import client
    from app.api import whiteboard as api
    factory,settings,product_id,other_id=environment
    with factory() as db:
        db.get(Product,product_id).slug='servgo'
        db.commit()
    with client() as browser:
        for pid,expected in ((product_id,45),(other_id,36)):
            q={'topic':'Почему возникает радуга?', 'duration_seconds':'auto',
               'science_mode':'scientific','visual_review':'once','max_api_calls':'auto'}
            quote=browser.get(f'/studio/products/{pid}/whiteboard/quote.json',params=q)
            assert quote.status_code==200 and quote.json()['limit']==expected and quote.json()['content_guard_version']==1
            response=browser.post(f'/products/{pid}/whiteboard/jobs',json={
                'topic':q['topic'],'duration_seconds':'auto','science_mode':'scientific','visual_review':True})
            assert response.status_code==201
            assert response.json()['request']['content_guard_version']==1
            assert response.json()['max_api_calls']==expected

def test_studio_topic_click_freezes_guard_in_actual_approval(environment,monkeypatch):
    from test_whiteboard_jobs import client,ready
    from app.api import whiteboard as api
    from app.models.domain import Task
    factory,settings,product_id,_=environment
    topic='Почему возникает радуга?'
    with factory() as db:
        db.get(Product,product_id).slug='servgo'
        db.commit()
    monkeypatch.setattr(api,'preflight',ready)
    monkeypatch.setattr(api,'suggest_company_video_topics',lambda *_:{'topics':[{'topic':topic}]})
    with client() as browser:
        response=browser.post(f'/studio/products/{product_id}/whiteboard',data={
            'topic':topic,'duration_seconds':'auto','science_mode':'scientific','visual_review':'once',
            'max_api_calls':'auto','wb_paid_start':'yes','wb_paid_consent':'yes','wb_topic_choice':topic},
            follow_redirects=False)
        assert response.status_code==303
    with factory() as db:
        task=db.scalar(select(Task).where(Task.product_id==product_id))
        _,_,approval,payload=records(db,task)
        assert task.status==TaskStatus.QUEUED and approval.status=='approved'
        assert payload.request.content_guard_version==1

@pytest.mark.asyncio
async def test_dispatcher_shared_executor_freezes_guard(environment):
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
        assert records(db,task)[3].request.content_guard_version==1
        assert task.status==TaskStatus.WAITING_APPROVAL
