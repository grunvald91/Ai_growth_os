from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator


class Settings(BaseSettings):
    app_env: str = "development"
    release_sha: str = ""
    database_url: str = "postgresql+psycopg://ai_growth:ai_growth@localhost:5432/ai_growth"
    llm_provider: str = "xai"
    llm_model: str = "kimi-2.7"
    # Routing only the short owner-home command classifier, without changing the
    # model used by content, strategy, video or the rest of the team.
    dispatcher_llm_model: str = "deepseek-v4.1-flash"
    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    xai_api_key: str | None = None
    xai_base_url: str = "https://api.claudehub.fun/v1"
    xai_reasoning_effort: Literal["low", "medium", "high", "xhigh"] = "low"
    xai_timeout_seconds: float = 300.0
    llm_fallback_models: str = "grok-4.7"
    # Format-only recovery, never a second content author or publication approver.
    llm_schema_repair_model: str = "deepseek-v4.1-flash"
    openrouter_api_key: str | None = None
    fish_api_key: str | None = None
    fish_voice_id: str = ''
    speechify_api_key: str | None = None
    speechify_voice_id: str = ''
    # Direct OpenAI Images API, separate from LLM provider routing.
    openai_api_key: str | None = None
    # Optional: company registry lookup by ИНН/ОГРН during company intake.
    dadata_api_key: str | None = None
    # Released feature: Growth deploys the app on retained server Compose files.
    # Default on in the application, not only in the repository Compose template.
    # An explicit MOTION_LITE_ENABLED=false still disables the UI and worker.
    motion_lite_enabled: bool = True
    whiteboard_storyboard_model: str = ""
    # Company data collection: if an attempt gives no usable result, models of OTHER providers are
    # tried in this order, up to the attempt limit (the first attempt is the normal model).
    # Company intake tries these in turn (one per provider) until one gives a usable result;
    # models chosen for "company_intake" on the team page go first.
    intake_models: str = "deepseek-v4.1-flash,kimi-2.7,grok-4.7,claude-sonnet-5-5"
    intake_max_attempts: int = Field(default=3, ge=1, le=5)
    # Tried in this order when the storyboard model gets no answer from the provider.
    whiteboard_storyboard_fallback_models: str = "kimi-k3,grok-4.7,claude-sonnet-5-5"
    whiteboard_image_model: str = ""
    whiteboard_speech_model: str = ""
    whiteboard_regions_model: str = ""
    whiteboard_voice: str = "Kore"
    whiteboard_proxy_url: str | None = None
    # Automatic continuations after a transient failure (0 disables), inside the approved call limit.
    whiteboard_auto_resume_attempts: int = Field(default=12, ge=0, le=20)
    # Jeff is an optional OpenAI-compatible decision endpoint, never a search adapter.
    jeff_api_key: str | None = None
    jeff_base_url: str | None = None
    jeff_model: str = "jeff"
    intelligence_confidence_threshold: float = Field(default=.8, ge=0, le=1)
    intelligence_campaign_enabled: bool = True
    # Disabled until explicitly enabled for a measured rollout; review adds LLM calls.
    agent_critic_enabled: bool = False
    # Strict default-off per-company canary; no implicit '*' activation.
    brand_stories_enabled: bool = False
    brand_story_canary_product_ids: str = ""
    # Default SEO generation slots per company/day (distinct active articles, not attempts).
    # The limit does not apply to ordinary Studio posts or content plans.
    seo_articles_per_day: int = Field(default=30, ge=1)
    seo_publications_per_day: int = Field(default=3, ge=1)
    # Explicit rollout switch for additional author and critic calls.
    seo_held_repair_enabled: bool = False
    # Disabled by default. Set only AFTER the public verification key file
    # is accessible on servgo.ru. Key is a public domain verification token.
    geo_indexnow_key: str | None = None
    # Global safe rollout switch; individual owners also must enable SEO.
    # Keep it OFF until three real end-to-end production canaries pass.
    seo_autorun_enabled: bool = False
    # Refill the next seven publication days only when coverage is lacking.
    seo_reserve_enabled: bool = False
    seo_watchdog_enabled: bool = False
    seo_autorun_interval_days: int = Field(default=7, ge=1, le=90)
    seo_servgo_autorun_enabled: bool = False
    # Existing production workers need no new environment wiring for the pilot.
    # Explicit false disables generation; other environments never spend.
    seo_servgo_cover_enabled: bool | None = None
    seo_servgo_cover_model: Literal["gemini", "openai"] = "gemini"
    seo_model_availability_enabled: bool = False
    # Shared rollout for all configured text-model chains; no model allowlist.
    llm_availability_enabled: bool = False
    seo_servgo_autorun_interval_days: int = Field(default=7, ge=1, le=90)
    seo_schema_recovery_enabled: bool = False
    # Critic bounds. The reviewer sees the complete task, so oversized contexts
    # are skipped rather than compacted; raise these together with the model.
    agent_critic_max_context_chars: int = Field(default=24000, ge=1000, le=2_000_000)
    agent_critic_review_timeout_seconds: int = Field(default=45, ge=5, le=900)
    agent_critic_revision_timeout_seconds: int = Field(default=75, ge=5, le=900)
    # Opt-in, operator-verified LLM routing; unverified models stay disabled.
    model_router_enabled: bool = False
    model_router_admin_token: str | None = None
    model_router_profiles: str = (
        '[{"model":"kimi-2.7","tier":"economy"},'
        '{"model":"deepseek-v4.1-flash","tier":"economy"},'
        '{"model":"grok-4.7","tier":"balanced"},'
        '{"model":"kimi-k3","tier":"balanced","enabled":false},'
        '{"model":"claude-sonnet-5-5","tier":"balanced","enabled":false},'
        '{"model":"claude-opus-5-5","tier":"premium","enabled":false}]'
    )
    model_router_overrides: str = "{}"
    model_router_max_call_usd: str | None = None
    skills_root: Path = Path("skills")
    products_root: Path = Path("products")
    # Companies (slugs, comma-separated) whose Studio home is the dispatcher. The previous home stays at /classic.
    dispatcher_enabled_slugs: str = "*"  # "*" = every company; or a comma-separated list of slugs
    review_skill: str | None = None
    studio_admin_username: str | None = None
    studio_admin_password: str | None = None
    studio_public_origin: str | None = None
    # Canonical ServGo origin is disabled until nginx and SSO pass staging checks.
    studio_servgo_gateway_enabled: bool = False
    studio_htpasswd_file: Path | None = None
    studio_users_file: Path | None = None
    # Optional; without it a private key file is created next to the accounts file.
    studio_session_secret: str | None = None
    # Sign-in from the ServGo admin. Both secrets must match the ServGo server (>= 32 characters);
    # without them the one-time-link sign-in stays switched off.
    servgo_sso_secret: str | None = None
    servgo_internal_key: str | None = None
    servgo_api_url: str = "https://servgo.ru/api"
    # Explicit migration mode, never a runtime fallback from MCP to REST.
    servgo_booking_read_transport: Literal["rest", "mcp"] = "rest"
    servgo_booking_mcp_url: str = "http://127.0.0.1:8091/mcp"
    # Host systemd to Docker API transport; fixed socket, never model supplied.
    servgo_booking_mcp_unix_socket_enabled: bool = False
    servgo_booking_mcp_signing_key: SecretStr | None = None
    # Activate only when the structured admin UI and private approval host are deployed.
    servgo_booking_mcp_prepare_enabled: bool = False
    # Explicit native provider cutover; do not silently fall back to JSON.
    servgo_booking_native_tools_enabled: bool = False
    servgo_booking_mcp_approval_key: SecretStr | None = None
    # Comma-separated Studio logins allowed to open /studio/tune (agent prompts and settings).
    studio_tune_usernames: str = ""
    telegram_bot_token: str | None = None
    telegram_owner_chat_id: int | None = None
    telegram_poll_timeout_seconds: int = 25
    team_worker_batch_size: int = 1
    team_worker_idle_poll_seconds: int = 20
    team_worker_busy_poll_seconds: int = 2
    telegram_proxy_url: str | None = None
    content_telegram_autopost_enabled: bool = False
    # VK ID web app ID, canonical OAuth callback and explicit publish kill switch.
    social_vk_client_id: str | None = None
    # Separate legacy VK community OAuth application, NOT a VK ID app.
    # This flow needs live provider verification: new VK ID apps may reject it.
    social_vk_community_app_id: str | None = None
    social_vk_community_app_secret: SecretStr | None = None
    # Platform-owned read-only service key. Never expose it to the browser or tenants.
    social_vk_service_token: str | None = None
    social_vk_redirect_base: str = "https://servgo.ru"
    # Text VK worker is enabled by default after production preflight: no
    # post is sent without a company's verified connection and approved intent.
    # Setting CONTENT_VK_AUTOPOST_ENABLED=false remains an emergency kill switch.
    content_vk_autopost_enabled: bool = True
    # Fail closed on old queued posts; never release a stale backlog unexpectedly.
    content_vk_max_lateness_minutes: int = Field(default=60, ge=1, le=1440)
    content_telegram_max_lateness_minutes: int = 30
    comment_platform_proxy_url: str | None = None
    # New Meta apps use Unified Login (Facebook Login for Business config_id).
    # All secrets stay in the protected server environment, never in Studio HTML.
    comment_meta_app_id: str | None = None
    comment_meta_app_secret: str | None = None
    comment_meta_login_config_id: str | None = None
    comment_meta_public_base: str | None = None
    comment_meta_webhook_verify_token: str | None = None
    # Both operator and company must opt in before signed webhooks import data.
    comment_meta_webhook_enabled: bool = False
    comment_meta_graph_version: str = "v27.0"
    # Optional bounded native nested-reply scan. Off until real Meta permission
    # compatibility is checked; never enables background imports on its own.
    comment_instagram_reply_scan_enabled: bool = False
    comment_instagram_reply_scan_calls: int = Field(default=2, ge=1, le=5)

    # Background comment import: operator switch AND per-business opt-in, both off by default.
    comment_background_poll_enabled: bool = False
    comment_background_poll_seconds: int = Field(default=600, ge=60, le=86400)
    # Paid generation is independently guarded and limited per company, per UTC day.
    comment_background_draft_enabled: bool = False
    comment_background_draft_daily_limit: int = Field(default=20, ge=1, le=500)
    # Unknown-age and historical platform comments require explicit manual review.
    comment_background_draft_max_age_days: int = Field(default=30, ge=1, le=365)
    # Observed per-company/day token threshold (not a USD price estimate).
    comment_background_draft_daily_token_limit: int = Field(default=100_000, ge=1_000, le=20_000_000)
    viral_research_mode: Literal["public_multisource", "youtube_public", "disabled"] = "public_multisource"
    viral_research_max_queries: int = 4
    viral_research_max_candidates: int = 16
    viral_research_timeout_seconds: float = 20.0

    # Voice module (dictation: speech recognition + correction by meaning). Keys stay on the server.
    # Speech recognition goes through OpenRouter (OPENROUTER_API_KEY and, from this server, WHITEBOARD_PROXY_URL).
    voice_stt_provider: Literal["openrouter", "openai", "compatible"] = "openrouter"
    voice_openai_model: str = "gpt-transcribe"
    voice_openai_proxy_url: str | None = None
    voice_compatible_api_key: str | None = None
    voice_compatible_base_url: str = ""
    voice_compatible_model: str = ""
    # Realtime is separate from batch recognition; opt in explicitly.
    voice_realtime_provider: Literal["disabled", "openai"] = "disabled"
    voice_realtime_model: Literal["gpt-live-transcribe"] = "gpt-live-transcribe"
    voice_realtime_delay: Literal["minimal","low","medium","high","xhigh"] = "medium"
    voice_stt_base_url: str = "https://openrouter.ai/api/v1"
    voice_stt_model: str = "openai/whisper-large-v3"
    # Fast Claude-class model through the same gateway as every other model call.
    voice_cleanup_model: str = "claude-haiku-5-5"
    voice_cleanup_timeout_seconds: float = Field(default=20.0, ge=3, le=120)
    # Access key for bots and pages outside the Studio. Without it the key endpoint stays closed.
    voice_api_key: str | None = None
    # Recording length chosen by the owner (23.10.2026), in seconds.
    voice_max_audio_seconds: int = Field(default=300, ge=10, le=3600)
    # Silence pre-check: recordings shorter than this, or WAV quieter than this (share of full scale), are empty.
    voice_min_audio_ms: int = Field(default=300, ge=0, le=5000)
    voice_silence_rms: float = Field(default=0.002, ge=0, le=0.5)
    # Spend estimate (operator-entered rates, verify against the provider consoles).
    voice_stt_usd_per_hour: str = "0.03"
    voice_llm_input_usd_per_million: str = "1.0"
    voice_llm_output_usd_per_million: str = "5.0"
    # Telegram notice to the owner when today's spend is this many times the usual day (no request limits).
    voice_cost_alert_factor: float = Field(default=3.0, ge=1.0, le=100)
    voice_cost_alert_min_usd: str = "0.5"

    # ServGo AI Chat (/studio/chat): per-user limits and bounds.
    ai_chat_max_requests_per_hour: int = Field(default=60, ge=1, le=10000)
    ai_chat_max_requests_per_day: int = Field(default=300, ge=1, le=100000)
    ai_chat_daily_spend_limit_usd: str | None = None
    ai_chat_max_message_chars: int = Field(default=32000, ge=1000, le=200000)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def seo_servgo_cover_active(self) -> bool:
        return self.app_env == "production" and self.seo_servgo_cover_enabled is not False

    @field_validator("studio_users_file", "whiteboard_proxy_url", mode="before")
    @classmethod
    def optional_account_file(cls, value):
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
