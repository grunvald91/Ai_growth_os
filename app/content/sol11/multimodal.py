"""SOL-10 evidence adapter through the existing ServGo LLM service.

Media input is restricted to public synthetic trial assets. Only a mock
transport is enabled here; actual provider/model media support is unverified.
"""
import base64
import io
import json
import wave
from dataclasses import dataclass
from types import SimpleNamespace

import httpx
from app.content.whiteboard.runtime import SingleCallStoryboardLLM
from app.content.sol06.providers import GATEWAY
from app.llm.schemas import LLMMessage, LLMRequest
from app.llm.service import LLMService
from app.privacy import PrivacyGateway


@dataclass
class WireMessage:
    role: str
    content: list

    def model_dump(self):
        return dict(role=self.role,content=self.content)


def evidence_parts(value, *, enabled):
    parts=[]
    total=0
    def visit(x):
        nonlocal total
        if isinstance(x,bytes):
            total+=len(x)
            if total>4_000_000 or len(parts)>=8:
                raise ValueError('bounded media evidence exceeded')
            data=base64.b64encode(x).decode('ascii')
            if x.startswith(b'\xff\xd8\xff') or x.startswith(b'\x89PNG\r\n\x1a\n'):
                if 'image' not in enabled:raise ValueError('image modality not verified')
                mime='image/jpeg' if x.startswith(b'\xff') else 'image/png'
                parts.append(dict(type='image_url',image_url=dict(url='data:'+mime+';base64,'+data)))
            elif x.startswith(b'RIFF') and x[8:12]==b'WAVE':
                if 'audio' not in enabled:raise ValueError('audio modality not verified')
                with wave.open(io.BytesIO(x),'rb') as wav:
                    if wav.getnframes()/wav.getframerate()>20:raise ValueError('audio excerpt too long')
                parts.append(dict(type='input_audio',input_audio=dict(data=data,format='wav')))
            else:raise ValueError('unknown binary modality')
            return {'media_index':len(parts)-1}
        if isinstance(x,dict):return {k:visit(v) for k,v in x.items()}
        if isinstance(x,(tuple,list)):return [visit(v) for v in x]
        return x
    text=json.dumps(visit(value),ensure_ascii=False,allow_nan=False)
    if len(text.encode())>48_000:raise ValueError('bounded text evidence exceeded')
    return text,parts


class MediaProvider:
    def __init__(self, provider,parts):
        self.provider=provider
        self.parts=parts

    async def generate(self,request):
        # LLMService first sanitizes the text. Wire-only content blocks are
        # materialized after that boundary; binary media is public-fixture-only.
        content=[dict(type='text',text=request.messages[0].content),*self.parts]
        wire=request.model_copy(update={'messages':[WireMessage('user',content)]})
        return await self.provider.generate(wire)


class MockMultimodalCritic:
    def __init__(self,transport,model,*,modalities):
        if not isinstance(transport,httpx.MockTransport):
            raise ValueError('live media transport is not enabled')
        self.transport=transport
        self.model=model
        self.modalities=frozenset(modalities)
        self.calls=0

    async def __call__(self,role,evidence):
        if role.model!=self.model or role.retries:
            raise ValueError('explicit model and no automatic network retries required')
        text,parts=evidence_parts(evidence,enabled=self.modalities)
        async with httpx.AsyncClient(base_url=GATEWAY+'/',transport=self.transport,
                                     follow_redirects=False,trust_env=False) as client:
            upstream=SingleCallStoryboardLLM(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key='public-mock'),
                client=client,allow_fallback=False,allow_ceiling_retry=False,strict_one_call=True)
            service=LLMService(privacy_gateway=PrivacyGateway(allowed_context_fields=set()),
                               provider=MediaProvider(upstream,parts))
            self.calls+=1
            reply=await service.generate(LLMRequest(model=self.model,system_prompt=role.instruction,
                messages=[LLMMessage(role='user',content=text)],max_tokens=512,
                response_schema=role.response_schema),review_enabled=False)
        return dict(model=reply.model,provider=role.provider,output=reply.content)
