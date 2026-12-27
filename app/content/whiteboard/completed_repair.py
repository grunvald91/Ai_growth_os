"""Scoped owner-approved replacement of the single historical defective video.

The original task remains completed and downloadable while a guarded candidate
is produced.  This operator never queues another task.  A separate, hash-bound
publication phase exchanges directories only after independent human/agent QA.
All provider attempts are append-only AgentRun rows tied to the dedicated grant.
"""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Product, Task, TaskStatus
from .checkpoints import CheckpointStore, _Lock
from .contracts import cta_location, factual_beats
from .adapters import closing_beat
from .shorts import blocking_story_issues
from .jobs import (AGENT, LEGACY_START, LEGACY_CUTOFF, LEGACY_TOPUP_MARKER,
    LEGACY_SCIENCE_REPAIR_MARKER, RESUME_ACTION, JobRequest, GuardedStage, digest,
    effective_image_model, effective_speech, effective_storyboard_model, job_directory,
    legacy_grant_remaining, owner_task, records, required_calls)
from .motion_direction import MotionStoryboard
from .runtime import ReadinessError, preflight, science_recheck_model, scoped_settings, speech_on_fish
from .science import ScienceSources, deicing_reference_anchors
from .completed_repair_v4 import MARKER_V4, DIR_NAME_V4

MARKER = "owner-chat-completed-content-repair-20261227-v1"
DIR_NAME = "completed-content-repair-v1"
MARKER_V2 = "owner-chat-completed-content-repair-20261227-v2"
DIR_NAME_V2 = "completed-content-repair-v2"
MARKER_V3 = "owner-chat-completed-content-repair-20261227-v3"
DIR_NAME_V3 = "completed-content-repair-v3"
FAILED_REVIEWER = "gemini-flash-3.8"
RESERVE_REVIEWER = "grok-4.7"
OPTIONAL_AUTHOR = "claude-sonnet-5-5"
ORIGINAL_ROLES = ("HOOK", "QUESTION", "CLUE", "MECHANISM", "REVEAL", "PAYOFF")
REPAIRED_ROLES = ("HOOK", "QUESTION", "CLUE", "MECHANISM", "MECHANISM", "CLUE",
                  "MECHANISM", "REVEAL", "PAYOFF", "PAYOFF")
CAP = 36
EXPECTED_OLD_MP4_BYTES = 618504
RUN_PREFIX = "whiteboard_completed_repair_"
OUTPUT_NAMES = ("video.mp4", "video.srt", "video.png", "video.json")
STAGE_LIMITS = {"science_review": 1, "science_correction": 1, "science_correction_reserve": 1, "science_corrected_review": 1,
                "image": 5, "regions": 5, "speech": 11, "visual_review": 1,
                "visual_decision": 1, "image_revision": 5}


