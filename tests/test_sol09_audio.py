import asyncio
import json

import pytest
from pydantic import ValidationError

from app.content.sol09.contracts import AudioPlan, Effect
from app.content.sol09.pipeline import Pipeline


def test_closed_effect_cannot_author_time():
    with pytest.raises(ValidationError):
        Effect.model_validate(dict(asset='knock',variant=0,gain=.7,character='natural',
                                   condition='confirmed_event',frame=11))


def test_closed_audio_plan_requires_four_tracks_and_sources():
    with pytest.raises(ValidationError):
        AudioPlan.model_validate(dict(project_id='story',revision=1,fps=24,duration_frames=123))


def test_audio_role_cache_and_independent_effect(tmp_path):
    async def trial():
        calls=[]
        async def adapter(role,payload):
            calls.append(payload['scope_id'])
            ctx=payload['context']
            if role.output_field=='effect':
                value=dict(asset='knock',variant=ctx['preference'],gain=.7,character='natural',
                           condition='confirmed_event')
            else:
                value=dict(profile='yard',gain=.75)
            return {'provider':role.provider,'model':role.model,'output':json.dumps({role.output_field:value})}
        def tasks(variant):
            return [
                ('knock','action_sound_designer','knock',{'action':{},'catalog':['knock'],'preference':variant}),
                ('yard','ambience_designer','yard',{'location':'yard','profile':'yard','preference':None}),
            ]
        async def build(variant,revision):
            return await Pipeline(tmp_path,adapter).run(tenant='audio-test',project='audio-test',
                                                       revision=revision,tasks=tasks(variant))
        assert (await build(0,1))['status']=='complete'
        assert sorted(calls)==['knock','yard']
        calls.clear()
        assert (await build(1,2))['status']=='complete'
        assert calls==['knock']
        calls.clear()
        assert (await build(1,2))['status']=='complete'
        assert calls==[]
    asyncio.run(trial())


@pytest.mark.parametrize(('approved','expected'), [
    ('нейтральность','neutral'),('радость','joyful'),('удивление','surprised'),('испуг','afraid'),
    ('тревога','anxious'),('решимость','determined'),('облегчение','relieved'),
    ('разочарование','disappointed'),('раздражение','irritated'),('усталость','tired'),('грусть','sad'),
])
def test_approved_emotion_is_preserved_in_role_validation(approved,expected):
    from app.content.sol06.contracts import ContractViolation
    from app.content.sol09.contracts import ROLES
    from app.content.sol09.pipeline import Domain
    from app.content.sol09.prosody import EMOTIONS, STYLES, approved_emotion

    assert approved_emotion(approved)==expected
    style,pace=STYLES[expected]
    role=ROLES['speech_performance_director']
    value=dict(emotion=expected,style=style,pace=pace,intensity=.75,emphasis=[],
               pause_policy='approved',attack='immediate',ending='falling',delay_frames=0)
    context={'cue':{'emotion':approved,'word_count':3},'voice':{'emotions':list(EMOTIONS)}}
    assert Domain().accept(role,{'performance':value},None,context,{})['performance']['emotion']==expected
    if expected!='neutral':
        with pytest.raises(ContractViolation):
            Domain().accept(role,{'performance':{**value,'emotion':'neutral'}},None,context,{})


def test_media_cache_selective_invalidation_and_integrity(tmp_path):
    from scripts.sol09.media_cache import MediaCache

    target=tmp_path/'output'
    target.mkdir()
    count=0
    def materialize(kind,inputs):
        def produce():
            nonlocal count
            count+=1
            (target/'file.wav').write_bytes(str(count).encode())
            return {'file.wav'}
        cache=MediaCache(tmp_path/'cache','tenant','project')
        return cache.materialize(kind,inputs,target,{'file.wav'},produce)

    video=materialize('picture',{'staging':1})
    audio=materialize('mix',{'music':'a'})
    changed=materialize('mix',{'music':'b'})
    assert changed['executed'] and changed['artifacts']!=audio['artifacts']
    assert materialize('picture',{'staging':1})['artifacts']==video['artifacts']
    assert not materialize('mix',{'music':'b'})['executed']
    path=next((tmp_path/'cache').glob('*/mix/'+changed['key']+'/file.wav'))
    path.write_bytes(b'bad bytes')
    assert materialize('mix',{'music':'b'})['executed']
    assert count==4
