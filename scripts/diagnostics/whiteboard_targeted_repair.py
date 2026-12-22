"""One bounded, manually authored repair of isolated acceptance run 51058784155.
No production DB, no retry, no full generation, no automatic approval.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import uuid

OLD = Path('/var/tmp/servgo-whiteboard-eval-51058784155/eval')
SAFE = ('repair.json', 'storyboard.json', 'visual-review.json', 'video.mp4',
        'video.json', 'video.png', 'video.srt', 'scene-02-repaired.png')


def read_json(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError('invalid bounded json')
    return json.loads(path.read_text())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cached(stages, manifest, name, limit=12_000_000):
    p = stages / (name + '.data')
    if p.is_symlink() or not p.is_file() or p.stat().st_size > limit:
        raise ValueError('missing cached stage')
    data = p.read_bytes()
    record = manifest['stages'][name]
    if record.get('status') != 'complete' or record.get('size_bytes') != len(data) or record.get('sha256') != digest(data):
        raise ValueError('cached stage integrity')
    return data


async def inside():
    from app.content.whiteboard.adapters import ClaudeHubGeminiImageProvider, OpenRouterSpeechProvider
    from app.content.whiteboard.contracts import WhiteboardRequest, WhiteboardRegionPlan, WhiteboardSceneAssets
    from app.content.whiteboard.layout import complete_diagram_regions
    from app.content.whiteboard.motion_direction import MotionStoryboard
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    from app.content.whiteboard.review import ClaudeHubVisualCritic
    from app.content.whiteboard.visual_context import visual_story_context

    output = Path('/work')
    previous = Path('/previous')
    candidates = [p for p in (previous / 'scratch').rglob('manifest.json') if p.parent.name == 'stages']
    if len(candidates) != 1:
        raise ValueError('cannot identify previous synthetic checkpoint')
    stages = candidates[0].parent
    manifest = read_json(candidates[0])
    request = WhiteboardRequest.model_validate(manifest['request'])
    if request.topic != 'Почему у бутылки колы пятилепестковое дно?' or request.visual_style != 'motion_lite' or request.quality_policy_version != 2 or request.voice != 'eve':
        raise ValueError('unexpected prior request')
    story = MotionStoryboard.model_validate_json(cached(stages, manifest, 'storyboard', 64000))
    if [len(s.beats) for s in story.scenes] != [2, 3, 2]:
        raise ValueError('unexpected prior story shape')
    if 'дешевле' not in story.scenes[0].beats[1].narration or 'штабеля' not in story.scenes[2].beats[1].narration:
        raise ValueError('unexpected story version')
    images = [cached(stages, manifest, f'scene-{i:02}-image') for i in range(3)]
    audio = [[cached(stages, manifest, f'scene-{i:02}-beat-{j:02}-speech', 10_000_000)
              for j in range(len(scene.beats))] for i, scene in enumerate(story.scenes)]
    regions = [WhiteboardRegionPlan.model_validate_json(cached(stages, manifest, f'scene-{i:02}-regions', 64000))
               for i in range(3)]
    scenes = story.scenes
    scenes[0].beats[1].narration = 'Зачем усложнять форму, если бутылке можно сделать плоское дно?'
    scenes[2].beats[0].visual = ('Боковой разрез именно той же бутылки колы. Изогнутая оболочка дна '
        'показана точно, опорные ножки касаются горизонтального стола, центральная часть выше стола. '
        'Стрелки изнутри по нормали к стенке показывают давление; не рисовать силы давления как силы тяжести.')
    scenes[2].beats[1].narration = 'Изогнутое дно сопротивляется выпучиванию, а пять ножек дают бутылке устойчивую опору.'
    scenes[2].beats[1].visual = ('Сравнение двух нижних частей одинаковых бутылок под одинаковым давлением и в одном масштабе. '
        'Слева условное плоское дно выпучилось ниже линии стола, поэтому бутылка качается. Справа '
        'пятилепестковое дно сохраняет пять точек опоры. Рядом отдельный небольшой вид снизу с ровно '
        'пятью выступами. Никаких штабелей, посторонних бутылок или других преимуществ. '
        'Различие должно быть видно без подписи.')
    story.packaging.central_answer = 'Изогнутая форма дна сопротивляется деформации от внутреннего давления, а пять ножек обеспечивают устойчивую опору.'
    story.packaging.visual_payoff = 'При одинаковом внутреннем давлении условное плоское дно выпучивается, а пятилепестковое сохраняет устойчивую опору; отдельный вид снизу показывает пять ножек.'
    story = MotionStoryboard.model_validate(story.model_dump())
    (output / 'storyboard.json').write_text(story.model_dump_json(indent=2), encoding='utf-8')
    report = {'status': 'in_progress', 'prior_attempts': 16, 'additional_limit': 4,
              'manual_story_edit': True, 'manual_review_required': True, 'calls': []}
    def save():
        (output / 'repair.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    # Persist a bounded status before constructing adapters so every failure is diagnosable.
    save()
    async def once(name, fn):
        if len(report['calls']) >= 4 or any(c['stage'] == name for c in report['calls']):
            raise RuntimeError('additional call ceiling or duplicate')
        call = {'stage': name, 'status': 'begun'}
        report['calls'].append(call)
        save()
        try:
            result = await fn()
        except Exception as exc:
            call['status'] = 'failed'
            call['error_type'] = type(exc).__name__
            if hasattr(exc, 'response'):
                call['http_status'] = exc.response.status_code
            save()
            raise
        call['status'] = 'completed'
        save()
        return result

    base_url = 'https://api.claudehub.fun/v1'
    speech = OpenRouterSpeechProvider(api_key=os.environ['REPAIR_AUDIO_KEY'], model='x-ai/grok-voice-tts-1.0',
                                      proxy_url=os.environ['REPAIR_PROXY'])
    painter = ClaudeHubGeminiImageProvider(api_key=os.environ['REPAIR_IMAGE_KEY'], base_url=base_url, model='gpt-image-2.6')
    critic = ClaudeHubVisualCritic(api_key=os.environ['REPAIR_IMAGE_KEY'], base_url=base_url, model='gemini-flash-3.8')
    context = visual_story_context(story, request)
    save()
    try:
        # Fail before touching other calls if the most important repair cannot be made.
        images[2] = await once('final_image', lambda: painter.generate(story.scenes[2], request, scene_context=context['scenes'][2]))
        (output / 'scene-02-repaired.png').write_bytes(images[2])
        regions[2], audit = complete_diagram_regions(story.scenes[2], images[2], None)
        report['local_layout'] = audit
        audio[0][1] = await once('opening_question_speech', lambda: speech.synthesize(story.scenes[0].beats[1].narration, language='ru', voice='eve'))
        audio[2][1] = await once('final_speech', lambda: speech.synthesize(story.scenes[2].beats[1].narration, language='ru', voice='eve'))
        try:
            review = await once('visual_critic', lambda: critic.review(story, tuple(images), visual_context=context))
            (output / 'visual-review.json').write_text(review.model_dump_json(indent=2))
            report['critic_status'] = 'completed'
        except Exception:
            report['critic_status'] = 'unavailable'
        assets = []
        for i, scene in enumerate(story.scenes):
            plan, _ = complete_diagram_regions(scene, images[i], regions[i])
            assets.append(WhiteboardSceneAssets(scene, images[i], tuple(audio[i]), plan))
        MotionStyledRenderer().render_sync(tuple(assets), output / 'video.mp4', request)
        report['status'] = 'rendered'
    except Exception as exc:
        report['status'] = 'repair_failed'
        report['error_type'] = type(exc).__name__
    finally:
        save()
    return int(report['status'] != 'rendered')


def host(root):
    root.mkdir(mode=0o700)
    previous = read_json(OLD / 'server-status.json')
    if previous.get('begun_operations') != 16 or previous.get('stage') != 'completed' or not previous.get('ledger_available'):
        raise ValueError('previous attempt count not verified')
    work = root / 'work'
    work.mkdir(mode=0o700)
    # The first targeted launch failed in local validation before any provider call.
    # Permit exactly one corrected continuation only after verifying that immutable report.
    started = OLD / 'targeted-repair-started'
    resumed = OLD / 'targeted-repair-resumed'
    if started.is_file():
        if started.read_text() != 'servgo-whiteboard-eval-51097533421':
            raise ValueError('unexpected first targeted run marker')
        failed = read_json(Path('/var/tmp/servgo-whiteboard-eval-51097533421/eval/server-status.json'))
        if failed != {'status': 'test_failed', 'ledger_available': True, 'prior_attempts': 16,
                      'additional_attempts': 0, 'begun_operations': 16, 'hard_attempt_limit': 20,
                      'semantic_acceptance': 'manual_review_required', 'critic_status': None}:
            raise ValueError('first targeted run was not a zero-call preflight failure')
        with resumed.open('x') as marker:
            marker.write(str(root.parent.name))
    else:
        with started.open('x') as marker:
            marker.write(str(root.parent.name))
    name = 'whiteboard-targeted-repair-' + uuid.uuid4().hex
    rc = 1
    try:
        raw = subprocess.check_output(['docker','exec','ai-growth-os-worker-1','python','-c',
            'import json; from app.core.config import get_settings; s=get_settings(); print(json.dumps([s.xai_api_key,s.openrouter_api_key,s.whiteboard_proxy_url]))'],
            stderr=subprocess.DEVNULL, timeout=30)
        keys = json.loads(raw)
        if len(keys) != 3 or not all(isinstance(k, str) and k for k in keys):
            raise ValueError('missing credentials')
        env = dict(os.environ, REPAIR_IMAGE_KEY=keys[0], REPAIR_AUDIO_KEY=keys[1], REPAIR_PROXY=keys[2])
        del keys, raw
        image = subprocess.check_output(['docker','inspect','--format','{{.Image}}','ai-growth-os-worker-1'],
            stderr=subprocess.DEVNULL, timeout=30).decode().strip()
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
            raise ValueError('invalid image')
        cmd = ['docker','run','--rm','--name',name,'--read-only','--cap-drop=ALL',
               '--security-opt=no-new-privileges','--pids-limit=256','--memory=2g','--cpus=0.5',
               '--network=bridge','--tmpfs','/tmp:rw,noexec,nosuid,size=256m',
               '--mount',f'type=bind,src={OLD / "source"},dst=/eval,readonly',
               '--mount',f'type=bind,src={OLD},dst=/previous,readonly',
               '--mount',f'type=bind,src={work},dst=/work',
               '--mount',f'type=bind,src={Path(__file__).absolute()},dst=/repair.py,readonly',
               '--workdir','/work','--env','PYTHONPATH=/eval',
               '--env','PYTHONDONTWRITEBYTECODE=1','--env','REPAIR_IMAGE_KEY','--env','REPAIR_AUDIO_KEY','--env','REPAIR_PROXY',
               '--entrypoint','python',image,'/repair.py','inside']
        rc = subprocess.run(cmd,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=3600).returncode
    finally:
        subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
    repair = read_json(work / 'repair.json') if (work / 'repair.json').is_file() else {'status':'repair_failed','calls':[]}
    additional = len(repair.get('calls', []))
    report = {'status': 'test_completed' if rc == 0 and repair['status'] == 'rendered' else 'test_failed',
              'ledger_available': True, 'prior_attempts':16, 'additional_attempts':additional,
              'begun_operations':16+additional, 'hard_attempt_limit':20,
              'semantic_acceptance':'manual_review_required', 'critic_status':repair.get('critic_status')}
    path = root / 'server-status.json'
    path.write_text(json.dumps(report))
    with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as bundle:
        bundle.add(path,arcname=path.name)
        for file in SAFE:
            p = work / file
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= 200_000_000:
                bundle.add(p,arcname=file,recursive=False)
    return int(report['status'] != 'test_completed')


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(asyncio.run(inside()) if sys.argv[1] == 'inside' else host(Path(sys.argv[1])))
