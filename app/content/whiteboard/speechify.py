"""Direct Speechify Simba TTS. Exactly one billed POST per narration beat."""
import base64
import binascii
import re
from urllib.parse import quote

import httpx

from .provider_trace import traced_post

from .runtime import ReadinessError, TRANSIENT_STATUSES

MODEL = 'simba-3.5'
EGOR_NAMES = frozenset({'egor', 'yegor', 'егор'})


def is_egor(voice):
    return (isinstance(voice, dict)
            and str(voice.get('display_name', '')).strip().casefold() in EGOR_NAMES
            and voice.get('gender') == 'male'
            and str(voice.get('locale', '')).lower().split('-')[0] == 'ru'
            and voice.get('type') == 'shared'
            and isinstance(voice.get('models'), list)
            and any(isinstance(m, dict) and m.get('name') == MODEL
                    for m in voice.get('models', [])))


async def check_speechify_voice(client, api_key, voice_id):
    if not api_key or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', voice_id):
        raise ReadinessError('configuration_missing')
    try:
        response = await client.get('voices/' + quote(voice_id, safe=''), headers={
            'Authorization': 'Bearer ' + api_key, 'Speechify-Version': '2026-09-21'})
    except httpx.HTTPError:
        raise ReadinessError('speechify_unavailable') from None
    if response.status_code in (401, 403):
        raise ReadinessError('speechify_key_invalid')
    if response.status_code == 402:
        raise ReadinessError('speechify_quota')
    if response.status_code in TRANSIENT_STATUSES:
        raise ReadinessError('speechify_unavailable')
    if response.status_code != 200:
        raise ReadinessError('speechify_request_rejected')
    try:
        entry = response.json()
        if not is_egor(entry) or entry.get('id') != voice_id:
            raise ReadinessError('model_unavailable')
    except (ValueError, TypeError):
        raise ReadinessError('speechify_request_rejected') from None


class SpeechifySpeechProvider:
    def __init__(self, *, api_key, voice_override=None, client=None):
        self.api_key, self.voice_override, self.client = api_key, voice_override, client

    async def synthesize(self, text, *, language, voice):
        voice_id = self.voice_override or voice
        if not self.api_key or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', voice_id):
            raise ReadinessError('configuration_missing')
        if language not in ('ru', 'ru-RU') or not 1 <= len(text) <= 2000:
            raise ReadinessError('speechify_request_rejected')
        payload = {'input': text, 'voice_id': voice_id, 'model': MODEL,
                   'language': 'ru-RU', 'audio_format': 'mp3'}

        async def request(connection):
            try:
                response = await traced_post(connection, 'audio/speech', json=payload, headers={
                    'Authorization': 'Bearer ' + self.api_key, 'Speechify-Version': '2026-09-21'})
            except (httpx.ConnectError, httpx.ConnectTimeout):
                raise ReadinessError('speechify_unavailable') from None
            except httpx.HTTPError:
                # A request may have reached the provider. Never auto-repeat an
                # operation whose billing/output is unknown.
                raise ReadinessError('speechify_outcome_unknown') from None
            response.raise_for_status()
            try:
                data = response.json()
                if data['audio_format'] != 'mp3' or len(data['audio_data']) > 14_000_000:
                    raise ValueError
                audio = base64.b64decode(data['audio_data'], validate=True)
                if not 100 <= len(audio) <= 10_000_000 or not (
                    audio.startswith(b'ID3') or (audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0)):
                    raise ValueError
            except (ValueError, TypeError, KeyError, binascii.Error):
                raise ReadinessError('speechify_outcome_unknown') from None
            return audio

        if self.client is not None:
            return await request(self.client)
        async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/', timeout=120,
                                     follow_redirects=False, trust_env=False) as connection:
            return await request(connection)
