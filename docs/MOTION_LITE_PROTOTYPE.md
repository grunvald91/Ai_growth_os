# Motion Lite phase 2 — offline prototype

This is not a new job format yet. The default worker still constructs MarkerSweepRenderer.
MotionLiteRenderer uses the same validated images, exact audio beat timing, MP4 encoder and output checks.
It replaces rectangular horizontal sweeps with fades and small non-cropping camera moves, returns to full image at scene end. No new model requests or dependencies. No claim of independent object movement or cross-scene transitions in this prototype.

Run the existing renderer tests (including synthetic Motion Lite MP4) via CI. Phase 1 server baseline remains a release gate. After baseline, compare renderers with same synthetic assets at default resolution and duration, record host and process resource use and API latency. Do not expose a production UI entry until the runtime budget and separate job format are implemented.
