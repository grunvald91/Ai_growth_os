"""Immutable paid requests, persisted approvals and a bounded per-job call ledger."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from typing import Literal

import httpx
from sqlalchemy import func, select

from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Product, Task, TaskStatus
from app.privacy import PrivacyGateway
from .contracts import Contract, WhiteboardRequest
from .provider_trace import attempts as provider_attempts
from .science import requires_science_review
from .runtime import TRANSIENT_STATUSES, ReadinessError, WhiteboardModels, regions_on_claudehub, CLAUDEHUB_IMAGE_MODELS, FISH_SPEECH_MODEL, speech_on_fish
from .runtime import CLAUDEHUB_VISION_MODEL, CLAUDEHUB_VISION_RESERVE, ProviderRequestNotSent, storyboard_quality_model, science_recheck_model, science_correction_reserve_model
from .image_recovery import IMAGE_RECOVERY_RESERVE, MAX_UNSENT_IMAGE_STREAK, image_recovery_enabled, schedule_image_recovery, effective_image_model
from pydantic import Field, model_serializer, model_validator
from . import recovery_policy as recovery

AGENT = 'whiteboard_renderer'
ACTION = 'paid_whiteboard_video_generation'
# The most API calls one video job may be approved for (the one-minute video needs more).
MAX_API_CALLS = 70
TOP_UP_TOTAL = 25  # Maximum additional owner-authorized calls for a job.
# Owner-authorized pilot for the ServGo workspace only. A 5xx gateway
# outcome can still be billed: allow a small separate bounded pool.
OUTAGE_PILOT_SLUG = 'servgo'
OUTAGE_HTTP_STATUSES = frozenset({502, 503, 504})
OUTAGE_ATTEMPT_LIMIT = 12
LEGACY_RESERVE_MARKER = 'owner-chat-legacy-storyboard-reserve-20261225T211205Z'
LEGACY_TOPUP_MARKER = 'owner-chat-legacy-storyboard-topup-20261226T062834Z'
LEGACY_TOPUP_AUTHORIZATION = {
    'confirmation_ref': 'owner-confirmation-20261226T062834Z-exactly-14-each',
    'confirmed_at': '2026-12-26T06:28:34Z',
    'additional_per_job': 14,
    'contingency_per_job': 7,
    'contingency_confirmation_ref': 'owner-confirmation-20261226T062902Z-bounded-internal-ceilings',
    'contingency_confirmed_at': '2026-12-26T06:29:02Z',
}
LEGACY_SCIENCE_REPAIR_MARKER = 'owner-chat-legacy-science-targeted-repair-20261226'
LEGACY_RESUME_MARKER = 'owner-chat-resume-two-20261225T211205Z'
LEGACY_RESERVE_CANDIDATES = ('kimi-k3', 'grok-4.7', 'claude-sonnet-5-5')
LEGACY_START = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
LEGACY_CUTOFF = datetime(2026, 12, 25, 21, 12, 5, tzinfo=timezone.utc)



def required_calls(request: WhiteboardRequest, *, visual_review: bool = False, science_repair: bool = False) -> int:
    """Calls a video needs when nothing fails: script, a picture and region plan per scene,
    one speech call per beat (two per scene, plus an optional call to action). With the picture review: the critic, the author's decision and,
    at worst, one redrawn picture per scene."""
    beats = 2 * request.scenes + int(request.cta_position != "off")
    calls = 1 + 2 * request.scenes + beats
    return (calls + (2 + request.scenes if visual_review else 0)
            + (1 if requires_science_review(request) else 0) + int(request.quality_policy_version != 0)
            + (2 if science_repair and requires_science_review(request) else 0))


def owner_science_repair_fits(request, *, visual_review, owner_workspace, explicit_limit=None):
    """Automatic owner-only opt-in; explicit ceilings are never enlarged."""
    return (owner_workspace and request.science_policy_version >= 2 and requires_science_review(request)
            and (explicit_limit is None or explicit_limit >= required_calls(
                request, visual_review=visual_review, science_repair=True)))


def with_storyboard_quality(request, *, visual_review, explicit_limit=None):
    """One advisory text pass, never increase an explicit owner call limit."""
    candidate = request.model_copy(update={'quality_policy_version': 2})
    if explicit_limit is not None and required_calls(candidate, visual_review=visual_review) > explicit_limit:
        return request
    return candidate


class SpeechReserve(Contract):
    model: Literal['fish/s2.1-pro-free', 'speechify/simba-3.5', 'x-ai/grok-voice-tts-1.0']
    voice: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")


class JobRequest(Contract):
    schema_version: int = 1
    request: WhiteboardRequest
    models: WhiteboardModels
    max_api_calls: int = Field(default=25, ge=13, le=MAX_API_CALLS)
    visual_review: bool = False
    image_recovery: bool = False  # Explicitly included in newly approved ClaudeHub requests.
    image_provider: Literal['openrouter', 'claudehub'] = 'openrouter'
    visual_repair_from: UUID | None = None
    repair_source_digest: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    repair_manifest_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    # Historical usage is audit-only for a repair. The source may include up to
    # TOP_UP_TOTAL owner-approved extra calls beyond the initial MAX_API_CALLS.
    inherited_calls: int = Field(default=0, ge=0, le=MAX_API_CALLS + TOP_UP_TOTAL + IMAGE_RECOVERY_RESERVE)
    # New repairs receive their own separately approved budget; the original calls are audit-only.
    repair_regenerate_images: bool = False
    vision_fallback: bool = False
    storyboard_reserves: list[str] = Field(default_factory=list, max_length=3)
    science_repair: bool = False
    recovery_policy_version: Literal[0, 1] = 0
    # 0 preserves all historical approved model selections; 2 is vision-only.
    vision_policy_version: Literal[0, 2] = 0
    speech_reserves: list[SpeechReserve] = Field(default_factory=list, max_length=2)

    @model_serializer(mode='wrap')
    def _legacy_vision_policy(self, handler):
        data = handler(self)
        if not self.vision_policy_version:
            data.pop('vision_policy_version', None)
        return data

    @model_validator(mode='after')
    def review_budget(self):
        if self.vision_policy_version and (not self.recovery_policy_version or self.models.regions != recovery.VISION_V2_INITIAL[0]
                or self.visual_repair_from is not None or self.image_provider != 'claudehub'):
            raise ValueError('Vision policy requires a newly approved protected ClaudeHub generation')
        if self.recovery_policy_version and (self.visual_repair_from is not None or self.image_provider != 'claudehub'
                or not self.request.content_guard_version or self.max_api_calls < 50):
            raise ValueError('Recovery policy requires a new protected generation with 50+ calls')
        if self.speech_reserves and (not self.recovery_policy_version or len({x.model for x in self.speech_reserves}) != len(self.speech_reserves)
                or self.models.speech in {x.model for x in self.speech_reserves}):
            raise ValueError('Invalid approved speech reserves')
        if self.science_repair and (self.image_provider != 'claudehub' or self.visual_repair_from is not None
                                    or self.request.science_policy_version < 2 or not requires_science_review(self.request)):
            raise ValueError('Science repair requires a v2 scientific generation')
        if (len(set(self.storyboard_reserves)) != len(self.storyboard_reserves)
                or self.models.storyboard in self.storyboard_reserves
                or any(WhiteboardModels.public_id(model) != model for model in self.storyboard_reserves)
                or (self.storyboard_reserves and (self.image_provider != 'claudehub' or self.visual_repair_from is not None))):
            raise ValueError('Invalid storyboard reserve chain')
        if self.vision_fallback and not (self.repair_regenerate_images and self.image_provider == 'claudehub'
                                        and self.models.regions == CLAUDEHUB_VISION_MODEL):
            raise ValueError('Vision fallback is only enabled for ClaudeHub image repair')
        if self.image_recovery and self.image_provider != 'claudehub':
            raise ValueError('Image recovery requires ClaudeHub')
        if self.visual_review and self.max_api_calls < 18 and not self.repair_regenerate_images:
            raise ValueError('One visual review and up to three redraws require at least 18 calls')
        if ((self.request.scenes > 3 or self.science_repair) and not self.repair_regenerate_images
                and self.max_api_calls < required_calls(self.request, visual_review=self.visual_review, science_repair=self.science_repair)):
            raise ValueError('The one-minute video needs more calls than this limit')
        if self.image_provider == 'claudehub' and self.models.image not in CLAUDEHUB_IMAGE_MODELS:
            raise ValueError('ClaudeHub image generation must use a supported image model')
        if self.visual_repair_from is not None:
            if not self.visual_review or not self.repair_source_digest or not self.repair_manifest_sha256:
                raise ValueError('A visual repair must bind its original approved request and media manifest')
            if (self.repair_regenerate_images and self.request.duration_seconds != 'auto'
                    and self.max_api_calls < 3 * self.request.scenes + 2):
                raise ValueError('Image regeneration must cover images, visual review, revisions and regions')
        elif (self.repair_source_digest is not None or self.repair_manifest_sha256 is not None
              or self.inherited_calls or self.repair_regenerate_images):
            raise ValueError('Repair metadata requires a source job')
        return self


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def records(db, task, *, lock=False):
    rows = select(Artifact).where(Artifact.task_id == task.id, Artifact.product_id == task.product_id,
                                 Artifact.kind.in_(['whiteboard_request', 'whiteboard_job_state']))
    if lock:
        rows = rows.with_for_update().execution_options(populate_existing=True)
    entries = {r.kind: r for r in db.scalars(rows)}
    if set(entries) != {'whiteboard_request', 'whiteboard_job_state'}:
        raise ReadinessError('approval_invalid')
    source, state = entries['whiteboard_request'], entries['whiteboard_job_state']
    approval_statement = select(Approval).where(Approval.product_id == task.product_id,
                                                Approval.artifact_id == source.id,
                                                Approval.action_type == ACTION)
    if lock:
        approval_statement = approval_statement.with_for_update().execution_options(populate_existing=True)
    approval = db.scalar(approval_statement)
    if approval is None:
        raise ReadinessError('approval_invalid')
    payload = JobRequest.model_validate_json(source.content)
    if payload.schema_version != 1 or payload.request.product_id != task.product_id or source.version != 1:
        raise ReadinessError('approval_invalid')
    if payload.vision_policy_version:
        product = db.get(Product, task.product_id)
        if product is None or product.slug != OUTAGE_PILOT_SLUG:
            raise ReadinessError('approval_invalid')
    if not secrets.compare_digest(approval.reason or '', 'sha256:' + digest(source.content)):
        raise ReadinessError('approval_invalid')
    if not payload.storyboard_reserves:
        payload = legacy_storyboard_payload(db, task, source, state, approval, payload)
    payload = science_repair_payload(db, task, source, state, approval, payload)
    payload = recovery_upgrade_payload(db,task,source,state,approval,payload)
    return source, state, approval, payload


def legacy_storyboard_payload(db, task, source, state, approval, payload):
    """The original request and digest are never rewritten. A separate owner
    continuation approval supplies a frozen chain for exactly the scoped jobs.
    """
    rows = list(db.scalars(select(Approval).where(
        Approval.product_id == task.product_id, Approval.artifact_id == source.id,
        Approval.action_type == RESUME_ACTION, Approval.decided_by.in_((LEGACY_RESERVE_MARKER, LEGACY_TOPUP_MARKER)))))
    if not rows:
        return payload
    if len(rows) != 1:
        raise ReadinessError('approval_invalid')
    grant = rows[0]
    value = json.loads(state.content)
    product = db.get(Product, task.product_id)
    try:
        data = json.loads(grant.reason or '')
        cap = value['owner_chat_paid_attempt_cap']
        created = task.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        topup = grant.decided_by == LEGACY_TOPUP_MARKER
        budget_valid = (
            type(data['max_additional']) is int and data['max_additional'] == 43 and data['call_limit'] == 57
            and data['baseline_budgeted'] == 14
            and data['authorization'] == LEGACY_TOPUP_AUTHORIZATION
            and type(data['original_extra_calls']) is int
            and data['original_extra_calls'] >= 0
            and value.get('extra_calls') == data['original_extra_calls'] + 21
            and budgeted_attempts(value) >= 14
            and data['baseline_runs'] == data['baseline_started']
            if topup else
            type(data['max_additional']) is int and 0 < data['max_additional'] <= 22
            and data['call_limit'] == 36)
        valid = (
            budget_valid and product is not None and product.slug == OUTAGE_PILOT_SLUG
            and LEGACY_START <= created <= LEGACY_CUTOFF
            and approval.status == 'approved' and grant.status == 'approved'
            and grant.requested_by == 'owner'
            and data['request_digest'] == digest(source.content)
            and data['task_id'] == str(task.id)
            and data['reserves'] == list(LEGACY_RESERVE_CANDIDATES)
            and data['primary'] == payload.models.storyboard == 'kimi-2.7'
            and payload.image_provider == 'claudehub' and payload.visual_repair_from is None
            and type(data['baseline_started']) is int and data['baseline_started'] >= 0
            and value['legacy_storyboard_baseline_started'] == data['baseline_started']
            and started_attempts(value) >= data['baseline_started']
            and type(data['baseline_runs']) is int and data['baseline_runs'] >= 0
            and cap == {'approval_id': str(grant.id), 'authorization': grant.decided_by,
                        'baseline_runs': data['baseline_runs'], 'max_additional': data['max_additional']}
            and value['active_storyboard_model'] in data['reserves'])
    except (ValueError, KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ReadinessError('approval_invalid')
    # Revalidate selection against the exact earlier owner continuation and
    # cutoff, rather than trusting a state flag or accepting an arbitrary task.
    prior = db.scalar(select(Approval.id).where(Approval.product_id == task.product_id,
        Approval.artifact_id == source.id, Approval.action_type == RESUME_ACTION,
        Approval.decided_by == LEGACY_RESUME_MARKER, Approval.status == 'approved').limit(1))
    candidates = list(db.scalars(select(Task.id).where(Task.product_id == task.product_id,
        Task.assigned_agent == AGENT, Task.created_at >= LEGACY_START, Task.created_at <= LEGACY_CUTOFF)
        .order_by(Task.created_at.desc(), Task.id.desc()).limit(2)))
    if prior is None or len(candidates) != 2 or task.id not in candidates:
        raise ReadinessError('approval_invalid')
    return payload.model_copy(update={'storyboard_reserves': data['reserves']})


def science_repair_payload(db, task, source, state, approval, payload):
    """Legacy one-time correction grant is distinct from the original paid request."""
    value = json.loads(state.content)
    repair_id = value.get('science_repair_approval_id')
    if repair_id is None:
        if payload.science_repair and db.get(Product, task.product_id).slug != OUTAGE_PILOT_SLUG:
            raise ReadinessError('approval_invalid')
        return payload
    try:
        grant = db.get(Approval, UUID(str(repair_id)))
        data = json.loads(grant.reason or '')
        cap = value['owner_chat_paid_attempt_cap']
        valid = (grant.product_id == task.product_id and grant.artifact_id == source.id
                 and grant.action_type == RESUME_ACTION and grant.status == 'approved'
                 and grant.requested_by == 'owner' and grant.decided_by == LEGACY_SCIENCE_REPAIR_MARKER
                 and approval.status == 'approved' and cap['authorization'] == LEGACY_TOPUP_MARKER
                 and payload.image_provider == 'claudehub' and payload.request.science_policy_version >= 2
                 and payload.request.quality_policy_version == 2 and requires_science_review(payload.request)
                 and data['request_digest'] == digest(source.content) and data['task_id'] == str(task.id)
                 and data['baseline_budgeted'] == 17 and data['hard_remaining_at_grant'] == 40
                 and data['max_repair_calls'] == 2 and legacy_grant_remaining(value) <= 40
                 and re.fullmatch(r'[0-9a-f]{64}', data['capture_digest']) is not None)
        failed_run = db.get(AgentRun, UUID(data['source_run_id']))
        valid = valid and failed_run is not None and failed_run.task_id == task.id and failed_run.agent_name == 'whiteboard_science_review' and failed_run.status == 'failed'
        candidates = list(db.scalars(select(Task.id).where(Task.product_id == task.product_id,
            Task.assigned_agent == AGENT, Task.created_at >= LEGACY_START, Task.created_at <= LEGACY_CUTOFF)
            .order_by(Task.created_at.desc(), Task.id.desc()).limit(2)))
        valid = valid and len(candidates) == 2 and task.id == candidates[0]
    except (AttributeError, ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise ReadinessError('approval_invalid')
    return payload.model_copy(update={'science_repair': True})


def recovery_upgrade_payload(db,task,source,state,approval,payload):
    """Append-only recovery authorization; the old request/digest never changes."""
    val=json.loads(state.content)
    grant_id=val.get('recovery_upgrade_id')
    if grant_id is None:
        return payload
    try:
        grant=db.get(Approval,UUID(grant_id))
        if (grant is None or grant.product_id!=task.product_id or grant.artifact_id!=source.id
                or grant.action_type!=RECOVERY_UPGRADE_ACTION or grant.status!='approved'
                or approval.status!='approved' or payload.recovery_policy_version
                or db.get(Product,task.product_id).slug!=OUTAGE_PILOT_SLUG or legacy_grant_active(val)
                or payload.visual_repair_from is not None):
            raise ValueError('invalid recovery grant')
        data=json.loads(grant.reason)
        if set(data)!={'request_digest','max_api_calls','speech_reserves','science_repair'} or data['request_digest']!=digest(source.content) or data['max_api_calls']!=70:
            raise ValueError('invalid recovery grant')
        return JobRequest.model_validate({**payload.model_dump(),'recovery_policy_version':1,
            'max_api_calls':70,'speech_reserves':data['speech_reserves'],'science_repair':data['science_repair']})
    except (ValueError,TypeError,AttributeError,KeyError) as exc:
        raise ReadinessError('approval_invalid') from exc


def can_upgrade_recovery(db,task,payload,value):
    product=db.get(Product,task.product_id)
    return (task.status==TaskStatus.FAILED and product is not None and product.slug==OUTAGE_PILOT_SLUG
            and payload.recovery_policy_version==0 and payload.request.content_guard_version==1
            and payload.image_provider=='claudehub' and payload.visual_repair_from is None
            and not legacy_grant_active(value) and value.get('owner_chat_paid_attempt_cap') is None and value.get('error') in recovery.RECOVERABLE
            and started_attempts(value)<70)


def upgrade_recovery_job(db,product_id,task_id,settings,*,decided_by,confirmed,request_digest):
    """Only a single authenticated owner's existing failed video may be upgraded."""
    db.scalar(select(Product).where(Product.id==product_id).with_for_update())
    task=owner_task(db,product_id,task_id,lock=True)
    source,state,approval,payload=records(db,task,lock=True)
    value=json.loads(state.content)
    if not confirmed or request_digest!=digest(source.content) or approval.status!='approved' or not can_upgrade_recovery(db,task,payload,value):
        raise ReadinessError('approval_invalid')
    prior_runs=db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.task_id==task.id))
    if prior_runs>=70:
        raise ReadinessError('call_limit')
    reserves=recovery.speech_options(settings,payload.models.speech)[:2]
    repair=requires_science_review(payload.request) and payload.request.science_policy_version>=2
    approved=JobRequest.model_validate({**payload.model_dump(),'recovery_policy_version':1,'max_api_calls':70,
                                      'speech_reserves':reserves,'science_repair':repair})
    value['attempts_started']=max(started_attempts(value),prior_runs)
    if not recovery.decide(approved,value,value.get('error')) and not recovery.manual_plan(value):
        raise ReadinessError('recovery_exhausted')
    grant=Approval(product_id=product_id,artifact_id=source.id,action_type=RECOVERY_UPGRADE_ACTION,status='approved',
        risk_level='YELLOW',requested_by='owner',decided_by=decided_by,decided_at=datetime.now(timezone.utc),
        reason=json.dumps({'request_digest':digest(source.content),'max_api_calls':70,'speech_reserves':reserves,'science_repair':repair},sort_keys=True))
    db.add(grant);db.flush()
    value.update(recovery_upgrade_id=str(grant.id),stage='queued',error=None,retry_at=None,resume_requested=True,
                 last_error=json.loads(state.content).get('error'))
    state.content=json.dumps(value);task.status=TaskStatus.QUEUED;db.commit()
    return task


