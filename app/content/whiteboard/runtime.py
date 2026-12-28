"""Explicit model configuration and read-only provider readiness; no generation retries."""
from __future__ import annotations

from app.llm.limits import output_ceiling, rejects_ceiling
import re
import json
import logging
import os
from pathlib import Path
from uuid import uuid4

import httpx

from .provider_trace import traced_post
from pydantic import field_validator

from .contracts import Contract
from .image_models import DEFAULT_IMAGE_MODEL, GPT_IMAGE_MODEL, CLAUDEHUB_IMAGE_MODELS
from app.llm.schemas import LLMResponse, LLMUsage


class WhiteboardModels(Contract):
    storyboard: str
    image: str
    speech: str
    regions: str

    @field_validator('*')
    @classmethod
    def public_id(cls, value):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}', value) or value.startswith(('sk-', 'sk_')):
            raise ValueError('Configure four public model IDs')
        return value


def configured_models(settings) -> WhiteboardModels:
    return WhiteboardModels(**{name: getattr(settings, 'whiteboard_' + name + '_model', '')
                              for name in ('storyboard', 'image', 'speech', 'regions')})


def scoped_settings(settings, models: WhiteboardModels, voice: str):
    """Copy public job choices, retaining the existing credentials and proxy."""
    return settings.model_copy(update={
        **{'whiteboard_' + name + '_model': value for name, value in models.model_dump().items()},
        'whiteboard_voice': voice,
    })


STORYBOARD_ROLE = 'whiteboard_storyboard'
# Everything except speech goes through ClaudeHub; OpenRouter ids always contain a slash.
CLAUDEHUB_VISION_MODEL = 'gemini-flash-3.8'
CLAUDEHUB_VISION_RESERVE = 'grok-4.6'


# Frozen for v2 approvals. A change to these IDs requires a new policy version.
QUALITY_V2_PRIMARY = 'gemini-flash-3.8'
QUALITY_V2_ALTERNATE = 'grok-4.6'


def storyboard_quality_model(models: WhiteboardModels, policy_version: int) -> str | None:
    """Versioned, deterministic selection from existing public ClaudeHub model IDs.

    V1 approvals retain the author-model editor. V2 uses a different model family
    where the author is Gemini or Grok; no mutable router override or silent fallback.
    """
    if policy_version == 0:
        return None
    if policy_version == 1:
        return models.storyboard
    if policy_version != 2:
        raise ValueError('Unknown storyboard quality policy')
    author = models.storyboard.casefold().split('/')[-1]
    if author.startswith('gemini'):
        return QUALITY_V2_ALTERNATE
    if author.startswith('grok'):
        return QUALITY_V2_PRIMARY
    return (models.regions if models.regions in (QUALITY_V2_PRIMARY, QUALITY_V2_ALTERNATE)
            else QUALITY_V2_PRIMARY)

def repair_image_model(models):
    return models.image if models.image in CLAUDEHUB_IMAGE_MODELS else DEFAULT_IMAGE_MODEL


FISH_SPEECH_MODEL = 'fish/s2.1-pro-free'
SPEECHIFY_MODEL = 'speechify/simba-3.5'


def speech_on_speechify(models) -> bool:
    return models.speech == SPEECHIFY_MODEL


def speech_on_fish(models) -> bool:
    return models.speech == FISH_SPEECH_MODEL


def regions_on_claudehub(models) -> bool:
    return '/' not in models.regions


def science_recheck_model(models: WhiteboardModels) -> str:
    """Independent factual recheck: never the correction author family."""
    author = models.storyboard.casefold().split('/')[-1]
    reviewer = models.regions.casefold().split('/')[-1]
    family = lambda name: name.split('-')[0]
    if regions_on_claudehub(models) and family(author) != family(reviewer):
        return models.regions
    return storyboard_quality_model(models, 2)


def science_correction_reserve_model(models: WhiteboardModels, reserves) -> str | None:
    """One already-approved alternative author, independent of the rechecker."""
    family = lambda model: model.casefold().split('/')[-1].split('-')[0]
    excluded = {family(models.storyboard), family(science_recheck_model(models))}
    return next((model for model in reserves if family(model) not in excluded), None)


def storyboard_model(settings) -> str:
    """New jobs use the model chosen on the team page; otherwise the configured default."""
    from app.llm.router_store import role_override
    chosen = role_override(settings, STORYBOARD_ROLE)
    return chosen[0] if chosen else settings.whiteboard_storyboard_model