def _json(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(path, *, limit=100_000_000):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ReadinessError("repair_source_invalid")
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def output_hashes(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ReadinessError("repair_source_invalid")
    return {name: _sha(directory / name) for name in OUTPUT_NAMES}


def _write_once(path, value):
    if path.is_symlink():
        raise ReadinessError("repair_source_invalid")
    data = _json(value).encode()
    if path.exists():
        if path.read_bytes() != data:
            raise ReadinessError("repair_source_invalid")
        return
    temporary = path.parent / (".repair-" + uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)  # Never replace an existing intent.
        _sync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exchange_output(left, right):
    """Atomically exchange two real directories on Linux, never a partial file set."""
    if any(p.is_symlink() or not p.is_dir() for p in (left, right)):
        raise ReadinessError("repair_source_invalid")
    if left.stat().st_dev != right.stat().st_dev:
        raise ReadinessError("repair_source_invalid")
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise ReadinessError("repair_source_invalid")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(left), -100, os.fsencode(right), 2) != 0:
        raise OSError(ctypes.get_errno(), "repair directory exchange failed")
    _sync_dir(left.parent)
    if right.parent != left.parent:
        _sync_dir(right.parent)


def _selected(db):
    product = db.scalar(select(Product).where(Product.slug == "servgo"))
    if product is None:
        raise ReadinessError("repair_source_invalid")
    rows = list(db.scalars(select(Task.id).where(
        Task.product_id == product.id, Task.assigned_agent == AGENT,
        Task.created_at >= LEGACY_START, Task.created_at <= LEGACY_CUTOFF
    ).order_by(Task.created_at.desc(), Task.id.desc()).limit(2)))
    if len(rows) != 2:
        raise ReadinessError("repair_source_invalid")
    return product.id, rows[0]


def _scope(db, product_id, task_id, *, lock=False):
    if _selected(db) != (product_id, task_id):
        raise ReadinessError("repair_source_invalid")
    task = owner_task(db, product_id, task_id, lock=lock)
    source, state, approval, payload = records(db, task, lock=lock)
    value = json.loads(state.content)
    if (task.status != TaskStatus.COMPLETED or approval.status != "approved"
            or source.status != ArtifactStatus.APPROVED
            or (value.get("owner_chat_paid_attempt_cap") or {}).get("authorization") != LEGACY_TOPUP_MARKER
            or legacy_grant_remaining(value) != 28
            or payload.request.visual_style != "motion_lite"
            or payload.request.duration_seconds != "auto"
            or payload.request.cta_position != "end"
            or payload.request.science_policy_version != 2
            or payload.request.quality_policy_version != 2 or not payload.science_repair
            or payload.image_provider != "claudehub" or not payload.visual_review):
        raise ReadinessError("repair_source_invalid")
    prior = db.scalar(select(Approval.id).where(Approval.product_id == product_id,
        Approval.artifact_id == source.id, Approval.action_type == RESUME_ACTION,
        Approval.decided_by == LEGACY_SCIENCE_REPAIR_MARKER + "-envelope-recovery",
        Approval.status == "approved"))
    if prior is None:
        raise ReadinessError("repair_source_invalid")
    return task, source, state, payload, value


def _original_result(db, task, value, *, expected_id=None):
    try:
        result_id = UUID(str(expected_id or value["artifact_id"]))
    except (KeyError, TypeError, ValueError):
        raise ReadinessError("repair_source_invalid") from None
    result = db.scalar(select(Artifact).where(Artifact.id == result_id,
        Artifact.task_id == task.id, Artifact.product_id == task.product_id,
        Artifact.kind == "whiteboard_video").with_for_update())
    if result is None or result.status != ArtifactStatus.AWAITING_APPROVAL:
        # Never silently replace a separately approved or published artifact.
        raise ReadinessError("repair_source_invalid")
    data = json.loads(result.content)
    if data.get("scene_count") != 2 or not 11.8 <= data.get("duration_seconds", 0) <= 12.1:
        raise ReadinessError("repair_source_invalid")
    return result, data


def _source_store(root, payload):
    directory = root / "stages"
    if not (directory / "manifest.json").is_file() or (directory / "manifest.json").is_symlink():
        raise ReadinessError("repair_source_invalid")
    return CheckpointStore(directory, payload.request, models=payload.models.model_dump(),
                           visual_review=True, image_provider="claudehub")


def _candidate_payload(db, task, source, value, payload):
    # The new request is bound by the separate grant, not substituted into the
    # immutable legacy approval.  Skip the already disproved compressive editor.
    if "content_guard_version" not in type(payload.request).model_fields:
        raise ReadinessError("repair_source_invalid")
    active_speech, voice = effective_speech(db, task, source, value, payload)
    models = payload.models.model_copy(update={
        "storyboard": effective_storyboard_model(value, payload),
        "image": effective_image_model(value, payload),
        "speech": active_speech})
    request = payload.request.model_copy(update={"content_guard_version": 1,
        "quality_policy_version": 0, "voice": voice})
    return JobRequest.model_validate(payload.model_copy(update={
        "request": request, "models": models, "science_repair": True,
        "storyboard_reserves": [model for model in payload.storyboard_reserves if model != models.storyboard],
        "max_api_calls": required_calls(request, visual_review=True, science_repair=True),
        "image_recovery": False}).model_dump())


def _revision_config(revision):
    if type(revision) is not int or revision not in (1, 2, 3, 4):
        raise ReadinessError("repair_source_invalid")
    return {1: (MARKER, DIR_NAME), 2: (MARKER_V2, DIR_NAME_V2), 3: (MARKER_V3, DIR_NAME_V3), 4: (MARKER_V4, DIR_NAME_V4)}[revision]


def _grant_row(db, source, marker=MARKER):
    if marker not in (MARKER, MARKER_V2, MARKER_V3, MARKER_V4):
        raise ReadinessError("repair_source_invalid")
    grants = list(db.scalars(select(Approval).where(
        Approval.product_id == source.product_id, Approval.artifact_id == source.id,
        Approval.action_type == RESUME_ACTION, Approval.decided_by == marker)))
    if len(grants) > 1 or (grants and (grants[0].status != "approved" or grants[0].requested_by != "owner")):
        raise ReadinessError("repair_source_invalid")
    return grants[0] if grants else None


def _validate_initial_draft(draft, request):
    # The exact restoration skips the destructive paid quality pass, not its
    # deterministic story checks. Do not advance a known incomplete plan.
    authored = [beat for _, beat in factual_beats(draft, request)]
    cut = {"start": 1, "middle": len(draft.scenes), "end": len(authored), "off": None}[request.cta_position]
    if (draft.packaging is None or not draft.packaging.central_answer.strip()
            or blocking_story_issues(authored, draft.packaging, position=request.cta_position,
                                     cut=cut, owner_cta=closing_beat(request).narration)):
        raise ReadinessError("storyboard_unresolved")


def _candidate_source(root, payload, candidate):
    store = _source_store(root, payload)
    draft_raw = store.load("storyboard-draft", limit=64_000)
    draft = MotionStoryboard.model_validate_json(draft_raw)
    corrected = MotionStoryboard.model_validate_json(store.load("science-corrected-storyboard", limit=64_000))
    if (len(draft.scenes) != 5 or sum(len(s.beats) for s in draft.scenes) != 11
            or len(corrected.scenes) != 2):
        raise ReadinessError("repair_source_invalid")
    _validate_initial_draft(draft, candidate.request)
    sources = ScienceSources.model_validate_json(store.load("science-corrected-sources", limit=64_000))
    if not sources.sources or sources.sources != deicing_reference_anchors(candidate.request):
        raise ReadinessError("repair_source_invalid")
    return store, draft, corrected, sources, hashlib.sha256(draft_raw).hexdigest()


def _grant_data(task, source, result, root, candidate, draft_hash):
    old_mp4 = root / "output" / "video.mp4"
    if old_mp4.is_symlink() or not old_mp4.is_file() or old_mp4.stat().st_size != EXPECTED_OLD_MP4_BYTES:
        raise ReadinessError("repair_source_invalid")
    return {"task_id": str(task.id), "request_digest": digest(source.content),
        "topic_digest": digest(candidate.request.topic),
        "prior_artifact_id": str(result.id), "prior_artifact_digest": digest(result.content),
        "prior_outputs": output_hashes(root / "output"),
        "source_manifest_sha256": _sha(root / "stages" / "manifest.json", limit=64_000),
        "draft_sha256": draft_hash, "candidate_request_digest": digest(candidate.model_dump_json()),
        "max_attempts": CAP, "owner_authorization": "2026-12-27T00:29+03:00"}


def _normalize_exact_roles(draft, request):
    """Repair the audited metadata only; no authored text is changed."""
    from .story_validation import story_text_issues, story_text_metrics
    metrics = story_text_metrics(draft, request)
    if (draft.packaging is None or tuple(draft.packaging.roles or ()) != ORIGINAL_ROLES
            or metrics.scenes != 5 or metrics.factual_beats != 10 or metrics.factual_words != 122
            or story_text_issues(draft, request) != ("PACKAGING_COVERAGE",)):
        raise ReadinessError("repair_source_invalid")
    data = draft.model_dump()
    original_data = draft.model_dump()
    data["packaging"]["roles"] = list(REPAIRED_ROLES)
    repaired = MotionStoryboard.model_validate(data)
    restored = repaired.model_dump()
    restored["packaging"]["roles"] = list(ORIGINAL_ROLES)
    if restored != original_data or story_text_issues(repaired, request):
        raise ReadinessError("repair_source_invalid")
    _validate_initial_draft(repaired, request)
    return repaired


def _v2_grant_data(db, task, source, root, candidate, draft, data, current):
    """Bind a new grant to the exact existing *zero-call* failed v1 revision."""
    prior = _grant_row(db, source)
    if prior is None or prior.reason != _json(data):
        raise ReadinessError("repair_source_invalid")
    prior_dir = root / DIR_NAME
    prior_output = prior_dir / "output"
    if (prior_dir.is_symlink() or prior_output.is_symlink() or not prior_output.is_dir()
            or any(prior_output.iterdir())
            or (prior_dir / "prepared.json").exists() or (prior_dir / "prepared.json").is_symlink()):
        raise ReadinessError("repair_source_invalid")
    manifest = prior_dir / "stages" / "manifest.json"
    prior_hash = _sha(manifest, limit=64_000)
    prior_store = CheckpointStore(prior_dir / "stages", candidate.request, models=candidate.models.model_dump(),
                                  visual_review=True, image_provider="claudehub")
    prior_story = MotionStoryboard.model_validate_json(prior_store.load("storyboard", limit=64_000))
    prior_stages = prior_store._read_manifest()["stages"]
    allowed = {"storyboard", "science-sources", "scene-04-beat-02-speech"}
    if (prior_story != draft or set(prior_stages) - allowed
            or any(stage.get("status") != "complete" for stage in prior_stages.values())):
        raise ReadinessError("repair_source_invalid")
    rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task.id,
        AgentRun.agent_name.like(RUN_PREFIX + "%"))))
    # Creation requires zero total attempts. An existing v2 grant may resume
    # completed checkpoints, but any v1 or alien attempt permanently blocks.
    if rows and (current is None or any(str(current.id) not in (r.input_references or []) for r in rows)):
        raise ReadinessError("repair_source_invalid")
    repaired = _normalize_exact_roles(draft, candidate.request)
    revised = {**data, "revision": 2, "prior_zero_grant_id": str(prior.id),
        "prior_zero_grant_digest": digest(prior.reason), "prior_candidate_manifest_sha256": prior_hash,
        "repaired_draft_sha256": digest(repaired.model_dump_json()), "metadata_repair": "packaging_roles_only",
        "prior_attempts": 0}
    return repaired, revised