def queue_job(db, request: WhiteboardRequest, models: WhiteboardModels, *, max_api_calls=25, visual_review=False, image_provider='openrouter', storyboard_reserves=(), science_repair=False, recovery_policy_version=0, speech_reserves=(), vision_policy_version=0):
    # New approvals are v1. Do not alter already persisted legacy requests:
    # only requests entering the queue path are upgraded.
    if request.science_policy_version == 0:
        request = request.model_copy(update={'science_policy_version': 1})
    gateway = PrivacyGateway()
    if any(gateway.sanitize_text(value) != value for value in (
        request.topic, request.call_to_action, request.source_script,
        request.background_notes, request.reference_materials,
    )):
        raise ValueError('Sensitive text is not allowed')
    if max_api_calls < required_calls(request, visual_review=visual_review, science_repair=science_repair):
        raise ValueError('The call limit is below what this video needs')
    product = db.scalar(select(Product).where(Product.id == request.product_id).with_for_update())
    if product is None:
        raise LookupError('Product not found')
    if science_repair and product.slug != OUTAGE_PILOT_SLUG:
        raise ValueError('Science correction policy is not enabled for this workspace')
    if vision_policy_version and product.slug != OUTAGE_PILOT_SLUG:
        raise ValueError('Vision recovery policy is not enabled for this workspace')
    payload = JobRequest(request=request.model_copy(update={'request_generation': True}),
                         models=models, max_api_calls=max_api_calls, visual_review=visual_review, image_provider=image_provider,
                          image_recovery=image_provider == 'claudehub', storyboard_reserves=list(storyboard_reserves), science_repair=science_repair,
                          recovery_policy_version=recovery_policy_version, speech_reserves=list(speech_reserves),
                          vision_policy_version=vision_policy_version)
    return _persist_job(db, product, payload, commit=True)


