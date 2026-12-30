import asyncio
import json
import copy
import base64
import io
import wave
from dataclasses import replace

import pytest
import httpx

from app.content.sol11.pipeline import generate, read
from app.content.sol11.intent import audit
from app.content.sol11.offline import make_plan
from app.content.sol11.modes import Execution
from app.content.sol11.multimodal import MockMultimodalCritic
from app.content.sol10.engine import Critic
from scripts.sol11.reaccept import CASES,request,CLOCKS


@pytest.mark.parametrize('name',CASES)
def test_source_contract(name,tmp_path):
    r=request(name)
    result=asyncio.run(generate(r,state=tmp_path/'state',out=tmp_path/'out',project='opaque',plan_only=True))
    assert result['status']==CASES[name][2],result
    if result['status']!='planned':
        assert not result['publish_allowed'] and not (tmp_path/'out/inputs').exists() or result['stage']=='duration'
        return
    meaning=read(tmp_path/'out/meaning.json')
    assert all(x['status']=='fulfilled' for x in meaning['requirements'])
    staged=read(tmp_path/'out/staging.json')
    if 'clocks' in name:
        expected=['06:45','06:47']+(['06:49'] if name=='three-clocks' else [])
        atoms=[a for f in staged['passport']['outline']['fragments'] for a in staged['roles']['semantic.'+f['id']]['actions']]
        assert [a.get('clock_value') for a in atoms if a['action_type']=='observe_time']==expected
    if name=='knock-count':
        assert next(x for x in meaning['requirements'] if x['action']=='knock')['repetitions']==2
    if name in ('two-identical-lines','unique-line-edit'):
        lines=[l for f in staged['passport']['outline']['fragments'] for l in staged['passport']['fragments'][f['id']]['dialogue']['lines']]
        assert lines[0]['speaker']!=lines[1]['speaker']
        assert [l['text'] for l in lines]==['Понятно','Теперь ясно.' if name=='unique-line-edit' else 'Понятно']


def test_audit_rejects_mutated_plan(tmp_path):
    result=asyncio.run(generate(dict(description=CLOCKS,seconds='auto'),state=tmp_path/'s',out=tmp_path/'o',project='p',plan_only=True))
    assert result['status']=='planned'
    staged=read(tmp_path/'o/staging.json')
    f=next(k for k,v in staged['roles'].items() if k.startswith('semantic.') and v['actions'][0].get('clock_value')=='06:47')
    staged['roles'][f]['actions'][0]['clock_value']='06:45'
    assert audit(CLOCKS,staged)['status']=='unresolved'


def test_media_wire_and_fail_closed():
    # Entire transport is local; exact bytes checked after the existing
    # PrivacyGateway / LLMService / strict single-call provider boundary.
    from PIL import Image
    image=io.BytesIO()
    Image.new('RGB',(16,16),'green').save(image,format='PNG')
    pcm=io.BytesIO()
    with wave.open(pcm,'wb') as w:
        w.setparams((1,2,8000,0,'NONE','not compressed'))
        w.writeframes(b'\x00\x00'*800)
    received=[]
    def mock(req):
        data=json.loads(req.content)
        parts=data['messages'][-1]['content']
        assert parts[0]['type']=='text'
        assert base64.b64decode(parts[1]['image_url']['url'].split(',',1)[1])==image.getvalue()
        assert base64.b64decode(parts[2]['input_audio']['data'])==pcm.getvalue()
        assert parts[2]['input_audio']['format']=='wav'
        received.append(True)
        return httpx.Response(200,json={'model':'mock-multimodal','choices':[{'finish_reason':'stop','message':{'content':'{"findings":[]}'}}]})
    role=Critic('semantic_story','Review evidence','v1','stub','mock-multimodal',10,0,(),('report',),'findings','scene')
    adapter=MockMultimodalCritic(httpx.MockTransport(mock),'mock-multimodal',modalities={'image','audio'})
    result=asyncio.run(adapter(role,dict(frames=[image.getvalue()],audio=pcm.getvalue())))
    assert json.loads(result['output'])=={'findings':[]} and received==[True]
    with pytest.raises(ValueError,match='modality'):
        asyncio.run(MockMultimodalCritic(httpx.MockTransport(mock),'mock-multimodal',modalities={'image'})(role,{'audio':pcm.getvalue()}))
    with pytest.raises(ValueError,match='authorization'):
        Execution('live')
    with pytest.raises(ValueError,match='not enabled'):
        MockMultimodalCritic(httpx.AsyncHTTPTransport(),'mock-multimodal',modalities={'image'})
