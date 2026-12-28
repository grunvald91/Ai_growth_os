"""Owner-approved, at-most-once whiteboard jobs on the existing persistent worker."""
from __future__ import annotations

import asyncio
import json
import os
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, select, update

from app.models.domain import AgentRun, Artifact, ArtifactStatus, Task, TaskStatus
from app.llm.service import LLMService
from app.privacy import PrivacyGateway
from .adapters import (ClaudeHubGeminiImageProvider, ClaudeHubRegionProvider, LLMStoryboardProvider,
                       OpenRouterRegionProvider, OpenRouterSpeechProvider, FishSpeechProvider)
from .speechify import SpeechifySpeechProvider
from .checkpoints import CheckpointStore, CheckpointError, _Lock
from .jobs import (AGENT, CallLedger, GuardedStage, job_directory, owner_task, record_error, records, refund_unanswered,
                   retry_due, schedule_auto_resume, effective_speech, vision_fallback_allowed, prefers_vision_reserve, science_review_model, effective_storyboard_model)
from .pipeline import WhiteboardPipeline
from . import recovery_policy as recovery
from .image_recovery import effective_image_model, image_recovery_enabled
from .render import MarkerSweepRenderer
from .review import ClaudeHubVisualCritic, CompactClaudeHubVisualCritic, LLMVisualAuthor, OpenRouterVisualCritic
from .science import FactReviewer, requires_science_review
from .runtime import ReadinessError, SingleCallStoryboardLLM, preflight, regions_on_claudehub, speech_on_fish, safe_error, scoped_settings, storyboard_quality_model, science_recheck_model, science_correction_reserve_model, CLAUDEHUB_IMAGE_MODELS, CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE


class CachedAudioOnlySpeech:
    """Non-network placeholder. Repair jobs are never allowed to request TTS."""

    async def synthesize(self, *args, **kwargs):
        raise PermissionError('New speech generation is forbidden during image regeneration')


def build_pipeline(settings, payload, store, *, critic_model=None, science_model=None, quality_model_override=None, science_recheck_override=None, science_correction_override=None, visual_author_override=None):
    if payload.image_provider != 'claudehub' or payload.models.image not in CLAUDEHUB_IMAGE_MODELS:
        raise ReadinessError('image_provider_required')
    privacy = PrivacyGateway()
    # GuardedStage counts exactly one provider operation. Disable hidden model
    # fallbacks and hidden ceiling retries, which otherwise perform additional
    # HTTP POSTs without another paid-call ledger entry.
    service = LLMService(privacy_gateway=privacy, provider=SingleCallStoryboardLLM(
        settings, diagnostic_directory=store.directory,
        allow_fallback=False, allow_ceiling_retry=False))
    science_service = (LLMService(privacy_gateway=privacy,
        provider=SingleCallStoryboardLLM(settings, diagnostic_directory=store.directory,
                                         allow_fallback=False, allow_ceiling_retry=False))
        if requires_science_review(payload.request) else None)
    if regions_on_claudehub(payload.models):
        regions = ClaudeHubRegionProvider(api_key=settings.xai_api_key, base_url=settings.xai_base_url, model=payload.models.regions)
        critic_type=CompactClaudeHubVisualCritic if recovery.active(payload) else ClaudeHubVisualCritic
        critic = critic_type(api_key=settings.xai_api_key, base_url=settings.xai_base_url,
                                         model=critic_model or payload.models.regions)
    else:  # jobs approved before the switch keep their own OpenRouter vision model
        regions = OpenRouterRegionProvider(api_key=settings.openrouter_api_key, model=payload.models.regions, proxy_url=settings.whiteboard_proxy_url)
        critic = OpenRouterVisualCritic(api_key=settings.openrouter_api_key, model=payload.models.regions, proxy_url=settings.whiteboard_proxy_url)
    motion = payload.request.visual_style == 'motion_lite'
    if motion:
        from .motion_direction import MotionStoryboard, MotionStoryboardProvider
        from .motion_style import MotionStyledRenderer
    from .contracts import WhiteboardStoryboard
    planner_cls = MotionStoryboardProvider if motion else LLMStoryboardProvider
    quality_model = quality_model_override or storyboard_quality_model(payload.models, payload.request.quality_policy_version)
    pipeline = WhiteboardPipeline(
        storyboard=planner_cls(service, model=payload.models.storyboard),
        quality_reviewer=planner_cls(service, model=quality_model) if quality_model and payload.request.quality_policy_version == 2 else None,
        storyboard_contract=MotionStoryboard if motion else WhiteboardStoryboard,
        images=ClaudeHubGeminiImageProvider(api_key=settings.xai_api_key, base_url=settings.xai_base_url, model=payload.models.image),
        speech=(CachedAudioOnlySpeech() if payload.repair_regenerate_images else
                SpeechifySpeechProvider(api_key=settings.speechify_api_key, voice_override=settings.whiteboard_voice)
                if payload.models.speech == 'speechify/simba-3.5' else
                FishSpeechProvider(api_key=settings.fish_api_key, model=payload.models.speech, voice_override=settings.whiteboard_voice)
                if speech_on_fish(payload.models) else
                OpenRouterSpeechProvider(api_key=settings.openrouter_api_key, model=payload.models.speech,
                                         proxy_url=settings.whiteboard_proxy_url)),
        regions=regions,
        renderer=MotionStyledRenderer() if motion else MarkerSweepRenderer(), sanitizer=privacy, checkpoints=store,
        visual_review=payload.visual_review, max_api_calls=payload.max_api_calls,
        science_reviewer=FactReviewer(science_service, science_model or payload.models.regions) if science_service else None,
        critic=critic if payload.visual_review else None,
        visual_author=LLMVisualAuthor(service,model=visual_author_override or payload.models.storyboard) if payload.visual_review else None)
    if payload.science_repair:
        pipeline.science_corrector = planner_cls(service, model=payload.models.storyboard)
        pipeline.science_recheck = FactReviewer(science_service, science_recheck_override or science_recheck_model(payload.models))
        if payload.request.content_guard_version:
            reserve = (science_correction_override if recovery.active(payload) else science_correction_reserve_model(payload.models, payload.storyboard_reserves))
            if reserve:
                pipeline.science_corrector_reserve = planner_cls(service, model=reserve)
    return pipeline