def _persist_job(db, product, payload, *, commit):
    request = payload.request
    visual_review, image_provider = payload.visual_review, payload.image_provider
    # Preserve the exact legacy serialization when this feature is not selected.
    content = payload.model_dump_json(exclude={'visual_repair_from', 'repair_source_digest',
        'repair_manifest_sha256', 'inherited_calls', 'repair_regenerate_images'} | ({'visual_review'} if not visual_review else set())
        | ({'image_provider', 'image_recovery'} if image_provider == 'openrouter' else set())
        | ({'storyboard_reserves'} if not payload.storyboard_reserves else set())
        | ({'science_repair'} if not payload.science_repair else set())
        | ({'recovery_policy_version','speech_reserves'} if not payload.recovery_policy_version else set()))
    title = 'WHITEBOARD-JOB: ' + digest(content)[:24]
    existing = db.scalar(select(Task).where(Task.product_id == product.id, Task.assigned_agent == AGENT,
                                           Task.title == title, Task.status.in_([
                                               TaskStatus.WAITING_APPROVAL, TaskStatus.QUEUED, TaskStatus.RUNNING])))
    if existing:
        return existing
    video_label = 'Анимационное видео' if request.visual_style == 'motion_lite' else 'Рисованное видео'
    task = Task(product_id=product.id, assigned_agent=AGENT, title=title, priority=50,
                status=TaskStatus.WAITING_APPROVAL, description=video_label + ': ' + request.topic)
    db.add(task); db.flush()
    source = Artifact(product_id=product.id, task_id=task.id, kind='whiteboard_request',
                      title=video_label + ': ' + request.topic[:180], content=content,
                      status=ArtifactStatus.AWAITING_APPROVAL)
    db.add(source); db.flush()
    db.add(Artifact(product_id=product.id, task_id=task.id, kind='whiteboard_job_state',
                    title='Ход генерации', content=json.dumps({'calls': 0, 'attempts_started': 0, 'stage': 'waiting_approval',
                        'error': None, 'cost_usd': None, 'cost_known': False, 'request_digest': digest(content)})))
    db.add(Approval(product_id=product.id, artifact_id=source.id, action_type=ACTION, risk_level='YELLOW',
                    status='pending', requested_by='owner', reason='sha256:' + digest(content)))
    if commit:
        db.commit()
    return task


def replace_pending_video_draft(db, product_id, task_id, *, request_digest, revise, decided_by):
    # This is a new pending request, not a rewrite of any immutable approval.
    product = db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    task = owner_task(db, product_id, task_id, lock=True)
    source, state, approval, payload = records(db, task, lock=True)
    value = json.loads(state.content)
    if (product is None or task.status != TaskStatus.WAITING_APPROVAL or approval.status != 'pending'
            or source.status != ArtifactStatus.AWAITING_APPROVAL or started_attempts(value) != 0
            or not secrets.compare_digest(request_digest, digest(source.content))
            or payload.visual_repair_from is not None or payload.image_provider != 'claudehub'):
        raise ReadinessError('approval_invalid')
    edited = revise(payload)
    if edited == payload:
        return task
    replacement = _persist_job(db, product, edited, commit=False)
    if replacement.status != TaskStatus.WAITING_APPROVAL or records(db, replacement)[2].status != 'pending':
        raise ReadinessError('approval_invalid')
    task.status = TaskStatus.CANCELLED
    approval.status = 'rejected'
    approval.decided_by = decided_by
    approval.decided_at = datetime.now(timezone.utc)
    value.update(stage='cancelled', error='cancelled', superseded_by=str(replacement.id))
    state.content = json.dumps(value)
    db.flush()
    return replacement


def owner_task(db, product_id: UUID, task_id: UUID, *, lock=False):
    statement = select(Task).where(Task.id == task_id, Task.product_id == product_id, Task.assigned_agent == AGENT)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    task = db.scalar(statement)
    if task is None:
        raise LookupError('Job not found')
    return task


