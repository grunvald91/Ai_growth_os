import asyncio
import json

import httpx
import pytest

from app.core.config import Settings
from app.voice.providers import batch_provider, realtime_provider
from app.voice.realtime import OpenAIRealtimeSTT, TranscriptEvent
from app.voice.stt import STTError


def test_provider_selection_is_explicit():
    base = Settings(_env_file=None, openrouter_api_key="old", openai_api_key="new")
    assert batch_provider(base)._model == base.voice_stt_model
    assert realtime_provider(base) is None
    direct = base.model_copy(update={"voice_stt_provider":"openai","voice_realtime_provider":"openai"})
    assert batch_provider(direct)._model == "gpt-transcribe"
    assert batch_provider(direct)._api_key == "new"
    assert isinstance(realtime_provider(direct), OpenAIRealtimeSTT)
    assert batch_provider(direct.model_copy(update={"openai_api_key":None})) is None
    assert realtime_provider(direct.model_copy(update={"openai_api_key":None})) is None
    other = base.model_copy(update={"voice_stt_provider":"compatible","voice_compatible_api_key":"other",
        "voice_compatible_model":"model","voice_compatible_base_url":"https://example.org/v1"})
    assert batch_provider(other)._api_key=="other"
    assert batch_provider(other.model_copy(update={"voice_compatible_base_url":"http://example.org"})) is None


@pytest.mark.asyncio
async def test_current_openai_file_schema():
    provider=batch_provider(Settings(_env_file=None,voice_stt_provider="openai",openai_api_key="test"))
    calls=[]
    def handler(request):
        calls.append(request)
        data=request.content.decode("utf-8")
        assert request.url.host=="api.openai.com"
        assert 'gpt-transcribe' in data and 'languages[]' in data
        assert 'verbose_json' not in data and 'temperature' not in data
        assert 'PRIVATE DIALOGUE' not in data
        return httpx.Response(200,json={"text":"Запиши на завтра","languages":[{"code":"ru"}]})
    provider._transport=httpx.MockTransport(handler)
    result=await provider.transcribe(b"audio",filename="a.wav",content_type="audio/wav",prompt="PRIVATE DIALOGUE")
    assert result.text=="Запиши на завтра" and len(calls)==1


class Socket:
    def __init__(self,fail=False):
        self.events=asyncio.Queue()
        self.sent=[]
        self.fail=fail

    async def __aenter__(self):
        return self

    async def __aexit__(self,*args):
        return None

    async def send(self,raw):
        event=json.loads(raw)
        self.sent.append(event)
        kind=event["type"]
        if kind=="session.update":
            await self.events.put(json.dumps({"type":"session.updated"}))
        elif kind=="input_audio_buffer.append" and len(self.sent)==2:
            await self.events.put(json.dumps({"type":"conversation.item.input_audio_transcription.delta",
                "item_id":"actual","delta":"Запиши"}))
        elif kind=="input_audio_buffer.commit":
            if self.fail:
                await self.events.put(json.dumps({"type":"error","error":{"message":"SECRET"}}))
            else:
                # Completion can precede commit acknowledgement; never accept a different item.
                await self.events.put(json.dumps({"type":"conversation.item.input_audio_transcription.completed",
                    "item_id":"other","transcript":"wrong"}))
                await self.events.put(json.dumps({"type":"conversation.item.input_audio_transcription.completed",
                    "item_id":"actual","transcript":"Запиши завтра"}))
                await self.events.put(json.dumps({"type":"input_audio_buffer.committed","item_id":"actual"}))

    async def recv(self):
        return await self.events.get()


@pytest.mark.asyncio
async def test_realtime_incremental_and_exact_final():
    socket=Socket()
    got_partial=asyncio.Event()
    def connect(url,**kwargs):
        assert url=="wss://api.openai.com/v1/realtime?intent=transcription"
        assert kwargs["additional_headers"]["Authorization"]=="Bearer test"
        return socket
    async def chunks():
        yield b"\0"*4800
        # The first partial must arrive BEFORE the second chunk / final commit.
        await asyncio.wait_for(got_partial.wait(),2)
        yield b"\0"*4800
    result=[]
    async for event in OpenAIRealtimeSTT(api_key="test",connect=connect,max_seconds=10).transcribe_stream(chunks()):
        result.append(event)
        if event.kind=="delta":
            got_partial.set()
    assert result==[TranscriptEvent("delta","Запиши"),TranscriptEvent("final","Запиши завтра")]
    config=socket.sent[0]["session"]["audio"]["input"]
    assert config["format"]=={"type":"audio/pcm","rate":24000}
    assert config["transcription"]["model"]=="gpt-live-transcribe"
    assert config["turn_detection"] is None
    assert [x["type"] for x in socket.sent]==["session.update","input_audio_buffer.append",
        "input_audio_buffer.append","input_audio_buffer.commit"]


@pytest.mark.asyncio
async def test_realtime_errors_do_not_return_final_or_leak_provider_message():
    async def chunks():
        yield b"\0"*4800
    socket=Socket(fail=True)
    events=[]
    with pytest.raises(STTError,match="Ошибка потокового") as exc:
        async for event in OpenAIRealtimeSTT(api_key="test",connect=lambda *a,**k:socket,
                                             max_seconds=10).transcribe_stream(chunks()):
            events.append(event)
    assert "SECRET" not in str(exc.value)
    assert all(e.kind!="final" for e in events)
