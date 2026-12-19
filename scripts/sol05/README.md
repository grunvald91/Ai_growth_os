# SOL-05 — engine-driven sound pilot

Stacked on approved SOL-04 at `716c63f4db36b0f7370d5f25e035a83c9befb659`.
No production or provider changes. The workflow replays physical observations with the
approved voice/face plan, checks every original trace field, then remuxes the accepted H.264
bitstream without replacing picture or Russian dialogue.

- `cues.mjs`: frame-clock cues from new physical footfalls, latches, hinges, seat and power
  state. The score is driven by observed story events and decoded line bounds.
- `synth.py`: searchable catalog and seeded original Foley, atmosphere and score, no samples.
- `mix.py`: three separate sound role inputs may optionally set their own gain multipliers.
  For example `{"actions":{"footstep":1.1},"atmosphere":{"city":0.8},"music":{"music":0.9}}`.
  Role inputs cannot edit timing, world coordinates, file paths or another role's fields.
- Two MP4s, four WAV stems, mono WAV, timeline, provenance, decoded AAC checks and runner
  measurements. Premaster stems can be recombined using the gain recorded in the report.

All verification runs in Actions. The demo downloads the exact prior artifact from run
50368336726 and verifies its hashes. Archive this artifact past its hosted retention window.
The mixer itself accepts source and plan arguments and needs no network. Verification includes
numeric mono checks; the mono WAV is supplied for independent listening.
