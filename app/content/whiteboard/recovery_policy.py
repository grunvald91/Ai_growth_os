"""Versioned, bounded recovery for newly approved ServGo video jobs.

Persisted decisions advance a failed component; no hidden provider retries or
unbounded replenishment. Legacy approvals keep their original policy.
"""
from datetime import datetime, timedelta, timezone

from .image_models import DEFAULT_IMAGE_MODEL, CLAUDEHUB_IMAGE_MODELS
from .runtime import CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE, FISH_SPEECH_MODEL, SPEECHIFY_MODEL

MAX_RECOVERIES = 50
MAX_STAGE_RECOVERIES = 4
MAX_VISION_RECOVERIES = 8
# Fixed, inexpensive/balanced ClaudeHub vision candidates. Authenticated catalog
# capability flags decide current eligibility; every real POST is ledgered.
VISION_MODELS=(CLAUDEHUB_VISION_MODEL,CLAUDEHUB_VISION_RESERVE,
    'claude-haiku-4.5','gemini-3.7-flash','qwen3-8-flash','grok-4.7','gemini-4-neon')
# Version 2 is immutable once approved. Do not edit the historical V1 pool.
# Ranked after 2026-12-28 catalogue/pricing review and tiny synthetic image
# probes: Sol, Argon and Astra succeeded; Neon had a transient 502. Other
# candidates are catalogue/benchmark-backed reserves, not proven live calls.
# CloudHub catalog flags/availability are checked for every actual selection.
VISION_V2_INITIAL = ('gpt-6.2-sol', 'gemini-4-argon', 'gpt-6.2-astra', 'gemini-4-neon',
    'gpt-6.3-astra', 'gemini-4-carbon', 'grok-4.7', 'claude-haiku-5-5', 'claude-haiku-4.5')
VISION_V2_FINAL = ('gemini-4-argon', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gemini-4-neon',
    'gemini-4-carbon', 'gpt-6.3-astra', 'grok-4.7', 'claude-haiku-5-5', 'claude-haiku-4.5')


def vision_v2(payload):
    return getattr(payload, 'vision_policy_version', 0) == 2


def vision_models(payload):
    return VISION_V2_INITIAL if vision_v2(payload) else VISION_MODELS


def vision_role_chain(payload, role):
    if role not in {'initial', 'final', 'regions'}:
        raise ValueError('Unknown vision role')
    if vision_v2(payload):
        return VISION_V2_FINAL if role == 'final' else VISION_V2_INITIAL
    return VISION_MODELS


def distinct_vision_order(chain, initial):
    """Never recheck with the identical model; alternate family first."""
    if not initial:
        return list(chain)
    candidates = [m for m in chain if m != initial]
    return sorted(candidates, key=lambda model: family(model) == family(initial))


