"""Single-turn real-time PCM transcription; transport-independent consumer interface.

Audio is sent incrementally, not as repeated growing files. A consumer may display
deltas but must use only the final committed transcript for dispatcher actions.
No browser endpoint, authentication ticket, or recording persistence in this layer.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import dataclass
from typing import AsyncIterable, AsyncIterator, Protocol

from app.voice.stt import STTError


@dataclass(frozen=True)
class TranscriptEvent:
    kind: str  # delta | final
    text: str


class RealtimeSTTProvider(Protocol):
    def transcribe_stream(self, chunks: AsyncIterable[bytes], *, language: str = "ru") -> AsyncIterator[TranscriptEvent]: ...


class OpenAIRealtimeSTT:
    def __init__(self, *, api_key: str, model: str = "gpt-live-transcribe",
                 delay: str = "medium", proxy_url: str | None = None,
                 max_seconds: int = 300, connect=None):
        if not api_key or model != "gpt-live-transcribe" or delay not in {
                "minimal","low","medium","high","xhigh"} or not 1 <= max_seconds <= 300:
            raise ValueError("Invalid realtime STT configuration")
        self._key = api_key
        self._model = model
        self._delay = delay
        self._proxy = proxy_url
        self._max_seconds = max_seconds
        self._connect = connect

    async def transcribe_stream(self, chunks: AsyncIterable[bytes], *, language: str = "ru") -> AsyncIterator[TranscriptEvent]:
        if not re.fullmatch(r"[a-z]{2,3}", language):
            raise STTError("Некорректный язык распознавания")
        from websockets.asyncio.client import connect
        connector = self._connect or connect
        sender = None
        receiver = None
        try:
            async with asyncio.timeout(self._max_seconds + 45):
                async with connector("wss://api.openai.com/v1/realtime?intent=transcription",
                        additional_headers={"Authorization": "Bearer " + self._key},
                        proxy=self._proxy, open_timeout=10, close_timeout=3,
                        max_size=256*1024, max_queue=8) as ws:
                    async def send(event):
                        await ws.send(json.dumps(event))

                    await send({"type":"session.update","session":{"type":"transcription",
                        "audio":{"input":{"format":{"type":"audio/pcm","rate":24000},
                        "transcription":{"model":self._model,"languages":[language],"delay":self._delay},
                        "turn_detection":None}}}})
                    # Do not send audio before the provider acknowledges configuration.
                    async with asyncio.timeout(10):
                        for _ in range(16):
                            event=json.loads(await ws.recv())
                            if event.get("type")=="session.updated":
                                break
                            if event.get("type")=="error":
                                raise STTError("Провайдер отклонил потоковую сессию")
                        else:
                            raise STTError("Потоковая сессия не подтверждена")

                    committed = asyncio.Event()
                    async def upload():
                        size = 0
                        async with asyncio.timeout(self._max_seconds + 5):
                            async for chunk in chunks:
                                if not isinstance(chunk, bytes) or not chunk or len(chunk)%2 or len(chunk)>48000:
                                    raise STTError("Ожидается PCM16 mono 24 кГц, не более секунды в пакете")
                                size += len(chunk)
                                if size>self._max_seconds*48000:
                                    raise STTError("Превышена длительность потоковой записи")
                                await send({"type":"input_audio_buffer.append",
                                    "audio":base64.b64encode(chunk).decode("ascii")})
                            if size<4800:
                                raise STTError("Слишком короткая потоковая запись")
                            await send({"type":"input_audio_buffer.commit"})
                            committed.set()

                    sender=asyncio.create_task(upload())
                    item_id=None
                    completed={}
                    failed=set()
                    pending_text=0
                    while True:
                        receiver=asyncio.create_task(ws.recv())
                        tasks={receiver}
                        if not sender.done():
                            tasks.add(sender)
                        done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                        if sender.done():
                            sender.result()
                        raw=await receiver
                        receiver=None
                        event=json.loads(raw)
                        kind=event.get("type")
                        ident=event.get("item_id")
                        if kind=="error":
                            raise STTError("Ошибка потокового распознавания")
                        if kind=="input_audio_buffer.committed":
                            if not committed.is_set() or not isinstance(ident,str) or item_id is not None:
                                raise STTError("Некорректное подтверждение потока")
                            item_id=ident
                        if kind=="conversation.item.input_audio_transcription.delta":
                            delta=event.get("delta")
                            if isinstance(delta,str) and (item_id is None or ident==item_id):
                                pending_text+=len(delta)
                                if pending_text>32000:
                                    raise STTError("Слишком длинная расшифровка")
                                yield TranscriptEvent("delta",delta)
                        elif kind=="conversation.item.input_audio_transcription.completed":
                            text=event.get("transcript")
                            if not isinstance(ident,str) or not isinstance(text,str) or len(text)>32000:
                                raise STTError("Некорректная расшифровка")
                            completed[ident]=text
                        elif kind=="conversation.item.input_audio_transcription.failed" and isinstance(ident,str):
                            failed.add(ident)
                        if len(completed)+len(failed)>4:
                            raise STTError("Неожиданные элементы потоковой сессии")
                        if item_id in failed:
                            raise STTError("Потоковое распознавание не завершено")
                        if item_id in completed:
                            await sender
                            yield TranscriptEvent("final",completed[item_id].strip())
                            return
        except STTError:
            raise
        except Exception:
            raise STTError("Потоковое распознавание недоступно или не завершилось") from None
        finally:
            for task in (sender,receiver):
                if task is not None:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
