"""Versioned, bounded recovery for newly approved ServGo video jobs.

Persisted decisions advance a failed component; no hidden provider retries or
unbounded replenishment. Legacy approvals keep their original policy.
"""
from datetime import datetime, timedelta, timezone

from .image_models import DEFAULT_IMAGE_MODEL, CLAUDEHUB_IMAGE_MODELS
from .runtime import CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE, FISH_SPEECH_MODEL, SPEECHIFY_MODEL

MAX_RECOVERIES = 50
MAX_STAGE_RECOVERIES = 4
MAX_VIDEO_TOKENS = 500_000
TEXT_STAGES = {'storyboard', 'storyboard_quality', 'science_review', 'science_correction',
               'science_correction_reserve', 'science_corrected_review', 'visual_decision'}
SPEECH_ERRORS = {'speechify_unavailable','speechify_key_invalid','speechify_quota','speechify_request_rejected',
                 'speechify_outcome_unknown','fish_unavailable','fish_key_invalid','fish_request_rejected'}
PREFLIGHT_WAIT = {'claudehub_unavailable','claudehub_storyboard_unavailable','claudehub_image_unavailable',
                  'claudehub_vision_unavailable','claudehub_vision_reserve_unavailable','openrouter_unavailable',
                  'claudehub_rejected','claudehub_catalog_error','openrouter_catalog_error','openrouter_key_invalid',
                  'openrouter_forbidden','openrouter_security_policy','model_unavailable','configuration_missing',*SPEECH_ERRORS}
CONTENT_FAILURES = {'storyboard_empty','storyboard_truncated','storyboard_content_invalid','storyboard_unresolved','storyboard_quality_invalid',
                    'science_unsupported','science_content_invalid','science_reviewer_missing','science_sources_missing',
                    'media_content_invalid','review_budget','science_repair_used','storyboard_quality_used'}
RECOVERABLE = CONTENT_FAILURES | PREFLIGHT_WAIT | {'generation_failed','provider_server_error','interrupted',
              'visual_review_too_large','visual_review_unavailable','image_revision_invalid','visual_recheck_blocked','visual_decision_invalid','visual_advisory_used','visual_decision_recovery_used'}


def active(payload):
    return getattr(payload, 'recovery_policy_version', 0) == 1


def image_chain(primary):
    # All are explicitly supported image IDs, not inferred capability. Catalogue
    # selection is read-only. Prefer another model family, then other variants.
    alternates = ('gpt-image-2.6', DEFAULT_IMAGE_MODEL, 'gpt-image-2.6-sunburst',
                  'gpt-image-2.6-flare', 'gpt-image-2.5-sunburst')
    return [primary, *(m for m in alternates if m != primary and m in CLAUDEHUB_IMAGE_MODELS)]


def family(model):
    return model.casefold().split('/')[-1].split('-')[0]


def reviewer_chain(payload, author):
    return list(dict.fromkeys(m for m in (payload.models.regions, CLAUDEHUB_VISION_MODEL,
                 CLAUDEHUB_VISION_RESERVE, *payload.storyboard_reserves) if family(m) != family(author)))


def select_reviewer(payload, value, author, role):
    pool = reviewer_chain(payload, author)
    if not pool:
        return None
    stored = value.get('recovery_' + role + '_model')
    return stored if stored in pool else pool[0]


def correction_author_reserve(payload,value,author):
    reviewer=select_reviewer(payload,value,author,'science_recheck')
    excluded={family(author)} | ({family(reviewer)} if reviewer else set())
    return next((m for m in payload.storyboard_reserves if family(m) not in excluded),None)


def speech_options(settings, primary):
    options = []
    # Store only public voice IDs, never a secret; configured independent
    # providers must be shown in the immutable approval before automatic use.
    if primary != FISH_SPEECH_MODEL and getattr(settings, 'fish_api_key', None):
        options.append({'model': FISH_SPEECH_MODEL, 'voice': settings.fish_voice_id or 'default'})
    if primary != SPEECHIFY_MODEL and getattr(settings, 'speechify_api_key', None) and getattr(settings,'speechify_voice_id',None):
        options.append({'model': SPEECHIFY_MODEL, 'voice': settings.speechify_voice_id})
    if primary != 'x-ai/grok-voice-tts-1.0' and getattr(settings,'openrouter_api_key',None):
        options.append({'model':'x-ai/grok-voice-tts-1.0','voice':'eve'})
    return options