def approve_job(db, product_id, task_id, *, request_digest, confirmed, decided_by):
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    task = owner_task(db, product_id, task_id, lock=True)
    source, state, approval, payload = records(db, task, lock=True)
    if not confirmed or not secrets.compare_digest(digest(source.content), request_digest):
        raise ReadinessError('approval_invalid')
    if task.status in {TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.COMPLETED} and approval.status == 'approved':
        return task
    if task.status != TaskStatus.WAITING_APPROVAL or approval.status != 'pending':
        raise ReadinessError('approval_invalid')
    approval.status = 'approved'; approval.decided_by = decided_by
    approval.decided_at = datetime.now(timezone.utc)
    source.status = ArtifactStatus.APPROVED
    value = json.loads(state.content); value.update(stage='queued', error=None)
    state.content = json.dumps(value)
    task.status = TaskStatus.QUEUED
    db.commit()
    return task


# Transient failures: a later attempt can succeed without changing the request.
# A storyboard cut off at the (now generous) output ceiling is a runaway reply: repeating the
# same request five times only bills the same failure again, so it is not resumed automatically.
RESUMABLE_ERRORS = frozenset({'generation_failed', 'interrupted', 'provider_server_error',
                              'openrouter_unavailable', 'claudehub_unavailable', 'claudehub_storyboard_unavailable', 'fish_unavailable', 'speechify_unavailable', 'science_sources_missing', 'storyboard_empty', 'storyboard_content_invalid'})
RESUME_ACTION = 'whiteboard_resume'
AUTO_RESUME_ACTION = 'whiteboard_auto_resume'
RECOVERY_UPGRADE_ACTION = 'whiteboard_recovery_v1'
# Pause before an automatic continuation, the same every time (it never grows):
# 5 minutes when the provider is down or silent (it is checked again at that rhythm),
# 30 seconds for anything else (a reply that missed our format; waiting does not help it).
PROVIDER_RESUME_DELAY = 300
# Keep checking preflight-only outages without any paid calls; after the ordinary retry
# window, slow the checks down to avoid repeated load while the provider is offline.
PROVIDER_POLL_DELAY = 1800
OTHER_RESUME_DELAY = 30
PROVIDER_EXCEPTIONS = frozenset({'ConnectError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout', 'PoolTimeout',
                                 'RemoteProtocolError', 'ReadError', 'TimeoutError', 'ProviderRequestNotSent'})


def resume_delay(code, value) -> int:
    """How long to wait before the next automatic attempt, by who caused the stop."""
    diagnostic = value.get('diagnostic') or {}
    provider = (code in ('provider_server_error', 'openrouter_unavailable', 'claudehub_unavailable', 'claudehub_storyboard_unavailable', 'fish_unavailable', 'speechify_unavailable', 'science_sources_missing')
                or diagnostic.get('exception_type') in PROVIDER_EXCEPTIONS
                or diagnostic.get('http_status') in TRANSIENT_STATUSES)
    return PROVIDER_RESUME_DELAY if provider else OTHER_RESUME_DELAY
ERROR_HISTORY_LIMIT = 50
TOP_UP_STEP = 10       # extra calls one owner confirmation may add


def legacy_grant_active(value) -> bool:
    cap = value.get('owner_chat_paid_attempt_cap')
    return isinstance(cap, dict) and cap.get('authorization') in (LEGACY_RESERVE_MARKER, LEGACY_TOPUP_MARKER)


def legacy_grant_remaining(value):
    cap = value['owner_chat_paid_attempt_cap']
    baseline = value.get('legacy_storyboard_baseline_started')
    allowed = cap.get('max_additional')
    if type(baseline) is not int or type(allowed) is not int or started_attempts(value) < baseline:
        return 0
    return max(0, allowed - (started_attempts(value) - baseline))


def call_limit(value, payload) -> int:
    """Approved limit plus owner-confirmed top-ups; never anything automatic."""
    if recovery.active(payload):
        return payload.max_api_calls  # hard non-refundable budget for all future attempts
    credits = min(IMAGE_RECOVERY_RESERVE, max(0, int(value.get('image_recovery_failures', 0)))) if image_recovery_enabled(payload) else 0
    limit = payload.max_api_calls + int(value.get('extra_calls', 0)) + credits
    if legacy_grant_active(value):
        return min(limit, 57 if value['owner_chat_paid_attempt_cap']['authorization'] == LEGACY_TOPUP_MARKER else 36)
    return limit


def started_attempts(value) -> int:
    """Conservative count for new requests. Legacy jobs lack this field."""
    counted = value.get('calls', 0)
    raw = value.get('attempts_started')
    if raw is None:
        return counted
    if type(raw) is not int or raw < 0:
        # Corrupted counters must not silently authorize paid calls.
        return MAX_API_CALLS + TOP_UP_TOTAL + IMAGE_RECOVERY_RESERVE + 1
    return max(counted, raw)


def not_sent_attempts(value) -> int:
    count = value.get('image_requests_not_sent', 0)
    recorded = value.get('attempts_started')
    return count if type(count) is int and type(recorded) is int and 0 <= count <= recorded else 0


def outage_attempts(value) -> int:
    count = value.get('provider_outage_attempts', 0)
    recorded = value.get('attempts_started')
    return count if (type(count) is int and type(recorded) is int
                     and 0 <= count <= min(OUTAGE_ATTEMPT_LIMIT, recorded - not_sent_attempts(value))) else 0


def budgeted_attempts(value) -> int:
    """Generation pool; technical outages in the pilot have a separate, bounded pool."""
    return started_attempts(value) - not_sent_attempts(value) - outage_attempts(value)


def pilot_outage_status(exc) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in OUTAGE_HTTP_STATUSES:
        return exc.response.status_code
    return None


def can_resume(task_status, value, payload) -> bool:
    if recovery.active(payload):
        return (task_status == TaskStatus.FAILED and value.get('error') in recovery.RECOVERABLE
                and (started_attempts(value)<call_limit(value,payload) or value.get('failed_stage')=='rendering')
                and (int(value.get('provider_tokens',0))<recovery.MAX_VIDEO_TOKENS or value.get('failed_stage')=='rendering')
                and int(value.get('recovery_count',0)) < recovery.MAX_RECOVERIES)
    return (task_status == TaskStatus.FAILED and value.get('error') in RESUMABLE_ERRORS | {'call_limit', 'speechify_quota', 'speechify_key_invalid', 'speechify_outcome_unknown', 'claudehub_vision_reserve_unavailable', 'claudehub_vision_unavailable'}
            and (payload.visual_repair_from is None or payload.repair_regenerate_images)
            # Rendering is local: a job stopped there needs no further paid calls.
            and ((budgeted_attempts(value) < call_limit(value, payload)
                  and (not legacy_grant_active(value) or legacy_grant_remaining(value) > 0))
                 or value.get('failed_stage') == 'rendering'))


def can_top_up(task_status, value, payload) -> bool:
    """The approved calls are spent: only the owner may add more to finish the video."""
    if recovery.active(payload):
        return False
    return (task_status == TaskStatus.FAILED and not legacy_grant_active(value)
            and value.get('error') in RESUMABLE_ERRORS | {'call_limit', 'speechify_quota', 'speechify_key_invalid', 'speechify_outcome_unknown', 'claudehub_vision_reserve_unavailable', 'claudehub_vision_unavailable'}
            and (payload.visual_repair_from is None or payload.repair_regenerate_images) and value.get('failed_stage') != 'rendering'
            and budgeted_attempts(value) >= call_limit(value, payload)
            and int(value.get('extra_calls', 0)) < TOP_UP_TOTAL)


def record_error(value, code, *, details=None, at=None) -> dict:
    """Append one failure to the job's bounded error history for later analysis."""
    entry = {'at': (at or datetime.now(timezone.utc)).isoformat(), 'stage': value.get('failed_stage'),
             'code': code, 'calls': value.get('calls', 0), **(details or {})}
    value['errors'] = (value.get('errors') or [])[-(ERROR_HISTORY_LIMIT - 1):] + [entry]
    return entry


# Some HTTP/network failures can still be billed by the provider; this historical
# counter refund does NOT prove a monetary refund. New jobs also have a separate
# non-refundable attempts_started ceiling so no response can replenish permission.
UNANSWERED_STATUSES = frozenset({429, 500, 502, 503})
UNANSWERED_EXCEPTIONS = frozenset({'ConnectError', 'ConnectTimeout'})


def refund_unanswered(value) -> int:
    """Give back the calls the provider did not answer; each failure is refunded once."""
    refunded = 0
    for entry in value.get('errors') or []:
        unanswered = (entry.get('http_status') in UNANSWERED_STATUSES
                      or entry.get('exception_type') in UNANSWERED_EXCEPTIONS)
        if unanswered and not entry.get('refunded') and value.get('calls', 0) > 0:
            entry['refunded'] = True
            value['calls'] -= 1
            refunded += 1
    return refunded