def _append_error_log(directory, entry):
    """Durable per-job JSON lines next to the checkpoints; never secrets or provider text."""
    if directory is None:
        return
    try:
        with open(directory / 'errors.jsonl', 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except OSError:
        logging.getLogger(__name__).warning('whiteboard_error_log_failed')


def _failure(session_factory, product_id, task_id, code, *, exception=None, directory=None, auto_resume_attempts=0,stale_before=None):
    with session_factory() as db:
        task = owner_task(db, product_id, task_id, lock=True)
        if task.status == TaskStatus.COMPLETED:
            return
        if stale_before is not None:
            updated=task.updated_at
            if updated is not None and updated.tzinfo is None:
                updated=updated.replace(tzinfo=timezone.utc)
            if task.status!=TaskStatus.RUNNING or updated is None or updated>=stale_before:
                return
        if task.status == TaskStatus.CANCELLED:
            code = 'cancelled'
        else:
            task.status = TaskStatus.FAILED
        state = db.scalar(select(Artifact).where(Artifact.task_id == task.id,
                                                Artifact.kind == 'whiteboard_job_state'))
        if state:
            value = json.loads(state.content)
            value['failed_stage'] = value.get('stage')
            details = {}
            if exception is not None:
                details = {'exception_type': type(exception).__name__}
                from pydantic import ValidationError
                import httpx
                if isinstance(exception, ValidationError):
                    details['validation_types'] = sorted({e['type'] for e in exception.errors(include_input=False)})
                if isinstance(exception, httpx.HTTPStatusError):
                    details['http_status'] = exception.response.status_code
                # Do not log arbitrary exception strings; providers and parsers
                # can put private input into a ValueError.
                value['diagnostic'] = details
            if (value.get('failed_stage') == 'visual_review' and
                    value.get('critic_model') in {CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE, *recovery.VISION_V2_INITIAL}):
                details['model'] = value['critic_model']
            if value.get('failed_stage') == 'science_review' and value.get('science_review_model'):
                details['model'] = value['science_review_model']
            if value.get('failed_stage') == 'storyboard':
                run = db.scalar(select(AgentRun).where(AgentRun.task_id == task.id,
                    AgentRun.agent_name == 'whiteboard_storyboard').order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))
                if run is not None:
                    details['model'] = run.model
            entry = record_error(value, code, details=details)
            refund_unanswered(value)
            value.update(stage='failed', error=code)
            retried = False
            if code != 'cancelled':
                try:
                    source, _, approval, payload = records(db, task, lock=True)
                except ReadinessError:
                    approval = None
                if approval is not None and approval.status == 'approved':
                    retried = schedule_auto_resume(db, task, source, value, payload, code,
                                                   attempts=auto_resume_attempts)
            entry['auto_resume'] = value.get('retry_at') if retried else None
            logging.getLogger(__name__).warning('whiteboard_failed %s', json.dumps({
                'task_id': str(task_id), **entry}))
            _append_error_log(directory, {'task_id': str(task_id), **entry})
            state.content = json.dumps(value)
        db.execute(update(AgentRun).where(AgentRun.task_id == task_id, AgentRun.status == 'running')
                   .values(status='failed', error=code, finished_at=datetime.now(timezone.utc)))
        db.commit()