def _verify_v2_anchor(db, source, grant_data):
    prior = _grant_row(db, source)
    base = {k: v for k, v in grant_data.items() if k not in {"revision", "prior_zero_grant_id",
        "prior_zero_grant_digest", "prior_candidate_manifest_sha256", "repaired_draft_sha256",
        "metadata_repair", "prior_attempts"}}
    if (prior is None or str(prior.id) != grant_data.get("prior_zero_grant_id")
            or prior.reason != _json(base) or digest(prior.reason) != grant_data.get("prior_zero_grant_digest")
            or grant_data.get("revision") != 2 or grant_data.get("prior_attempts") != 0
            or grant_data.get("metadata_repair") != "packaging_roles_only"
            or grant_data.get("max_attempts") != CAP):
        raise ReadinessError("repair_source_invalid")
    return base


def _failed_review_proof(run, source_id, prior_id):
    traces = run.output_references or []
    if (run.agent_name != RUN_PREFIX + "science_review" or run.status != "failed"
            or run.model != FAILED_REVIEWER or run.provider != "configured_text"
            or not run.finished_at or not run.started_at
            or run.input_references != [str(source_id), str(prior_id)]
            or len(traces) != 1 or not isinstance(traces[0], dict)
            or traces[0].get("kind") != "whiteboard_provider_attempt"
            or traces[0].get("requested_model") != FAILED_REVIEWER
            or type(traces[0].get("http_status")) is not int or traces[0]["http_status"] != 502):
        raise ReadinessError("repair_source_invalid")
    return {"id": str(run.id), "trace_digest": digest(_json(traces)), "model": FAILED_REVIEWER,
            "http_status": 502}


def _v3_rows(db, task_id, source_id, prior_id, current_id, successor_id=None):
    rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id,
        AgentRun.agent_name.like(RUN_PREFIX + "%"))))
    if successor_id is not None:
        rows = [r for r in rows if (r.input_references or [])[:2] != [str(source_id), str(successor_id)]]
    prior = [r for r in rows if str(prior_id) in (r.input_references or [])]
    current = [r for r in rows if current_id is not None and str(current_id) in (r.input_references or [])]
    if len(prior) != 1 or len(rows) != len(prior) + len(current):
        raise ReadinessError("repair_source_invalid")
    proof = _failed_review_proof(prior[0], source_id, prior_id)
    if any(str(source_id) not in (r.input_references or []) for r in current):
        raise ReadinessError("repair_source_invalid")
    return proof, rows