def vision_fallback_allowed(value, payload):
    return (payload.repair_regenerate_images and payload.image_provider == 'claudehub'
            and payload.models.regions == CLAUDEHUB_VISION_MODEL
            and (payload.vision_fallback or value.get('vision_fallback_on_resume') is True))


def actual_vision_model(value, payload, stage):
    key = 'critic_model' if stage == 'visual_review' else 'regions_model'
    if recovery.vision_v2(payload) and value.get(key) is not None and value[key] not in recovery.vision_models(payload):
        raise ReadinessError('approval_invalid')
    if recovery.active(payload) and value.get(key) in recovery.vision_models(payload):
        return value[key]
    if vision_fallback_allowed(value, payload) and value.get(key) == CLAUDEHUB_VISION_RESERVE:
        return CLAUDEHUB_VISION_RESERVE
    return payload.models.regions


def _retryable_visual_review(details):
    return (details.get('http_status') in TRANSIENT_STATUSES
            or details.get('exception_type') in PROVIDER_EXCEPTIONS | {'InvalidVisualReview'})


def prefers_vision_reserve(value, payload):
    return vision_fallback_allowed(value, payload) and any(
        item.get('stage') == 'visual_review' and _retryable_visual_review(item)
        and item.get('model', CLAUDEHUB_VISION_MODEL) == CLAUDEHUB_VISION_MODEL
        for item in value.get('errors') or [] if isinstance(item, dict))


def science_transport_failure(details):
    """Retry only transport/rate failures, never a factual rejection."""
    return (details.get('http_status') in TRANSIENT_STATUSES
            or details.get('exception_type') in PROVIDER_EXCEPTIONS)


def science_review_model(value, payload):
    """Reuse the approved structured-text model as the fact-check reserve.

    A legacy failure lacks a model field because it could only use regions.
    Stay on the selected reserve during the same recovery; a different-stage
    failure must not change the cause or the checkpoint identity.
    """
    if recovery.active(payload):
        return recovery.select_reviewer(payload,value,effective_storyboard_model(value,payload),'science') or payload.models.regions
    primary, reserve = payload.models.regions, effective_storyboard_model(value, payload)
    if primary == reserve:
        return primary
    for item in reversed(value.get('errors') or []):
        if item.get('stage') == 'science_review' and science_transport_failure(item):
            return reserve
    return primary


def effective_storyboard_model(value, payload):
    active = value.get('active_storyboard_model')
    if active is not None and active not in payload.storyboard_reserves:
        raise ReadinessError('approval_invalid')
    return active or payload.models.storyboard


def effective_storyboard_models(value, payload):
    return payload.models.model_copy(update={'storyboard': effective_storyboard_model(value, payload)})


def storyboard_retry_model(value, payload):
    """Two gateway failures per approved model, then forward only.

    Unknown delivery, authentication, payment and invalid output must not
    trigger another automatic paid attempt or a model substitution.
    """
    if not payload.storyboard_reserves or value.get('failed_stage') != 'storyboard':
        return None
    status = (value.get('diagnostic') or {}).get('http_status')
    if status not in {502, 503, 504, 404}:
        return None
    chain = [payload.models.storyboard, *payload.storyboard_reserves]
    current = effective_storyboard_model(value, payload)
    failures = sum(item.get('stage') == 'storyboard' and item.get('model') == current
                   and item.get('http_status') in {502, 503, 504, 404}
                   for item in value.get('errors') or [])
    if status != 404 and failures < 2:
        return current
    index = chain.index(current) + 1
    return chain[index] if index < len(chain) else None


def schedule_auto_resume(db, task, source, value, payload, code, *, attempts, now=None) -> bool:
    """Requeue a transient failure after a short fixed pause, inside the approved call limit.

    No extra money is approved here: continuation spends only calls the owner
    already confirmed, completed stages are reused, and every automatic attempt
    is recorded as its own policy Approval row.
    """
    if recovery.active(payload):
        if value.get('failed_stage')!='rendering' and (started_attempts(value)>=call_limit(value,payload) or int(value.get('provider_tokens',0))>=recovery.MAX_VIDEO_TOKENS):
            value['recovery_block_reason']='global_limit'
            return False
        decision = recovery.decide(payload,value,code,now=now)
        if decision is None:
            value['recovery_block_reason']='paths_exhausted'
            return False
        value.pop('recovery_block_reason',None)
        at, strategy = decision
        now = now or datetime.now(timezone.utc)
        db.add(Approval(product_id=task.product_id, artifact_id=source.id, action_type=AUTO_RESUME_ACTION,
            risk_level='YELLOW', status='approved', requested_by='policy', decided_by='policy:recovery_v1',
            decided_at=now, reason=f'{strategy}; {code}; {started_attempts(value)}/{call_limit(value,payload)}'))
        value.update(stage='retry_wait',error=None,last_error=code,resume_requested=True,retry_at=at.isoformat())
        task.status=TaskStatus.QUEUED
        return True
    if value.get('failed_stage') in {'science_correction', 'science_correction_reserve', 'science_corrected_review'}:
        return False  # A possibly billed correction/recheck is never repeated automatically.
    if (value.get('failed_stage') == 'science_review'
            and (value.get('diagnostic') or {}).get('exception_type') == 'ValidationError'):
        # Another identical paid request cannot repair the response parser.
        return False
    if value.get('failed_stage') == 'science_review' and science_transport_failure(value.get('diagnostic') or {}):
        # The primary already failed. One actual attempt on the reserve is
        # useful; repeating the same request there (or with no reserve) is not.
        primary, reserve = payload.models.regions, effective_storyboard_model(value, payload)
        if primary == reserve or value['diagnostic'].get('model') == reserve:
            return False
    if value.get('failed_stage') == 'visual_review' and payload.image_provider == 'claudehub':
        # Do not keep charging attempts for identical vision failures. Only a
        # transient/invalid primary response may continue once, on an approved reserve.
        if (not prefers_vision_reserve(value, payload)
                or actual_vision_model(value, payload, 'visual_review') != CLAUDEHUB_VISION_MODEL
                or not _retryable_visual_review(value.get('diagnostic') or {})):
            return False
    if ((value.get('diagnostic') or {}).get('exception_type') == 'ProviderRequestNotSent'
            and int(value.get('image_requests_not_sent_streak', 0)) >= MAX_UNSENT_IMAGE_STREAK):
        return False
    if legacy_grant_active(value) and legacy_grant_remaining(value) == 0 and value.get('failed_stage') != 'rendering':
        return False
    if image_recovery_enabled(payload):
        decision = schedule_image_recovery(value, payload, code, now=now)
        if decision is not None:
            if not (budgeted_attempts(value) < call_limit(value, payload) or decision.preflight_only):
                return False
            now = now or datetime.now(timezone.utc)
            db.add(Approval(product_id=task.product_id, artifact_id=source.id, action_type=AUTO_RESUME_ACTION,
                            risk_level='YELLOW', status='approved', requested_by='policy', decided_by='policy:image_recovery',
                            decided_at=now, reason=f'image recovery: {code}; model {effective_image_model(value, payload)}; next {decision.at.isoformat()}'))
            value.update(stage='retry_wait', error=None, last_error=code, resume_requested=True,
                         retry_at=decision.at.isoformat())
            task.status = TaskStatus.QUEUED
            return True
    if not attempts:
        return False
    if code == 'storyboard_content_invalid' and (value.get('failed_stage') != 'storyboard' or not payload.storyboard_reserves):
        return False
    used = int(value.get('auto_resumes', 0))
    next_storyboard = None
    if value.get('failed_stage') == 'storyboard' and getattr(payload, 'storyboard_reserves', ()):
        if code == 'storyboard_content_invalid':
            # Only a returned, locally rejected protected draft permits one
            # forward-only alternate. Never retry an unknown billing outcome.
            latest = db.scalar(select(AgentRun).where(AgentRun.task_id == task.id,
                AgentRun.agent_name == 'whiteboard_storyboard').order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))
            returned = latest is not None and latest.status == 'completed' and any(
                isinstance(e, dict) and e.get('kind') == 'whiteboard_provider_attempt' and e.get('http_status') == 200
                for e in (latest.output_references or []))
            if (not payload.request.content_guard_version or not returned or value.get('content_storyboard_reserve_used')
                    or sum(e.get('code') == code for e in value.get('errors') or []) != 1):
                return False
            chain = [payload.models.storyboard, *payload.storyboard_reserves]
            index = chain.index(effective_storyboard_model(value, payload)) + 1
            next_storyboard = chain[index] if index < len(chain) else None
        else:
            next_storyboard = storyboard_retry_model(value, payload)
        remaining = call_limit(value, payload) - budgeted_attempts(value)
        if legacy_grant_active(value):
            remaining = min(remaining, legacy_grant_remaining(value))
        owner_workspace = db.get(Product, task.product_id)
        preserve_visual = legacy_grant_active(value) or (owner_workspace is not None and owner_workspace.slug == OUTAGE_PILOT_SLUG)
        minimum = required_calls(payload.request, visual_review=payload.visual_review if preserve_visual else False,
                                 science_repair=payload.science_repair)
        if next_storyboard is None or remaining < minimum:
            return False
    limit = min(attempts, 3) if code == 'science_sources_missing' else attempts
    # Preflight only checks connectivity/catalogues. No paid call has begun on this
    # attempt, so a prolonged outage must not require an operator to click Resume.
    provider_wait = (value.get('failed_stage') == 'preflight'
                     and code in {'openrouter_unavailable', 'claudehub_unavailable', 'claudehub_storyboard_unavailable', 'fish_unavailable', 'speechify_unavailable'})
    pilot_gateway_failure = ((value.get('diagnostic') or {}).get('http_status') in OUTAGE_HTTP_STATUSES
                             and outage_attempts(value) > 0)
    if (pilot_gateway_failure and outage_attempts(value) >= OUTAGE_ATTEMPT_LIMIT
            and not (next_storyboard and legacy_grant_active(value))):
        # Never roll a prolonged outage over into the normal reserve by
        # automatically scheduling another ambiguous billable request.
        return False
    pilot_wait = pilot_gateway_failure
    if (code not in RESUMABLE_ERRORS or (used >= limit and not (provider_wait or pilot_wait))
            or (payload.visual_repair_from is not None and not payload.repair_regenerate_images)
            or not (budgeted_attempts(value) < call_limit(value, payload) or provider_wait
                    or value.get('failed_stage') == 'rendering')):
        return False
    now = now or datetime.now(timezone.utc)
    delay = PROVIDER_POLL_DELAY if provider_wait and used >= limit else resume_delay(code, value)
    if next_storyboard and next_storyboard != effective_storyboard_model(value, payload):
        value['active_storyboard_model'] = next_storyboard
        if code == 'storyboard_content_invalid':
            value['content_storyboard_reserve_used'] = True
    db.add(Approval(product_id=task.product_id, artifact_id=source.id, action_type=AUTO_RESUME_ACTION,
                    risk_level='YELLOW', status='approved', requested_by='policy', decided_by='policy:auto_resume',
                    decided_at=now, reason=f'auto resume {used + 1}/{limit} after {code} at {value.get("failed_stage")}; '
                                           f'calls {value.get("calls", 0)}/{call_limit(value, payload)}; delay {delay}s'
                                           + (f'; storyboard model {next_storyboard}' if next_storyboard else '')))
    value.update(stage='retry_wait', error=None, last_error=code, resume_requested=True,
                 auto_resumes=used + 1, auto_resume_limit=limit,
                 retry_at=(now + timedelta(seconds=delay)).isoformat())
    task.status = TaskStatus.QUEUED
    return True


