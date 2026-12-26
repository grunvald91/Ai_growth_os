"""Protected requests reject content locally, before paid downstream stages."""
import json
from uuid import uuid4
import pytest

from app.content.whiteboard.contracts import WhiteboardRequest, WhiteboardStoryboard, WhiteboardScene, WhiteboardBeat
from app.content.whiteboard.checkpoints import CheckpointStore, CheckpointError
from app.content.whiteboard.pipeline import WhiteboardPipeline
from app.content.whiteboard.runtime import ReadinessError
from app.content.whiteboard.media_validation import MediaReadinessError
from app.content.whiteboard import media_validation
from app.privacy import PrivacyGateway
from test_whiteboard import FakeImages, FakeSpeech, FakeRegions, FakeRenderer

MODELS = {'storyboard':'test-author','image':'test-image','speech':'test-speech','regions':'test-critic'}

def req(**changes):
    values = dict(product_id=uuid4(), topic='Почему меняется видимый размер предмета?', duration_seconds='auto',
                  scenes=6, cta_position='off', request_generation=True, content_guard_version=1)
    values.update(changes)
    return WhiteboardRequest(**values)

def story(count=5, invalid=False):
    lines = [
        'Яркий предмет вдали выглядит меньше, потому что он занимает меньшую часть поля зрения.',
        'При приближении предмета угол зрения увеличивается, хотя сам предмет не меняет размер.',
        'Наш глаз собирает свет, который поступает от разных точек видимой поверхности предмета.',
        'Мозг сравнивает эти направления и оценивает расстояние до наблюдаемого объекта.',
        'У далёкого предмета крайние лучи расположены ближе друг к другу на сетчатке.',
        'При приближении разница направлений лучей становится больше, и видимое изображение растёт.',
        'Если рядом поставить знакомый предмет, можно оценить длину без прямого измерения.',
        'Перспектива зависит от точки наблюдения, а не от реального изменения размеров объекта.',
        'Поэтому на фотографии дальние деревья выглядят ниже ближних деревьев той же высоты.',
        'Видимый размер определяется углом зрения, который зависит от расстояния до предмета.',
    ]
    if invalid:
        lines[:2] = ['A diagram appears...', '...geometry...']
    return WhiteboardStoryboard(scenes=[WhiteboardScene(title=f'Объяснение {i+1}', beats=[
        WhiteboardBeat(label='Предмет', narration=lines[2*i], visual='Покажи предмет и направления двух лучей к наблюдателю.'),
        WhiteboardBeat(label='Угол зрения', narration=lines[2*i+1], visual='Покажи расстояние и ширину угла на чистой схеме.')
    ]) for i in range(count)])

class Planner:
    def __init__(self, value):
        self.value, self.calls = value, 0
    async def plan(self, request):
        self.calls += 1
        return self.value

class Reviewer:
    def __init__(self, value):
        self.value, self.calls = value, 0
    async def review(self, draft, request):
        self.calls += 1
        return self.value

class Images(FakeImages):
    def __init__(self):
        self.calls = 0
    async def generate(self, s, req):
        self.calls += 1
        return await super().generate(s, req)

def pipeline(planner, images, speech, renderer, **kwargs):
    return WhiteboardPipeline(storyboard=planner, images=images, speech=speech, regions=FakeRegions(),
                              renderer=renderer, sanitizer=PrivacyGateway(), max_api_calls=45, **kwargs)

def test_guard_version_is_immutable_and_legacy_serialization_unchanged():
    old = req(content_guard_version=0)
    new = old.model_copy(update={'content_guard_version':1})
    assert 'content_guard_version' not in old.model_dump()
    assert new.model_dump()['content_guard_version'] == 1
    assert WhiteboardRequest.model_validate(old.model_dump()).content_guard_version == 0

@pytest.mark.asyncio
async def test_initial_invalid_text_never_committed_or_sent_to_media(tmp_path):
    request = req()
    store = CheckpointStore(tmp_path/'stages', request, models=MODELS)
    planner, images, speech, renderer = Planner(story(1, invalid=True)), Images(), FakeSpeech(), FakeRenderer()
    with pytest.raises(ReadinessError, match='storyboard_content_invalid'):
        await pipeline(planner, images, speech, renderer, checkpoints=store).produce(
            request, tmp_path/'video.mp4', approval_verified=True)
    assert planner.calls == 1 and images.calls == 0 and not speech.seen
    with pytest.raises(CheckpointError):
        store.load('storyboard', limit=64000)
    assert not (tmp_path/'video.mp4').exists()

@pytest.mark.asyncio
async def test_destructive_quality_edit_keeps_valid_original(tmp_path, monkeypatch):
    request = req(quality_policy_version=2)
    planner, reviewer = Planner(story(5)), Reviewer(story(2))
    images, speech, renderer = Images(), FakeSpeech(), FakeRenderer()
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    monkeypatch.setattr(media_validation,'validate_media_readiness',lambda *_:{'duration':30})
    out = await pipeline(planner, images, speech, renderer, quality_reviewer=reviewer).produce(
        request, tmp_path/'video.mp4', approval_verified=True)
    assert out.scene_count == 5 and images.calls == 5 and len(speech.seen)==10 and reviewer.calls==1
    assert out.storyboard == planner.value

@pytest.mark.asyncio
async def test_invalid_paid_speech_does_not_spend_next_clip(tmp_path, monkeypatch):
    request = req()
    images, speech, renderer = Images(), FakeSpeech(), FakeRenderer()
    def invalid(*_args):
        raise MediaReadinessError('SPEECH_INVALID')
    monkeypatch.setattr(media_validation,'validate_speech_clip',invalid)
    with pytest.raises(ReadinessError, match='media_content_invalid'):
        await pipeline(Planner(story(1)), images, speech, renderer).produce(
            request, tmp_path/'video.mp4', approval_verified=True)
    assert len(speech.seen)==1 and renderer.asset_count==0

@pytest.mark.asyncio
async def test_render_readiness_blocks_success_return(tmp_path, monkeypatch):
    request = req()
    monkeypatch.setattr(media_validation,'validate_speech_clip',lambda *_:{})
    def invalid(*_args):
        raise MediaReadinessError('AUDIO_VIDEO_SYNC')
    monkeypatch.setattr(media_validation,'validate_media_readiness',invalid)
    with pytest.raises(ReadinessError, match='media_content_invalid'):
        await pipeline(Planner(story(1)), Images(), FakeSpeech(), FakeRenderer()).produce(
            request, tmp_path/'video.mp4', approval_verified=True)

def test_science_not_factual_cannot_override_invalid_text():
    from app.content.whiteboard.science import ScienceSources, assess_fact_review, evidence_supported, science_fallback
    from app.content.whiteboard.contracts import factual_narrations
    request = req(science_mode='scientific',science_policy_version=2)
    candidate=story(1,invalid=True)
    rows=ScienceSources(sources=[])
    assessment=assess_fact_review(json.dumps({'status':'supported','summary':'Independent assessment completed.',
        'findings':[{'claim':line,'verdict':'not_factual','explanation':'The phrase is not factual.',
                     'reference_id':None,'evidence_quote':None} for line in factual_narrations(candidate,request)]}),
        rows.sources,request,candidate)
    assert not evidence_supported(assessment,request,candidate)
    assert science_fallback(assessment,request,candidate,rows) is None