def generation_profile(settings, profile: str, image_model: str = DEFAULT_IMAGE_MODEL):
    if image_model not in CLAUDEHUB_IMAGE_MODELS:
        raise ValueError('Unknown ClaudeHub image model')
    if profile == 'speechify' or (profile == 'gemini_ru' and getattr(settings, 'speechify_api_key', None)):
        voice = getattr(settings, 'speechify_voice_id', '')
        if not getattr(settings, 'speechify_api_key', None) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', voice):
            raise ValueError('Speechify key or voice is not configured')
        return WhiteboardModels(storyboard=storyboard_model(settings), image=image_model,
                                speech=SPEECHIFY_MODEL, regions=CLAUDEHUB_VISION_MODEL), voice
    if profile in ('gemini_ru', 'fish', 'grok'):
        fish = profile == 'fish' or (profile == 'gemini_ru' and bool(settings.fish_api_key))
        return WhiteboardModels(storyboard=storyboard_model(settings),
            image=image_model, speech=FISH_SPEECH_MODEL if fish else 'x-ai/grok-voice-tts-1.0',
            regions=CLAUDEHUB_VISION_MODEL), (settings.fish_voice_id or 'default') if fish else 'eve'
    if profile == 'configured':
        return (configured_models(settings).model_copy(update={'image': image_model,
                                                              'regions': CLAUDEHUB_VISION_MODEL,
                                                              'storyboard': storyboard_model(settings)}),
                settings.whiteboard_voice)
    raise ValueError('Unknown generation profile')


class ProviderRequestNotSent(RuntimeError):
    """The direct HTTP transport could not establish a connection or get a connection slot."""


class ReadinessError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