def advance(chain, current):
    try:
        index = chain.index(current) + 1
    except ValueError:
        return None
    return chain[index] if index < len(chain) else None


def key_for(value):
    stage = str(value.get('failed_stage') or '')
    # These are actual persisted pipeline coordinates, not arbitrary strings.
    scene, beat = value.get('scene_index'), value.get('beat_index')
    return f'{stage}:{scene if type(scene) is int else "-"}:{beat if type(beat) is int else "-"}'


def safe_advisory_completion(value):
    """No factual/visual defect may be relabelled as a provider outage.

    An explicitly unavailable independent visual check can be recorded honestly
    on a draft only when neither review identified a proven blocking defect.
    Local encoded-media checks are still mandatory.
    """
    if value.get('recovery_visual_targets'):
        return False
    audit=value.get('visual_review_result')
    review=audit.get('review') if isinstance(audit,dict) else None
    if not isinstance(review,dict) or not isinstance(review.get('issues'),list):
        return False
    return not any(isinstance(i,dict) and i.get('severity')=='blocking' and i.get('confidence')=='high'
                   and i.get('category')!='style' for i in review['issues'])


def decide(payload, value, code, *, now=None):
    """Return a bounded next action, or None when no useful path remains.

    Call under the task lock. Preflight waits do not consume paid recovery
    attempts; once a real call starts, its reservation is never refunded.
    """
    now = now or datetime.now(timezone.utc)
    stage = value.get('failed_stage')
    if code not in RECOVERABLE:
        return None
    if stage == 'preflight' and code in PREFLIGHT_WAIT:
        if code in SPEECH_ERRORS or code in {'openrouter_key_invalid','openrouter_forbidden','openrouter_security_policy','openrouter_unavailable','model_unavailable'}:
            chain = [payload.models.speech, *(x.model for x in payload.speech_reserves)]
            selected = value.get('recovery_speech_model', chain[0])
            nxt = advance(chain, selected)
            if nxt:
                value['recovery_speech_model'] = nxt
                return now, 'speech_reserve_preflight'
            if len(chain)>1:
                # After exhausting catalogue/access probes only, revisit the
                # primary on the next cooldown; no generation request is sent.
                value['recovery_speech_model']=chain[0]
        return now + timedelta(minutes=15), 'provider_readiness_wait'
    if value.get('recovery_count', 0) >= MAX_RECOVERIES:
        return None
    per_stage = dict(value.get('recovery_by_stage') or {})
    key = key_for(value)
    used = int(per_stage.get(key, 0))
    if used >= MAX_STAGE_RECOVERIES:
        return None
    author = value.get('active_storyboard_model') or payload.models.storyboard
    author_pool = [payload.models.storyboard, *payload.storyboard_reserves]
    plan = 'retry_failed_stage'
    if stage in {'storyboard', 'storyboard_quality'} or code in {'storyboard_unresolved','review_budget'}:
        nxt = advance(author_pool, author)
        if stage == 'storyboard_quality' and code not in {'storyboard_unresolved','storyboard_content_invalid'} and used == 0:
            # Keep the draft and try a fresh independent critic first.
            pool = reviewer_chain(payload, author)
            critic = select_reviewer(payload, value, author, 'quality')
            alt = advance(pool, critic)
            if alt:
                value['recovery_quality_model'] = alt
                plan = 'quality_review_only'
            elif nxt:
                value['active_storyboard_model'] = nxt
                plan = 'rebuild_story'
            else:
                return None
        elif nxt:
            value['active_storyboard_model'] = nxt
            plan = 'rebuild_story'
        elif stage == 'storyboard_quality' or code == 'storyboard_unresolved':
            pool=reviewer_chain(payload,author)
            alt=advance(pool,select_reviewer(payload,value,author,'quality'))
            if not alt:
                return None
            value['recovery_quality_model']=alt
            plan='quality_review_only'
        else:
            return None
    elif stage in {'science_review','science_corrected_review'}:
        pool = reviewer_chain(payload, author)
        role = 'science_recheck' if stage == 'science_corrected_review' else 'science'
        alt = advance(pool, select_reviewer(payload,value,author,role))
        if alt:
            value['recovery_' + role + '_model'] = alt
            plan = 'science_recheck_only' if role == 'science_recheck' else 'science_review_only'
        elif (nxt := advance(author_pool, author)):
            value['active_storyboard_model'] = nxt
            plan = 'rebuild_story'
        else:
            return None
    elif stage in {'science_correction','science_correction_reserve'}:
        if (nxt := advance(author_pool, author)):
            value['active_storyboard_model'] = nxt
            plan = 'rebuild_story'
        else:
            return None
    elif stage in {'image','image_revision'}:
        chain = image_chain(payload.models.image)
        nxt = advance(chain, value.get('active_image_model', chain[0]))
        if nxt is None:
            return None
        value['active_image_model'] = nxt
        plan = 'image_reserve'
    elif stage == 'speech':
        chain = [payload.models.speech, *(x.model for x in payload.speech_reserves)]
        nxt = advance(chain, value.get('recovery_speech_model',chain[0]))
        if nxt is None:
            return None
        value['recovery_speech_model'] = nxt
        plan = 'speech_reserve'
    elif stage == 'visual_decision':
        current=value.get('recovery_visual_author_model',author)
        pool=list(dict.fromkeys([author,*payload.storyboard_reserves]))
        nxt=advance(pool,current)
        if not nxt:
            return None
        value['recovery_visual_author_model']=nxt
        plan='visual_decision_only'
    elif stage == 'visual_recheck':
        if code == 'visual_recheck_blocked':
            chain=image_chain(payload.models.image)
            nxt=advance(chain,value.get('active_image_model',chain[0]))
            if nxt and used < 2:
                value['active_image_model']=nxt
                plan='visual_repair'
            elif not value.get('recovery_recheck_switched'):
                value['recovery_recheck_switched']=True
                plan='visual_recheck_only'
            else:
                return None
        elif not value.get('recovery_recheck_switched'):
            value['recovery_recheck_switched']=True
            plan='visual_recheck_only'
        elif not value.get('recovery_visual_advisory_only') and safe_advisory_completion(value):
            # Both available critic models have failed. A local, explicitly
            # unverified annotation is useful; another identical paid POST is not.
            value['recovery_visual_advisory_only']=True
            plan='visual_recheck_only'
        else:
            return None
    elif stage in {'regions','visual_review'}:
        flag='recovery_regions_reserve' if stage=='regions' else 'recovery_vision_reserve'
        if value.get(flag):
            return None
        value[flag] = True
        plan = 'vision_reserve'
    elif stage == 'rendering':
        plan = 'render_again'
    # Each selected strategy is persisted once, before the next provider call.
    per_stage[key] = used + 1
    value.update(recovery_by_stage=per_stage, recovery_count=int(value.get('recovery_count',0)) + 1,
                 recovery_reset=plan)
    return now + timedelta(seconds=30), plan


def manual_plan(value):
    """One explicit retry of a stopped stage, still under the immutable cap.

    Reset the failing checkpoint, not the global counters. Only the owner's
    actual manual action can use this path; the worker never loops here.
    """
    if int(value.get('recovery_count',0)) >= MAX_RECOVERIES:
        return None
    stage=value.get('failed_stage')
    plan={'storyboard':'rebuild_story','storyboard_quality':'quality_review_only',
          'science_review':'science_review_only','science_corrected_review':'science_recheck_only',
          'science_correction':'rebuild_story','science_correction_reserve':'rebuild_story',
          'visual_recheck':'visual_recheck_only','speech':'speech_reserve','rendering':'render_again'}.get(stage,'retry_failed_stage')
    value.update(recovery_reset=plan,recovery_count=int(value.get('recovery_count',0))+1)
    return plan