def vision_disclosure(payload):
    if not vision_v2(payload):
        return {}
    return {role: list(vision_role_chain(payload, role)) for role in ('initial', 'final', 'regions')}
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
    # A vision-only policy change must not silently upgrade paid text reviewers.
    preferred = CLAUDEHUB_VISION_MODEL if vision_v2(payload) else payload.models.regions
    return list(dict.fromkeys(m for m in (preferred, CLAUDEHUB_VISION_MODEL,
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


def vision_candidates(payload,value,role,*,initial=None,defer_initial=False):
    """Only same-provider known vision IDs, ordered and excluding actual failures."""
    key={'initial':'recovery_vision_model','final':'recovery_visual_critic_model','regions':'recovery_regions_model'}[role]
    if vision_v2(payload):
        chain = vision_role_chain(payload, role)
        failed = set(value.get('recovery_vision_failed_'+role, [])) & set(chain)
        preferred = value.get(key) or value.get({'initial': 'critic_model', 'regions': 'regions_model', 'final': key}[role])
        pool = list(dict.fromkeys([preferred, *chain])) if preferred in chain else list(chain)
        if role == 'final' and not defer_initial:
            pool = distinct_vision_order(pool, initial or value.get('critic_model'))
        return [model for model in pool if model not in failed]
    failed=set(value.get('recovery_vision_failed_'+role,[])) & set(VISION_MODELS)
    if role=='final' and value.get('recovery_recheck_switched') and not value.get('recovery_vision_failed_final'):
        failed|={CLAUDEHUB_VISION_MODEL,CLAUDEHUB_VISION_RESERVE}
    if role=='initial' and value.get('recovery_vision_reserve') and not value.get('recovery_vision_failed_initial'):
        failed.add(CLAUDEHUB_VISION_MODEL)
    if role=='regions' and value.get('recovery_regions_reserve') and not value.get('recovery_vision_failed_regions'):
        failed.add(CLAUDEHUB_VISION_MODEL)
    preferred=value.get(key)
    if preferred not in VISION_MODELS:
        preferred=(CLAUDEHUB_VISION_RESERVE if initial!=CLAUDEHUB_VISION_RESERVE else CLAUDEHUB_VISION_MODEL) if role=='final' else payload.models.regions
    pool=list(dict.fromkeys([preferred,*VISION_MODELS]))
    return [m for m in pool if m in VISION_MODELS and m not in failed]


def next_vision(payload,value,role):
    key={'initial':'recovery_vision_model','final':'recovery_visual_critic_model','regions':'recovery_regions_model'}[role]
    actual=(value.get('critic_model') if role=='initial' else value.get('regions_model') if role=='regions' else value.get(key))
    current_key='recovery_vision_failed_'+role
    if vision_v2(payload):
        chain = vision_role_chain(payload, role)
        failed = list(dict.fromkeys(x for x in value.get(current_key, []) if x in chain))
        if actual in chain and actual not in failed:
            failed.append(actual)
        elif actual is None:
            guess = vision_candidates(payload, value, role)
            if guess:
                failed.append(guess[0])
        value[current_key] = failed
        # Visual critic stages allow at most eight actual begun calls. A ninth
        # catalogue reserve can be selected earlier if unavailable ones were
        # skipped for free, but never schedule a paid attempt past the cap.
        if role in {'initial', 'final'} and len(failed) >= MAX_VISION_RECOVERIES:
            return None
        pool = vision_candidates(payload, value, role)
        if not pool:
            return None
        value[key] = pool[0]
        return pool[0]
    failed=list(dict.fromkeys(x for x in value.get(current_key,[]) if x in VISION_MODELS))
    if role=='final' and value.get('recovery_recheck_switched') and not failed:
        failed.extend([CLAUDEHUB_VISION_MODEL,CLAUDEHUB_VISION_RESERVE])
    if role=='initial' and value.get('recovery_vision_reserve') and not failed:
        failed.append(CLAUDEHUB_VISION_MODEL)
    if role=='regions' and value.get('recovery_regions_reserve') and not failed:
        failed.append(CLAUDEHUB_VISION_MODEL)
    if actual in VISION_MODELS and actual not in failed:
        failed.append(actual)
    elif actual is None:
        guess=vision_candidates(payload,value,role)
        if guess:failed.append(guess[0])
    value[current_key]=failed
    pool=vision_candidates(payload,value,role)
    if not pool:return None
    value[key]=pool[0]
    return pool[0]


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
    if used >= (MAX_VISION_RECOVERIES if stage in {'visual_review','visual_recheck','regions'} else MAX_STAGE_RECOVERIES):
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
            elif next_vision(payload,value,'final'):
                plan='visual_recheck_only'
            else:
                return None
        elif next_vision(payload,value,'final'):
            plan='visual_recheck_only'
        elif not value.get('recovery_visual_advisory_only') and safe_advisory_completion(value):
            # Both available critic models have failed. A local, explicitly
            # unverified annotation is useful; another identical paid POST is not.
            value['recovery_visual_advisory_only']=True
            plan='visual_recheck_only'
        else:
            return None
    elif stage in {'regions','visual_review'}:
        role='regions' if stage=='regions' else 'initial'
        if next_vision(payload,value,role):
            plan='vision_reserve'
        elif role=='initial' and not value.get('recovery_initial_advisory_only'):
            value['recovery_initial_advisory_only']=True
            plan='vision_reserve'
        else:
            return None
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