MESSAGES = {
    'provider_funds_exhausted': 'Провайдер явно подтвердил исчерпание средств. Платные запросы остановлены.',
    'visual_decision_invalid': 'Автор не смог обработать замечания к рисункам; предусмотрен резерв.',
    'visual_recheck_blocked': 'Повторная проверка нашла существенный дефект рисунков. Сохранены изображения для адресного исправления.',
    'visual_review_unavailable': 'Критик рисунков не ответил или вернул некорректный результат.',
    'image_revision_invalid': 'Модель не вернула пригодный рисунок.',
    'storyboard_quality_invalid': 'Не получен пригодный ответ редактора сценария.',
    'token_limit': 'Достигнут защитный предел расхода токенов. Готовые этапы сохранены.',
    'recovery_exhausted': 'Все доступные способы восстановления этого этапа исчерпаны. Готовые этапы сохранены.',
    'claudehub_storyboard_unavailable': 'Основная и разрешённые резервные модели сценариста временно недоступны. Проверка повторится без платных вызовов.',
    'speechify_unavailable': 'Speechify временно недоступен. Готовые этапы сохранены.',
    'speechify_key_invalid': 'Speechify отклонил API-ключ или доступ.',
    'speechify_outcome_unknown': 'Speechify не вернул пригодное аудио. Стоимость вызова неизвестна; продолжение только после подтверждения владельца.',
    'speechify_quota': 'Speechify: исчерпан лимит или требуется оплата. Генерация остановлена.',
    'speechify_request_rejected': 'Speechify отклонил запрос или голос. Замены диктора нет.',
    'fish_unavailable': 'Fish Audio временно недоступен. Завершённые этапы сохранены.',
    'fish_key_invalid': 'Fish Audio не принял API-ключ или отклонил доступ.',
    'fish_request_rejected': 'Fish Audio отклонил параметры запроса или доступ к модели.',
    'brand_logo_unavailable': 'Логотип изменён или недоступен. Создайте новое видео с актуальным фирменным стилем.',
    'motion_lite_disabled': 'Анимационное видео пока недоступно: проверяются ресурсы сервера.',
    'configuration_missing': 'Администратору нужно настроить ключи и модели генерации.',
    'openrouter_security_policy': 'OpenRouter отклонил доступ сервера: HTTP 403, Access denied by security policy. Новые вызовы остановлены. Администратору нужно обратиться в поддержку OpenRouter.',
    'openrouter_forbidden': 'OpenRouter вернул HTTP 403. Новые вызовы остановлены; проверьте разрешения аккаунта и доступ сервера.',
    'openrouter_key_invalid': 'OpenRouter не принял API-ключ. Администратору нужно проверить ключ.',
    'openrouter_unavailable': 'OpenRouter сейчас недоступен с сервера. Платная генерация не началась.',
    'openrouter_catalog_error': 'OpenRouter отклонил проверку каталога моделей. Автоматические повторы остановлены: необходимо проверить параметры подключения.',
    'claudehub_unavailable': 'ClaudeHub временно недоступен при проверке моделей. Генерация автоматически продолжится после восстановления API.',
    'claudehub_catalog_error': 'ClaudeHub отклонил проверку каталога моделей. Необходимо проверить настройки доступа и API.',
    'model_unavailable': 'Выбранная модель или голос отсутствует в каталоге провайдера.',
    'approval_invalid': 'Подтверждение отсутствует или относится к другой версии задания.',
    'call_limit': 'Достигнут подтверждённый лимит API-вызовов. Чтобы доделать видео, добавьте вызовы и продолжите: готовые этапы повторно не оплачиваются.',
    'generation_failed': 'Генерация остановлена. Завершённые этапы сохранены; стоимость незавершённого вызова может быть неизвестна. Можно продолжить с места остановки.',
    'provider_server_error': 'Сервис модели вернул ошибку на своей стороне (HTTP 5xx) — это сбой провайдера, а не задания. Готовые этапы сохранены; можно продолжить с места остановки.',
    'storyboard_empty': 'Модель сценария вернула пустой ответ. Генерация остановлена до создания изображений.',
    'storyboard_truncated': 'Модель сценария писала больше 16 000 токенов и так и не закончила ответ — это сбой модели, а не нехватка лимита. Генерация остановлена до создания изображений; попробуйте ещё раз или переформулируйте тему.',
    'interrupted': 'Worker был остановлен. Готовые этапы сохранены; можно продолжить с места остановки.',
    'cancelled': 'Задание остановлено. Начатый API-вызов мог завершиться и быть оплачен; следующие вызовы запрещены.',
    'review_budget': 'В сценарии больше реплик, чем предусмотрено лимитом проверки рисунков. Генерация остановлена до изображений; автоматического повтора нет.',
    'storyboard_content_invalid': 'Сценарий не прошёл проверку языка или полноты. Рисунки и озвучка не запускались.',
    'science_content_invalid': 'Научная правка не сохранила полноценный сценарий. Рисунки и озвучка не запускались.',
    'media_content_invalid': 'Ролик не прошёл проверку готовности звука, титров или длительности. Некорректный результат не опубликован.',
    'storyboard_unresolved': 'В сценарии осталось дословное повторение ответа или призыва. Рисунки и озвучка не запускались. Исправьте сценарий в новом задании; автоматического повтора нет.',
    'science_unsupported': 'Научные утверждения не подтверждены источниками. Создание рисунков и озвучки остановлено. Уточните сценарий и добавьте ссылки на опубликованные научные материалы.',
    'science_reviewer_missing': 'Не удалось подключить научную проверку. Генерация изображений не началась.',
    'science_sources_missing': 'Не удалось найти подходящие научные источники. Нейросети и изображения не запускались. Добавьте ссылку на научную публикацию или уточните тему.',
    'repair_source_invalid': 'Исходный сценарий или озвучка не прошли проверку сохранённых файлов. Визуальная правка остановлена; новая озвучка не запускается.',
    'repair_model_invalid': 'Выберите поддерживаемую модель новых рисунков: Gemini или GPT Image.',
    'repair_retry_budget_invalid': 'Выберите обычный лимит или явно включите расширенный резерв.',
    'repair_model_busy': 'Перерисовка с другими настройками уже запущена. Откройте её в заданиях и дождитесь завершения или остановите её перед новым запуском.',
    'repair_budget': 'В подтверждённом лимите исходного ролика осталось меньше 8 вызовов для визуальной правки. Повтор автоматически не запускается.',
    'image_provider_required': 'Новые рисунки разрешены только через поддерживаемые модели Gemini и GPT Image в ClaudeHub. Автоматической замены нет.',
    'claudehub_vision_unavailable': 'Модель ClaudeHub для разметки и проверки рисунков недоступна с текущим ключом. Платная генерация не началась.',
    'visual_review_too_large': 'Кадры не удалось уместить в один запрос критика. Оригинальные изображения сохранены.',
    'claudehub_vision_reserve_unavailable': 'Основной критик не ответил, а резервный недоступен с текущим ключом. Кадры сохранены.',
    'claudehub_rejected': 'ClaudeHub отклонил запрос (HTTP 401/403). Новые вызовы остановлены; администратору нужно проверить ключ и доступ модели.',
    'claudehub_image_unavailable': 'Выбранная модель изображений недоступна с текущим ключом ClaudeHub. Новые изображения не заказаны; замены модели нет.',
}


