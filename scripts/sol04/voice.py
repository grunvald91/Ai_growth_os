"""Experimental, credential-free implementation of ServGo's SpeechProvider boundary."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import re
import sys
import wave
from array import array
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from xml.sax.saxutils import escape

MODEL = 'v5_cis_base_nostress'
MODEL_URL = 'https://models.silero.ai/models/tts/ru/v5_cis_base_nostress.pt'
MODEL_SHA256 = '0405777e332906f0644e08a680f7cfdc2137ea864090079c1fdd30a43c1b8761'
LICENSE_URL = 'https://github.com/snakers4/silero-models/blob/master/LICENSE_CIS'
SAMPLE_RATE = 24000
MAX_LINES, MAX_CHARS, MAX_CLIP_SECONDS = 12, 320, 12
SAFE_ID = re.compile(r'[a-z][a-z0-9_-]{0,62}\Z')
VOICES = {'ru_zhadyra', 'ru_dmitriy', 'ru_igor', 'ru_roman', 'ru_ramilia'}
DEFAULT_CAST = {'narrator': 'ru_zhadyra', 'hero-voice': 'ru_dmitriy'}
PRESETS = {'narrate': ('medium', 'medium'), 'alert': ('fast', 'high'),
           'sigh': ('medium', 'low'), 'neutral': ('medium', 'medium'),
           'bright': ('medium', 'high'), 'lift': ('medium', 'x-high'),
           'tense': ('fast', 'medium'), 'firm': ('fast', 'low'),
           'ease': ('slow', 'medium'), 'clipped': ('fast', 'high'),
           'weary': ('slow', 'low'), 'quiet': ('slow', 'low')}
STRESS = {
    'В тот день он ещё не знал, что опоздает…': 'В т+от д+ень он ещ+ё не зн+ал, что опозд+ает…',
    'Чёрт, уже девять!': 'Ч+ёрт, уж+е д+евять!',
    'Ну только не сегодня…': 'Ну т+олько не сег+одня…',
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def read_plan(path: Path) -> list[dict]:
    p = json.loads(path.read_text(encoding='utf-8'))
    require(isinstance(p, dict) and set(p) <= {'cast', 'lines'}, 'speech script must be an object with known fields')
    lines = p.get('lines')
    require(isinstance(lines, list) and 1 <= len(lines) <= MAX_LINES, 'invalid line count')
    cast = p.get('cast', {})
    require(isinstance(cast, dict) and len(cast) <= MAX_LINES, 'invalid cast')
    for key, value in cast.items():
        require(isinstance(key, str) and SAFE_ID.fullmatch(key) is not None and
                isinstance(value, str) and value in VOICES, 'invalid cast mapping')
    cast = {**DEFAULT_CAST, **cast}
    res, ids = [], set()
    for n, line in enumerate(lines, start=1):
        require(isinstance(line, dict) and set(line) <= {
            'id', 'speaker', 'text', 'voice', 'style', 'window', 'emotion', 'pronunciation'}, f'line {n}: invalid record')
        ident, speaker, text = (line.get(k) for k in ('id', 'speaker', 'text'))
        require(isinstance(ident, str) and SAFE_ID.fullmatch(ident) is not None and ident not in ids,
                f'line {n}: unsafe or duplicate id')
        ids.add(ident)
        require(isinstance(speaker, str) and SAFE_ID.fullmatch(speaker) is not None,
                f'line {n}: invalid speaker id')
        require(isinstance(text, str) and 1 <= len(text) <= MAX_CHARS and
                re.fullmatch(r'[А-Яа-яЁё ,.!?…:;—–\-]+', text) is not None and bool(text.strip()),
                f'line {n}: invalid or too long plain Russian text; shorten the segment')
        voice = line.get('voice', cast.get(speaker))
        require(isinstance(voice, str) and voice in VOICES, f'line {n}: voice is not allowed')
        style = line.get('style', 'neutral')
        require(isinstance(style, str) and style in PRESETS, f'line {n}: unknown style')
        speech = line.get('pronunciation', STRESS.get(text, text))
        require(isinstance(speech, str) and len(speech) <= (2 * MAX_CHARS) and speech.replace('+', '') == text,
                f'line {n}: pronunciation must preserve the approved words')
        res.append(dict(id=ident, speaker=speaker, text=text, voice=voice, style=style,
                        pronunciation=speech, window=line.get('window')))
    return res


def encode_pcm(torch, signal) -> tuple[bytes, dict]:
    require(isinstance(signal, torch.Tensor) and signal.ndim == 1, 'provider did not return mono PCM')
    signal = signal.detach().cpu().float()
    samples = signal.numel()
    require(SAMPLE_RATE // 10 <= samples <= SAMPLE_RATE * MAX_CLIP_SECONDS and
            bool(torch.isfinite(signal).all()), 'provider did not return bounded finite PCM')
    peak = float(signal.abs().max())
    require(peak >= .005, 'provider emitted silence')
    gain = min(1., .90 / peak)
    pcm = array('h', (signal * (gain * 32767.)).round().to(torch.int16).tolist())
    if sys.byteorder != 'little':
        pcm.byteswap()
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setparams((1, 2, SAMPLE_RATE, samples, 'NONE', 'not compressed'))
        wav.writeframes(pcm.tobytes())
    return output.getvalue(), dict(samples=samples, duration_seconds=samples / SAMPLE_RATE,
                                   source_peak=round(peak, 8), gain=round(gain, 8))


class SileroSpeechProvider:
    def __init__(self, path: Path, *, preset: str = 'neutral') -> None:
        with path.open('rb') as asset:
            digest = hashlib.file_digest(asset, 'sha256').hexdigest()
        require(digest == MODEL_SHA256, 'Silero asset SHA-256 mismatch; refusing to load package')
        import torch
        self.torch = torch
        torch.set_num_threads(2)
        torch.manual_seed(0)
        self.model = torch.package.PackageImporter(str(path)).load_pickle('tts_models', 'model')
        self.model.to(torch.device('cpu'))
        self.preset, self.last_measurement = preset, None

    async def synthesize(self, text: str, *, language: str, voice: str,
                         rate: str | None = None, pitch: str | None = None,
                         emphasis: tuple[tuple[int, int], ...] = ()) -> bytes:
        require(language == 'ru' and voice in VOICES and 1 <= len(text) <= 2 * MAX_CHARS,
                'unsupported language, voice or utterance size')
        default_rate, default_pitch = PRESETS[self.preset]
        rate, pitch = rate or default_rate, pitch or default_pitch
        require(rate in {'x-slow', 'slow', 'medium', 'fast', 'x-fast'} and
                pitch in {'x-low', 'low', 'medium', 'high', 'x-high'}, 'unsupported SSML prosody')
        pitch_values = ('x-low', 'low', 'medium', 'high', 'x-high')
        raised = pitch_values[min(pitch_values.index(pitch) + 1, len(pitch_values) - 1)]
        def tag(piece, tone):
            return f'<prosody rate="{rate}" pitch="{tone}">{escape(piece.replace("…", "..."))}</prosody>' if piece else ''
        parts, cursor = [], 0
        for start, end in emphasis:
            require(cursor <= start < end <= len(text), 'invalid SSML emphasis span')
            parts.extend((tag(text[cursor:start], pitch), tag(text[start:end], raised)))
            cursor = end
        parts.append(tag(text[cursor:], pitch))
        self.applied_prosody = {'rate': rate, 'pitch': pitch, 'emphasis_pitch': raised if emphasis else None}
        markup = '<speak>' + ''.join(parts) + '</speak>'
        with self.torch.inference_mode():
            signal = self.model.apply_tts(ssml_text=markup, speaker=voice, sample_rate=SAMPLE_RATE)
        clip, self.last_measurement = encode_pcm(self.torch, signal)
        return clip


async def build(args) -> None:
    plan = read_plan(args.script)
    args.out.mkdir(parents=True, exist_ok=True)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        provider = SileroSpeechProvider(args.model)
    audio, rows = {}, []
    for n, line in enumerate(plan, start=1):
        provider.preset = line['style']
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                clip = await provider.synthesize(line['pronunciation'], language='ru', voice=line['voice'])
        except Exception as exc:
            raise ValueError(f'line {n}: synthesis failed ({type(exc).__name__})') from None
        rate, pitch = PRESETS[provider.preset]
        name = f"{line['id']}.wav"
        audio[name] = clip
        rows.append(dict(id=line['id'], speaker=line['speaker'], voice=line['voice'], audio=name,
                         sample_rate=SAMPLE_RATE, style=provider.preset, sample_format='pcm_s16le_mono',
                         prosody={'rate': rate, 'pitch': pitch},
                         pronunciation='approved words with explicit lexical stress',
                         source_padding='model-produced boundary silence preserved; this adapter did not trim',
                         word_timing_source=None, provider_word_timestamps=False,
                         time_precision='waveform/phrase only', tempo_transform=1.,
                         audio_sha256=hashlib.sha256(clip).hexdigest(), **provider.last_measurement))
    provenance = dict(schema_version=1, provider='silero-local', model=MODEL, model_url=MODEL_URL,
                      model_sha256=MODEL_SHA256, license='MIT', license_url=LICENSE_URL,
                      attribution='Silero Team, copyright 2025-present', language='ru',
                      torch_version=provider.torch.__version__, lines=rows)
    for name, clip in audio.items():
        (args.out / name).write_bytes(clip)
    (args.out / 'voices.json').write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'SOL-04: {len(rows)} Russian voice clips, model verified by SHA-256.')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model', type=Path, required=True)
    ap.add_argument('--script', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    try:
        asyncio.run(build(ap.parse_args()))
    except (OSError, ValueError, ImportError, RuntimeError) as e:
        msg = str(e) if type(e) is ValueError and not isinstance(e, json.JSONDecodeError) else type(e).__name__
        raise SystemExit(f'SOL-04 voice adapter: {msg}') from None
