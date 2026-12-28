"""Private, request-bound stage checkpoints. Never automatically repeat a call.

An interrupted/failed paid call has unknown billing state and needs operator
reconciliation. This store is not a spending cap or persisted owner approval.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from .contracts import WhiteboardRequest


class CheckpointError(RuntimeError):
    pass


class CheckpointStore:
    def __init__(self, directory: Path, request: WhiteboardRequest, *, models: dict[str, str], visual_review=False, image_provider=None):
        if image_provider not in (None, 'claudehub'):
            raise ValueError('Unsupported explicit image provider')
        if set(models) != {'storyboard', 'image', 'speech', 'regions'} or any(
            not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}', value)
            or value.startswith(('sk-', 'sk_')) for value in models.values()
        ):
            raise ValueError('Four explicit public model IDs required')
        self.directory = Path(directory).absolute()
        for part in (self.directory, *self.directory.parents):
            if part.is_symlink():
                raise ValueError('Checkpoint directories must not contain symlinks')
        if self.directory.is_dir() and not (self.directory / 'manifest.json').exists() and any(self.directory.iterdir()):
            raise CheckpointError('Use a dedicated empty run directory')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        self.identity = {'request': request.model_dump(mode='json'), 'models': dict(models)}
        if visual_review:
            from .review import REVIEW_POLICY
            self.identity['visual_review'] = REVIEW_POLICY
        if image_provider:
            self.identity['image_provider'] = image_provider
        self.fingerprint = hashlib.sha256(json.dumps(self.identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self._lock():
            if self._path('manifest.json').exists():
                self._read_manifest()
            else:
                self._write_manifest({'schema_version': 1, 'fingerprint': self.fingerprint, **self.identity, 'stages': {}})

    def _path(self, name: str) -> Path:
        path = self.directory / name
        if path.is_symlink():
            raise CheckpointError('Symlink checkpoint file rejected')
        return path

    def _lock(self):
        return _Lock(self._path('run.lock'))

    def _atomic_write(self, path: Path, data: bytes) -> None:
        temporary = self.directory / ('.part-' + uuid4().hex)
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)

    def brand_logo(self, data: bytes | None = None, *, allow_missing=False) -> bytes | None:
        """Local immutable logo snapshot, not a provider stage or a billed call."""
        request = self.identity['request']
        expected = request.get('logo_sha256')
        if not expected:
            if data is not None:
                raise CheckpointError('Unrequested brand logo')
            return None
        limit = 6 * 1024 * 1024

        def verify(raw):
            if not isinstance(raw, bytes) or not 0 < len(raw) <= limit or hashlib.sha256(raw).hexdigest() != expected:
                raise CheckpointError('Brand logo integrity check failed')
            return raw

        with self._lock():
            path = self._path('brand-logo.data')
            if path.exists():
                if not path.is_file() or not 0 < path.stat().st_size <= limit:
                    raise CheckpointError('Invalid brand logo snapshot')
                if data is not None:
                    verify(data)
                return verify(path.read_bytes())
            if data is None:
                if allow_missing:
                    return None
                raise CheckpointError('Missing brand logo snapshot')
            verify(data)
            self._atomic_write(path, data)
            return data

    def _write_manifest(self, state: dict) -> None:
        self._atomic_write(self._path('manifest.json'), json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2).encode())

    def _read_manifest(self) -> dict:
        path = self._path('manifest.json')
        if path.stat().st_size > 64_000:
            raise CheckpointError('Manifest exceeds limit')
        try:
            state = json.loads(path.read_text(encoding='utf-8'))
            identity = {'request': state['request'], 'models': state['models']}
            if 'visual_review' in state:
                identity['visual_review'] = state['visual_review']
            if 'image_provider' in state:
                identity['image_provider'] = state['image_provider']
            actual = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if state['schema_version'] != 1 or state['fingerprint'] != self.fingerprint or actual != self.fingerprint or not isinstance(state['stages'], dict):
                raise ValueError('identity mismatch')
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointError('Invalid checkpoint identity; request/models changed') from exc
        return state

    def _cached(self, name: str, stage: dict, *, limit: int) -> bytes:
        if stage.get('status') != 'complete':
            raise CheckpointError('Prior call failed or was interrupted; billing is unknown. Automatic retry blocked')
        path = self._path(name + '.data')
        if not path.is_file() or path.stat().st_size > limit:
            raise CheckpointError('Missing or oversized cached stage')
        data = path.read_bytes()
        if len(data) != stage.get('size_bytes') or hashlib.sha256(data).hexdigest() != stage.get('sha256'):
            raise CheckpointError('Cached stage integrity check failed')
        return data

    def reset_unfinished(self) -> list[str]:
        """Forget failed/interrupted stages; only on an owner-confirmed resume."""
        with self._lock():
            state = self._read_manifest()
            names = [name for name, stage in state['stages'].items()
                     if stage.get('status') != 'complete'
                     and name not in {'science-corrected-storyboard','science-corrected-review'}
                     and not (name == 'storyboard-quality' and
                              self.identity['request'].get('quality_policy_version') == 2)]
            for name in names:
                del state['stages'][name]
            if names:
                self._write_manifest(state)
            return names

    def _invalidate(self, state, names, reason):
        """Retain bounded provenance for an invalidated stage; do not touch unrelated files."""
        history = state.get('recovery_history', [])
        for name in sorted(set(names)):
            if name not in state['stages']:
                continue
            self._validate_name(name)
            previous = state['stages'].pop(name)
            history.append({'stage': name, 'status': previous.get('status'),
                            'sha256': previous.get('sha256'), 'reason': reason})
            # The old bytes remain private until the replacement is committed.
            # The manifest no longer considers them valid or billable cache hits.
        state['recovery_history'] = history[-50:]
        if names:
            self._write_manifest(state)

    def reset_recovery(self, strategy, *, scene=None, beat=None, visual_targets=()):
        """Apply a persisted bounded v1 recovery decision under the job lock.

        Pre-media invalidations never throw away already generated media. A
        science recheck is independent of the author checkpoint, and a speech
        replacement does not touch images or already verified earlier clips.
        """
        with self._lock():
            state = self._read_manifest()
            stages = state['stages']
            names = {n for n,stage in stages.items() if stage.get('status') != 'complete'}
            if strategy in {'rebuild_story','quality_review_only','science_review_only','science_recheck_only'}:
                if any(n.startswith('scene-') for n in stages):
                    raise CheckpointError('Refusing to change a story after media production started')
                if strategy == 'rebuild_story':
                    names |= {n for n in stages if n.startswith('storyboard') or n.startswith('science-') and n != 'science-sources'}
                elif strategy == 'quality_review_only':
                    names |= {n for n in stages if n in {'storyboard-quality','storyboard'} or n.startswith('science-') and n != 'science-sources'}
                elif strategy == 'science_review_only':
                    names |= {n for n in stages if n.startswith('science-') and n != 'science-sources'}
                else:
                    names.add('science-corrected-review')
            if strategy in {'visual_repair','visual_recheck_only'}:
                names.add('visual-recheck')
                if strategy == 'visual_repair':
                    for target in visual_targets:
                        index=target.get('scene_index') if isinstance(target,dict) else None
                        if type(index) is not int or not 0 <= index < 6:
                            raise CheckpointError('Invalid recovery visual target')
                        names |= {f'scene-{index:02}-image-revised',f'scene-{index:02}-regions'}
            if strategy == 'speech_reserve' and type(scene) is int and type(beat) is int and 0 <= scene < 6 and 0 <= beat < 10:
                names.add(f'scene-{scene:02}-beat-{beat:02}-speech')
            self._invalidate(state,names,strategy or 'unfinished')

    def recover_integrity(self):
        """Detect missing or corrupted material and invalidate its dependencies.

        The request/manifest identity itself stays fail-closed. A damaged
        image needs its region plan redone, but does not invalidate speech;
        a damaged screenplay invalidates all derived media.
        """
        with self._lock():
            state=self._read_manifest(); stages=state['stages']; bad=set()
            for name, stage in stages.items():
                self._validate_name(name)
                if stage.get('status') != 'complete':
                    continue
                try:
                    self._cached(name,stage,limit=12_000_000)
                except CheckpointError:
                    bad.add(name)
            if not bad:
                return []
            if any(name.startswith('storyboard') or name.startswith('science-') for name in bad):
                # All of these can affect the final script. Never reuse assets
                # whose source storyboard or evidence can no longer be proved.
                names=set(stages)
                if 'science-sources' not in bad:
                    names.discard('science-sources')
            else:
                names=set(bad)
                for name in bad:
                    match=re.fullmatch(r'(scene-0[0-5])-image(?:-revised)?',name)
                    if match:
                        prefix=match.group(1)
                        names |= {n for n in stages if n.startswith(prefix+'-') and ('image' in n or 'regions' in n)}
                        names |= {n for n in stages if n.startswith('visual-')}
                    elif name.startswith('visual-'):
                        names |= {n for n in stages if n.startswith('visual-') or n.endswith('-image-revised') or n.endswith('-regions')}
            self._invalidate(state,names,'integrity_failed')
            return sorted(names)

    def readiness_remaining(self, *, visual_advisory_only=False):
        """Provider checks are needed only for stages not yet checkpointed.

        Use after hash verification and recovery invalidation under the job
        lock. Any uncertainty conservatively requires the provider.
        """
        with self._lock():
            stages=self._read_manifest()['stages']
            def done(name): return stages.get(name,{}).get('status')=='complete'
            if not done('storyboard'):
                return {'storyboard':True,'image':True,'vision':True,'speech':True}
            try:
                name='science-corrected-storyboard' if done('science-corrected-storyboard') else 'storyboard'
                data=json.loads(self._cached(name,stages[name],limit=64_000))
                scenes=data['scenes']
                if not 1<=len(scenes)<=6:
                    raise ValueError('invalid scene count')
                imaging=any(not done(f'scene-{i:02}-image') for i in range(len(scenes)))
                vision=any(not done(f'scene-{i:02}-regions') for i in range(len(scenes)))
                speech=any(not done(f'scene-{i:02}-beat-{j:02}-speech') for i,s in enumerate(scenes) for j in range(len(s['beats'])))
                if self.identity.get('visual_review') and not done('visual-recheck') and not visual_advisory_only:
                    imaging=vision=True
                from .science import requires_science_review
                request=WhiteboardRequest.model_validate(self.identity['request'])
                science=requires_science_review(request) and not (done('science-review') and (not done('science-corrected-storyboard') or done('science-corrected-review')))
                return {'storyboard':science,'image':imaging,'vision':(vision and not visual_advisory_only) or science,'speech':speech}
            except (ValueError,TypeError,KeyError,CheckpointError):
                return {'storyboard':True,'image':True,'vision':True,'speech':True}

    def vision_readiness_remaining(self, *, initial_advisory_only=False, visual_advisory_only=False):
        """Use after recover_integrity/reset_recovery under the job lock.

        Recheck each referenced file before treating a role as cached, so a
        corrupted complete manifest entry cannot suppress the required probe.
        """
        with self._lock():
            stages = self._read_manifest()['stages']
            def done(name):
                stage = stages.get(name, {})
                if stage.get('status') != 'complete':
                    return False
                try:
                    self._cached(name, stage, limit=64_000)
                except CheckpointError:
                    return False
                return True
            review_enabled = bool(self.identity.get('visual_review'))
            storyboard_ready = done('storyboard')
            initial = review_enabled and not initial_advisory_only and (not storyboard_ready or not done('visual-review'))
            final = review_enabled and not visual_advisory_only and (not storyboard_ready or not done('visual-recheck'))
            regions = not visual_advisory_only
            if regions and storyboard_ready:
                try:
                    name = 'science-corrected-storyboard' if done('science-corrected-storyboard') else 'storyboard'
                    scenes = json.loads(self._cached(name, stages[name], limit=64_000))['scenes']
                    if not 1 <= len(scenes) <= 6:
                        raise ValueError('invalid scene count')
                    regions = any(not done(f'scene-{i:02}-regions') for i in range(len(scenes)))
                except (ValueError, TypeError, KeyError, CheckpointError):
                    pass
            return {'initial': initial, 'final': final, 'regions': regions}

    def reset_empty_science_sources(self, *, keep_completed_empty=False) -> None:
        """Recover only the free source lookup; preserve nonempty evidence and all paid stages."""
        name = 'science-sources'
        with self._lock():
            state = self._read_manifest()
            stage = state['stages'].get(name)
            if stage is None:
                return
            if stage.get('status') == 'complete':
                data = json.loads(self._cached(name, stage, limit=64_000))
                if data != {'sources': []} or keep_completed_empty:
                    return
            elif stage.get('status') not in ('running', 'interrupted_or_failed'):
                raise CheckpointError('Invalid science lookup checkpoint')
            del state['stages'][name]
            self._write_manifest(state)

    def load(self, name: str, *, limit: int = 12_000_000) -> bytes:
        self._validate_name(name)
        with self._lock():
            state = self._read_manifest()
            stage = state['stages'].get(name)
            if stage is None:
                raise CheckpointError('Stage has not completed')
            return self._cached(name, stage, limit=limit)

    def recover_science_annotation(self, raw, *, source_run_id, response_sha256, apply=False, for_repair=False):
        """Recover one already-paid, captured science review without a provider call.

        Every semantic field still goes through the same parser and evidence
        gates, bound to the exact completed storyboard and source checkpoints.
        Only an interrupted science-review can be recovered; no other stage or
        original provider response may be modified.
        """
        from uuid import UUID
        from .contracts import WhiteboardStoryboard
        from .science import (ScienceSources, assess_fact_review, effective_source_rows,
                              evidence_supported, science_fallback, correction_basis)
        request = WhiteboardRequest.model_validate(self.identity['request'])
        if request.science_policy_version < 2 or not re.fullmatch(r'[0-9a-f]{64}', response_sha256):
            raise CheckpointError('Invalid science recovery provenance')
        provenance = {'source_run_id': str(UUID(str(source_run_id))), 'response_sha256': response_sha256,
                      'repair': 'explanation_length_only'}
        with self._lock():
            state = self._read_manifest()
            stages = state['stages']
            stage = stages.get('science-review')
            if not stage or stage.get('status') not in ('interrupted_or_failed', 'complete'):
                raise CheckpointError('Science review not interrupted')
            story_model = WhiteboardStoryboard
            if request.visual_style == 'motion_lite':
                from .motion_direction import MotionStoryboard
                story_model = MotionStoryboard
            story = story_model.model_validate_json(self._cached('storyboard', stages['storyboard'], limit=64_000))
            saved_sources = ScienceSources.model_validate_json(self._cached('science-sources', stages['science-sources'], limit=64_000))
            prepared = ScienceSources(sources=effective_source_rows(request, saved_sources.sources))
            review = assess_fact_review(raw, prepared.sources, request, story)
            supported = evidence_supported(review, request, story)
            fallback = science_fallback(review, request, story, prepared)
            gate = 'editorial_fallback' if fallback else 'supported' if supported else 'blocked'
            if gate == 'blocked':
                if not for_repair:
                    return review, gate
                if correction_basis(review, request, story, prepared) is None:
                    raise CheckpointError('Blocked review is not eligible for targeted correction')
                provenance['blocked_review_preserved'] = True
            elif for_repair:
                raise CheckpointError('Science correction requires a genuinely blocked review')
            data = review.model_dump_json().encode()
            if len(data) > 64_000:
                raise CheckpointError('Recovered science checkpoint exceeds limit')
            if stage.get('status') == 'complete':
                if stage.get('offline_annotation_recovery') != provenance or self._cached('science-review', stage, limit=64_000) != data:
                    raise CheckpointError('Existing science checkpoint recovery differs')
                return review, gate
            if apply:
                self._atomic_write(self._path('science-review.data'), data)
                stage.update(status='complete', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                             recovered_without_provider=True, offline_annotation_recovery=provenance)
                self._write_manifest(state)
            return review, gate

    def recover_corrected_science_annotation(self, raw, *, source_run_id, response_sha256, apply=False):
        """Recover exactly the previously billed independent recheck, never re-author."""
        from uuid import UUID
        from .contracts import WhiteboardStoryboard
        from .science import (ScienceSources, FactReview, assess_fact_review, effective_source_rows,
                              evidence_supported, science_fallback, correction_basis, validate_science_correction)
        request = WhiteboardRequest.model_validate(self.identity['request'])
        if request.science_policy_version < 2 or not re.fullmatch(r'[0-9a-f]{64}', response_sha256):
            raise CheckpointError('Invalid corrected science recovery provenance')
        provenance = {'source_run_id': str(UUID(str(source_run_id))), 'response_sha256': response_sha256,
                      'repair': 'envelope_status_only'}
        with self._lock():
            state = self._read_manifest()
            stages = state['stages']
            name = 'science-corrected-review'
            stage = stages.get(name)
            if not stage or stage.get('status') not in ('interrupted_or_failed', 'complete'):
                raise CheckpointError('Corrected review not interrupted')
            basis = ['storyboard', 'science-review', 'science-sources', 'science-corrected-sources']
            stored = {key: self._cached(key, stages[key], limit=64_000) for key in basis + ['science-corrected-storyboard']}
            source_hashes = {key: stages[key]['sha256'] for key in basis}
            if stages['science-corrected-storyboard'].get('science_repair_source') != source_hashes:
                raise CheckpointError('Corrected storyboard provenance changed')
            source_hashes['science-corrected-storyboard'] = stages['science-corrected-storyboard']['sha256']
            story_model = WhiteboardStoryboard
            if request.visual_style == 'motion_lite':
                from .motion_direction import MotionStoryboard
                story_model = MotionStoryboard
            original = story_model.model_validate_json(stored['storyboard'])
            corrected = story_model.model_validate_json(stored['science-corrected-storyboard'])
            prior_review = FactReview.model_validate_json(stored['science-review'])
            prior_sources = ScienceSources.model_validate_json(stored['science-sources'])
            prior_sources = ScienceSources(sources=effective_source_rows(request, prior_sources.sources))
            verdicts = correction_basis(prior_review, request, original, prior_sources)
            if verdicts is None:
                raise CheckpointError('Original blocked review provenance changed')
            validate_science_correction(original, corrected, request, verdicts)
            # FactReviewer.use_prepared_sources uses this exact snapshot directly.
            prepared = ScienceSources.model_validate_json(stored['science-corrected-sources'])
            review = assess_fact_review(raw, prepared.sources, request, corrected)
            supported = evidence_supported(review, request, corrected)
            fallback = science_fallback(review, request, corrected, prepared)
            gate = 'editorial_fallback' if fallback else 'supported' if supported else 'blocked'
            if gate == 'blocked':
                return review, gate
            data = review.model_dump_json().encode()
            if len(data) > 64_000:
                raise CheckpointError('Recovered corrected review exceeds limit')
            if stage.get('status') == 'complete':
                if (stage.get('offline_annotation_recovery') != provenance
                        or stage.get('science_repair_source') != source_hashes
                        or self._cached(name, stage, limit=64_000) != data):
                    raise CheckpointError('Existing corrected review recovery differs')
                return review, gate
            if apply:
                self._atomic_write(self._path(name + '.data'), data)
                stage.update(status='complete', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                             recovered_without_provider=True, offline_annotation_recovery=provenance,
                             science_repair_source=source_hashes)
                self._write_manifest(state)
            return review, gate

    def record_science_correction(self, name):
        """Bind corrected output to the immutable original story, review and sources."""
        if name not in {'science-corrected-storyboard', 'science-corrected-review'}:
            raise CheckpointError('Unknown science correction stage')
        with self._lock():
            state = self._read_manifest()
            stages = state['stages']
            stage = stages[name]
            self._cached(name, stage, limit=64_000)
            basis = ['storyboard', 'science-review', 'science-sources', 'science-corrected-sources']
            if name == 'science-corrected-review':
                basis.append('science-corrected-storyboard')
            provenance = {}
            for key in basis:
                self._cached(key, stages[key], limit=64_000)
                provenance[key] = stages[key]['sha256']
            if stage.get('science_repair_source') not in (None, provenance):
                raise CheckpointError('Science correction provenance changed')
            if stage.get('science_repair_source') is None:
                stage['science_repair_source'] = provenance
                self._write_manifest(state)

    def record_import(self, name, *, source_job_id, source_model_id):
        from uuid import UUID
        source_job_id = str(UUID(str(source_job_id)))
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}', source_model_id):
            raise ValueError('Invalid imported source model ID')
        with self._lock():
            state = self._read_manifest()
            stage = state['stages'][name]
            self._cached(name, stage, limit=12_000_000)
            origin = {'source_job_id':source_job_id, 'source_model_id':source_model_id}
            if stage.get('imported_from') not in (None, origin):
                raise CheckpointError('Imported media provenance changed')
            stage['imported_from'] = origin
            self._write_manifest(state)

    @staticmethod
    def _validate_name(name: str) -> None:
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,79}', name):
            raise ValueError('Invalid stage name')

    async def _perform(self, name: str, callback, *, encode, decode, limit: int, before_start=None,
                       interrupted_value=None):
        self._validate_name(name)
        with self._lock():
            state = self._read_manifest()
            stage = state['stages'].get(name)
            if stage is not None:
                if interrupted_value is not None and stage.get('status') in ('running', 'interrupted_or_failed'):
                    # Do not retry an optional paid editorial stage whose billing
                    # may be unknown. Preserve its provenance and replace only
                    # the missing result with an explicitly unavailable review.
                    data = encode(interrupted_value)
                    if not isinstance(data, bytes) or not 0 < len(data) <= limit:
                        raise ValueError('Invalid interrupted-stage fallback')
                    checked = decode(data)
                    self._atomic_write(self._path(name + '.data'), data)
                    stage.update(status='complete', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                 recovered_without_provider=True)
                    self._write_manifest(state)
                    return checked
                return decode(self._cached(name, stage, limit=limit))
            stage_count = len(state['stages'])
            # A late redraw keeps all six old region plans for provenance and
            # can append up to six replacement layouts plus decision/audit.
            # Only these fixed metadata/stage names may use the bounded reserve.
            recovery_stage = (name in {'visual-decision-recovery', 'visual-layout-audit-recovered','visual-recheck'}
                              or re.fullmatch(r'scene-0[0-5]-recovered-regions', name) is not None)
            science_stages = {'science-corrected-storyboard','science-corrected-review','science-corrected-sources'}
            science_extra = 3 if name in science_stages or science_stages.issubset(state['stages']) else 0
            if stage_count >= (48 if recovery_stage else 40) + science_extra:
                raise CheckpointError('Stage count limit exceeded')
            if before_start is not None:
                before_start()
            state['stages'][name] = {'status': 'running', 'cost_usd': None, 'billing_status': 'unknown'}
            self._write_manifest(state)
            try:
                value = await callback()
                data = encode(value)
                if not isinstance(data, bytes) or not 0 < len(data) <= limit:
                    raise ValueError('Invalid stage output size')
                checked = decode(data)
                self._atomic_write(self._path(name + '.data'), data)
                state['stages'][name].update(status='complete', size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                self._write_manifest(state)
                return checked
            except BaseException:
                state['stages'][name]['status'] = 'interrupted_or_failed'
                self._write_manifest(state)
                raise

    async def json_stage(self, name: str, callback, model, *, before_start=None, interrupted_value=None):
        if interrupted_value is not None and (
            name != 'storyboard-quality' or self.identity['request'].get('quality_policy_version') != 2
        ):
            raise CheckpointError('Interrupted fallback is restricted to v2 advisory storyboard review')
        return await self._perform(name, callback, encode=lambda value: value.model_dump_json().encode(),
            decode=model.model_validate_json, limit=64_000, before_start=before_start,
            interrupted_value=interrupted_value)

    async def bytes_stage(self, name: str, callback, *, limit: int = 12_000_000):
        return await self._perform(name, callback, encode=lambda value: value, decode=lambda value: value, limit=limit)


class _Lock:
    def __init__(self, path: Path):
        self.path = path
        self.descriptor = None

    def __enter__(self):
        self.descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self.descriptor)
            self.descriptor = None
            raise CheckpointError('This run is already executing') from exc
        return self

    def __exit__(self, *args):
        if self.descriptor is not None:
            fcntl.flock(self.descriptor, fcntl.LOCK_UN)
            os.close(self.descriptor)