# The provider did not answer; nothing was produced, so another model may take over.
TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def safe_error(exc) -> str:
    if isinstance(exc, ReadinessError):
        return exc.code
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            host = exc.response.request.url.host
        except RuntimeError:
            host = None
        if host == 'api.speechify.ai':
            status = exc.response.status_code
            if status in (401, 403):
                return 'speechify_key_invalid'
            if status == 402:
                return 'speechify_quota'
            if status in TRANSIENT_STATUSES:
                return 'speechify_unavailable'
            return 'speechify_request_rejected'
        if host == 'api.fish.audio':
            if exc.response.status_code in (401, 403):
                return 'fish_key_invalid'
            if exc.response.status_code in TRANSIENT_STATUSES:
                return 'fish_unavailable'
            return 'fish_request_rejected'
        if host == 'api.claudehub.fun' and exc.response.status_code == 402 and len(exc.response.content) <= 16_384:
            try:
                body=exc.response.json(); items=(body, body.get('error',{})) if isinstance(body,dict) else ()
                codes={item.get(k) for item in items if isinstance(item,dict) for k in ('code','type') if isinstance(item.get(k),str)}
                if codes & {'insufficient_balance','insufficient_funds','insufficient_credits','balance_exhausted'}:
                    return 'provider_funds_exhausted'
            except (ValueError,TypeError):
                pass
        if host == 'api.claudehub.fun' and exc.response.status_code in (401, 403):
            return 'claudehub_rejected'
        if exc.response.status_code == 403:
            return 'openrouter_security_policy' if 'Access denied by security policy' in exc.response.text else 'openrouter_forbidden'
        if exc.response.status_code == 401:
            return 'openrouter_key_invalid'
        if exc.response.status_code >= 500:
            return 'provider_server_error'
    return 'generation_failed'


