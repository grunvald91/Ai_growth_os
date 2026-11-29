"""Server-side STT configuration. No client-supplied keys, endpoints, or automatic paid fallback."""
from urllib.parse import urlsplit

from app.core.config import Settings
from app.voice.stt import OpenAICompatibleSTT, STTProvider


def batch_provider(settings: Settings) -> STTProvider | None:
    if settings.voice_stt_provider == "openrouter":
        if not settings.openrouter_api_key:
            return None
        return OpenAICompatibleSTT(api_key=settings.openrouter_api_key,
            model=settings.voice_stt_model, base_url=settings.voice_stt_base_url,
            proxy_url=settings.whiteboard_proxy_url)
    if settings.voice_stt_provider == "openai":
        if not settings.openai_api_key:
            return None
        return OpenAICompatibleSTT(api_key=settings.openai_api_key,
            model=settings.voice_openai_model, base_url="https://api.openai.com/v1",
            proxy_url=settings.voice_openai_proxy_url, send_prompt=True,
            modern_openai=settings.voice_openai_model == "gpt-transcribe")
    if settings.voice_stt_provider == "compatible":
        url = urlsplit(settings.voice_compatible_base_url)
        if (not settings.voice_compatible_api_key or not settings.voice_compatible_model
                or url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment):
            return None
        return OpenAICompatibleSTT(api_key=settings.voice_compatible_api_key,
            model=settings.voice_compatible_model, base_url=settings.voice_compatible_base_url)
    return None


def realtime_provider(settings: Settings):
    if settings.voice_realtime_provider != "openai" or not settings.openai_api_key:
        return None
    from app.voice.realtime import OpenAIRealtimeSTT
    return OpenAIRealtimeSTT(api_key=settings.openai_api_key,
        model=settings.voice_realtime_model, delay=settings.voice_realtime_delay,
        proxy_url=settings.voice_openai_proxy_url,
        max_seconds=min(settings.voice_max_audio_seconds, 300))
