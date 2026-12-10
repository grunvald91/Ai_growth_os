# Motion Lite release review

Offline comparison: identical synthetic imagery, audio, narration timing,
720x1280, 20 fps, both durations and the existing encoder. CI media checks
verify both formats; CI time/RSS is not evidence of production capacity.
For comparable process peaks run each command in its own process on the actual
worker, using existing authorized access and the same output volume:

    python -m scripts.diagnostics.motion_baseline --workdir /tmp
    python -m scripts.diagnostics.motion_baseline --render 30 --renderer marker
    python -m scripts.diagnostics.motion_baseline --render 30 --renderer motion
    python -m scripts.diagnostics.motion_baseline --render 60 --renderer marker
    python -m scripts.diagnostics.motion_baseline --render 60 --renderer motion

Run sequentially in a low-load window, never concurrently with real rendering.
Observe API responsiveness and the existing queue. The default off flag remains
mandatory until real-server measurements and visual QA with actual model output
are accepted. No external compute is introduced for production. Synthetic runs
do not spend AI credits. The motion storyboard now requires exactly two authored
beats per scene plus a local final CTA, matching existing approved call accounting.
Visual repair uses the original typed storyboard and cached audio with its own
approval. Production resource limits and a live paid quality sample remain
unverified; do not activate or claim rollout readiness from CI alone.

The diagnostic script is included in the existing worker image. The compose flag
MOTION_LITE_ENABLED defaults to false for both API and worker containers; do not
set it true before the production acceptance gate. CI logs only synthetic
measurements and run each renderer in an independent process for comparable RSS.

## Owner-authorized production trial — 2026-12-10

The owner explicitly approved enabling Motion Lite on production before the real-server benchmark, to test the feature personally. Production Compose defaults to true; API/worker receive the same setting. An explicit MOTION_LITE_ENABLED=false remains an emergency rollback. Local Settings still default to false. No additional infrastructure or paid test is authorized by this rollout. Production capacity and visual acceptance remain unmeasured.