def retry_due(value, now=None) -> bool:
    at = value.get('retry_at')
    if not at:
        return True
    try:
        return datetime.fromisoformat(at) <= (now or datetime.now(timezone.utc))
    except (TypeError, ValueError):
        return True


def resume_job(db, product_id, task_id, *, confirmed, decided_by, extra_calls=0):
    """Owner-confirmed continuation of a failed job.

    Completed checkpoints are reused; only the failed and remaining stages are
    called again. When the approved calls are spent the owner may add up to
    TOP_UP_STEP more in the same audited confirmation.
    """
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    task = owner_task(db, product_id, task_id, lock=True)
    source, state, approval, payload = records(db, task, lock=True)
    value = json.loads(state.content)
    refund_unanswered(value)
    extra = int(extra_calls or 0)
    if extra and (not 0 < extra <= TOP_UP_STEP or int(value.get('extra_calls', 0)) + extra > TOP_UP_TOTAL
                  or not can_top_up(task.status, value, payload)):
        raise ReadinessError('approval_invalid')
    proposed = {**value, 'extra_calls': int(value.get('extra_calls', 0)) + extra}
    if (payload.repair_regenerate_images and decided_by and payload.image_provider == 'claudehub'
            and payload.models.regions == CLAUDEHUB_VISION_MODEL):
        proposed['vision_fallback_on_resume'] = True
    if not confirmed or approval.status != 'approved' or not can_resume(task.status, proposed, payload):
        raise ReadinessError('approval_invalid')
    if recovery.active(payload):
        decision = recovery.decide(payload,proposed,value.get('error'))
        if decision is None and not recovery.manual_plan(proposed):
            raise ReadinessError('recovery_exhausted')
    db.add(Approval(product_id=product_id, artifact_id=source.id, action_type=RESUME_ACTION, risk_level='YELLOW',
                    status='approved', requested_by='owner', decided_by=decided_by,
                    decided_at=datetime.now(timezone.utc),
                    reason=f'resume after {value["error"]} at {value.get("failed_stage")}; '
                           f'calls {value["calls"]}/{payload.max_api_calls}' + (f'; +{extra} calls' if extra else '')))
    proposed.pop('recovery_block_reason',None)
    proposed.update(stage='queued', error=None, failed_stage=None, diagnostic=None, retry_at=None,
                    resume_requested=True, resumes=value.get('resumes', 0) + 1,
                    # A fresh owner decision gives a fresh series of automatic attempts.
                    auto_resumes=0)
    state.content = json.dumps(proposed)
    task.status = TaskStatus.QUEUED
    db.commit()
    return task


FISH_RESUME_ACTION = 'whiteboard_resume_fish'


def can_switch_to_fish(task_status, value, payload):
    if recovery.active(payload):
        return False
    return (task_status in {TaskStatus.FAILED, TaskStatus.QUEUED}
            and (task_status == TaskStatus.FAILED or value.get('stage') == 'retry_wait')
            and not value.get('fish_resume')
            and not speech_on_fish(payload.models)
            and payload.visual_repair_from is None
            and payload.image_provider == 'claudehub'
            and payload.models.image in CLAUDEHUB_IMAGE_MODELS
            and regions_on_claudehub(payload.models)
            and budgeted_attempts(value) < call_limit(value, payload))


def effective_speech(db, task, source, value, payload):
    if recovery.active(payload) and value.get('recovery_speech_model'):
        model = value['recovery_speech_model']
        if model==payload.models.speech:
            return model,payload.request.voice
        reserve = next((r for r in payload.speech_reserves if r.model == model),None)
        if reserve is None:
            raise ReadinessError('approval_invalid')
        return reserve.model,reserve.voice
    grant_data = value.get('fish_resume')
    if grant_data is None:
        return payload.models.speech, payload.request.voice
    try:
        voice = grant_data['voice']
        grant = db.get(Approval, UUID(grant_data['approval_id']))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ReadinessError('approval_invalid') from None
    if (not isinstance(voice, str) or len(voice) > 80 or not voice
            or grant is None or grant.status != 'approved'
            or grant.product_id != task.product_id or grant.artifact_id != source.id
            or grant.action_type != FISH_RESUME_ACTION
            or grant.reason != f'sha256:{digest(source.content)};fish:{voice}'
            or payload.visual_repair_from is not None):
        raise ReadinessError('approval_invalid')
    return FISH_SPEECH_MODEL, voice


def resume_with_fish(db, product_id, task_id, *, confirmed, request_digest, decided_by, settings):
    if not confirmed or not settings.fish_api_key:
        raise ReadinessError('approval_invalid')
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    task = owner_task(db, product_id, task_id, lock=True)
    source, state, approval, payload = records(db, task, lock=True)
    value = json.loads(state.content)
    if (approval.status != 'approved' or not secrets.compare_digest(digest(source.content), request_digest)
            or not can_switch_to_fish(task.status, value, payload)):
        raise ReadinessError('approval_invalid')
    voice = settings.fish_voice_id or 'default'
    import re
    if voice != 'default' and not re.fullmatch(r'[0-9a-fA-F]{32}', voice):
        raise ReadinessError('configuration_missing')
    grant = Approval(product_id=product_id, artifact_id=source.id, action_type=FISH_RESUME_ACTION,
                     risk_level='YELLOW', status='approved', requested_by='owner', decided_by=decided_by,
                     decided_at=datetime.now(timezone.utc), reason=f'sha256:{digest(source.content)};fish:{voice}')
    db.add(grant); db.flush()
    value.update(fish_resume={'approval_id': str(grant.id), 'voice': voice}, stage='queued',
                 error=None, failed_stage=None, diagnostic=None, retry_at=None,
                 resume_requested=True, auto_resumes=0)
    state.content = json.dumps(value)
    task.status = TaskStatus.QUEUED
    db.commit()
    return task