def _v3_grant_data(db, task, source, root, candidate, draft, data, current):
    prior = _grant_row(db, source, MARKER_V2)
    if prior is None:
        raise ReadinessError("repair_source_invalid")
    prior_data = json.loads(prior.reason)
    if (_verify_v2_anchor(db, source, prior_data) != data
            or prior_data["prior_candidate_manifest_sha256"] != _sha(root / DIR_NAME / "stages" / "manifest.json", limit=64_000)
            or candidate.models.storyboard != "kimi-k3" or science_recheck_model(candidate.models) != FAILED_REVIEWER
            or RESERVE_REVIEWER not in candidate.storyboard_reserves):
        raise ReadinessError("repair_source_invalid")
    proof, _ = _v3_rows(db, task.id, source.id, prior.id, current.id if current else None)
    revised = _normalize_exact_roles(draft, candidate.request)
    if digest(revised.model_dump_json()) != prior_data["repaired_draft_sha256"]:
        raise ReadinessError("repair_source_invalid")
    prior_dir = root / DIR_NAME_V2
    prior_output = prior_dir / "output"
    if (prior_dir.is_symlink() or prior_output.is_symlink() or not prior_output.is_dir()
            or any(prior_output.iterdir()) or (prior_dir / "prepared.json").exists()
            or (prior_dir / "prepared.json").is_symlink()):
        raise ReadinessError("repair_source_invalid")
    manifest = _sha(prior_dir / "stages" / "manifest.json", limit=64_000)
    prior_store = CheckpointStore(prior_dir / "stages", candidate.request,
                                  models=candidate.models.model_dump(), visual_review=True, image_provider="claudehub")
    prior_story = MotionStoryboard.model_validate_json(prior_store.load("storyboard", limit=64_000))
    prior_stages = prior_store._read_manifest()["stages"]
    allowed = {"storyboard", "science-sources", "scene-04-beat-02-speech", "science-review"}
    if (prior_story != revised or set(prior_stages) - allowed
            or prior_stages.get("science-review", {}).get("status") != "interrupted_or_failed"
            or any(stage.get("status") != "complete" for name, stage in prior_stages.items() if name != "science-review")):
        raise ReadinessError("repair_source_invalid")
    # Reserve reviewer cannot also write the correction. Only the originally
    # frozen third-family author can be offered, if present in the free catalogue.
    candidate = JobRequest.model_validate(candidate.model_copy(update={
        "storyboard_reserves": [OPTIONAL_AUTHOR] if OPTIONAL_AUTHOR in candidate.storyboard_reserves else []
    }).model_dump())
    next_data = {**data, "revision": 3, "prior_v2_grant_id": str(prior.id),
        "prior_v2_grant_digest": digest(prior.reason), "prior_v2_manifest_sha256": manifest,
        "prior_failed_review": proof, "prior_attempts": 1, "max_new_attempts": CAP - 1,
        "repaired_draft_sha256": digest(revised.model_dump_json()),
        "prior_candidate_request_digest": data["candidate_request_digest"],
        "candidate_request_digest": digest(candidate.model_dump_json()),
        "reviewer_model": RESERVE_REVIEWER, "author_reserve": candidate.storyboard_reserves}
    return revised, candidate, next_data


def _verify_grant(db, task, source, grant, grant_data, *, successor_id=None):
    revision = grant_data.get("revision", 1)
    marker, _ = _revision_config(revision)
    actual = _grant_row(db, source, marker)
    if actual is None or actual.id != grant.id or actual.reason != _json(grant_data):
        raise ReadinessError("repair_source_invalid")
    next_grant = _grant_row(db, source, MARKER_V4)
    if revision < 4 and next_grant is not None and (revision != 3 or next_grant.id != successor_id):
        raise ReadinessError("repair_source_invalid")
    if successor_id is not None and (revision != 3 or next_grant is None or next_grant.id != successor_id):
        raise ReadinessError("repair_source_invalid")
    if revision < 3 and _grant_row(db, source, MARKER_V3) is not None:
        raise ReadinessError("repair_source_invalid")
    if revision == 1:
        if _grant_row(db, source, MARKER_V2) is not None:
            raise ReadinessError("repair_source_invalid")
    elif revision == 2:
        _verify_v2_anchor(db, source, grant_data)
    elif revision == 4:
        from .completed_repair_v4 import verify_grant
        verify_grant(db, task, source, grant, grant_data)
    else:
        prior = _grant_row(db, source, MARKER_V2)
        if prior is None or str(prior.id) != grant_data.get("prior_v2_grant_id") or digest(prior.reason) != grant_data.get("prior_v2_grant_digest"):
            raise ReadinessError("repair_source_invalid")
        prior_data = json.loads(prior.reason)
        base = _verify_v2_anchor(db, source, prior_data)
        if (any(grant_data.get(k) != v for k, v in base.items() if k != "candidate_request_digest")
                or grant_data.get("prior_candidate_request_digest") != base.get("candidate_request_digest")
                or grant_data.get("repaired_draft_sha256") != prior_data.get("repaired_draft_sha256")
                or grant_data.get("prior_attempts") != 1 or grant_data.get("max_new_attempts") != CAP - 1
                or grant_data.get("reviewer_model") != RESERVE_REVIEWER
                or grant_data.get("author_reserve") not in ([], [OPTIONAL_AUTHOR])):
            raise ReadinessError("repair_source_invalid")
        proof, _ = _v3_rows(db, task.id, source.id, prior.id, grant.id, successor_id=successor_id)
        if proof != grant_data.get("prior_failed_review"):
            raise ReadinessError("repair_source_invalid")


