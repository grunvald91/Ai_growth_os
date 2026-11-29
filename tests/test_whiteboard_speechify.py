import base64
import json

import httpx
import pytest

from app.core.config import Settings
from app.content.whiteboard.speechify import SpeechifySpeechProvider
from app.content.whiteboard.runtime import (
    SPEECHIFY_MODEL, FISH_SPEECH_MODEL, generation_profile, preflight,
    scoped_settings, ReadinessError, safe_error,
)


def settings():
    return Settings(_env_file=None, speechify_api_key='speechify-test',
                    speechify_voice_id='egor_test', fish_api_key='fish-test',
                    openrouter_api_key=None, xai_api_key='hub-test',
                    xai_base_url='https://api.claudehub.fun/v1',
                    whiteboard_storyboard_model='kimi-2.7')


def test_profile_is_pinned_and_legacy_remains_available():
    s = settings()
    models, voice = generation_profile(s, 'gemini_ru')
    assert (models.speech, voice) == (SPEECHIFY_MODEL, 'egor_test')
    assert generation_profile(s, 'speechify') == (models, voice)
    assert generation_profile(s, 'fish')[0].speech == FISH_SPEECH_MODEL
    assert generation_profile(s, 'grok')[0].speech == 'x-ai/grok-voice-tts-1.0'
    with pytest.raises(ValueError):
        generation_profile(s.model_copy(update={'speechify_voice_id': ''}), 'speechify')


@pytest.mark.asyncio
async def test_speechify_single_post_pinned_voice_and_mp3():
    seen = []
    audio = b'ID3' + b'x' * 200
    def handler(req):
        seen.append(req)
        assert req.method == 'POST' and req.url.path == '/v1/audio/speech'
        assert req.headers['authorization'] == 'Bearer speechify-test'
        assert json.loads(req.content) == {
            'input': 'Привет!', 'voice_id': 'egor_test', 'model': 'simba-3.5',
            'language': 'ru-RU', 'audio_format': 'mp3'}
        return httpx.Response(200, json={'audio_data': base64.b64encode(audio).decode(), 'audio_format': 'mp3'})
    async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/', transport=httpx.MockTransport(handler)) as c:
        adapter = SpeechifySpeechProvider(api_key='speechify-test', voice_override='egor_test', client=c)
        assert await adapter.synthesize('Привет!', language='ru', voice='eve') == audio
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('status, code', [(401, 'speechify_key_invalid'), (402, 'speechify_quota'),
                                         (429, 'speechify_unavailable'), (503, 'speechify_unavailable')])
async def test_errors_are_not_openrouter(status, code):
    async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/',
                                 transport=httpx.MockTransport(lambda r: httpx.Response(status))) as c:
        with pytest.raises(httpx.HTTPStatusError) as err:
            await SpeechifySpeechProvider(api_key='test', client=c).synthesize('Привет!', language='ru', voice='egor_test')
        assert safe_error(err.value) == code


@pytest.mark.asyncio
@pytest.mark.parametrize('name,ready', [('Egor', True), ('Егор', True), ('Other', False)])
async def test_preflight_checks_exact_voice_without_openrouter(name, ready):
    s = settings()
    models, voice = generation_profile(s, 'speechify')
    s = scoped_settings(s, models, voice)
    def hub(req):
        assert req.method == 'GET'
        return httpx.Response(200, json={'data': [{'id': models.image}, {'id': models.regions}]})
    def speech(req):
        assert req.method == 'GET' and req.url.path == '/v1/voices/egor_test'
        return httpx.Response(200, json={'display_name': name, 'gender': 'male', 'locale': 'ru-RU',
                                        'id': 'egor_test', 'type': 'shared', 'models': [{'name': 'simba-3.5'}]})
    def forbidden(req):
        pytest.fail('OpenRouter must not be contacted')
    async with (
        httpx.AsyncClient(base_url='https://api.claudehub.fun/v1/', transport=httpx.MockTransport(hub)) as h,
        httpx.AsyncClient(base_url='https://api.speechify.ai/v1/', transport=httpx.MockTransport(speech)) as f,
        httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', transport=httpx.MockTransport(forbidden)) as o,
    ):
        if ready:
            assert (await preflight(s, models, voice, client=o, claudehub_client=h, speechify_client=f))['ready']
        else:
            with pytest.raises(ReadinessError, match='model_unavailable'):
                await preflight(s, models, voice, client=o, claudehub_client=h, speechify_client=f)