def cancel_job(db, product_id, task_id):
    task = owner_task(db, product_id, task_id, lock=True)
    if task.status not in {TaskStatus.WAITING_APPROVAL, TaskStatus.QUEUED, TaskStatus.RUNNING}:
        return task
    _, state, approval, _ = records(db, task, lock=True)
    task.status = TaskStatus.CANCELLED
    if approval.status == 'pending':
        approval.status = 'rejected'; approval.decided_at = datetime.now(timezone.utc)
    value = json.loads(state.content); value.update(stage='cancelled', error='cancelled')
    state.content = json.dumps(value)
    db.commit()
    return task


def job_directory(root: Path, product_id: UUID, task_id: UUID) -> Path:
    root = Path(root).absolute()
    result = root / '_whiteboard' / str(UUID(str(product_id))) / str(UUID(str(task_id)))
    for part in (result, *result.parents):
        if part.is_symlink():
            raise ValueError('Symlink storage rejected')
    return result


class CallLedger:
    def __init__(self, session_factory, product_id, task_id):
        self.session_factory, self.product_id, self.task_id = session_factory, product_id, task_id

    def begin(self, stage, *, minimum_remaining=1, check_only=False, scene_index=None,
              storyboard_scene_count=None):
        with self.session_factory() as db:
            task = owner_task(db, self.product_id, self.task_id, lock=True)
            source, state, approval, payload = records(db, task, lock=True)
            if task.status == TaskStatus.CANCELLED:
                raise ReadinessError('cancelled')
            if task.status != TaskStatus.RUNNING or approval.status != 'approved' or source.status != ArtifactStatus.APPROVED:
                raise ReadinessError('approval_invalid')
            value = json.loads(state.content)
            if stage == 'visual_decision_recovery':
                if not payload.repair_regenerate_images or not 1 <= minimum_remaining <= payload.request.scenes + 1:
                    raise ReadinessError('approval_invalid')
                if db.scalar(select(AgentRun.id).where(AgentRun.task_id == task.id,
                        AgentRun.agent_name == 'whiteboard_visual_decision_recovery').limit(1)) is not None:
                    # An interrupted stage may already have incurred a charge.
                    raise ReadinessError('visual_decision_recovery_used')
            elif minimum_remaining != 1 or check_only:
                raise ReadinessError('approval_invalid')
            if scene_index is not None and stage != 'image_revision':
                raise ReadinessError('approval_invalid')
            if storyboard_scene_count is not None and stage != 'storyboard_quality':
                raise ReadinessError('approval_invalid')
            revision_attempts = None
            if stage in {'science_correction', 'science_correction_reserve', 'science_corrected_review'}:
                if not payload.science_repair or not requires_science_review(payload.request) or payload.visual_repair_from is not None:
                    raise ReadinessError('approval_invalid')
                if db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.task_id == task.id,
                        AgentRun.agent_name == 'whiteboard_' + stage)) >= (3 if recovery.active(payload) else 1):
                    raise ReadinessError('science_repair_used')
                if stage == 'science_correction_reserve':
                    first = db.scalar(select(AgentRun).where(AgentRun.task_id == task.id,
                        AgentRun.agent_name == 'whiteboard_science_correction'))
                    if (not payload.request.content_guard_version or first is None or first.status != 'completed'
                            or not any(isinstance(e, dict) and e.get('kind') == 'whiteboard_provider_attempt' and e.get('http_status') == 200
                                       for e in (first.output_references or []))
                            or (recovery.correction_author_reserve(payload,value,effective_storyboard_model(value,payload)) if recovery.active(payload) else science_correction_reserve_model(effective_storyboard_models(value, payload), payload.storyboard_reserves)) is None):
                        raise ReadinessError('approval_invalid')
                minimum_remaining = required_calls(payload.request, visual_review=payload.visual_review) - int(bool(payload.request.quality_policy_version))
                if stage == 'science_corrected_review':
                    minimum_remaining -= 1
            if stage == 'storyboard_quality':
                if not payload.request.quality_policy_version or payload.visual_repair_from is not None:
                    raise ReadinessError('approval_invalid')
                if db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.task_id == task.id,
                        AgentRun.agent_name == 'whiteboard_storyboard_quality')) >= (3 if recovery.active(payload) else 1):
                    raise ReadinessError('storyboard_quality_used')
                # Preserve the remaining approved production budget before starting an advisory call.
                minimum_remaining = required_calls(payload.request, visual_review=False) - 1
                if payload.request.duration_seconds == 'auto' and storyboard_scene_count is not None:
                    if (type(storyboard_scene_count) is not int
                            or not payload.request.accepts_scene_count(storyboard_scene_count)):
                        raise ReadinessError('approval_invalid')
                    # The editor may only reduce this validated draft. Each absent scene saves
                    # one image, one region plan and two speech calls; retain CTA and science reserves.
                    minimum_remaining -= 4 * (payload.request.scenes - storyboard_scene_count)
            if stage in {'visual_review', 'visual_decision', 'image_revision'} and payload.visual_repair_from is None:
                # The optional critique/redraw cannot spend the reserved region and speech calls.
                # For older simple-video replies with extra beats, reserve their actual media budget.
                base_remaining = 3 * payload.request.scenes + int(payload.request.cta_position != 'off')
                recorded_remaining = value.get('advisory_media_calls_remaining', base_remaining)
                if type(recorded_remaining) is not int or not 0 <= recorded_remaining <= 7 * payload.request.scenes:
                    raise ReadinessError('approval_invalid')
                minimum_remaining = 1 + recorded_remaining
                if stage == 'image_revision':
                    if type(scene_index) is not int or not 0 <= scene_index < payload.request.scenes:
                        raise ReadinessError('approval_invalid')
                    revision_attempts = value.get('advisory_revision_attempts', [])
                    if not isinstance(revision_attempts, list) or any(type(i) is not int or not 0 <= i < payload.request.scenes for i in revision_attempts):
                        raise ReadinessError('approval_invalid')
                    if revision_attempts.count(scene_index) >= (3 if recovery.active(payload) else 1):
                        raise ReadinessError('visual_advisory_used')
                if stage in {'visual_review', 'visual_decision'} and db.scalar(
                    select(func.count()).select_from(AgentRun).where(AgentRun.task_id == task.id,
                        AgentRun.agent_name == 'whiteboard_' + stage)) >= ((recovery.MAX_VISION_RECOVERIES if stage=='visual_review' else 3) if recovery.active(payload) else 1):
                    raise ReadinessError('visual_advisory_used')
            if stage == 'visual_recheck':
                if value.get('recovery_visual_critic_model') is not None and value['recovery_visual_critic_model'] not in recovery.vision_models(payload):
                    raise ReadinessError('approval_invalid')
                if recovery.vision_v2(payload) and (value.get('recovery_visual_critic_model') is None
                        or value.get('recovery_visual_critic_model') == value.get('critic_model')):
                    raise ReadinessError('approval_invalid')
                if not recovery.active(payload) or not payload.visual_review or payload.visual_repair_from is not None:
                    raise ReadinessError('approval_invalid')
                if db.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.task_id==task.id,AgentRun.agent_name=='whiteboard_visual_recheck'))>=recovery.MAX_VISION_RECOVERIES:
                    raise ReadinessError('visual_advisory_used')
                minimum_remaining=1+int(value.get('advisory_media_calls_remaining',3*payload.request.scenes+1))
            if recovery.active(payload):
                if int(value.get('provider_tokens',0)) >= recovery.MAX_VIDEO_TOKENS:
                    raise ReadinessError('token_limit')
                if call_limit(value,payload) - started_attempts(value) < minimum_remaining:
                    raise ReadinessError('call_limit')
            if call_limit(value, payload) - budgeted_attempts(value) < minimum_remaining:
                raise ReadinessError('call_limit')
            # Optional owner-authorized hard ceiling on the number of *begun*
            # provider calls, not the refundable billing ledger. HTTP 502,
            # timeouts or a crashed worker cannot replenish this allowance.
            # Only a specifically approved rescue job receives this state key.
            attempt_cap = value.get('owner_chat_paid_attempt_cap')
            if attempt_cap is not None:
                if (not isinstance(attempt_cap, dict) or
                        type(attempt_cap.get('baseline_runs')) is not int or
                        type(attempt_cap.get('max_additional')) is not int or
                        not 0 <= attempt_cap['baseline_runs'] or
                        not 1 <= attempt_cap['max_additional'] <= MAX_API_CALLS):
                    raise ReadinessError('approval_invalid')
                try:
                    grant_id = UUID(str(attempt_cap.get('approval_id')))
                except (TypeError, ValueError) as exc:
                    raise ReadinessError('approval_invalid') from exc
                grant = db.get(Approval, grant_id)
                if (grant is None or grant.status != 'approved'
                        or grant.action_type != RESUME_ACTION
                        or grant.product_id != task.product_id
                        or grant.artifact_id != source.id
                        or grant.decided_by != attempt_cap.get('authorization')):
                    raise ReadinessError('approval_invalid')
                total_begun = db.scalar(select(func.count()).select_from(AgentRun).where(
                    AgentRun.task_id == task.id))
                if total_begun < attempt_cap['baseline_runs']:
                    raise ReadinessError('approval_invalid')
                if attempt_cap['max_additional'] - (total_begun - attempt_cap['baseline_runs']) < minimum_remaining:
                    raise ReadinessError('call_limit')
            if check_only:
                return None
            model_stage = {'storyboard_quality': 'storyboard', 'visual_review': 'regions', 'visual_recheck':'regions', 'visual_decision': 'storyboard',
                           'visual_decision_recovery': 'storyboard', 'image_revision': 'image',
                           'science_review': 'regions', 'science_correction': 'storyboard', 'science_correction_reserve': 'storyboard', 'science_corrected_review': 'regions'}.get(stage, stage)
            speech_model, _ = effective_speech(db, task, source, value, payload)
            provider_name = ('speechify' if model_stage == 'speech' and speech_model == 'speechify/simba-3.5'
                             else 'fish_audio' if model_stage == 'speech' and speech_model == FISH_SPEECH_MODEL
                             else 'openrouter' if model_stage == 'speech'
                             else 'configured_text' if model_stage == 'storyboard' or stage in {'science_review', 'science_corrected_review'}
                             else payload.image_provider if model_stage == 'image'
                             else 'claudehub' if regions_on_claudehub(payload.models) else 'openrouter')
            run = AgentRun(task_id=task.id, agent_name='whiteboard_' + stage,
                           provider=provider_name,
                           model=(effective_image_model(value, payload) if model_stage == 'image' else
                                  speech_model if model_stage == 'speech' else
                                  (recovery.select_reviewer(payload,value,effective_storyboard_model(value,payload),'quality') if recovery.active(payload) else storyboard_quality_model(effective_storyboard_models(value, payload), payload.request.quality_policy_version)) if stage == 'storyboard_quality' else
                                  science_review_model(value, payload) if stage == 'science_review' else
                                  (recovery.select_reviewer(payload,value,effective_storyboard_model(value,payload),'science_recheck') if recovery.active(payload) else science_recheck_model(effective_storyboard_models(value, payload))) if stage == 'science_corrected_review' else
                                  (recovery.correction_author_reserve(payload,value,effective_storyboard_model(value,payload)) if recovery.active(payload) else science_correction_reserve_model(effective_storyboard_models(value, payload), payload.storyboard_reserves)) if stage == 'science_correction_reserve' else
                                  value.get('recovery_visual_critic_model') if stage == 'visual_recheck' else
                                  actual_vision_model(value, payload, stage) if stage in {'regions', 'visual_review'} else
                                  value.get('recovery_visual_author_model',effective_storyboard_model(value,payload)) if stage=='visual_decision' and recovery.active(payload) else
                                  effective_storyboard_model(value, payload) if model_stage == 'storyboard' else
                                  getattr(payload.models, model_stage)), status='running',
                           started_at=datetime.now(timezone.utc), input_references=[str(source.id)])
            db.add(run); db.flush()
            if revision_attempts is not None:
                value['advisory_revision_attempts'] = [*revision_attempts, scene_index]
            if 'attempts_started' in value:
                value['attempts_started'] += 1  # Never decremented on HTTP 502.
            if stage == 'science_review':
                value['science_review_model'] = run.model
            task.updated_at=datetime.now(timezone.utc)
            value.update(calls=value['calls'] + 1, stage=stage, error=None,
                         last_call_started_at=datetime.now(timezone.utc).isoformat())
            state.content = json.dumps(value)
            db.commit()
            return run.id

    def finish(self, run_id, *, error=None, not_sent=False, outage_status=None, trace=()):
        with self.session_factory() as db:
            task = owner_task(db, self.product_id, self.task_id, lock=True)
            run = db.scalar(select(AgentRun).where(AgentRun.id == run_id,
                                                   AgentRun.task_id == task.id).with_for_update())
            if run is None or run.status != 'running':
                return  # Do not release twice or overwrite a terminated attempt.
            if run.agent_name in {'whiteboard_image', 'whiteboard_image_revision'}:
                _, state, _, payload = records(db, task, lock=True)
                value = json.loads(state.content)
                if not_sent and run.provider == 'claudehub' and type(value.get('attempts_started')) is int:
                    count = not_sent_attempts(value)
                    if count < value['attempts_started']:
                        value['image_requests_not_sent'] = count + 1
                        value['image_requests_not_sent_streak'] = int(value.get('image_requests_not_sent_streak', 0)) + 1
                        state.content = json.dumps(value)
                elif not error:
                    value.pop('image_requests_not_sent_streak', None)
                    if image_recovery_enabled(payload) and run.model == payload.models.image:
                        value.pop('image_outage_since', None)
                    state.content = json.dumps(value)
            if error and not not_sent and outage_status in OUTAGE_HTTP_STATUSES:
                # The locked run is finalized once. Do not double-credit the
                # legacy, explicitly approved extended image recovery pool.
                product = db.get(Product, task.product_id)
                if product is not None and product.slug == OUTAGE_PILOT_SLUG:
                    _, state, _, payload = records(db, task, lock=True)
                    value = json.loads(state.content)
                    expanded_image = (run.agent_name in {'whiteboard_image', 'whiteboard_image_revision'}
                                      and image_recovery_enabled(payload))
                    recorded = value.get('attempts_started')
                    count = outage_attempts(value)
                    if (not recovery.active(payload) and not expanded_image and value.get('owner_chat_paid_attempt_cap') is None
                            and type(recorded) is int
                            and count < min(OUTAGE_ATTEMPT_LIMIT, recorded - not_sent_attempts(value))):
                        value['provider_outage_attempts'] = count + 1
                        state.content = json.dumps(value)
                        error = f'provider_outage_billing_unknown:{outage_status}'
            if trace:
                _, state, _, payload = records(db,task,lock=True)
                if recovery.active(payload):
                    value=json.loads(state.content)
                    value['provider_tokens']=int(value.get('provider_tokens',0)) + sum(int(e.get('total_tokens',0)) for e in trace if type(e.get('total_tokens')) is int and e['total_tokens']>=0)
                    state.content=json.dumps(value)
                run.output_references = [*(run.output_references or []), *trace]
            run.status = 'failed' if error else 'completed'
            run.error = error
            run.finished_at = datetime.now(timezone.utc)
            db.commit()