class CandidateLedger:
    """Hard cap counts begun calls, even failed/timeouts, with immutable scope."""
    def __init__(self, session_factory, product_id, task_id, grant_id, grant_data, candidate):
        self.factory, self.product_id, self.task_id = session_factory, product_id, task_id
        self.grant_id, self.grant_data, self.candidate = grant_id, grant_data, candidate

    def _runs(self, db):
        rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == self.task_id,
            AgentRun.agent_name.like(RUN_PREFIX + "%"))))
        if self.grant_data.get("revision") == 4:
            from .completed_repair_v4 import verify_grant
            task, source, *_ = _scope(db, self.product_id, self.task_id)
            grant = db.get(Approval, self.grant_id)
            if grant is None:
                raise ReadinessError("repair_source_invalid")
            return verify_grant(db, task, source, grant, self.grant_data)
        if self.grant_data.get("revision") == 3:
            old = [r for r in rows if str(r.id) == self.grant_data["prior_failed_review"]["id"]]
            if len(old) != 1 or any(str(self.grant_id) not in (r.input_references or [])
                                   for r in rows if r not in old):
                raise ReadinessError("repair_source_invalid")
            return rows
        if any(str(self.grant_id) not in (r.input_references or []) for r in rows):
            raise ReadinessError("repair_source_invalid")
        return rows

    def _check(self, db):
        task, source, state, payload, value = _scope(db, self.product_id, self.task_id, lock=True)
        grant = db.get(Approval, self.grant_id)
        if (grant is None or value.get("completed_content_repair")
                or value.get("artifact_id") != self.grant_data["prior_artifact_id"]
                or digest(source.content) != self.grant_data["request_digest"]
                or digest(self.candidate.model_dump_json()) != self.grant_data["candidate_request_digest"]):
            raise ReadinessError("repair_source_invalid")
        _verify_grant(db, task, source, grant, self.grant_data)
        return source

    def begin(self, stage, *, minimum_remaining=1, check_only=False, scene_index=None, storyboard_scene_count=None):
        if (self.grant_data.get("revision") == 4 and stage in {"science_correction", "science_correction_reserve", "science_corrected_review"}):
            raise ReadinessError("repair_source_invalid")
        if (stage not in STAGE_LIMITS or minimum_remaining != 1 or check_only
                or storyboard_scene_count is not None
                or (stage == "image_revision" and (type(scene_index) is not int or not 0 <= scene_index < 5))
                or (stage != "image_revision" and scene_index is not None)):
            raise ReadinessError("repair_source_invalid")
        with self.factory() as db:
            source = self._check(db)
            rows = self._runs(db)
            current = [r for r in rows if str(self.grant_id) in (r.input_references or [])]
            matching = [r for r in current if r.agent_name == RUN_PREFIX + stage]
            if (len(rows) >= CAP or len(matching) >= STAGE_LIMITS[stage]
                    or any(r.status == "running" for r in rows)):
                raise ReadinessError("call_limit")
            scene_ref = "scene:" + str(scene_index) if scene_index is not None else None
            if scene_ref and any(scene_ref in r.input_references for r in matching):
                raise ReadinessError("call_limit")
            models = self.candidate.models
            reserve_model = None
            if stage == "science_correction_reserve":
                from .runtime import science_correction_reserve_model
                reserve_model = science_correction_reserve_model(models, self.candidate.storyboard_reserves)
                primary = [r for r in rows if r.agent_name == RUN_PREFIX + "science_correction"]
                trace = [event for event in (primary[0].output_references or [])
                         if isinstance(event, dict) and event.get("kind") == "whiteboard_provider_attempt"] if len(primary) == 1 else []
                if (reserve_model is None or len(primary) != 1 or primary[0].status != "completed"
                        or len(trace) != 1 or trace[0].get("http_status") != 200
                        or trace[0].get("requested_model") != models.storyboard
                        or any(r.agent_name == RUN_PREFIX + "science_corrected_review" for r in rows)):
                    raise ReadinessError("repair_source_invalid")
            model = (reserve_model if stage == "science_correction_reserve"
                     else self.grant_data.get("reviewer_model", science_recheck_model(models)) if stage in {"science_review", "science_corrected_review"}
                     else models.storyboard if stage in {"science_correction", "visual_decision"}
                     else models.regions if stage in {"regions", "visual_review"}
                     else models.image if stage in {"image", "image_revision"}
                     else models.speech)
            provider = ("configured_text" if stage in {"science_review", "science_corrected_review", "science_correction", "science_correction_reserve", "visual_decision"}
                        else "speechify" if stage == "speech" and models.speech.startswith("speechify/")
                        else "fish_audio" if stage == "speech" and speech_on_fish(models)
                        else "openrouter" if stage == "speech" else "claudehub")
            refs = [str(source.id), str(self.grant_id)] + ([scene_ref] if scene_ref else [])
            run = AgentRun(task_id=self.task_id, agent_name=RUN_PREFIX + stage,
                model=model, provider=provider, status="running", input_references=refs,
                started_at=datetime.now(timezone.utc))
            db.add(run)
            db.flush()
            ident = run.id
            db.commit()
            return ident

    def finish(self, run_id, *, error=None, not_sent=False, outage_status=None, trace=()):
        with self.factory() as db:
            # Complete a begun call even if a later approval was revoked. No new
            # call is authorized without the strict scope check above.
            owner_task(db, self.product_id, self.task_id, lock=True)
            run = db.scalar(select(AgentRun).where(AgentRun.id == run_id,
                AgentRun.task_id == self.task_id).with_for_update())
            if (run is None or run.status != "running" or not run.agent_name.startswith(RUN_PREFIX)
                    or str(self.grant_id) not in (run.input_references or [])):
                return
            run.status = "failed" if error else "completed"
            run.error = error
            run.finished_at = datetime.now(timezone.utc)
            if trace:
                run.output_references = [*(run.output_references or []), *trace]
            db.commit()

    def counts(self):
        with self.factory() as db:
            return dict(Counter(r.agent_name.removeprefix(RUN_PREFIX) for r in self._runs(db)))


def _cta_index(story, request):
    loc = cta_location(story, request.cta_position)
    if loc is None:
        return None
    i, j = loc
    return i, len(story.scenes[i].beats) - 1 if j is None else j


