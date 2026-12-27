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
