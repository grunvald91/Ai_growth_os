"""Opt-in live acceptance of one synthetic video; ordinary CI makes no paid calls."""
import json
import os
from pathlib import Path
import shutil

import pytest

from app.content.whiteboard.checkpoints import CheckpointStore
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import budgeted_attempts, job_directory, queue_job, records, required_calls
from app.content.whiteboard.runtime import WhiteboardModels
from app.content.whiteboard.worker import run_whiteboard_once
from app.models.domain import Task, TaskStatus
from test_whiteboard_jobs import approve, client, environment


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get('WHITEBOARD_EVAL_LIVE') != '1',
                    reason='Dedicated owner-approved live evaluation only')
async def test_live_bottle_acceptance(environment):
    factory, settings, product, _ = environment
    key = os.environ.get('WHITEBOARD_EVAL_CLAUDEHUB_KEY')
    audio_key = os.environ.get('WHITEBOARD_EVAL_OPENROUTER_KEY')
    if not key or not audio_key:
        pytest.fail('Dedicated evaluation credentials not configured; no generation started', pytrace=False)
    style = os.environ.get('WHITEBOARD_EVAL_STYLE', 'whiteboard_marker')
    if style not in ('whiteboard_marker', 'motion_lite'):
        pytest.fail('Unsupported evaluation style; no generation started', pytrace=False)
    settings = settings.model_copy(update={
        'xai_api_key': key, 'openrouter_api_key': audio_key,
        'llm_provider': 'xai', 'xai_base_url': 'https://api.claudehub.fun/v1',
        'whiteboard_proxy_url': None, 'whiteboard_auto_resume_attempts': 0,
        'motion_lite_enabled': True,
    })
    models = WhiteboardModels(storyboard='kimi-2.7', image='gemini-3.1-flash-image',
                               regions='gemini-flash-3.8', speech='x-ai/grok-voice-tts-1.0')
    request = WhiteboardRequest(product_id=product, topic='Почему у бутылки колы пятилепестковое дно?',
                                duration_seconds=30, scenes=3, cta_position='middle',
                                quality_policy_version=2, visual_style=style, voice='eve',
                                science_mode='general')
    # One case only; no top-up, resume, replacement or production DB.
    maximum = required_calls(request, visual_review=True)
    assert maximum == 20
    output = Path('whiteboard-eval-output')
    output.mkdir(exist_ok=False)
    with factory() as db:
        task = queue_job(db, request, models, max_api_calls=maximum,
                         visual_review=True, image_provider='claudehub')
        task_id = task.id
    approve(environment, task_id)
    assert await run_whiteboard_once(factory, settings) == 1
    directory = job_directory(settings.products_root, product, task_id)
    with factory() as db:
        task = db.get(Task, task_id)
        _, saved, _, payload = records(db, task)
        state = json.loads(saved.content)
        attempts = budgeted_attempts(state)
        report = {
            'topic': request.topic, 'style': style, 'models': models.model_dump(),
            'status': task.status.value, 'error': state.get('error'), 'budgeted_attempts': attempts,
            'limit': maximum, 'semantic_acceptance': 'manual_review_required',
            'science_verified': False,
        }
    (output / 'run.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    assert attempts <= maximum
    assert task.status == TaskStatus.COMPLETED, 'Generation did not complete; see run.json'
    store = CheckpointStore(directory / 'stages', payload.request, models=payload.models.model_dump(),
                            visual_review=True, image_provider='claudehub')
    for stage in ('storyboard-draft', 'storyboard', 'storyboard-quality', 'visual-review', 'visual-decision'):
        (output / (stage + '.json')).write_bytes(store.load(stage, limit=64_000))
    for filename in ('video.mp4', 'video.json', 'video.png', 'video.srt'):
        shutil.copyfile(directory / 'output' / filename, output / filename)
    # VTT is synthesized by the authenticated download endpoint, not
    # a file produced by the renderer. Exercise the real interface.
    with client() as browser:
        subtitles = browser.get(f'/studio/products/{product}/whiteboard/{task_id}/files/video.vtt')
        assert subtitles.status_code == 200 and subtitles.text.startswith('WEBVTT\n\n')
        assert 'text/vtt' in subtitles.headers['content-type']
        (output / 'video.vtt').write_bytes(subtitles.content)
    metadata = json.loads((output / 'video.json').read_text())
    assert metadata['storyboard_quality']['status'] in {'accepted', 'revised'}, 'Independent editor unavailable'
    assert metadata['visual_review']['critic_passes'] == 1, 'Visual critic unavailable'
    # Completion is NOT semantic acceptance. Inspect the actual assets separately.