async def _prime(destination, original, draft, corrected, sources, payload, candidate, result, task_id, *, reuse_audio, manual_repair=False):
    async def story(): return draft
    await destination.json_stage("storyboard", story, MotionStoryboard)
    if destination.load("storyboard", limit=64_000) != draft.model_dump_json().encode():
        # Checkpoint serialization can vary in whitespace; require semantic identity.
        if MotionStoryboard.model_validate_json(destination.load("storyboard", limit=64_000)) != draft:
            raise ReadinessError("repair_source_invalid")
    destination.record_import("storyboard", source_job_id=task_id,
                              source_model_id="manual-repair" if manual_repair else candidate.models.storyboard)
    async def refs(): return sources
    await destination.json_stage("science-sources", refs, ScienceSources)
    if ScienceSources.model_validate_json(destination.load("science-sources", limit=64_000)) != sources:
        raise ReadinessError("repair_source_invalid")
    destination.record_import("science-sources", source_job_id=task_id, source_model_id="public-evidence")
    # Only the user CTA is identical between the failed output and restored draft.
    # No original image/region or factual speech is compatible with the rewrite.
    old, new = _cta_index(corrected, payload.request), _cta_index(draft, candidate.request)
    if (reuse_audio and old and new and payload.request.voice == candidate.request.voice
            and payload.request.language == candidate.request.language
            and result.get("final_speech_model") == candidate.models.speech
            and corrected.scenes[old[0]].beats[old[1]].narration == draft.scenes[new[0]].beats[new[1]].narration):
        data = original.load(f"scene-{old[0]:02}-beat-{old[1]:02}-speech", limit=10_000_000)
        name = f"scene-{new[0]:02}-beat-{new[1]:02}-speech"
        async def audio(): return data
        await destination.bytes_stage(name, audio, limit=10_000_000)
        if destination.load(name, limit=10_000_000) != data:
            raise ReadinessError("repair_source_invalid")
        destination.record_import(name, source_job_id=task_id, source_model_id=candidate.models.speech)


def _result_content(task_id, candidate, output):
    return {"task_id": str(task_id), "duration_seconds": output.duration_seconds,
        "scene_count": output.scene_count, "storyboard": output.storyboard.model_dump(),
        "suggested_youtube_title": output.storyboard.suggested_title(),
        "cost_usd": None, "cost_known": False, "human_review_required": True,
        "primary_image_model": candidate.models.image, "final_image_model": candidate.models.image,
        "primary_storyboard_model": candidate.models.storyboard, "final_storyboard_model": candidate.models.storyboard,
        "primary_speech_model": candidate.models.speech, "final_speech_model": candidate.models.speech,
        "visual_review": output.visual_review, "science_review": output.science_review,
        "storyboard_quality": output.storyboard_quality}


