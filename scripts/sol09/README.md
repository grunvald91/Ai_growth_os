# SOL-09 automatic audio

The PR workflow first generates an approved SOL-07 passport, runs SOL-08,
and compiles the picture. The three accepted scenarios are regenerated
from the same fixtures, and the fourth uses the general door, actor and
parcel actions. No manually edited final SOL-02 project is an input.

Each public fixture uses explicitly synthetic role answers through the
SOL-06 engine. The pipeline is adapter-injected. The six contracts limit
what each role can select. The local Silero model and SOL-05 recording
are pinned by SHA-256. Audio is actual 48 kHz PCM and AAC. SOL-04 acoustic
mouth samples are selected by actor ID. Narration has no actor track.

The audio plan links speech to approved line and fragment IDs, and sound
transients to observed physical transitions. SOL-04 measured decoded
samples replace preliminary timing in SOL-08. The written SOL-02 scene
and camera data remain authoritative. The editor can allow a settled
terminal hold; a physically impossible placement fails with diagnostics.
The renderer is shared. Only the speaking mouth is replaced, keeping
staging expression, blink, and eye direction.

The existing SOL-05 mixer creates four WAV stems, full and no-music
masters, mono fold-down, AAC verification and measured audible onset.
The music uses the existing original SOL-05 procedural score. Its no-music
variant requires no new decisions or synthesis. The artifact includes
each WAV and its cache identity, an SRT, event and timing reports, the
typed plan, role receipts, resource measurements, and draft files even
if a later acceptance gate fails. Frame positions are half-open;
contact timing comes from simulated traces, not prose.

Limitations: the controlled catalog and physical actions are bounded.
Silero supports a compact set of prosody presets; expressive labels are
not proof of audible emotion, and the acoustic mouth shapes are not
phoneme timestamps. The automatic editor adjusts speech placement and
settled length and does not redesign accepted shot geometry.

## SOL-09.1 review evidence

The single-project render runs the same geometry as SOL-08 and checks the chosen
camera on each frame. It tests lines of sight to the active actor, visible
physical interaction and real moving door surfaces. A separate check samples
the measured speaker's face and mouth against the same opaque scene meshes.
The camera tries alternate view angles for obstructed intervals and prefers a
continuous shot for nearby lines if both faces can be seen. Existing visible
contact markers must survive camera changes. A failure is an explicit staging
error and the frame ranges are retained in the artifact. The motion report
compares the final video against compiled staging frame by frame.

The voice role maps approved emotions for arbitrary words. The real local
checkpoint receives SSML rate and pitch, with pitch for selected emphasized
words and supplied pronunciation hints. Approved pauses are inserted into PCM.
See the [Silero SSML controls](https://github.com/snakers4/silero-models/wiki/SSML).
The comparison job renders WAVs from the reviewed baseline and current code,
tests rate and pitch at a common seed, and records the measured durations and
voiced median frequencies. Native emotion, independent attack/release
controls, automatic lexical stress on arbitrary Russian text and word
alignment are not guaranteed. Acting quality and accent placement remain
listening judgments.

The final reaction uses the actual last audible sample. If an auto-timed
scene can safely settle, the editor reserves a half second after the last
line. Longer authored action after early dialogue remains in the video.
The four seeded soundscapes have separate spectral and level profiles,
bounded irregular birds/traffic, and a continuous crossfade at boundaries.

The eight cache experiments use the same synthesizer, renderer and mixer as
the main build. Each report identifies an actual executed stage versus
a verified checkpoint, and contains per-line WAV, stem, picture and master
SHA-256 values before and after. Disabling music selects the cached
music-free master, with no change to staging, dialogue or camera. The CI
profiles are local Silero inference and synthetic role responses.

## SOL-09.2 physical and audio acceptance

The shared staging renderer checks exact oriented meshes for the carried load,
the carrier's occupied body, and surrounding solids before camera review. It
measures penetration with a separating axis on all output frames and probes
intermediate rotations and positions on a distance-bounded grid. A measured
obstruction can trigger an adjusted walking direction, an offset waypoint, or
an earlier clearance move. A meeting may be moved beyond the swept doorway
with the distance between participants and the approved contact/ownership
sequence preserved. A two-handed grip is checked in steady carrying poses and
a single free hand can reach the door during a knock. The restaged project
feeds both the dialogue retiming and physical audio event extraction.
Each carried scene includes a per-class maximum, rejected penetrations, grip
measurements and the chosen edits in its clearance report. Unresolved geometry
fails before the camera can affect the decision. Geometry verification uses
sampled cuboid bounds rather than a continuous rigid-body engine.

The independent ambience stem uses a reduced broadband bed and a short,
frequency-selective envelope around significant physical sounds. Effective
levels depend on source distance, gait and the type of impact. The original
sound is retained as a pre-balance measurement and compared over 150 ms with
the new output in `foley-masking.json`. The timing envelope uses the physical
event and a stable reference waveform, so changing a Foley variant leaves the
ambience checkpoint stable. Final decoded loudness, true peak, dialogue
masking, AAC sample rate and cue alignment remain separate acceptance checks.
