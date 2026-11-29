# Speech recognition providers

The existing OpenRouter Whisper Large V3 integration remains the default. It is remote, not a self-hosted model. Existing dictation, voice-service and preview endpoints continue to use the selected batch provider.

| Server environment | Effect |
| --- | --- |
| VOICE_STT_PROVIDER=openrouter | Existing OPENROUTER_API_KEY, VOICE_STT_MODEL and WHITEBOARD_PROXY_URL |
| VOICE_STT_PROVIDER=openai | OPENAI_API_KEY, VOICE_OPENAI_MODEL (default gpt-transcribe), optional VOICE_OPENAI_PROXY_URL |
| VOICE_STT_PROVIDER=compatible | VOICE_COMPATIBLE_API_KEY, VOICE_COMPATIBLE_BASE_URL (HTTPS), VOICE_COMPATIBLE_MODEL |
| VOICE_REALTIME_PROVIDER=disabled | Default; no realtime session |
| VOICE_REALTIME_PROVIDER=openai | Makes the server-side realtime provider factory available; model gpt-live-transcribe, delay medium by default |

The realtime adapter sends PCM16 mono 24 kHz chunks over a single WebSocket and returns incremental deltas and exactly one committed final transcript. It has bounded audio size, duration, event size and timeout; no raw audio persistence. This PR prepares the provider layer, not a browser WebSocket endpoint. The next integration must implement the authenticated browser relay, microphone resampling, connection/recording lifecycle, per-tenant entitlements and concurrency limits, and usage accounting. No premium plan is activated automatically. On stream failure require explicit retry; no implicit retransmission to a second paid provider. Never dispatch partial text or bypass booking confirmation. Do not put API keys in client-side configuration.

Before activation validate provider credentials and network route, real Russian audio (names, dates and prices), mobile/browser fallback and usage pricing. Existing VOICE_STT_USD_PER_HOUR is an operator-supplied estimate; update it for the selected batch provider. Realtime billing must be integrated before customer activation.

References:
- https://developers.openai.com/api/docs/guides/speech-to-text
- https://developers.openai.com/api/docs/guides/realtime-transcription
- https://platform.claude.com/docs/en/build-with-claude/files

Claude remains a text-processing option, not an assumed STT endpoint.