async def preflight(settings, models: WhiteboardModels, voice: str, *, client=None, claudehub_client=None,
                    skip_speech=False, fish_client=None, speechify_client=None,
                    vision_fallback=False, prefer_vision_reserve=False, storyboard_candidates=(), image_candidates=(),
                    skip_images=False, skip_vision=False, prefer_regions_reserve=False,
                    vision_candidates=(), recheck_candidates=(), region_candidates=(),
                    distinct_vision_recheck=False, initial_vision_model=None):
    """Only GETs. Fail before any paid call, using the actual adapter's HTTP client."""
    fish_required = not skip_speech and speech_on_fish(models)
    speechify_required = not skip_speech and speech_on_speechify(models)
    claudehub_required = models.image in CLAUDEHUB_IMAGE_MODELS and (not skip_images or not skip_vision or bool(storyboard_candidates))
    openrouter_required = ((not skip_vision and not regions_on_claudehub(models)) or (not skip_images and models.image not in CLAUDEHUB_IMAGE_MODELS)
                           or (not skip_speech and not fish_required and not speechify_required))
    if ((not settings.xai_api_key and (not skip_images or not skip_vision or bool(storyboard_candidates))) or (fish_required and not settings.fish_api_key)
            or (speechify_required and not settings.speechify_api_key)
            or (openrouter_required and not settings.openrouter_api_key)):
        raise ReadinessError('configuration_missing')
    try:
        if configured_models(settings) != models or voice != settings.whiteboard_voice:
            raise ReadinessError('configuration_missing')
    except ValueError:
        raise ReadinessError('configuration_missing') from None
    async def check(client):
        headers = {'Authorization': 'Bearer ' + settings.openrouter_api_key}
        response = await client.get('key', headers=headers)
        if response.status_code == 403:
            code = 'openrouter_security_policy' if 'Access denied by security policy' in response.text else 'openrouter_forbidden'
            raise ReadinessError(code)
        if response.status_code == 401:
            raise ReadinessError('openrouter_key_invalid')
        if response.status_code != 200:
            raise ReadinessError('openrouter_unavailable' if response.status_code in TRANSIENT_STATUSES else 'openrouter_catalog_error')
        catalogues = [] if skip_speech or fish_required or speechify_required else [('models?output_modalities=speech', models.speech)]
        if not skip_vision and not regions_on_claudehub(models):
            catalogues.append(('models', models.regions))
        if not skip_images and models.image not in CLAUDEHUB_IMAGE_MODELS:
            catalogues.insert(0, ('images/models', models.image))
        for endpoint, chosen in catalogues:
            result = await client.get(endpoint, headers=headers)
            if result.status_code == 403:
                code = 'openrouter_security_policy' if 'Access denied by security policy' in result.text else 'openrouter_forbidden'
                raise ReadinessError(code)
            if result.status_code == 401:
                raise ReadinessError('openrouter_key_invalid')
            if result.status_code != 200:
                raise ReadinessError('openrouter_unavailable' if result.status_code in TRANSIENT_STATUSES else 'openrouter_catalog_error')
            entries = result.json().get('data', [])
            match = next((m for m in entries if m.get('id') == chosen), None)
            if match is None:
                raise ReadinessError('model_unavailable')
            if endpoint == 'models?output_modalities=speech':
                voices = match.get('supported_voices')
                if voices and voice not in voices:
                    raise ReadinessError('model_unavailable')
        return {'ready': True, 'code': 'ready'}
    async def check_claudehub(connection):
        try:
            response = await connection.get('models', headers={'Authorization':'Bearer '+settings.xai_api_key})
        except httpx.HTTPError:
            # An outage of ClaudeHub must not be mislabeled as OpenRouter.
            raise ReadinessError('claudehub_unavailable') from None
        if response.status_code in (401, 403):
            raise ReadinessError('claudehub_rejected')
        if response.status_code != 200:
            code = 'claudehub_unavailable' if response.status_code in TRANSIENT_STATUSES else 'claudehub_catalog_error'
            raise ReadinessError(code)
        try:
            entries = response.json()['data']
            if not isinstance(entries, list):
                raise ValueError('Invalid model catalogue')
            identifiers = {item['id'] for item in entries if isinstance(item, dict)
                           and isinstance(item.get('id'), str) and item.get('available') is not False
                           and item.get('enabled') is not False}
        except (KeyError, ValueError, TypeError):
            raise ReadinessError('claudehub_unavailable') from None
        selected = {}
        if skip_images:
            pass
        elif image_candidates:
            image = next((model for model in image_candidates if model in identifiers and model in CLAUDEHUB_IMAGE_MODELS), None)
            if image is None:
                raise ReadinessError('claudehub_image_unavailable')
            selected['image_model'] = image
        elif models.image not in identifiers:
            raise ReadinessError('claudehub_image_unavailable')
        if storyboard_candidates:
            # GET catalogue only. Choose in frozen approval order, never revive
            # an already abandoned model, and never issue a speculative POST.
            author = next((model for model in storyboard_candidates if model in identifiers), None)
            if author is None:
                raise ReadinessError('claudehub_storyboard_unavailable')
            selected['storyboard_model'] = author
        primary = models.regions
        if vision_candidates or recheck_candidates or region_candidates:
            # Current account's explicit vision flags (and not merely an
            # attractive model name) select from the reviewed CloudHub chain.
            vision_ids={item['id'] for item in entries if isinstance(item,dict) and item.get('id') in identifiers
                        and any(item.get(k) is True for k in ('vision','supports_vision','supports_images'))}
            for key,chain in (('critic_model',vision_candidates),('recheck_model',recheck_candidates),('regions_model',region_candidates)):
                if chain:
                    if key == 'recheck_model' and distinct_vision_recheck:
                        # Read-only selection after actual primary availability, not nominal preference.
                        from .recovery_policy import distinct_vision_order
                        chain = distinct_vision_order(chain, selected.get('critic_model') or initial_vision_model)
                    selected_model=next((m for m in chain if m in vision_ids),None)
                    if selected_model is None:
                        raise ReadinessError('claudehub_vision_reserve_unavailable')
                    selected[key]=selected_model
            return selected
        if skip_vision or not regions_on_claudehub(models):
            return selected
        allow_reserve = vision_fallback and primary == CLAUDEHUB_VISION_MODEL
        if allow_reserve and (prefer_vision_reserve or prefer_regions_reserve or primary not in identifiers):
            if CLAUDEHUB_VISION_RESERVE not in identifiers:
                raise ReadinessError('claudehub_vision_reserve_unavailable')
            return {**selected, 'critic_model': CLAUDEHUB_VISION_RESERVE,
                    'regions_model': primary if primary in identifiers and not prefer_regions_reserve else CLAUDEHUB_VISION_RESERVE}
        if primary not in identifiers:
            raise ReadinessError('claudehub_vision_unavailable')
        return {**selected, 'critic_model': primary, 'regions_model': primary}
    try:
        selected = {}
        if claudehub_required:
            from urllib.parse import urlsplit
            url = urlsplit(settings.xai_base_url)
            if url.scheme != 'https' or url.hostname != 'api.claudehub.fun' or url.path.rstrip('/') != '/v1' or url.username or url.password or url.query or url.fragment:
                raise ReadinessError('claudehub_image_unavailable')
            if claudehub_client is not None:
                selected = await check_claudehub(claudehub_client)
            else:
                async with httpx.AsyncClient(base_url=settings.xai_base_url.rstrip('/')+'/', timeout=15,
                        follow_redirects=False, trust_env=False) as connection:
                    selected = await check_claudehub(connection)
        if fish_required:
            async def check_fish(connection):
                try:
                    response = await connection.get('wallet/self/api-credit', headers={'Authorization': 'Bearer ' + settings.fish_api_key})
                except httpx.HTTPError:
                    raise ReadinessError('fish_unavailable') from None
                if response.status_code in (401, 403):
                    raise ReadinessError('fish_key_invalid')
                if response.status_code != 200:
                    raise ReadinessError('fish_unavailable' if response.status_code in TRANSIENT_STATUSES else 'fish_request_rejected')
            if fish_client is not None:
                await check_fish(fish_client)
            else:
                async with httpx.AsyncClient(base_url='https://api.fish.audio/', timeout=15, follow_redirects=False, trust_env=False) as connection:
                    await check_fish(connection)
        if speechify_required:
            from .speechify import check_speechify_voice
            if speechify_client is not None:
                await check_speechify_voice(speechify_client, settings.speechify_api_key, voice)
            else:
                async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/', timeout=15,
                                             follow_redirects=False, trust_env=False) as connection:
                    await check_speechify_voice(connection, settings.speechify_api_key, voice)
        # Independent speech providers do not require OpenRouter.
        if not openrouter_required:
            return {'ready': True, 'code': 'ready', **selected}
        if client is not None:
            return {**await check(client), **selected}
        async with httpx.AsyncClient(base_url='https://openrouter.ai/api/v1/', timeout=15, follow_redirects=False,
                                     proxy=settings.whiteboard_proxy_url, trust_env=False) as connection:
            return {**await check(connection), **selected}
    except ReadinessError:
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise ReadinessError('openrouter_unavailable') from None