async def prepare(session_factory, settings, *, factory=None, readiness=None, progress=None, revision=1,
                  ciphertext=None, cipher_sha=None, patch_sha=None, cert_sha=None):
    """Explicit owner-authorized operation; no publication and no task requeue."""
    marker, dir_name = _revision_config(revision)
    if not getattr(settings, "motion_lite_enabled", False):
        raise ReadinessError("motion_lite_disabled")
    with session_factory() as db:
        product_id, task_id = _selected(db)
    root = job_directory(settings.products_root, product_id, task_id)
    repair_dir = root / dir_name
    if repair_dir.is_symlink():
        raise ReadinessError("repair_source_invalid")
    with _Lock(root / "job.lock"):
        with session_factory() as db:
            task, source, state, payload, value = _scope(db, product_id, task_id, lock=True)
            if value.get("completed_content_repair"):
                raise ReadinessError("repair_source_invalid")
            result, result_data = _original_result(db, task, value)
            candidate = _candidate_payload(db, task, source, value, payload)
            original, draft, corrected, sources, draft_hash = _candidate_source(root, payload, candidate)
            grant_data = _grant_data(task, source, result, root, candidate, draft_hash)
            grant = _grant_row(db, source, marker)
            if (revision < 4 and _grant_row(db, source, MARKER_V4) is not None
                    or revision < 3 and _grant_row(db, source, MARKER_V3) is not None
                    or revision == 1 and _grant_row(db, source, MARKER_V2) is not None):
                raise ReadinessError("repair_source_invalid")
            if revision == 2:
                draft, grant_data = _v2_grant_data(db, task, source, root, candidate, draft, grant_data, grant)
            elif revision == 3:
                draft, candidate, grant_data = _v3_grant_data(db, task, source, root, candidate, draft, grant_data, grant)
            elif revision == 4:
                from .completed_repair_v4 import new_grant
                draft, candidate, sources, grant_data = new_grant(db, task, source, root, candidate, sources, grant_data, grant,
                    ciphertext=ciphertext, cipher_sha=cipher_sha, patch_sha=patch_sha, cert_sha=cert_sha)
            if grant is None:
                grant = Approval(product_id=product_id, artifact_id=source.id, action_type=RESUME_ACTION,
                    risk_level="YELLOW", status="approved", requested_by="owner",
                    decided_by=marker, decided_at=datetime.now(timezone.utc), reason=_json(grant_data))
                db.add(grant)
                db.flush()
            else:
                _verify_grant(db, task, source, grant, grant_data)
            grant_id = grant.id
            reuse_audio = not value.get("fish_resume")
            db.commit()
        repair_dir.mkdir(mode=0o700, exist_ok=True)
        output_dir = repair_dir / "output"
        output_dir.mkdir(mode=0o700, exist_ok=True)
        if output_dir.is_symlink():
            raise ReadinessError("repair_source_invalid")
        prepared = repair_dir / "prepared.json"
        if prepared.exists() or prepared.is_symlink():
            snapshot = _read_prepared(repair_dir)
            if (snapshot.get("grant_id") != str(grant_id) or snapshot.get("grant_data") != grant_data
                    or snapshot.get("output_hashes") != output_hashes(output_dir)):
                raise ReadinessError("repair_source_invalid")
            return snapshot
        if any(output_dir.iterdir()):
            # A crashed renderer may have left partial media. Refuse to erase it
            # or buy fresh calls; operator must examine the private candidate.
            raise ReadinessError("repair_source_invalid")
        destination = CheckpointStore(repair_dir / "stages", candidate.request,
            models=candidate.models.model_dump(), visual_review=True, image_provider="claudehub")
        await _prime(destination, original, draft, corrected, sources, payload, candidate,
                     result_data, task_id, reuse_audio=reuse_audio, manual_repair=revision == 4)
        if candidate.request.logo_position != "off":
            destination.brand_logo(original.brand_logo())
        job_settings = scoped_settings(settings, candidate.models, candidate.request.voice)
        ready = await (readiness or preflight)(job_settings, candidate.models, candidate.request.voice,
            storyboard_candidates=(candidate.models.storyboard,))
        if ready and any(ready.get(key, expected) != expected for key, expected in (
                ("critic_model", candidate.models.regions), ("regions_model", candidate.models.regions),
                ("storyboard_model", candidate.models.storyboard))):
            raise ReadinessError("repair_source_invalid")
        independent = grant_data.get("reviewer_model", science_recheck_model(candidate.models))
        if revision in (3, 4):
            available = await (readiness or preflight)(job_settings, candidate.models, candidate.request.voice,
                storyboard_candidates=(independent,))
            if not available or available.get("storyboard_model") != independent:
                raise ReadinessError("claudehub_storyboard_unavailable")
        if independent.casefold().split("/")[-1].split("-")[0] == candidate.models.storyboard.casefold().split("/")[-1].split("-")[0]:
            raise ReadinessError("repair_source_invalid")
        if factory is None:
            from .worker import build_pipeline
            factory = build_pipeline
        pipeline = factory(job_settings, candidate, destination,
                           critic_model=candidate.models.regions, science_model=independent)
        if revision in (3, 4):
            if getattr(pipeline.science_reviewer, "model", None) != independent:
                raise ReadinessError("repair_source_invalid")
            # Both factual reviews use the same independently approved reserve.
            if not hasattr(pipeline.science_recheck, "model"):
                raise ReadinessError("repair_source_invalid")
            pipeline.science_recheck.model = independent
        pipeline.strict_science_repair = True
        if progress is not None:
            pipeline.progress = progress
        pipeline.cached_audio_only = False
        if candidate.request.logo_position != "off":
            pipeline.renderer.logo_bytes = destination.brand_logo()
        ledger = CandidateLedger(session_factory, product_id, task_id, grant_id, grant_data, candidate)
        for attribute, stage in (("images", "image"), ("speech", "speech"), ("regions", "regions"),
                ("science_reviewer", "science_review"), ("science_corrector", "science_correction"),
                ("science_recheck", "science_corrected_review"), ("critic", "visual_review"),
                ("visual_author", "visual_decision")):
            provider = getattr(pipeline, attribute, None)
            if provider is None:
                raise ReadinessError("repair_source_invalid")
            setattr(pipeline, attribute, GuardedStage(provider, stage, ledger))
        if revision == 4:
            # One independent review only: a non-pass cannot start a new paid rewrite.
            pipeline.science_corrector = pipeline.science_recheck = pipeline.science_corrector_reserve = None
        if candidate.storyboard_reserves:
            from .runtime import science_correction_reserve_model
            reserve_model = science_correction_reserve_model(candidate.models, candidate.storyboard_reserves)
            reserve_provider = getattr(pipeline, "science_corrector_reserve", None)
            if reserve_model is None:
                pipeline.science_corrector_reserve = None
            else:
                if getattr(reserve_provider, "model", None) != reserve_model:
                    raise ReadinessError("repair_source_invalid")
                # Preflight is GET-only. If this optional model is absent,
                # no speculative reserve request is sent.
                try:
                    available = await (readiness or preflight)(job_settings, candidate.models, candidate.request.voice,
                        storyboard_candidates=(reserve_model,))
                    if available.get("storyboard_model") != reserve_model:
                        raise ReadinessError("claudehub_storyboard_unavailable")
                except ReadinessError as exc:
                    if exc.code != "claudehub_storyboard_unavailable":
                        raise
                    pipeline.science_corrector_reserve = None
                else:
                    pipeline.science_corrector_reserve = GuardedStage(reserve_provider, "science_correction_reserve", ledger)
        pipeline.revision_images = GuardedStage(pipeline.images.provider, "image_revision", ledger)
        # The original story is already checkpointed. Do not permit an accidental
        # paid whole-story plan if that checkpoint is missing or invalid.
        class NoNewStoryboard:
            async def plan(self, request):
                raise ReadinessError("repair_source_invalid")
        pipeline.storyboard = NoNewStoryboard()
        async with asyncio.timeout(7200):
            output = await pipeline.produce(candidate.request, output_dir / "video.mp4", approval_verified=True)
        # Strict science must pass before media; check again at the operator
        # boundary and require full five-scene content for this exact restore.
        review = output.science_review or {}
        if (output.scene_count != 5 or not 0 < output.duration_seconds <= 180
                or review.get("status") not in {"supported", "editorial_fallback"}
                or not review.get("findings")
                or any(f.get("verdict") in {"contradicted", "unverified"} for f in review["findings"])):
            raise ReadinessError("repair_source_invalid")
        if revision == 4 and (digest(output.storyboard.model_dump_json()) != grant_data["manual_story_sha256"]
                or digest(sources.model_dump_json()) != grant_data["manual_sources_sha256"]):
            raise ReadinessError("repair_source_invalid")
        hashes = output_hashes(output_dir)
        manifest = json.loads((output_dir / "video.json").read_bytes())
        if (manifest.get("video_sha256") != hashes["video.mp4"]
                or manifest.get("scene_count") != output.scene_count
                or abs(manifest.get("duration_seconds", -100) - output.duration_seconds) > 0.1):
            raise ReadinessError("repair_source_invalid")
        result_content = _result_content(task_id, candidate, output)
        if revision == 4:
            result_content.update(final_storyboard_model="manual-repair", manual_storyboard_repair=True)
        snapshot = {"grant_id": str(grant_id), "grant_data": grant_data,
                    "output_hashes": hashes, "result": result_content,
                    "attempts": ledger.counts()}
        _write_once(prepared, snapshot)
        return snapshot


def _read_prepared(repair_dir):
    path = repair_dir / "prepared.json"
    if repair_dir.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 128_000:
        raise ReadinessError("repair_source_invalid")
    return json.loads(path.read_bytes())


