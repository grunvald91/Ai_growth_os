"""Bounded local recognition adapter for existing audio callers (including bot API).

Uses the same pinned model/WASM as the browser. No user audio leaves the server
unless the configured legacy fallback is used after local recognition fails.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import subprocess
import threading
import time

from app.voice.stt import STTError, STTProvider, Transcript, PROVIDER_MAX_BYTES
from app.voice.tinyasr_assets import MODEL_NAME, asset_path

_MAX_SECONDS = 300
_LOCK = threading.Lock()
_ENGINE = None


class _Recognizer:
    def __init__(self):
        import wasmtime
        cfg = wasmtime.Config()
        cfg.epoch_interruption = True
        self.engine = wasmtime.Engine(cfg)
        self.store = wasmtime.Store(self.engine)
        self.store.set_limits(memory_size=512 * 1024 * 1024, instances=1, memories=1)
        self.store.set_epoch_deadline(1)
        module = wasmtime.Module.from_file(self.engine, str(asset_path("tinyasr.wasm")))
        now = wasmtime.Func(self.store, wasmtime.FuncType([], [wasmtime.ValType.f64()]), time.monotonic)
        self.exports = wasmtime.Instance(self.store, module, [now]).exports(self.store)
        self.memory = self.exports["memory"]
        weights = self.put(gzip.decompress(asset_path("en-ru-uk.tzf.gz").read_bytes()))
        vad = self.put(gzip.decompress(asset_path("silero_vad.onnx.gz").read_bytes()))
        error = self.put(bytes(512))
        try:
            self.model = self.call("load", *weights, *vad, *error)
            if not self.model:
                raise STTError("Локальная модель не загрузилась")
        finally:
            for region in (weights, vad, error):
                self.free(region)
        para = self.put(gzip.decompress(asset_path("tinypar.tpar.gz").read_bytes()))
        error = self.put(bytes(512))
        try:
            self.call("set_para", self.model, *para, *error)
        finally:
            self.free(para)
            self.free(error)

    def call(self, name, *args):
        return self.exports["tinyasr_" + name](self.store, *args)

    def put(self, data: bytes):
        p = self.call("alloc", len(data))
        if not p:
            raise STTError("Недостаточно памяти для распознавания")
        self.memory.write(self.store, data, p)
        return p, len(data)

    def free(self, region):
        self.call("dealloc", *region)

    def string(self, p):
        # Bound decoded JSON independently of the WASM memory size.
        end = min(self.memory.data_len(self.store), p + 2 * 1024 * 1024)
        buf = self.memory.read(self.store, p, end)
        return bytes(buf).split(b"\0", 1)[0].decode("utf-8")

    def recognize(self, pcm: bytes, language: str) -> str:
        self.store.set_epoch_deadline(1)
        timer = threading.Timer(60, self.engine.increment_epoch)
        timer.daemon = True
        timer.start()
        try:
            return self._recognize(pcm, language)
        finally:
            timer.cancel()
            timer.join()

    def _recognize(self, pcm, language):
        lang, error = self.put(language.encode() + b"\0"), self.put(bytes(512))
        try:
            f = self.call("file_new", self.model, lang[0], 1, *error)
        finally:
            self.free(lang)
            self.free(error)
        if not f:
            raise STTError("Не удалось начать локальное распознавание")
        words = []
        def drain():
            while p := self.call("file_next", f):
                words.extend(json.loads(self.string(p)))
        try:
            for start in range(0, len(pcm), 320000):
                chunk = pcm[start:start+320000]
                data = self.put(chunk)
                try:
                    self.call("file_push", f, data[0], len(chunk) // 4)
                finally:
                    self.free(data)
                drain()
            self.call("file_finish", f)
            drain()
            return "".join(("" if i == 0 or w.get("join") or w["text"].startswith("\n") else " ") + w["text"]
                           for i, w in enumerate(words)).strip()
        finally:
            self.call("file_free", f)


def _local(audio: bytes, language: str) -> Transcript:
    global _ENGINE
    if len(audio) > PROVIDER_MAX_BYTES:
        raise STTError("Запись больше 25 МБ")
    if not _LOCK.acquire(timeout=3):
        raise STTError("Локальное распознавание занято")
    try:
        # Decode to a bounded 16 kHz, mono, float32 buffer. The extra second
        # distinguishes an over-limit clip from one exactly at the limit.
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0",
             "-t", str(_MAX_SECONDS + 1), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
            input=audio, capture_output=True, timeout=30, check=False,
        )
        if result.returncode or len(result.stdout) % 4:
            raise STTError("Не удалось декодировать запись")
        duration = len(result.stdout) / 64000
        if duration > _MAX_SECONDS:
            return Transcript("", duration_seconds=duration, model=MODEL_NAME, cost_usd=0)
        if duration < 0.3:
            return Transcript("", duration_seconds=duration, model=MODEL_NAME, cost_usd=0)
        if _ENGINE is None:
            _ENGINE = _Recognizer()
        text = _ENGINE.recognize(result.stdout, language)
        return Transcript(text, duration_seconds=duration, model=MODEL_NAME, cost_usd=0)
    except STTError:
        raise
    except Exception:
        # A trap or corrupt instance is never reused; no audio or transcript in logs.
        _ENGINE = None
        raise STTError("Локальное распознавание недоступно") from None
    finally:
        _LOCK.release()


class TinyASRSTT:
    def __init__(self, fallback: STTProvider | None):
        self.fallback = fallback

    async def transcribe(self, audio: bytes, *, filename: str, content_type: str,
                         language: str = "ru", prompt: str | None = None) -> Transcript:
        try:
            if language not in {"ru", "en", "uk"}:
                raise STTError("Язык не поддерживается локальной моделью")
            return await asyncio.to_thread(_local, audio, language)
        except STTError:
            if self.fallback is None:
                raise
            return await self.fallback.transcribe(audio, filename=filename, content_type=content_type,
                                                  language=language, prompt=prompt)