def recover_interrupted_jobs(session_factory, settings):
    # A live process holds this filesystem lock for the entire job. A short
    # claim grace avoids racing the interval between SQL claim and flock.
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=90)
    with session_factory() as db:
        rows = list(db.execute(select(Task.id, Task.product_id).where(
            Task.assigned_agent == AGENT, Task.status == TaskStatus.RUNNING,
            Task.updated_at < cutoff).limit(20)))
    for task_id, product_id in rows:
        directory = job_directory(settings.products_root, product_id, task_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with _Lock(directory / 'job.lock'):
                _failure(session_factory, product_id, task_id, 'interrupted', directory=directory,
                         auto_resume_attempts=settings.whiteboard_auto_resume_attempts,stale_before=cutoff)
        except (CheckpointError,ReadinessError,ValueError):
            continue


async def run_whiteboard_once(session_factory, settings, *, factory=None, readiness=None):
    recover_interrupted_jobs(session_factory, settings)
    with session_factory() as db:
        # Check *all* queued jobs in priority order. Limiting the SQL result to the
        # first 20 before inspecting retry_at starves every due job behind 20
        # provider-outage jobs waiting for their next no-cost preflight check.
        # Join saved state in one query; do not perform one SELECT per candidate.
        queued = db.execute(
            select(Task, Artifact.content).outerjoin(
                Artifact, and_(Artifact.task_id == Task.id,
                               Artifact.kind == 'whiteboard_job_state'))
            .where(Task.assigned_agent == AGENT, Task.status == TaskStatus.QUEUED)
            .order_by(Task.priority.desc(), Task.created_at, Task.id))
        task = None
        malformed=[]
        try:
            for candidate, saved in queued:
                try:
                    value=json.loads(saved) if saved is not None else None
                    if not isinstance(value,dict):
                        raise ValueError('missing job state')
                    if retry_due(value):
                        task = candidate; break
                except (ValueError,TypeError):
                    malformed.append(candidate.id)
        finally:
            queued.close()
        if malformed:
            db.execute(update(Task).where(Task.id.in_(malformed),Task.assigned_agent==AGENT,Task.status==TaskStatus.QUEUED).values(status=TaskStatus.FAILED))
            db.commit()
            logging.getLogger(__name__).warning('whiteboard_invalid_queue_state count=%s',len(malformed))
        if task is None:
            return 0
        task_id, product_id = task.id, task.product_id
        claimed = db.execute(update(Task).where(Task.id == task_id, Task.status == TaskStatus.QUEUED)
                             .values(status=TaskStatus.RUNNING, updated_at=datetime.now(timezone.utc)))
        if claimed.rowcount != 1:
            db.rollback(); return 0
        db.commit()
    directory = None
    try:
        directory = job_directory(settings.products_root, product_id, task_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)
        with _Lock(directory / 'job.lock'):
            with session_factory() as db:
                task = owner_task(db, product_id, task_id)
                source, state, approval, payload = records(db, task)
                if approval.status != 'approved' or source.status != ArtifactStatus.APPROVED:
                    raise ReadinessError('approval_invalid')
                logo_bytes = None
                store = None
                if payload.request.logo_position != 'off':
                    from app.brand_kit.service import verified_asset
                    # An existing private snapshot belongs to this exact approved
                    # job. Only a genuinely absent snapshot may use the library.
                    # Corrupt snapshots must fail closed, not be overwritten.
                    store = CheckpointStore(directory / 'stages', payload.request,
                        models=payload.models.model_dump(), visual_review=payload.visual_review,
                        image_provider='claudehub' if payload.image_provider == 'claudehub' else None)
                    try:
                        logo_bytes = store.brand_logo(allow_missing=True)
                        if logo_bytes is None:
                            _, logo_path = verified_asset(db, settings.products_root, product_id, payload.request.logo_asset_id)
                            logo_bytes = store.brand_logo(logo_path.read_bytes())
                    except (CheckpointError, LookupError, ValueError, OSError):
                        raise ReadinessError('brand_logo_unavailable') from None
                value = json.loads(state.content); value.update(stage='preflight', error=None)
                for key in ('retry_at', 'failed_stage', 'diagnostic'):
                    value.pop(key, None)
                resuming = bool(value.get('resume_requested',False) or value.get('recovery_reset')) if recovery.active(payload) else bool(value.pop('resume_requested', False))
                refund_unanswered(value)
                speech_model, speech_voice = effective_speech(db, task, source, value, payload)
                storyboard_completed = db.scalar(select(AgentRun.id).where(AgentRun.task_id == task.id,
                    AgentRun.agent_name == 'whiteboard_storyboard', AgentRun.status == 'completed').limit(1)) is not None
                state.content = json.dumps(value); db.commit()
            if payload.request.visual_style == 'motion_lite' and not getattr(settings, 'motion_lite_enabled', False):
                raise ReadinessError('motion_lite_disabled')
            # The immutable approved request owns this job's model/voice choice.
            # Copy only these public fields; never alter shared settings or .env.
            active_model = effective_image_model(value, payload)
            active_storyboard = effective_storyboard_model(value, payload)
            execution_models = payload.models.model_copy(update={'image': active_model, 'speech': speech_model, 'storyboard': active_storyboard})
            execution_payload = payload.model_copy(update={'models': execution_models})
            job_settings = scoped_settings(settings, execution_models, speech_voice)
            pending_checks=None
            vision_needs=None
            if recovery.active(payload):
                if store is None:
                    store=CheckpointStore(directory/'stages',payload.request,models=payload.models.model_dump(),
                        visual_review=payload.visual_review,image_provider='claudehub')
                store.recover_integrity()
                if resuming:
                    store.reset_recovery(value.get('recovery_reset'),scene=value.get('scene_index'),beat=value.get('beat_index'),
                                         visual_targets=value.get('recovery_visual_targets',()))
                    with session_factory() as db:
                        current=owner_task(db,product_id,task_id,lock=True)
                        _, saved, _, checked=records(db,current,lock=True)
                        if current.status!=TaskStatus.RUNNING or checked!=payload:
                            raise ReadinessError('approval_invalid')
                        current_value=json.loads(saved.content);current_value.pop('recovery_reset',None);current_value.pop('resume_requested',None)
                        saved.content=json.dumps(current_value);db.commit()
                pending_checks=store.readiness_remaining(visual_advisory_only=bool(value.get('recovery_visual_advisory_only')))
                if recovery.vision_v2(payload):
                    vision_needs=store.vision_readiness_remaining(initial_advisory_only=bool(value.get('recovery_initial_advisory_only')),
                        visual_advisory_only=bool(value.get('recovery_visual_advisory_only')))
            critic_model = execution_models.regions
            if recovery.vision_v2(payload):
                critic_model = value.get('critic_model') or payload.models.regions
                if critic_model not in recovery.vision_models(payload):
                    raise ReadinessError('approval_invalid')
            selected_final_critic=None
            if readiness is None:
                candidates = [payload.models.storyboard, *payload.storyboard_reserves]
                available_candidates = candidates[candidates.index(active_storyboard):] if payload.storyboard_reserves and (pending_checks['storyboard'] if pending_checks is not None else not storyboard_completed) else ()
                image_candidates = ()
                if recovery.active(payload):
                    chain = recovery.image_chain(payload.models.image)
                    index=chain.index(active_model)
                    image_candidates = chain[index:]
                    if value.get('last_error')=='claudehub_image_unavailable':
                        image_candidates += chain[:index]
                vision_options={}
                if recovery.active(payload) and pending_checks is not None and (any(vision_needs.values()) if vision_needs is not None else pending_checks['vision']):
                    initial=recovery.vision_candidates(payload,value,'initial')
                    final=recovery.vision_candidates(payload,value,'final',initial=(critic_model if recovery.vision_v2(payload) else initial[0] if initial else critic_model),
                        defer_initial=bool(vision_needs and vision_needs['initial']))
                    regions=recovery.vision_candidates(payload,value,'regions')
                    # Old jobs keep their exact previous preflight selection.
                    if recovery.vision_v2(payload):
                        for role, key, chain in (('initial','vision_candidates',initial),
                                ('final','recheck_candidates',final),('regions','region_candidates',regions)):
                            if vision_needs[role]:
                                if not chain:
                                    raise ReadinessError('claudehub_vision_reserve_unavailable')
                                vision_options[key]=chain
                        vision_options.update(distinct_vision_recheck=True, initial_vision_model=critic_model)
                    else:
                        if payload.visual_review and not value.get('recovery_initial_advisory_only') and pending_checks['image']:
                            vision_options['vision_candidates']=initial
                        if payload.visual_review and not value.get('recovery_visual_advisory_only'):
                            vision_options['recheck_candidates']=final
                        if not value.get('recovery_visual_advisory_only'):
                            vision_options['region_candidates']=regions
                ready = await preflight(job_settings, execution_models, speech_voice,
                                        **vision_options,
                                        skip_speech=payload.repair_regenerate_images or (pending_checks is not None and not pending_checks['speech']),
                                        **({'skip_images':not pending_checks['image'],'skip_vision':not (any(vision_needs.values()) if vision_needs is not None else pending_checks['vision']),
                                            'prefer_regions_reserve':bool(value.get('recovery_regions_reserve'))} if pending_checks is not None else {}),
                                        vision_fallback=vision_fallback_allowed(value, payload) or recovery.active(payload),
                                        prefer_vision_reserve=prefers_vision_reserve(value, payload) or bool(value.get('recovery_vision_reserve')),
                                        **({'image_candidates':image_candidates} if image_candidates else {}),
                                        **({'storyboard_candidates': available_candidates} if available_candidates else {}))
                critic_model = ready.get('critic_model', critic_model)
                selected_final_critic=ready.get('recheck_model')
                if selected_final_critic and selected_final_critic not in recovery.vision_models(payload):
                    raise ReadinessError('approval_invalid')
                regions_model = ready.get('regions_model', (value.get('regions_model') or execution_models.regions) if recovery.vision_v2(payload) else execution_models.regions)
                if recovery.vision_v2(payload):
                    if (critic_model not in recovery.vision_models(payload) or regions_model not in recovery.vision_models(payload)
                            or (selected_final_critic and selected_final_critic not in recovery.vision_candidates(payload,value,'final',initial=critic_model))
                            or ('critic_model' in ready and critic_model not in vision_options.get('vision_candidates', ()))
                            or ('regions_model' in ready and regions_model not in vision_options.get('region_candidates', ()))):
                        raise ReadinessError('approval_invalid')
                selected_storyboard = ready.get('storyboard_model', active_storyboard)
                if selected_storyboard != active_storyboard and selected_storyboard not in available_candidates:
                    raise ReadinessError('approval_invalid')
                selected_image=ready.get('image_model',active_model)
                if selected_image != active_model and selected_image not in image_candidates:
                    raise ReadinessError('approval_invalid')
                execution_models = execution_models.model_copy(update={'regions': regions_model, 'storyboard': selected_storyboard,'image':selected_image})
                active_model=selected_image
                execution_payload = execution_payload.model_copy(update={'models': execution_models})
                job_settings = scoped_settings(settings, execution_models, speech_voice)
                with session_factory() as db:
                    task = owner_task(db, product_id, task_id, lock=True)
                    _, state, approval, checked = records(db, task, lock=True)
                    if task.status != TaskStatus.RUNNING or approval.status != 'approved' or checked != payload:
                        raise ReadinessError('cancelled' if task.status == TaskStatus.CANCELLED else 'approval_invalid')
                    value = json.loads(state.content)
                    value.update(critic_model=critic_model, regions_model=regions_model)
                    if recovery.active(payload):
                        value['active_image_model']=active_model
                    if selected_storyboard != active_storyboard:
                        value['active_storyboard_model'] = selected_storyboard
                    state.content = json.dumps(value)
                    db.commit()
            else:
                await readiness(job_settings, execution_models, speech_voice)
            active_storyboard = execution_models.storyboard
            if store is None:
                store = CheckpointStore(directory / 'stages', payload.request, models=payload.models.model_dump(),
                                        visual_review=payload.visual_review,
                                        image_provider='claudehub' if payload.image_provider == 'claudehub' else None)
            if resuming and not recovery.active(payload):
                store.reset_unfinished()
            if payload.visual_repair_from is not None:
                from .repair import prime_visual_repair
                try:
                    await prime_visual_repair(session_factory, job_settings, product_id, payload, store)
                except (CheckpointError, ValueError):
                    raise ReadinessError('repair_source_invalid') from None
            if factory:
                pipeline = factory(job_settings, execution_payload, store)
            else:
                models = {'critic_model': critic_model}
                if requires_science_review(payload.request):
                    models['science_model'] = science_review_model(value, payload)
                if recovery.active(payload):
                    models['quality_model_override']=recovery.select_reviewer(payload,value,active_storyboard,'quality')
                    models['science_recheck_override']=recovery.select_reviewer(payload,value,active_storyboard,'science_recheck')
                    models['science_correction_override']=recovery.correction_author_reserve(payload,value,active_storyboard)
                    models['visual_author_override']=value.get('recovery_visual_author_model')
                pipeline = build_pipeline(job_settings, execution_payload, store, **models)
            pipeline.recovery_enabled = recovery.active(payload)
            if recovery.active(payload):
                quality_pool=recovery.reviewer_chain(payload,active_storyboard)
                quality_current=recovery.select_reviewer(payload,value,active_storyboard,'quality')
                science_current=recovery.select_reviewer(payload,value,active_storyboard,'science')
                pipeline.science_no_source_fallback_allowed=bool(quality_pool and science_current == quality_pool[-1])
                pipeline.quality_fallback_allowed=(bool(quality_pool and quality_current == quality_pool[-1])
                    and active_storyboard == ([payload.models.storyboard,*payload.storyboard_reserves][-1]))
                pipeline.vision_fallback_exhausted=bool(value.get('recovery_initial_advisory_only'))
                visual_author_pool=list(dict.fromkeys([active_storyboard,*payload.storyboard_reserves]))
                pipeline.visual_author_fallback_allowed=value.get('recovery_visual_author_model',active_storyboard)==visual_author_pool[-1]
                pipeline.recovery_visual_targets=value.get('recovery_visual_targets',[])
                pipeline.visual_advisory_only=bool(value.get('recovery_visual_advisory_only'))
                if payload.visual_review and (not factory or recovery.vision_v2(payload)):
                    first=critic_model
                    options=recovery.vision_candidates(payload,value,'final',initial=first)
                    if recovery.vision_v2(payload) and not options and vision_needs['final']:
                        raise ReadinessError('claudehub_vision_reserve_unavailable')
                    chosen=selected_final_critic or (options[0] if options else first)
                    if not factory:
                        pipeline.final_critic=CompactClaudeHubVisualCritic(api_key=job_settings.xai_api_key,base_url=job_settings.xai_base_url,model=chosen)
                    with session_factory() as db:
                        current=owner_task(db,product_id,task_id,lock=True)
                        _, saved, _, checked=records(db,current,lock=True)
                        if current.status!=TaskStatus.RUNNING or checked!=payload:
                            raise ReadinessError('approval_invalid')
                        current_value=json.loads(saved.content); current_value['recovery_visual_critic_model']=chosen
                        saved.content=json.dumps(current_value); db.commit()
            if logo_bytes is not None:
                pipeline.renderer.logo_bytes = logo_bytes
            pipeline.cached_audio_only = payload.visual_repair_from is not None
            def progress(update):
                with session_factory() as db:
                    current = owner_task(db, product_id, task_id, lock=True)
                    _, saved, approved, checked = records(db, current, lock=True)
                    if current.status != TaskStatus.RUNNING or approved.status != 'approved' or checked != payload:
                        raise ReadinessError('cancelled' if current.status == TaskStatus.CANCELLED else 'approval_invalid')
                    value = json.loads(saved.content)
                    if isinstance(update.get('visual_review_result'), dict):
                        # On a checkpoint resume the whole visual review is
                        # reloaded, but cached region plans skip the provider
                        # callback. Retain their previously recorded offline
                        # fallback audit instead of hiding it from the owner.
                        previous = value.get('visual_review_result') or {}
                        # Keep the exact mutable audit object supplied by the
                        # pipeline: it is later written into the MP4 sidecar and
                        # result artifact. Copying it only to the DB state would
                        # silently drop prior fallback warnings on resume.
                        fresh = update['visual_review_result']
                        if isinstance(previous, dict):
                            regions = {}
                            for entry in previous.get('region_layout', []):
                                if isinstance(entry, dict) and type(entry.get('scene_index')) is int:
                                    regions[entry['scene_index']] = entry
                            for entry in fresh.get('region_layout', []):
                                if isinstance(entry, dict) and type(entry.get('scene_index')) is int:
                                    regions[entry['scene_index']] = entry
                            if regions:
                                fresh['region_layout'] = [regions[i] for i in sorted(regions)]
                    current.updated_at=datetime.now(timezone.utc)
                    value.update(update)
                    saved.content = json.dumps(value)
                    db.commit()
            pipeline.progress = progress
            ledger = CallLedger(session_factory, product_id, task_id)
            for attribute, stage in (('storyboard', 'storyboard'), ('images', 'image'), ('speech', 'speech'), ('regions', 'regions')):
                setattr(pipeline, attribute, GuardedStage(getattr(pipeline, attribute), stage, ledger))
            if payload.request.quality_policy_version and not pipeline.cached_audio_only:
                author = pipeline.storyboard.provider
                version = payload.request.quality_policy_version
                model = (recovery.select_reviewer(payload,value,active_storyboard,'quality') if recovery.active(payload)
                         else storyboard_quality_model(execution_models, version))
                reviewer = author if version == 1 else getattr(pipeline, 'quality_reviewer', None)
                # A v2 task must not silently fall back to the author.
                if version == 2 and (reviewer is author or getattr(reviewer, 'model', model) != model):
                    reviewer = None
                pipeline.quality_model_info = {
                    'author_model': active_storyboard, 'reviewer_model': model,
                    'independent_model_selected': version == 2,
                }
                pipeline.quality_reviewer = (GuardedStage(reviewer, 'storyboard_quality', ledger)
                    if callable(getattr(reviewer, 'review', None)) else None)
            if requires_science_review(payload.request):
                if pipeline.science_reviewer is None:
                    raise ReadinessError('science_reviewer_missing')
                pipeline.science_reviewer = GuardedStage(pipeline.science_reviewer, 'science_review', ledger)
                if payload.science_repair:
                    if getattr(pipeline, 'science_corrector', None) is None or getattr(pipeline, 'science_recheck', None) is None:
                        raise ReadinessError('approval_invalid')
                    pipeline.science_corrector = GuardedStage(pipeline.science_corrector, 'science_correction', ledger)
                    pipeline.science_recheck = GuardedStage(pipeline.science_recheck, 'science_corrected_review', ledger)
                    if getattr(pipeline, 'science_corrector_reserve', None) is not None:
                        pipeline.science_corrector_reserve = GuardedStage(pipeline.science_corrector_reserve, 'science_correction_reserve', ledger)
            if payload.visual_review:
                if not pipeline.visual_review:
                    raise ReadinessError('approval_invalid')
                pipeline.revision_images = GuardedStage(pipeline.images.provider, 'image_revision', ledger)
                pipeline.critic = GuardedStage(pipeline.critic, 'visual_review', ledger)
                if recovery.active(payload) and getattr(pipeline,'final_critic',None) is not None:
                    pipeline.final_critic=GuardedStage(pipeline.final_critic,'visual_recheck',ledger)
                if pipeline.cached_audio_only and callable(getattr(pipeline.visual_author, 'recover', None)):
                    pipeline.recovery_author = GuardedStage(pipeline.visual_author, 'visual_decision_recovery', ledger)
                pipeline.visual_author = GuardedStage(pipeline.visual_author, 'visual_decision', ledger)
            output_dir = directory / 'output'
            output_dir.mkdir(exist_ok=True, mode=0o700)
            if recovery.active(payload):
                # A failed render may leave MP4 or sidecars. Keep the failed
                # candidate under a private per-job directory, never publish it.
                from uuid import uuid4
                leftovers=[p for p in (output_dir/'video.mp4',output_dir/'video.json',output_dir/'video.srt',output_dir/'video.png',output_dir/'video.vtt') if p.exists()]
                if leftovers:
                    if any(p.is_symlink() or not p.is_file() for p in leftovers):
                        raise ReadinessError('approval_invalid')
                    quarantine=directory/'failed-renders'/uuid4().hex; quarantine.mkdir(parents=True,mode=0o700)
                    for p in leftovers: os.replace(p,quarantine/p.name)
            # Up to ~19 sequential provider calls of several minutes each (twice as many for the one-minute video).
            async with asyncio.timeout(3600 if payload.request.scenes == 3 else 7200):
                output = await pipeline.produce(payload.request, output_dir / 'video.mp4', approval_verified=True)
            with session_factory() as db:
                task = owner_task(db, product_id, task_id, lock=True)
                source, state, approval, checked = records(db, task, lock=True)
                if task.status != TaskStatus.RUNNING or approval.status != 'approved' or checked != payload:
                    raise ReadinessError('cancelled' if task.status == TaskStatus.CANCELLED else 'approval_invalid')
                result = Artifact(product_id=product_id, task_id=task_id, kind='whiteboard_video',
                    title=('Анимационное видео: ' if payload.request.visual_style == 'motion_lite' else 'Рисованное видео: ') + payload.request.topic[:180], status=ArtifactStatus.AWAITING_APPROVAL,
                    content=json.dumps({'task_id': str(task_id), 'duration_seconds': output.duration_seconds,
                        'scene_count': output.scene_count, 'storyboard': output.storyboard.model_dump(),
                        'suggested_youtube_title': output.storyboard.suggested_title(),
                        'cost_usd': None, 'cost_known': False, 'human_review_required': True,
                         'primary_image_model': payload.models.image, 'final_image_model': active_model,
                         'primary_storyboard_model': payload.models.storyboard, 'final_storyboard_model': active_storyboard,
                        'primary_speech_model': payload.models.speech, 'final_speech_model': speech_model,
                        'visual_review': output.visual_review,
                        'science_review': output.science_review,
                        'storyboard_quality': output.storyboard_quality}, ensure_ascii=False))
                db.add(result); db.flush()
                value = json.loads(state.content); value.update(stage='completed', error=None, artifact_id=str(result.id),
                             suggested_youtube_title=output.storyboard.suggested_title())
                if payload.request.duration_seconds == 'auto':
                    value.update(actual_duration_seconds=output.duration_seconds, actual_scene_count=output.scene_count)
                if value.get('progress_total') is not None:
                    value['progress_done'] = value['progress_total']
                state.content = json.dumps(value)
                task.status = TaskStatus.COMPLETED
                db.commit()
    except asyncio.CancelledError:
        _failure(session_factory, product_id, task_id, 'interrupted', directory=directory,
                 auto_resume_attempts=settings.whiteboard_auto_resume_attempts)
        raise
    except Exception as exc:
        import httpx
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                SingleCallStoryboardLLM(settings, diagnostic_directory=directory / 'stages').record_response(
                    exc.response, name='provider-error')
            except Exception:
                logging.getLogger(__name__).warning('whiteboard_diagnostic_capture_failed task_id=%s', task_id)
        _failure(session_factory, product_id, task_id, safe_error(exc), exception=exc, directory=directory,
                 auto_resume_attempts=settings.whiteboard_auto_resume_attempts)
    return 1