class SingleCallStoryboardLLM:
    """Configured ClaudeHub-compatible provider.

    One POST per model. When the chosen model does not answer at all (provider 5xx/429, no
    connection) the next configured model is tried, so a provider outage does not stop the job.
    A model that answered (even with a bad result) is never retried or replaced here."""
    def __init__(self, settings, *, client=None, diagnostic_directory=None, allow_fallback=True, allow_ceiling_retry=True):
        self.settings, self.client = settings, client
        self.diagnostic_directory = diagnostic_directory
        self.allow_fallback = allow_fallback
        self.allow_ceiling_retry = allow_ceiling_retry

    def record_response(self, response, *, name='storyboard'):
        # Private response capture permits offline diagnosis without repeating a paid call.
        # No request, credentials, headers or URL are recorded.
        if self.diagnostic_directory is None:
            return
        if not re.fullmatch(r'[a-z][a-z-]{0,40}', name):
            raise ValueError('Invalid diagnostic name')
        directory = Path(self.diagnostic_directory)
        if directory.is_symlink() or any(p.is_symlink() for p in directory.parents):
            raise ValueError('Symlink diagnostic directory rejected')
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        from app.privacy import PrivacyGateway
        body = response.text if len(response.content) <= 100000 else '{}'
        for key in (self.settings.xai_api_key, self.settings.openrouter_api_key):
            if key:
                body = body.replace(key, '[REDACTED]')
        body = PrivacyGateway().sanitize_text(body)
        path = directory / (name + '-response-' + uuid4().hex + '.json')
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            json.dump({'http_status': response.status_code, 'body': body}, stream, ensure_ascii=False)

    def fallback_models(self, model):
        from app.llm.router_store import role_override
        raw = getattr(self.settings, 'whiteboard_storyboard_fallback_models', '') or ''
        # The owner's reserve models (team page) go first, then the built-in chain.
        chosen = role_override(self.settings, STORYBOARD_ROLE)
        chain = chosen + [name.strip() for name in raw.split(',') if name.strip()]
        return [name for index, name in enumerate(chain) if name != model and name not in chain[:index]]

    async def generate(self, request):
        settings = self.settings
        if not settings.xai_api_key:
            raise ReadinessError('configuration_missing')
        messages = ([{'role': 'system', 'content': request.system_prompt}] if request.system_prompt else [])
        messages += [m.model_dump() for m in request.messages]

        diagnostic_name = ('storyboard-quality' if request.metadata.get('whiteboard_stage') == 'storyboard-quality'
                           else 'storyboard')

        async def send(connection, model):
            payload = {'model': model, 'messages': messages, 'max_completion_tokens': output_ceiling(request.max_tokens),
                       'response_format': {'type': 'json_schema', 'json_schema': {
                           'name': 'whiteboard_storyboard', 'strict': True, 'schema': request.response_schema}}}
            response = await traced_post(connection, 'chat/completions', json=payload,
                                             headers={'Authorization': 'Bearer ' + settings.xai_api_key})
            self.record_response(response, name=diagnostic_name)
            if (self.allow_ceiling_retry and payload['max_completion_tokens'] != request.max_tokens
                    and rejects_ceiling(response.status_code, response.text)):
                # This model has a smaller output limit: retry once with the caller's value.
                payload['max_completion_tokens'] = request.max_tokens
                response = await traced_post(connection, 'chat/completions', json=payload,
                                                 headers={'Authorization': 'Bearer ' + settings.xai_api_key})
                self.record_response(response, name=diagnostic_name)
            response.raise_for_status()
            data = response.json()
            usage = data.get('usage') or {}
            choice = data['choices'][0]
            content = choice['message'].get('content')
            reason = choice.get('finish_reason')
            logging.getLogger(__name__).warning('whiteboard_storyboard_response %s', json.dumps({
                'model': model,
                'http_status': response.status_code,
                'finish_reason': reason if reason in {'stop', 'length', 'content_filter', 'tool_calls'} else 'unknown',
                'content_chars': len(content) if isinstance(content, str) else 0,
                'output_tokens': usage.get('completion_tokens'),
            }))
            if reason == 'length':
                raise ReadinessError('storyboard_truncated')
            if not isinstance(content, str) or not content.strip():
                raise ReadinessError('storyboard_empty')
            return LLMResponse(model=str(data.get('model') or model),
                               content=content,
                               usage=LLMUsage(input_tokens=usage.get('prompt_tokens', 0), output_tokens=usage.get('completion_tokens', 0)))

        async def with_fallbacks(connection):
            candidates = ([request.model, *self.fallback_models(request.model)]
                          if self.allow_fallback else [request.model])
            first_error = None
            for index, model in enumerate(candidates):
                try:
                    return await send(connection, model)
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    # The chosen model: only "provider did not answer" moves on. A replacement that is
                    # unknown or refuses this request format is skipped as well.
                    if index == 0 and status not in TRANSIENT_STATUSES:
                        raise
                    first_error = first_error or exc
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    first_error = first_error or exc
                if index + 1 < len(candidates):
                    logging.getLogger(__name__).warning('whiteboard_storyboard_fallback %s', json.dumps({
                        'from': model, 'to': candidates[index + 1],
                        'http_status': getattr(getattr(first_error, 'response', None), 'status_code', None)}))
            raise first_error

        if self.client is not None:
            return await with_fallbacks(self.client)
        # A full storyboard at ClaudeHub takes ~2 min typically and up to ~7 min;
        # a client ReadTimeout drops a call that may already be billed.
        async with httpx.AsyncClient(base_url=settings.xai_base_url.rstrip('/') + '/',
                                     timeout=httpx.Timeout(600.0, connect=15.0), follow_redirects=False) as connection:
            return await with_fallbacks(connection)
