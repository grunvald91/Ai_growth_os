# SOL-10

Run `python -m scripts.sol10.run inputs private-state evidence` in the same environment as SOL-09 with Pillow, NumPy, SciPy and FFmpeg. Use a fresh private workspace for each acceptance run. The workflow binds the five synthetic SOL-09 masters and SOL-07 staging to their SHA-256 digests and revision 32482e2. If GitHub expires the artifacts, regenerate the inputs using the SOL-09 workflow and update the audited manifest.

## Integration

Use Film(root, tenant, project).load(approved_passport, output_directory), then await inspect(film.assets, revision). The project id selects the SOL-09 output paths. The checks receive only projected components. The caller owns tenant authorization and supplies the trusted SOL-07 approval. Keep the content store private. Only publish when publish_allowed is true. This branch neither invokes a publisher nor changes production entry points.

To restore a damaged export, pass the current component manifest and a previously verified manifest of the same approved cut to repair. Use a monotonically increasing revision above the last returned revision. The head digest points to an immutable manifest. read(head) retrieves the manifest. The container record points at the selected MP4 by sha256. Worker callbacks are trusted local code and receive an issue, the allowed component digests and an attempt number. Code recomputes affected checks before advancing the head. The coordinator can derive individual display, continuity, speaker and subtitle fields from local evidence. Controls 1, 11, 12, 16 and 22 withhold the damaged component from the repair reference. An unresolved defect without a suitable reference requires review. Changing an approved cut needs a new revision and a new reference.

## Evidence limits

- Geometry uses rendered trace coordinates, SOL-08 contact/clearance probes and sampled interpolation. Sampling is bounded and does not prove continuous collision freedom. Rig traces alone cannot prove how a frame looks.
- Controls 1 and 12 also render selected frames through SOL-08 in Actions. Cases 7, 17, 18, 20, 21 and 24 mutate an encoded file. Cases 13–15 replace line WAVs. Other controls mutate scoped trace, state or editorial data. JSON restoration does not imply a newly rendered movie. MP4 restoration reuses the known-good encoded output. No generative restaging is attempted.
- ASR uses a local Whisper installation and cached multilingual weights or an injected recognizer. Transcript disagreement requires human review. Acoustic dynamics do not prove emotion. A known swapped waveform or a conflicting casting record is distinct from identifying an unseen voice.
- The optional semantic adapter receives scoped media only. Its text is unconfirmed and cannot authorize repairs. The CI simulator exercises transport and caching only. No paid inference or publishing is configured.
- The reports separate pre-existing observations from regressions. A verified control means the introduced finding disappeared and the immutable components returned to the original baseline. The overall status can still require review.

## Physical clock versus viewer reading

The dial checker projects all 28 segment centers into the decoded frame using SOL-03 marker coordinates. Green pixels determine lit segments. It accounts for an upside-down dial and reports unreadable digits separately. For a reversed insert on the original not-today master the acceptance job also invokes the original SOL-08 wrist camera on the held frames. The separate candidate MP4 retains the original AAC, re-encodes the video and gets a second pixel reading. This only repairs the insert. It does not resolve other findings or authorize publication.