class GuardedStage:
    def __init__(self, provider, stage, ledger):
        self.provider, self.stage, self.ledger = provider, stage, ledger

    def ensure_recovery_available(self, minimum_remaining):
        if self.stage != 'visual_decision_recovery':
            raise ReadinessError('approval_invalid')
        self.ledger.begin(self.stage, minimum_remaining=minimum_remaining, check_only=True)

    def __getattr__(self, name):
        method = getattr(self.provider, name)
        async def guarded(*args, **kwargs):
            if self.stage == 'visual_decision_recovery':
                run_id = self.ledger.begin(self.stage, minimum_remaining=kwargs.pop('_minimum_remaining'))
            elif self.stage == 'storyboard_quality' and name == 'review':
                draft = args[0] if args else kwargs.get('storyboard')
                run_id = self.ledger.begin(self.stage, storyboard_scene_count=len(draft.scenes))
            elif self.stage == 'image_revision' and name == 'revise':
                corrections = args[2] if len(args) > 2 else kwargs.get('corrections', ())
                indices = {item.scene_index for item in corrections}
                if len(indices) != 1:
                    raise ReadinessError('approval_invalid')
                run_id = self.ledger.begin(self.stage, scene_index=next(iter(indices)))
            else:
                run_id = self.ledger.begin(self.stage)
            trace = []
            scope = provider_attempts.set(trace)
            try:
                # Existing adapter timeouts remain in place. The outer deadline
                # also prevents a stalled provider from holding the worker forever.
                if self.stage in {'image','image_revision'}:
                    deadline=660
                elif self.stage in {'speech','regions','visual_review','visual_recheck'}:
                    deadline=360
                else:
                    deadline=360
                import asyncio
                async with asyncio.timeout(deadline):
                    result = await method(*args, **kwargs)
            except BaseException as exc:
                # Keep the exception type so a timeout is distinguishable from a refusal.
                not_sent = isinstance(exc, ProviderRequestNotSent)
                self.ledger.finish(run_id, error=('provider_request_not_sent' if not_sent
                                                 else f'provider_call_failed_billing_unknown:{type(exc).__name__}'),
                                   not_sent=not_sent, outage_status=pilot_outage_status(exc), trace=trace)
                raise
            finally:
                provider_attempts.reset(scope)
            self.ledger.finish(run_id, trace=trace)
            return result
        return guarded