@pytest.mark.asyncio
async def test_speechify_ambiguous_post_timeout_is_not_auto_resumed():
    from app.content.whiteboard.jobs import RESUMABLE_ERRORS
    def handler(req):
        raise httpx.ReadTimeout('provider may already have received request', request=req)
    async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/',
                                 transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(ReadinessError, match='speechify_outcome_unknown'):
            await SpeechifySpeechProvider(api_key='test', client=c).synthesize(
                'Привет!', language='ru', voice='egor_test')
    assert 'speechify_outcome_unknown' not in RESUMABLE_ERRORS
    assert 'speechify_quota' not in RESUMABLE_ERRORS


@pytest.mark.asyncio
async def test_speechify_rejects_mismatched_or_malformed_catalogue():
    from app.content.whiteboard.speechify import check_speechify_voice
    entry = {'display_name': 'Egor', 'gender': 'male', 'locale': 'ru-RU',
             'type': 'shared', 'id': 'other', 'models': [{'name': 'simba-3.5'}]}
    for data in (entry, {**entry, 'id': 'egor_test', 'models': None},
                 {**entry, 'id': 'egor_test', 'type': 'personal'}):
        async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/',
                                     transport=httpx.MockTransport(lambda r: httpx.Response(200, json=data))) as c:
            with pytest.raises(ReadinessError, match='model_unavailable'):
                await check_speechify_voice(c, 'test', 'egor_test')


def test_provisioning_paginates_and_refuses_ambiguous_egor(monkeypatch):
    import io
    from deploy.ops import sync_speechify_env as sync
    voice = {'id': 'egor_test', 'display_name': 'Egor', 'gender': 'male',
             'type': 'shared', 'locale': 'ru-RU', 'models': [{'name': 'simba-3.5'}]}
    def check(pages):
        requests = []
        class Opener:
            def open(self, request, timeout):
                requests.append(request.full_url)
                assert request.get_header('Authorization') == 'Bearer fake-key'
                return io.BytesIO(json.dumps(pages.pop(0)).encode())
        monkeypatch.setattr(sync, 'build_opener', lambda *args: Opener())
        return requests
    requests = check([{'voices': [], 'has_more': True, 'next_cursor': 'next'},
                      {'voices': [voice], 'has_more': False}])
    assert sync.resolve_egor('fake-key') == 'egor_test'
    assert len(requests) == 2 and 'cursor=next' in requests[1]
    check([{'voices': [voice, {**voice, 'id': 'another'}], 'has_more': False}])
    with pytest.raises(SystemExit, match='missing or ambiguous'):
        sync.resolve_egor('fake-key')


def test_provisioning_reuses_verified_voice_when_key_unchanged(tmp_path, monkeypatch):
    import io
    from deploy.ops import sync_speechify_env as sync
    env = tmp_path / '.env'
    config = tmp_path / 'deploy.json'
    env.write_text('KEEP=1\nSPEECHIFY_API_KEY=fake-key\nSPEECHIFY_VOICE_ID=egor_test\n')
    config.write_text(json.dumps({'overlay_env': {'KEEP': '1'}}))
    monkeypatch.setattr(sync, 'ENV', env)
    monkeypatch.setattr(sync, 'CONFIG', config)
    monkeypatch.setattr(sync.sys, 'stdin', io.StringIO('fake-key'))
    monkeypatch.setattr(sync, 'resolve_egor', lambda key: pytest.fail('Unchanged secret must not call catalogue'))
    sync.main()
    assert env.read_text().count('SPEECHIFY_API_KEY=') == 1
    assert 'SPEECHIFY_VOICE_ID=egor_test' in env.read_text()
    overlay = json.loads(config.read_text())['overlay_env']
    assert overlay['SPEECHIFY_API_KEY'] == '${SPEECHIFY_API_KEY:-}'
    assert overlay['SPEECHIFY_VOICE_ID'] == '${SPEECHIFY_VOICE_ID:-}'
    assert overlay['KEEP'] == '1'
