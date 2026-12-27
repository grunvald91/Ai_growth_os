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
