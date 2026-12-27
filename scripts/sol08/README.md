# SOL-08 — automatic semantic staging (synthetic acceptance)

Stacked on approved SOL-07 #671. No UI, model credentials, production job registration,
sound generation or deployment. The existing SOL-06 orchestrator owns the operation
ledger, cache and tenant/project namespace. Seven bounded creative role contracts plus a narrow semantic translator and independent semantic coverage auditor are projected
into independent location/type/actor/fragment scopes. The demonstration uses explicit
public synthetic role replies, not model generation. It calls the SOL-07 pipeline to
produce the accepted handoff at runtime, expands motion macros with shared code and
compiles the resulting SOL-02 project; it does not read the historic final SOL-02 film.

The initial catalog is deliberately narrow: one outdoor location, calibrated voxel
rig proportions, door/car/watch/parcel/curb, explicit macro coverage and exact
semantic state vocabulary, independently validated from source prose at the role boundary. A name/action/state
outside that vocabulary returns unsupported. Alternatives require owner approval.
SOL-02 is extended with typed parcel ownership, release, catch and handover actions,
while its closed schema, state sampling and resource claims remain in force.
The visual sidecar records bounded wardrobe, environment, face, camera and lighting
decisions. Generic staging uses SOL-03 actor IK, gait, boarding, gate and vehicle
constructors. No generated JavaScript is accepted. Initial timeline may grow to
fit calibrated action timings; dialogue is preserved exactly, playback silent.

The GitHub Actions artifact contains generated SOL-07 and SOL-02 JSON, individual
role replies, motion-hash and frame-state experiments, calls/cache records,
unsupported evidence, MP4s, contact sheets, physical trace, FFprobe, time and sampled
RSS. It explicitly distinguishes synthetic role decisions from actual neural generation.
Three stories and paraphrase/compound regressions use hand-labeled synthetic role outputs. The compiler does not inspect event text to select motions. State, dependencies, contact contracts and animation coverage are checked against stable IDs. The third story reorders existing primitives and uses new entity IDs. Each required action is checked during its relevant frame interval; full parcel grip is limited to 3 cm, and failed obligations block acceptance. Reports, videos and sampled geometry evidence remain available even if acceptance fails. Sampled oriented bounds are not a complete continuous collision simulator or a substitute for independent visual review. No claims about real-model quality.

## SOL-08.1 frame acceptance

The semantic translation and audit outputs are synthetic fixture labels, not
real-model evaluations. Full palm contacts now use the palm surface and item
local axes, independently of forearm angle. The per-frame gate includes palm,
finger, arm and torso oriented bounds against the parcel, exact grip/ownership,
and ballistic samples including the impact frame. Mandatory contact tolerance
remains 0.03 m. The previous review fixture had a 16.74 cm contact error and a
missing last-frame owner; the new artifact reports all checks even if blocked.

The GitHub Actions preflight runs the same physical/visibility sampling without
pixel encoding, uploads separate diagnostics promptly, then runs the full MP4
and camera/light comparisons. Preflight alone is not video acceptance. The full
job fails on blocking diagnostics and always uploads the evidence. The third
story uses distinct stable IDs and reordered existing actions.

## SOL-08.2 composition, editing and continuity

The renderer samples candidate views throughout an action. It checks actor
landmarks, visible contact markers, projected subject extent and frame
margin. Long action windows require at least 80% visibility and at most
0.4 seconds of continuous occlusion. Contact inserts evaluate the portion
where the key or handle is in use, and short physical events evaluate the
event and neighboring samples. Tight framing is permitted on an intentional
detail. Reports include actual frame ranges for shots and occlusions, with
a 0.7-second minimum for ordinary shots.

The trip, release, flight, catch and recovery share a single selected
camera. The report measures the gap between each hand contact point and
the projected parcel envelope during flight. The parcel retains its
ballistic trajectory and the same ownership transitions throughout.

A CTA adds approved speech at the semantic boundary. The action clock
continues, and speech after the CTA cannot begin before it ends. The
courier regression compares every physical and camera sample during the
stumble through recovery with and without a CTA. The inside-door closure
regression has its own generated SOL-07 passport and is trace-only.

The source of the before measurements is the SOL-08.1 artifact linked in
`staging-comparison.json`. All role outputs in these demonstrations come
from synthetic fixtures.

## SOL-08.3 speech timing handoff

The Python staging entry point exports versioned per-line minima using the
SOL-07 speech estimator, with the original pace and pauses. The compiler
requires this export. To assemble a previously saved plan, re-export the
approved passport through staging so the cached roles can be reused.

Speech is placed after the calibrated physical timeline is built. Cues keep
their text, order, and scene association. Consecutive lines share the scene
window after their individual minima have been reserved. The final visual
reserve can be used after a settled ending; auto mode can also extend that
ending within the 60-second SOL-02 ceiling. Fixed mode uses the already
planned visual window and must stay within its approved limit. Gesture-bound
and reveal-bound lines must fit their physical scene. A visual reveal after
an overlay CTA must also start at or after the CTA's compiled end. Conflicts
carry a scene, cue, owner, required and available frames and
`ready_for_voiceover: false`.

The `timing` sidecar is the preliminary contract for SOL-09. It records
the estimate source, FPS, duration mode and limits, baseline visual length,
protected physical intervals, visual reveal starts and each cue's half-open
range, minimum frames, scene link and scheduling bounds. A later speech pass
can replace the minima with measured durations, then run scheduling and
validate the published bounds and reveal constraints again. It must not
use the estimated ranges as measured audio durations. SOL-08 neither
synthesizes nor measures audio.

CI writes `speech-timing-comparison.md`, `speech-timing-comparison.json`,
`timing-conflicts-and-reveal.json`, `error-addressing.json`, and
`sol082-visual-invariance.json`. The latter compares executable staging,
camera and world data, visual sidecars, and all sampled world/camera states
to SOL-08.2. The renderer and motion assets are checked against the
accepted commit as well.