def inspect_prepared(session_factory, settings, *, revision=1):
    """Return only safe aggregate metadata; private candidate remains local."""
    marker, dir_name = _revision_config(revision)
    with session_factory() as db:
        product_id, task_id = _selected(db)
        task, source, _, payload, value = _scope(db, product_id, task_id)
        grant = _grant_row(db, source, marker)
        root = job_directory(settings.products_root, product_id, task_id)
        snapshot = _read_prepared(root / dir_name)
        if (grant is None or snapshot["grant_id"] != str(grant.id) or grant.reason != _json(snapshot["grant_data"])
                or snapshot["grant_data"].get("topic_digest") != digest(payload.request.topic)):
            raise ReadinessError("repair_source_invalid")
        _verify_grant(db, task, source, grant, snapshot["grant_data"])
        path = root / "output" if value.get("completed_content_repair") else root / dir_name / "output"
        if output_hashes(path) != snapshot["output_hashes"]:
            raise ReadinessError("repair_source_invalid")
        if value.get("completed_content_repair"):
            _verify_published_result(db, task, value, snapshot)
        return {"sha256": snapshot["output_hashes"]["video.mp4"], "topic_digest": snapshot["grant_data"].get("topic_digest"),
                "duration_seconds": snapshot["result"]["duration_seconds"],
                "scene_count": snapshot["result"]["scene_count"], "attempts": snapshot["attempts"],
                "published": bool(value.get("completed_content_repair"))}


def _verify_published_result(db, task, value, snapshot):
    result = db.get(Artifact, UUID(str(value["artifact_id"])))
    old = db.get(Artifact, UUID(snapshot["grant_data"]["prior_artifact_id"]))
    result_data = snapshot["result"]
    if (result is None or old is None or result.product_id != task.product_id or result.task_id != task.id
            or old.product_id != task.product_id or old.task_id != task.id
            or result.kind != "whiteboard_video" or old.kind != "whiteboard_video"
            or result.version != old.version + 1 or old.status != ArtifactStatus.REJECTED
            or result.status not in {ArtifactStatus.AWAITING_APPROVAL, ArtifactStatus.APPROVED, ArtifactStatus.PUBLISHED}
            or json.loads(result.content) != result_data
            or value.get("actual_duration_seconds") != result_data["duration_seconds"]
            or value.get("actual_scene_count") != result_data["scene_count"]
            or value.get("suggested_youtube_title") != result_data["suggested_youtube_title"]):
        raise ReadinessError("repair_source_invalid")


def publish(session_factory, settings, *, expected_sha256, revision=1):
    """Explicit second-phase release only after exact candidate review."""
    grant_marker, dir_name = _revision_config(revision)
    with session_factory() as db:
        product_id, task_id = _selected(db)
    root = job_directory(settings.products_root, product_id, task_id)
    repair_dir = root / dir_name
    live, staged = root / "output", repair_dir / "output"
    with _Lock(root / "job.lock"):
        snapshot = _read_prepared(repair_dir)
        if expected_sha256 != snapshot["output_hashes"]["video.mp4"]:
            raise ReadinessError("repair_source_invalid")
        with session_factory() as db:
            task, source, state, payload, value = _scope(db, product_id, task_id, lock=True)
            grant = _grant_row(db, source, grant_marker)
            data = snapshot["grant_data"]
            if (grant is None or snapshot["grant_id"] != str(grant.id) or grant.reason != _json(data)
                    or data["request_digest"] != digest(source.content)
                    or data.get("topic_digest") != digest(payload.request.topic)
                    or data["source_manifest_sha256"] != _sha(root / "stages" / "manifest.json", limit=64_000)):
                raise ReadinessError("repair_source_invalid")
            _verify_grant(db, task, source, grant, data)
            marker = value.get("completed_content_repair")
            if marker:
                if (marker.get("grant_id") != str(grant.id) or marker.get("video_sha256") != expected_sha256
                        or output_hashes(live) != snapshot["output_hashes"]
                        or output_hashes(staged) != data["prior_outputs"]):
                    raise ReadinessError("repair_source_invalid")
                _verify_published_result(db, task, value, snapshot)
                return
            if value.get("artifact_id") != data["prior_artifact_id"]:
                raise ReadinessError("repair_source_invalid")
            old, _ = _original_result(db, task, value)
            if digest(old.content) != data["prior_artifact_digest"]:
                raise ReadinessError("repair_source_invalid")
            live_hashes, staged_hashes = output_hashes(live), output_hashes(staged)
            if live_hashes == data["prior_outputs"] and staged_hashes == snapshot["output_hashes"]:
                exchange_output(live, staged)
            elif live_hashes != snapshot["output_hashes"] or staged_hashes != data["prior_outputs"]:
                raise ReadinessError("repair_source_invalid")
            # If the process crashed immediately after the atomic exchange,
            # the hash pair above recognizes that state and completes publication.
            try:
                result_data = snapshot["result"]
                result = Artifact(product_id=product_id, task_id=task_id, kind="whiteboard_video",
                    title=old.title, content=_json(result_data), version=old.version + 1,
                    status=ArtifactStatus.AWAITING_APPROVAL)
                db.add(result)
                db.flush()
                old.status = ArtifactStatus.REJECTED
                value.update(artifact_id=str(result.id), actual_duration_seconds=result_data["duration_seconds"],
                    actual_scene_count=result_data["scene_count"],
                    suggested_youtube_title=result_data["suggested_youtube_title"],
                    science_review_result=result_data["science_review"], visual_review_result=result_data["visual_review"],
                    storyboard_quality_result=result_data["storyboard_quality"],
                    completed_content_repair={"grant_id":str(grant.id), "video_sha256":expected_sha256,
                        "prior_artifact_id":str(old.id), "attempts":snapshot["attempts"],
                        "backup_directory":dir_name + "/output"})
                state.content = _json(value)
                _verify_published_result(db, task, value, snapshot)
                db.commit()
            except Exception:
                db.rollback()
                # A confirmed rollback restores the old media in one atomic
                # operation. Commit ambiguity is handled by checking DB state.
                with session_factory() as check:
                    _, _, _, _, persisted = _scope(check, product_id, task_id)
                    if not persisted.get("completed_content_repair") and output_hashes(live) == snapshot["output_hashes"]:
                        exchange_output(live, staged)
                raise
