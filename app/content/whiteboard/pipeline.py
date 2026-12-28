"""A bounded, vendor-neutral whiteboard production pipeline.

This module never starts paid jobs itself. Provider adapters are passed in
explicitly by a future owner-approved worker, not loaded from global secrets.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol
import hashlib
import asyncio
import json
import httpx

from app.content.whiteboard.science import (FactReview, ScienceSources, evidence_supported,
    requires_science_review, science_context, science_fallback, correction_basis, validate_science_correction, correction_sources, scope_science_correction)
from .adapters import InvalidRegionResponse, closing_beat
from .shorts import blocking_story_issues, story_issues
from .runtime import TRANSIENT_STATUSES, ProviderRequestNotSent
from .quality import QualityReviewResult
from .visual_context import visual_story_context, visual_context_kwargs

from app.content.whiteboard.contracts import (
    WhiteboardOutput, WhiteboardRegionPlan, WhiteboardRequest,
    WhiteboardScene, WhiteboardSceneAssets, WhiteboardStoryboard, cta_location, factual_beats,
)


class StoryboardProvider(Protocol):
    async def plan(self, request: WhiteboardRequest) -> WhiteboardStoryboard: ...


class ImageProvider(Protocol):
    async def generate(self, scene: WhiteboardScene, request: WhiteboardRequest) -> bytes: ...


class SpeechProvider(Protocol):
    async def synthesize(self, text: str, *, language: str, voice: str) -> bytes: ...


class RegionProvider(Protocol):
    async def detect(self, scene: WhiteboardScene, image_png: bytes) -> WhiteboardRegionPlan: ...


class VideoRenderer(Protocol):
    async def render(
        self, scenes: tuple[WhiteboardSceneAssets, ...], destination: Path,
        request: WhiteboardRequest,
    ) -> float: ...


class WhiteboardPipeline:
    def __init__(
        self, *, storyboard: StoryboardProvider, images: ImageProvider,
        speech: SpeechProvider, regions: RegionProvider, renderer: VideoRenderer,
        sanitizer=None, checkpoints=None, progress=None,
        critic=None, visual_author=None, visual_review=False, max_api_calls=25,
        science_reviewer=None, storyboard_contract=WhiteboardStoryboard, quality_reviewer=None,
    ) -> None:
        if sanitizer is None or not callable(getattr(sanitizer, "sanitize_text", None)):
            raise ValueError("PrivacyGateway is required for outbound AI stages")
        self.storyboard = storyboard
        if not isinstance(storyboard_contract, type) or not issubclass(storyboard_contract, WhiteboardStoryboard):
            raise TypeError('Storyboard contract must extend WhiteboardStoryboard')
        self.storyboard_contract = storyboard_contract
        self.images = images
        self.speech = speech
        self.regions = regions
        self.renderer = renderer
        self.sanitizer = sanitizer
        self.checkpoints = checkpoints
        self.progress = progress
        self.critic, self.visual_author = critic, visual_author
        self.science_reviewer = science_reviewer
        self.quality_reviewer = quality_reviewer
        self.visual_review, self.max_api_calls = visual_review, max_api_calls
        if visual_review and (critic is None or visual_author is None):
            raise ValueError('An advisory critic and primary visual author are required')

    def _report(self, stage, completed, total=None, *, scene=None, beat=None):
        if self.progress is not None:
            self.progress({'stage': stage, 'progress_done': completed, 'progress_total': total,
                           'scene_index': scene, 'beat_index': beat})

    def _check_text(self, text: str) -> None:
        # Guard all external media calls, not just the LLM storyboard request.
        if self.sanitizer is not None and self.sanitizer.sanitize_text(text) != text:
            raise ValueError("Sensitive text is not allowed in a video generation request")

    async def produce(
        self, request: WhiteboardRequest, destination: Path, *, approval_verified: bool = False,
    ) -> WhiteboardOutput:
        destination = Path(destination)
        if destination.suffix.lower() != ".mp4" or not destination.parent.is_dir():
            raise ValueError("An existing output directory and .mp4 file name are required")
        if destination.exists():
            raise FileExistsError("Refusing to overwrite an existing video")
        if not request.request_generation or not approval_verified:
            raise PermissionError("Verified owner approval is required for paid generation")
        for value in (request.topic, request.source_script, request.background_notes,
                      request.reference_materials):
            self._check_text(value)
        if self.checkpoints is not None and bool(self.checkpoints.identity.get('visual_review')) != self.visual_review:
            raise ValueError('Checkpoint visual review policy does not match this job')
        science_required = requires_science_review(request)
        prepared_sources = None
        if science_required and self.science_reviewer is not None:
            reviewer = getattr(self.science_reviewer, 'provider', self.science_reviewer)
            prepare = getattr(reviewer, 'prepare_sources', None)
            if callable(prepare):
                prepared_sources = await prepare(request, checkpoints=self.checkpoints)  # Zero paid model calls.
                if request.science_policy_version >= 2 and isinstance(prepared_sources, ScienceSources):
                    for stage in (self.storyboard, self.quality_reviewer, getattr(self, 'science_corrector', None)):
                        if stage is None:
                            continue
                        model = getattr(stage, 'provider', stage)
                        configure = getattr(model, 'configure_science_context', None)
                        if callable(configure):
                            configure(science_context(prepared_sources))
                    recheck = getattr(self, 'science_recheck', None)
                    if recheck is not None:
                        provider = getattr(recheck, 'provider', recheck)
                        provider.use_prepared_sources(prepared_sources)
        self._report('storyboard', 0)
        from .runtime import ReadinessError
        if self.checkpoints is not None and self.checkpoints.identity['request'] != request.model_dump(mode='json'):
            raise ValueError('Checkpoint request does not match this job')

        protected = bool(request.content_guard_version)
        strict_science = bool(getattr(self, 'strict_science_repair', False))
        resilient = bool(getattr(self,'recovery_enabled',False))

        def reject_content(issues, code='storyboard_content_invalid'):
            if issues:
                if self.progress:
                    self.progress({'content_guard_result': {'status': 'blocked', 'issues': list(issues)}})
                raise ReadinessError(code)

        def validate_story(story):
            if type(story) is not self.storyboard_contract or not request.accepts_scene_count(len(story.scenes)):
                raise ValueError('Storyboard contract or scene count mismatch')
            if request.visual_style == 'motion_lite' or request.duration_seconds == 'auto':
                expected = [2] * len(story.scenes)
                location = cta_location(story, request.cta_position)
                if location is not None:
                    expected[location[0]] += 1
                if [len(scene.beats) for scene in story.scenes] != expected:
                    raise ValueError('Motion storyboard does not match the approved beat budget')
            if story.packaging is not None:
                for text in story.packaging.model_dump().values():
                    if isinstance(text, str):
                        self._check_text(text)
            for scene in story.scenes:
                for text in (scene.title, *(b.label for b in scene.beats),
                             *(b.narration for b in scene.beats), *(b.visual for b in scene.beats)):
                    self._check_text(text)
            if protected:
                from .story_validation import story_text_issues
                reject_content(story_text_issues(story, request))

        async def plan_checked():
            story = await self.storyboard.plan(request)
            if protected:
                validate_story(story)
            return story

        def check_rewrite(original, candidate, *, code='storyboard_content_invalid'):
            if protected:
                from .story_validation import rewrite_text_issues
                reject_content(rewrite_text_issues(original, candidate, request), code)

        def science_gate(assessment, supported, fallback):
            # Explicit strict rescue never promotes an unresolved scientific finding.
            if strict_science and any(f.verdict in {'contradicted', 'unverified'} for f in assessment.findings):
                return False, None
            return supported, fallback

        def story_checks(story, check):
            authored = [beat for _, beat in factual_beats(story, request)]
            cut = {"start": 1, "middle": len(story.scenes),
                   "end": len(authored), "off": None}[request.cta_position]
            return check(authored, story.packaging, position=request.cta_position,
                         cut=cut, owner_cta=closing_beat(request).narration)

        quality_audit = None
        if request.quality_policy_version and not getattr(self, 'cached_audio_only', False):
            draft = (await self.checkpoints.json_stage('storyboard-draft',
                plan_checked, self.storyboard_contract)
                if self.checkpoints else await plan_checked())
            validate_story(draft)
            self._report('storyboard_quality', 1)

            async def review_once():
                def keep(reason):
                    if resilient and not getattr(self,'quality_fallback_allowed',False):
                        # A rejected revision is not a successful editorial check.
                        # The coordinator first tries another author/critic.
                        raise ReadinessError('storyboard_unresolved' if reason in {'regressed','invalid_reply'}
                                             else 'storyboard_quality_invalid')
                    return QualityReviewResult(status='unavailable', reason=reason,
                                               storyboard=draft.model_dump())
                reviewer = getattr(self, 'quality_reviewer', None)
                if reviewer is None:
                    return keep('reviewer_missing')
                try:
                    candidate = await reviewer.review(draft, request)
                    validate_story(candidate)
                    check_rewrite(draft, candidate)
                    if draft.packaging is not None:
                        if candidate.packaging is None:
                            raise ValueError('Advisory editor removed the Shorts packaging')
                        for field in ('roles', 'ending'):
                            if (getattr(draft.packaging, field) is not None
                                    and getattr(candidate.packaging, field) is None):
                                raise ValueError('Advisory editor removed the story structure')
                    if request.duration_seconds == 'auto':
                        if len(candidate.scenes) > len(draft.scenes):
                            raise ValueError('Advisory editor increased the adaptive scene budget')
                    elif [len(s.beats) for s in candidate.scenes] != [len(s.beats) for s in draft.scenes]:
                        raise ValueError('Advisory editor changed the beat budget')
                    location = cta_location(draft, request.cta_position)
                    if location is not None:
                        index, insert_at = location
                        pos = len(draft.scenes[index].beats) - 1 if insert_at is None else insert_at
                        new_index, new_at = cta_location(candidate, request.cta_position)
                        new_pos = len(candidate.scenes[new_index].beats) - 1 if new_at is None else new_at
                        if candidate.scenes[new_index].beats[new_pos] != draft.scenes[index].beats[pos]:
                            raise ValueError('Advisory editor changed the owner CTA')
                except ReadinessError as exc:
                    reasons = {'call_limit': 'budget', 'storyboard_quality_used': 'already_attempted',
                               'storyboard_empty': 'invalid_reply', 'storyboard_truncated': 'invalid_reply',
                               'configuration_missing': 'provider_unavailable',
                               'storyboard_content_invalid': 'invalid_reply'}
                    if exc.code not in reasons:
                        raise
                    return keep(reasons[exc.code])
                except (TimeoutError, httpx.HTTPError, ProviderRequestNotSent):
                    return keep('provider_unavailable')
                except (ValueError, TypeError, KeyError, IndexError):
                    return keep('invalid_reply')
                if request.quality_policy_version == 2:
                    before = set(story_checks(draft, blocking_story_issues))
                    after = set(story_checks(candidate, blocking_story_issues))
                    if after - before:
                        return keep('regressed')
                return QualityReviewResult(status='accepted' if candidate == draft else 'revised',
                                           reason='none', storyboard=candidate.model_dump())

            fallback = (QualityReviewResult(status='unavailable', reason='already_attempted',
                                            storyboard=draft.model_dump())
                        if request.quality_policy_version == 2 else None)
            quality = (await self.checkpoints.json_stage('storyboard-quality', review_once, QualityReviewResult,
                                                        **({'interrupted_value': fallback} if fallback else {}))
                       if self.checkpoints else await review_once())
            final = self.storyboard_contract.model_validate(quality.storyboard)
            validate_story(final)
            check_rewrite(draft, final)
            async def final_story():
                return final
            storyboard = (await self.checkpoints.json_stage('storyboard', final_story, self.storyboard_contract)
                          if self.checkpoints else final)
            quality_audit = quality.audit()
            if getattr(self, 'quality_model_info', None) is not None:
                quality_audit.update(self.quality_model_info)
        else:
            storyboard = (await self.checkpoints.json_stage('storyboard',
                plan_checked, self.storyboard_contract)
                if self.checkpoints else await plan_checked())
        validate_story(storyboard)
        if protected:
            # Literal defects can be repaired by the already approved editor,
            # but the selected version (even with no editor) must not reach media.
            reject_content(story_checks(storyboard, blocking_story_issues), 'storyboard_unresolved')
        if quality_audit is not None:
            quality_audit["advisory_story_issues"] = list(story_checks(storyboard, story_issues))
            blocking = (list(story_checks(storyboard, blocking_story_issues))
                        if request.quality_policy_version == 2 else [])
            quality_audit['blocking_story_issues'] = blocking
            quality_audit['media_blocked'] = bool(blocking)
            if self.progress:
                self.progress({'storyboard_quality_result': quality_audit})
            if blocking:
                # The review/selected story is already checkpointed. No image,
                # speech or new editorial call is bought for a known literal defect.
                raise ReadinessError('storyboard_unresolved')
        total = 2 + 2 * len(storyboard.scenes) + sum(len(scene.beats) for scene in storyboard.scenes)
        if science_required:
            total += 1
        completed = 1
        if quality_audit is not None:
            total += 1
            completed += 1

        science_audit = None
        if science_required:
            from .runtime import ReadinessError
            if self.science_reviewer is None:
                raise ReadinessError('science_reviewer_missing')
            self._report('science_review', completed, total)
            async def review_facts():
                try:
                    return await self.science_reviewer.review(storyboard, request)
                except (httpx.HTTPError,ValueError,TypeError,TimeoutError,ReadinessError) as exc:
                    if not (resilient and getattr(self,'science_no_source_fallback_allowed',False)
                            and isinstance(prepared_sources,ScienceSources) and not prepared_sources.sources
                            and not strict_science):
                        raise
                    from .science import FactFinding, factual_narrations, _evidence_digest, _story_digest, known_mass_falsehood
                    if known_mass_falsehood(request,storyboard):
                        raise ReadinessError('science_unsupported') from None
                    # No study and no successful factual response: this is an
                    # explicitly incomplete review, never a successful verdict.
                    return FactReview(status='blocked',findings=[FactFinding(claim=line,verdict='unverified',
                        explanation='Научные источники не найдены; проверка модели недоступна.')
                        for line in factual_narrations(storyboard,request)],
                        summary='Научные источники не найдены. Изложена возможная интерпретация без подтверждения.',
                        evidence_request_digest=_evidence_digest(request),evidence_story_digest=_story_digest(storyboard))
            assessment = (await self.checkpoints.json_stage('science-review', review_facts, FactReview)
                          if self.checkpoints else await review_facts())
            supported = evidence_supported(assessment, request, storyboard)
            science_audit = assessment.model_dump()
            # Distinguish the model's verdict from the actual server evidence gate.
            science_audit['model_status'] = assessment.status
            fallback = (science_fallback(assessment, request, storyboard, prepared_sources)
                        if isinstance(prepared_sources, ScienceSources) else None)
            supported, fallback = science_gate(assessment, supported, fallback)
            science_audit['status'] = 'editorial_fallback' if fallback else ('supported' if supported else 'blocked')
            if fallback:
                science_audit['warning'] = fallback
            science_audit['source_ids'] = [
                item for item in assessment.verified_source_ids
            ]
            science_audit['check_type'] = 'curated_reference_ai_review'
            if self.progress is not None:
                self.progress({'science_review_result': science_audit})
            if not supported and not fallback:
                corrector = getattr(self, 'science_corrector', None)
                rechecker = getattr(self, 'science_recheck', None)
                if (corrector is None or rechecker is None or self.checkpoints is None
                        or not isinstance(prepared_sources, ScienceSources) or getattr(self, 'cached_audio_only', False)):
                    raise ReadinessError('science_unsupported')
                verdicts = correction_basis(assessment, request, storyboard, prepared_sources, allow_unverified=strict_science)
                if verdicts is None:
                    raise ReadinessError('science_unsupported')
                original_story = storyboard
                original_assessment = assessment
                async def repair_sources():
                    return correction_sources(request, prepared_sources)
                corrected_sources = await self.checkpoints.json_stage('science-corrected-sources', repair_sources, ScienceSources)
                # Both targeted author and independent reviewer use this same new
                # verified snapshot; the original blocked review keeps its own.
                getattr(corrector, 'provider', corrector).configure_science_context(science_context(corrected_sources))
                getattr(rechecker, 'provider', rechecker).use_prepared_sources(corrected_sources)
                total += 2
                self._report('science_correction', completed + 1, total)
                def check_correction(candidate):
                    validate_story(candidate)
                    validate_science_correction(original_story, candidate, request, verdicts)
                    check_rewrite(original_story, candidate, code='science_content_invalid')
                    if story_checks(candidate, blocking_story_issues):
                        raise ReadinessError('storyboard_unresolved')
                    return candidate
                async def repair_once():
                    candidate = await corrector.repair_science(original_story, request, original_assessment)
                    try:
                        return check_correction(scope_science_correction(original_story, candidate, request, verdicts))
                    except (ValueError, TypeError, ReadinessError) as exc:
                        # A returned candidate was locally rejected (not an unknown
                        # provider outcome). At most one independently ledgered reserve.
                        reserve = getattr(self, 'science_corrector_reserve', None)
                        if not protected or reserve is None:
                            raise
                        if isinstance(exc, ReadinessError) and exc.code not in {
                                'storyboard_content_invalid','science_content_invalid','storyboard_unresolved'}:
                            raise
                        getattr(reserve, 'provider', reserve).configure_science_context(science_context(corrected_sources))
                        self._report('science_correction_reserve', completed + 1, total)
                        candidate = await reserve.repair_science(original_story, request, original_assessment)
                        return check_correction(scope_science_correction(original_story, candidate, request, verdicts))
                corrected = await self.checkpoints.json_stage('science-corrected-storyboard', repair_once, self.storyboard_contract)
                check_correction(corrected)
                self.checkpoints.record_science_correction('science-corrected-storyboard')
                self._report('science_corrected_review', completed + 2, total)
                async def review_corrected():
                    return await rechecker.review(corrected, request)
                assessment = await self.checkpoints.json_stage('science-corrected-review', review_corrected, FactReview)
                self.checkpoints.record_science_correction('science-corrected-review')
                supported = evidence_supported(assessment, request, corrected)
                fallback = science_fallback(assessment, request, corrected, corrected_sources)
                supported, fallback = science_gate(assessment, supported, fallback)
                repaired_audit = assessment.model_dump()
                repaired_audit['model_status'] = assessment.status
                repaired_audit['status'] = 'editorial_fallback' if fallback else ('supported' if supported else 'blocked')
                if fallback:
                    repaired_audit['warning'] = fallback
                repaired_audit['source_ids'] = list(assessment.verified_source_ids)
                repaired_audit['check_type'] = 'curated_reference_ai_review_after_targeted_correction'
                repair_result = {'original_status': 'blocked', 'corrected_status': repaired_audit['status'],
                                 'original_contradictions': sum(f.verdict == 'contradicted' for f in original_assessment.findings),
                                 'corrected_contradictions': sum(f.verdict == 'contradicted' for f in assessment.findings)}
                if self.progress:
                    self.progress({'science_review_result': repaired_audit, 'science_repair_result': repair_result})
                if not supported and not fallback:
                    raise ReadinessError('science_unsupported')
                storyboard, science_audit = corrected, repaired_audit
                if quality_audit is not None:
                    quality_audit['advisory_story_issues'] = list(story_checks(storyboard, story_issues))
                    quality_audit['blocking_story_issues'] = []
                    quality_audit['science_corrected'] = True
                    if self.progress:
                        self.progress({'storyboard_quality_result': quality_audit})
                completed += 2
            completed += 1

        visual_context = visual_story_context(storyboard, request)

        async def generate_scene(index, scene):
            image = await self.images.generate(scene, request, **visual_context_kwargs(
                self.images, scene_context=visual_context['scenes'][index]))
            if resilient and (not isinstance(image,bytes) or not image.startswith(b'\x89PNG\r\n\x1a\n')):
                raise ReadinessError('image_revision_invalid')
            return image

        reviewed_images = {}
        visual_audit = None
        layout_repairs = []
        if self.visual_review:
            from .review import (VisualReview, VisualDecision, IssueDecision, REVIEW_POLICY,
                InvalidAuthorDecision, VISUAL_DECISION_FALLBACK_REASON,
                VISUAL_DECISION_PROVIDER_FALLBACK_REASON, author_fallback_kind)
            from pydantic import ValidationError
            from .runtime import ReadinessError
            if not getattr(self, 'cached_audio_only', False):
                # Optional redraw allowance is not a prerequisite for production.
                # Only fail early if even the mandatory stages cannot fit.
                mandatory = total - 1 - int(quality_audit is not None)
                if mandatory > self.max_api_calls:
                    raise ReadinessError('review_budget')
                if self.progress:
                    self.progress({'advisory_media_calls_remaining': len(storyboard.scenes) +
                                   sum(len(scene.beats) for scene in storyboard.scenes)})
            total += 2
            originals = []
            for index, scene in enumerate(storyboard.scenes):
                self._report('image', completed, total, scene=index)
                async def generate():
                    return await generate_scene(index, scene)
                image = (await self.checkpoints.bytes_stage(f'scene-{index:02}-image', generate)
                         if self.checkpoints else await generate())
                if not isinstance(image, bytes) or not image.startswith(b'\x89PNG\r\n\x1a\n'):
                    raise ValueError('Image provider returned invalid PNG bytes')
                originals.append(image); completed += 1
            self._report('visual_review', completed, total)
            repair_job = getattr(self, 'cached_audio_only', False)
            async def review_images():
                if resilient and getattr(self,'vision_fallback_exhausted',False):
                    return VisualReview(checked_scenes=[],unavailable_reason='provider_unavailable')
                if repair_job:
                    return await self.critic.review(storyboard, tuple(originals), **visual_context_kwargs(self.critic, visual_context=visual_context))
                try:
                    candidate = await self.critic.review(storyboard, tuple(originals), **visual_context_kwargs(self.critic, visual_context=visual_context))
                    candidate.check_for(storyboard)
                    for issue in candidate.issues:
                        self._check_text(issue.evidence)
                        self._check_text(issue.correction)
                    if len(candidate.model_dump_json().encode()) > 64_000:
                        raise ValueError('Advisory critic output exceeds checkpoint limit')
                    return candidate
                except ReadinessError as exc:
                    reasons = {'visual_review_too_large': 'payload_too_large',
                               'call_limit': 'budget', 'visual_advisory_used': 'already_attempted'}
                    if exc.code not in reasons:
                        raise
                    reason = reasons[exc.code]
                except (TimeoutError, httpx.HTTPError, ProviderRequestNotSent):
                    reason = 'provider_unavailable'
                except (ValueError, TypeError, KeyError, IndexError):
                    reason = 'invalid_reply'
                if resilient and not getattr(self,'vision_fallback_exhausted',False):
                    raise ReadinessError('visual_review_unavailable')
                return VisualReview(checked_scenes=[], unavailable_reason=reason)
            review = (await self.checkpoints.json_stage('visual-review', review_images, VisualReview)
                      if self.checkpoints else await review_images())
            review.check_for(storyboard)
            for issue in review.issues:
                self._check_text(issue.evidence); self._check_text(issue.correction)
            completed += 1
            self._report('visual_decision', completed, total)
            async def decide(make_decision):
                if any(i.eligible for i in review.issues):
                    try:
                        candidate = await make_decision()
                        if not repair_job:
                            candidate.check_for(review)
                            for item in candidate.decisions:
                                self._check_text(item.reason)
                        return candidate
                    except (InvalidAuthorDecision, ValidationError, json.JSONDecodeError, ValueError):
                        fallback_reason = VISUAL_DECISION_FALLBACK_REASON
                    except ReadinessError as exc:
                        if not repair_job and exc.code in {'call_limit', 'visual_advisory_used'}:
                            fallback_reason = VISUAL_DECISION_PROVIDER_FALLBACK_REASON
                        elif exc.code in {'storyboard_empty', 'storyboard_truncated'}:
                            fallback_reason = VISUAL_DECISION_FALLBACK_REASON
                        else:
                            raise
                    except httpx.HTTPStatusError as exc:
                        if repair_job and exc.response.status_code not in TRANSIENT_STATUSES:
                            raise
                        fallback_reason = VISUAL_DECISION_PROVIDER_FALLBACK_REASON
                    except (TimeoutError, httpx.TimeoutException, httpx.NetworkError,
                            httpx.RemoteProtocolError):
                        fallback_reason = VISUAL_DECISION_PROVIDER_FALLBACK_REASON
                    if resilient and not getattr(self,'visual_author_fallback_allowed',False):
                        raise ReadinessError('visual_decision_invalid')
                    # Critic evidence remains available for human review, but an
                    # unavailable advisory author never authorizes extra revisions.
                    return VisualDecision(decisions=[IssueDecision(
                        issue_id=i.id, accept=False, reason=fallback_reason)
                        for i in review.issues])
                return VisualDecision(decisions=[IssueDecision(issue_id=i.id, accept=False,
                    reason='Нет подтверждённого существенного дефекта; платная перерисовка не требуется.')
                    for i in review.issues])
            async def initial_decision():
                return await decide(lambda: self.visual_author.decide(storyboard, review, **visual_context_kwargs(self.visual_author, visual_context=visual_context)))

            decision = (await self.checkpoints.json_stage('visual-decision', initial_decision, VisualDecision)
                        if self.checkpoints else await initial_decision())
            decision.check_for(review)
            recovery_outcome = None
            recovered_scenes = set()
            fallback_reasons = {VISUAL_DECISION_FALLBACK_REASON, VISUAL_DECISION_PROVIDER_FALLBACK_REASON}
            recovery_author = getattr(self, 'recovery_author', None)
            eligible_scenes = {i.scene_index for i in review.issues if i.eligible}
            if (self.checkpoints is not None and getattr(self, 'cached_audio_only', False)
                    and recovery_author is not None and eligible_scenes and decision.decisions
                    and all(d.reason in fallback_reasons for d in decision.decisions)):
                minimum_remaining = len(eligible_scenes) + 1

                async def recover_decision():
                    recovered = await decide(lambda: recovery_author.recover(
                        storyboard, review, _minimum_remaining=minimum_remaining,
                            **visual_context_kwargs(recovery_author, visual_context=visual_context),
                    ))
                    recovered.check_for(review)
                    return recovered

                # Never replace the old fallback checkpoint or a genuine decision.
                # Denying an unpaid start must not freeze a fallback as "recovered".
                try:
                    decision = await self.checkpoints.json_stage(
                        'visual-decision-recovery', recover_decision, VisualDecision,
                        before_start=lambda: recovery_author.ensure_recovery_available(minimum_remaining),
                    )
                except ReadinessError as exc:
                    if exc.code not in {'call_limit', 'visual_decision_recovery_used'}:
                        raise
                    recovery_outcome = ('awaiting_budget' if exc.code == 'call_limit'
                                        else 'still_requires_review')
                else:
                    decision.check_for(review)
                    recovery_outcome = ('still_requires_review' if all(
                        d.reason in fallback_reasons for d in decision.decisions) else 'valid_decision')
                    if recovery_outcome == 'valid_decision':
                        recovered_scenes = {i for i in eligible_scenes if decision.accepted(review, i)}
            for item in decision.decisions:
                self._check_text(item.reason)
            completed += 1
            targets={}
            if resilient:
                from .review import VisualIssue
                for raw in getattr(self,'recovery_visual_targets',[]):
                    issue=VisualIssue.model_validate(raw)
                    if not issue.eligible or issue.severity != 'blocking' or issue.scene_index>=len(originals):
                        raise ReadinessError('approval_invalid')
                    self._check_text(issue.correction); self._check_text(issue.evidence)
                    targets.setdefault(issue.scene_index,[]).append(issue)
            chosen = [index for index in range(len(originals)) if decision.accepted(review, index) or index in targets]
            total += len(chosen)
            fallback_kind = author_fallback_kind(decision)
            visual_audit = {'policy': REVIEW_POLICY, 'critic_passes': int(review.unavailable_reason is None),
                'author_decision_fallback': fallback_kind is not None,
                'review': review.model_dump(), 'author_decision': decision.model_dump(),
                'redrawn_scenes': [], 'revised_images_reviewed_again': False,
                'human_review_required': True, 'images': []}
            if review.unavailable_reason is not None:
                visual_audit['critic_unavailable_reason'] = review.unavailable_reason
            if fallback_kind is not None:
                visual_audit['author_decision_fallback_kind'] = fallback_kind
            if recovery_outcome is not None:
                visual_audit['author_decision_recovery'] = recovery_outcome
            if self.progress:
                self.progress({'visual_review_result': visual_audit})
            for index, scene in enumerate(storyboard.scenes):
                image = originals[index]
                corrections = tuple(targets.get(index,())) or decision.accepted(review, index)
                if corrections:
                    self._report('image_revision', completed, total, scene=index)
                    async def revise():
                        provider = getattr(self, 'revision_images', self.images)
                        if repair_job:
                            return await provider.revise(scene, request, corrections, **visual_context_kwargs(provider, scene_context=visual_context['scenes'][index]))
                        try:
                            revised = await provider.revise(scene, request, corrections, **visual_context_kwargs(provider, scene_context=visual_context['scenes'][index]))
                            if not isinstance(revised, bytes) or not revised.startswith(b'\x89PNG\r\n\x1a\n'):
                                raise ValueError('Revised image provider returned invalid PNG bytes')
                            return revised
                        except ReadinessError as exc:
                            if exc.code not in {'call_limit', 'visual_advisory_used'}:
                                raise
                        except (TimeoutError, httpx.HTTPError, ValueError, ProviderRequestNotSent):
                            pass
                        if resilient:
                            raise ReadinessError('image_revision_invalid')
                        # Legacy optional advisory pass keeps the original.
                        return originals[index]
                    image = (await self.checkpoints.bytes_stage(f'scene-{index:02}-image-revised', revise)
                             if self.checkpoints else await revise())
                    if not isinstance(image, bytes) or not image.startswith(b'\x89PNG\r\n\x1a\n'):
                        raise ValueError('Revised image provider returned invalid PNG bytes')
                    completed += 1
                    if image == originals[index]:
                        visual_audit.setdefault('redraw_not_changed_scenes', []).append(index)
                reviewed_images[index] = image
                visual_audit['images'].append({'scene_index': index,
                    'original_sha256': hashlib.sha256(originals[index]).hexdigest(),
                    'final_sha256': hashlib.sha256(image).hexdigest()})
            if resilient and getattr(self,'final_critic',None) is not None:
                self._report('visual_recheck',completed,total+1)
                async def recheck_images():
                    advisory_only=getattr(self,'visual_advisory_only',False)
                    if advisory_only:
                        # Only omit a failed advisory review. A known blocking
                        # issue still requires actual evidence of its repair.
                        if targets or any(i.eligible and i.severity=='blocking' for i in review.issues):
                            raise ReadinessError('visual_recheck_blocked')
                        return VisualReview(checked_scenes=[], unavailable_reason='provider_unavailable')
                    result=await self.final_critic.review(storyboard,tuple(reviewed_images[i] for i in range(len(originals))),
                        **visual_context_kwargs(self.final_critic,visual_context=visual_context))
                    result.check_for(storyboard)
                    if result.unavailable_reason:
                        raise ReadinessError('visual_review_unavailable')
                    return result
                checked=(await self.checkpoints.json_stage('visual-recheck',recheck_images,VisualReview)
                         if self.checkpoints else await recheck_images())
                problems=[i for i in checked.issues if i.eligible and i.severity=='blocking']
                for issue in problems:
                    self._check_text(issue.evidence); self._check_text(issue.correction)
                visual_audit['final_review']=checked.model_dump()
                visual_audit['revised_images_reviewed_again']=checked.unavailable_reason is None
                if checked.unavailable_reason:
                    visual_audit['final_review_unavailable_reason']=checked.unavailable_reason
                    visual_audit['warning']='Повторная визуальная проверка не завершена: модели недоступны. Проверьте рисунки перед публикацией.'
                total+=1; completed+=1
                if problems:
                    if self.progress:
                        self.progress({'recovery_visual_targets':[i.model_dump() for i in problems], 'visual_review_result':visual_audit})
                    raise ReadinessError('visual_recheck_blocked')
                if self.progress:
                    self.progress({'recovery_visual_targets':[], 'visual_review_result':visual_audit})
            visual_audit['redrawn_scenes'] = [i for i in chosen if i not in visual_audit.get('redraw_not_changed_scenes', [])]
            from .review import semantic_visual_findings
            findings = semantic_visual_findings(review, decision, visual_audit['redrawn_scenes'])
            if findings:
                visual_audit['semantic_visual_findings'] = findings
            if self.progress:
                self.progress({'visual_review_result': visual_audit})

        from .runtime import ReadinessError
        assets: list[WhiteboardSceneAssets] = []
        # Sequential scenes bound concurrent API pressure and simplify failure recovery.
        for scene_index, scene in enumerate(storyboard.scenes):
            prefix = f'scene-{scene_index:02}'
            if self.visual_review:
                image = reviewed_images[scene_index]
            elif self.checkpoints is not None:
                self._report('image', completed, total, scene=scene_index)
                image = await self.checkpoints.bytes_stage(
                    prefix + '-image', lambda: generate_scene(scene_index, scene),
                )
            else:
                self._report('image', completed, total, scene=scene_index)
                image = await generate_scene(scene_index, scene)
            if not isinstance(image, bytes) or not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Image provider returned invalid PNG bytes")
            if not self.visual_review:
                completed += 1
            self._report('regions', completed, total, scene=scene_index)
            from .layout import complete_diagram_regions
            invalid_json_audit = None

            async def detect_or_split():
                nonlocal invalid_json_audit
                try:
                    if resilient and getattr(self,'visual_advisory_only',False):
                        plan,invalid_json_audit=complete_diagram_regions(scene,image,None)
                        invalid_json_audit.update(reason='vision_reserves_unavailable_local_layout',attempted_provider_calls=0)
                        return plan
                    return await self.regions.detect(scene, image)
                except ReadinessError as exc:
                    if exc.code != 'call_limit' or not getattr(self, 'cached_audio_only', False):
                        raise
                    # The ledger denied the provider request before it started.
                    plan, invalid_json_audit = complete_diagram_regions(scene, image, None)
                    invalid_json_audit.update(reason='vision_budget_local_layout', attempted_provider_calls=0)
                    return plan
                except InvalidRegionResponse:
                    # The paid vision response was unusable. Use the diagram's
                    # actual blank separators without paying for the same error.
                    plan, invalid_json_audit = complete_diagram_regions(scene, image, None)
                    return plan
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in TRANSIENT_STATUSES:
                        raise  # Never turn authentication/policy errors into success.
                    plan, invalid_json_audit = complete_diagram_regions(scene, image, None)
                    invalid_json_audit.update(
                        reason='vision_provider_http_unavailable',
                        provider_http_status=exc.response.status_code,
                        attempted_provider_calls=1, billing_status='unknown',
                    )
                    return plan
                except (TimeoutError, httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                    # Transient transport failures can be charged upstream.
                    # The in-flight attempt remains in the audit; don't send
                    # another paid request merely to obtain beat rectangles.
                    plan, invalid_json_audit = complete_diagram_regions(scene, image, None)
                    invalid_json_audit.update(
                        reason='vision_provider_transport_unavailable',
                        provider_exception_type=type(exc).__name__,
                        attempted_provider_calls=1, billing_status='unknown',
                    )
                    return plan

            if self.checkpoints is not None:
                region_stage = ('-recovered-regions' if self.visual_review and scene_index in recovered_scenes
                                else '-regions')
                regions = await self.checkpoints.json_stage(
                    prefix + region_stage, detect_or_split, WhiteboardRegionPlan,
                )
            else:
                regions = await detect_or_split()
            # Even parseable plans may omit beats or draw overlapping regions.
            regions, layout_repair = complete_diagram_regions(scene, image, regions)
            if invalid_json_audit is not None:
                layout_repair = invalid_json_audit
            if layout_repair is not None and visual_audit is not None:
                visual_audit.setdefault('region_layout', []).append({'scene_index':scene_index, **layout_repair})
                if self.progress:
                    self.progress({'visual_review_result':visual_audit})
            elif layout_repair is not None and self.progress:
                layout_repairs.append({'scene_index': scene_index, **layout_repair})
                self.progress({'region_layout': layout_repairs})
            completed += 1
            # Separate beat clips: exact drawing windows can later be measured
            # with ffprobe instead of guessing from pauses or character count.
            speech_parts = []
            for beat_index, beat in enumerate(scene.beats):
                self._report('audio_reuse' if getattr(self, 'cached_audio_only', False) else 'speech',
                             completed, total, scene=scene_index, beat=beat_index)
                clip_checked = False
                async def synthesize():
                    nonlocal clip_checked
                    if getattr(self, 'cached_audio_only', False):
                        raise PermissionError('Visual repair must never generate new speech')
                    clip = await self.speech.synthesize(
                        beat.narration, language=request.language, voice=request.voice,
                    )
                    if protected:
                        from .media_validation import MediaReadinessError, validate_speech_clip
                        try:
                            await asyncio.to_thread(validate_speech_clip, clip, beat.narration)
                            clip_checked = True
                        except MediaReadinessError as exc:
                            reject_content([exc.code], 'media_content_invalid')
                    return clip
                if self.checkpoints is not None:
                    audio = await self.checkpoints.bytes_stage(
                        f'{prefix}-beat-{beat_index:02}-speech', synthesize, limit=10_000_000,
                    )
                else:
                    audio = await synthesize()
                if protected and self.checkpoints is not None and not clip_checked:
                    # A resumed job also checks previously cached clips against
                    # the current immutable beat before buying another stage.
                    from .media_validation import MediaReadinessError, validate_speech_clip
                    try:
                        await asyncio.to_thread(validate_speech_clip, audio, beat.narration)
                    except MediaReadinessError as exc:
                        reject_content([exc.code], 'media_content_invalid')
                speech_parts.append(audio)
                completed += 1
            speech = tuple(speech_parts)
            assets_for_scene = WhiteboardSceneAssets(scene, image, speech, regions)
            assets_for_scene.validate()
            assets.append(assets_for_scene)

        if self.checkpoints is not None and visual_audit is not None:
            # Offline rendering cannot infer why a stored plan was computed
            # locally. Save only the bounded provenance, not provider payloads.
            audit_stage = ('visual-layout-audit-recovered' if recovery_outcome == 'valid_decision'
                           else 'visual-layout-audit')
            async def save_layout_audit():
                return json.dumps({'regions': visual_audit.get('region_layout', []),
                    'author_decision_recovery': recovery_outcome}, ensure_ascii=False).encode()
            audit_snapshot = json.loads(await self.checkpoints.bytes_stage(
                audit_stage, save_layout_audit, limit=64_000))
            if audit_snapshot['regions']:
                visual_audit['region_layout'] = audit_snapshot['regions']
        if resilient and science_audit and science_audit.get('status')=='editorial_fallback' and hasattr(self.renderer,'science_notice'):
            self.renderer.science_notice=('Научные источники не найдены' if not science_audit.get('source_ids')
                                         else 'Научное подтверждение неполное')
        self._report('rendering', completed, total)
        duration = await self.renderer.render(tuple(assets), destination, request)
        if not destination.is_file() or destination.stat().st_size == 0:
            raise RuntimeError("Renderer did not produce a nonempty MP4")
        if not (0 < duration <= 180):
            raise ValueError("Renderer returned an invalid video duration")
        media_metrics = None
        if protected:
            from .media_validation import MediaReadinessError, validate_media_readiness
            try:
                media_metrics = await asyncio.to_thread(validate_media_readiness, destination, tuple(assets), request, duration)
            except MediaReadinessError as exc:
                reject_content([exc.code], 'media_content_invalid')
            if self.progress:
                self.progress({'content_guard_result': {'status': 'passed', 'media': media_metrics}})
        if visual_audit is not None or science_audit is not None or quality_audit is not None or media_metrics is not None:
            meta_path = destination.with_suffix('.json')
            if meta_path.is_file() and not meta_path.is_symlink():
                meta = json.loads(meta_path.read_text())
                if visual_audit is not None:
                    meta['visual_review'] = visual_audit
                if science_audit is not None:
                    meta['science_review'] = science_audit
                if quality_audit is not None:
                    meta['storyboard_quality'] = quality_audit
                if media_metrics is not None:
                    meta['content_guard'] = {'version': request.content_guard_version, 'status': 'passed', 'media': media_metrics}
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
        return WhiteboardOutput(destination, storyboard, len(assets), duration, visual_audit, science_audit, quality_audit)
