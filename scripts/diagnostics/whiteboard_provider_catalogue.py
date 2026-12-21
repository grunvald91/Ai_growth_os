"""Read-only provider catalogue checks, from worker and same isolated network."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

PROBE = "import asyncio\nimport json\nimport os\nimport httpx\nfrom app.core.config import Settings, get_settings\nfrom app.content.whiteboard.runtime import (WhiteboardModels, preflight, scoped_settings,\n    ReadinessError, generation_profile, FISH_SPEECH_MODEL, SPEECHIFY_MODEL)\n\nasync def run():\n    s = get_settings() if os.environ.get('WB_PROBE_MODE') != 'isolated' else Settings(_env_file=None)\n    out = {'mode': os.environ.get('WB_PROBE_MODE', 'existing_worker'), 'paid_calls_requested': 0}\n    out['configuration'] = {'proxy_configured': bool(s.whiteboard_proxy_url), 'fish_key': bool(s.fish_api_key),\n                            'speechify_key': bool(s.speechify_api_key), 'speechify_voice': bool(s.speechify_voice_id)}\n    async def get(base, endpoint, key, proxy=None):\n        if not key:\n            return {'status': 'no_key'}, None\n        try:\n            async with httpx.AsyncClient(base_url=base, proxy=proxy, timeout=12, trust_env=False,\n                                         follow_redirects=False) as c:\n                r = await c.get(endpoint, headers={'Authorization': 'Bearer ' + key})\n            return {'http_status': r.status_code}, r\n        except (httpx.HTTPError, ValueError, ImportError) as exc:\n            return {'error_type': type(exc).__name__}, None\n    status, r = await get('https://api.claudehub.fun/v1/', 'models', s.xai_api_key)\n    if r is not None and r.status_code == 200:\n        try:\n            ids = {x.get('id') for x in r.json()['data'] if isinstance(x, dict)\n                   and x.get('available') is not False and x.get('enabled') is not False}\n            status['selected_models'] = {m: m in ids for m in ['kimi-2.7', 'gemini-3.1-flash-image',\n                                                               'gemini-flash-3.8', 'grok-4.6']}\n        except (KeyError, ValueError, TypeError):\n            status['catalogue_invalid'] = True\n    out['claudehub'] = status\n    image_choices = ['gemini-3.1-flash-image', 'gpt-image-2.6', 'gpt-image-2.6-flare',\n                     'gpt-image-2.6-sunburst', 'gpt-image-2.5-sunburst']\n    available = []\n    if r is not None and r.status_code == 200 and 'selected_models' in status:\n        available = [model for model in image_choices if model in ids]\n    out['supported_image_models_listed'] = available\n    for route, proxy in [('direct', None), ('configured_proxy', s.whiteboard_proxy_url)]:\n        if route == 'configured_proxy' and not proxy:\n            continue\n        key_status, _ = await get('https://openrouter.ai/api/v1/', 'key', s.openrouter_api_key, proxy)\n        speech_status, r = await get('https://openrouter.ai/api/v1/', 'models?output_modalities=speech',\n                                     s.openrouter_api_key, proxy)\n        if r is not None and r.status_code == 200:\n            try:\n                match = next((x for x in r.json()['data'] if x.get('id') == 'x-ai/grok-voice-tts-1.0'), None)\n                speech_status['model_listed'] = bool(match)\n                if match:\n                    voices = match.get('supported_voices')\n                    speech_status['eve_listed_or_unrestricted'] = not voices or 'eve' in voices\n            except (KeyError, ValueError, TypeError):\n                speech_status['catalogue_invalid'] = True\n        out['openrouter_'+route] = {'key': key_status, 'speech': speech_status}\n    base = WhiteboardModels(storyboard='kimi-2.7', image='gemini-3.1-flash-image',\n                           regions='gemini-flash-3.8', speech='x-ai/grok-voice-tts-1.0')\n    choices = []\n    if available:\n        base = base.model_copy(update={'image': available[0]})\n        if s.whiteboard_proxy_url:\n            choices.append(('available_image_with_server_proxy', base, 'eve', s.whiteboard_proxy_url))\n        if s.fish_api_key:\n            choices.append(('available_image_with_fish', base.model_copy(update={'speech': FISH_SPEECH_MODEL}), s.fish_voice_id or 'default', None))\n        if s.speechify_api_key and s.speechify_voice_id:\n            choices.append(('available_image_with_speechify', base.model_copy(update={'speech': SPEECHIFY_MODEL}), s.speechify_voice_id, None))\n        out['evaluated_image_model'] = available[0]\n    out['preflight'] = {}\n    for name, models, voice, proxy in choices:\n        try:\n            scoped = scoped_settings(s, models, voice).model_copy(update={'whiteboard_proxy_url': proxy})\n            result = await preflight(scoped, models, voice)\n            out['preflight'][name] = {'ready': bool(result.get('ready'))}\n        except ReadinessError as exc:\n            out['preflight'][name] = {'ready': False, 'code': exc.code}\n        except Exception as exc:\n            out['preflight'][name] = {'ready': False, 'error_type': type(exc).__name__}\n    print(json.dumps(out, ensure_ascii=False))\nasyncio.run(run())\n"
WORKER = 'ai-growth-os-worker-1'
FIELDS = ['xai_api_key','openrouter_api_key','whiteboard_proxy_url','fish_api_key','fish_voice_id',
          'speechify_api_key','speechify_voice_id']

def invoke(args, timeout=30, **kw):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **kw)

def result_json(r):
    if r.returncode:
        return {'exit_code': r.returncode, 'result_available': False}
    try:
        return json.loads(r.stdout.splitlines()[-1])
    except (ValueError, IndexError):
        return {'exit_code': r.returncode, 'result_available': False}

def main(root):
    name = 'whiteboard-catalogue-'+uuid.uuid4().hex
    report = {'paid_calls_requested': 0}
    try:
        archive = root / 'source.tar.gz'
        with archive.open('wb') as out:
            shutil.copyfileobj(sys.stdin.buffer, out)
        source = root / 'source'; source.mkdir()
        r = invoke(['tar','-xzf',str(archive),'-C',str(source)],60)
        if r.returncode:
            return {**report, 'error': 'archive_extract_failed'}
        # The production worker performs only GETs and returns a sanitized report.
        report['existing_worker'] = result_json(invoke(['docker','exec',WORKER,'python','-c',PROBE], 180))
        raw = invoke(['docker','exec',WORKER,'python','-c',
            'import json; from app.core.config import get_settings; s=get_settings(); '
            'print(json.dumps({k:getattr(s,k,None) for k in '+repr(FIELDS)+'}))'])
        if raw.returncode:
            return {**report,'error':'worker_configuration_unavailable'}
        config = json.loads(raw.stdout)
        image = invoke(['docker','inspect','--format','{{.Image}}',WORKER]).stdout.decode().strip()
        if not re.fullmatch(r'sha256:[a-f0-9]{64}',image):
            return {**report,'error':'image_unavailable'}
        scratch = root / 'scratch'; scratch.mkdir()
        env = os.environ.copy()
        env_names = []
        for field in FIELDS:
            value = config.get(field)
            if isinstance(value,str) and value:
                key = field.upper()
                env[key] = value
                env_names.extend(['--env',key])
        cmd = ['docker','run','--rm','--name',name,'--read-only','--cap-drop=ALL',
            '--security-opt=no-new-privileges','--pids-limit=256','--memory=2g','--cpus=0.5','--network=bridge',
            '--mount',f'type=bind,src={source},dst=/eval,readonly',
            '--mount',f'type=bind,src={scratch},dst=/tmp','--workdir','/tmp',
            '--env','PYTHONPATH=/eval','--env','PYTHONDONTWRITEBYTECODE=1',
            '--env','WB_PROBE_MODE=isolated','--env','DATABASE_URL=sqlite+pysqlite:////tmp/isolated.db',
            '--env','PRODUCTS_ROOT=/tmp/products',*env_names,'--entrypoint','python',image,'-c',PROBE]
        report['isolated'] = result_json(invoke(cmd, 180, env=env))
        return report
    except Exception as exc:
        report['error_type'] = type(exc).__name__
        return report
    finally:
        try:
            invoke(['docker','rm','-f',name])
        except Exception:
            pass

if __name__ == '__main__':
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='whiteboard-catalogue-') as name:
        print(json.dumps(main(Path(name)),ensure_ascii=False))
