# Motion Lite — phase 1: baseline on existing Growth server

Separate creation format; no video model, GPU, extra host or changes to simple video.
This diagnostic does not launch jobs or access a database or model API.

Run on the actual existing worker, at an operator-approved low-load time. First collect a snapshot, then run one synthetic 30s render. Only after reviewing its results, run 60s separately. Do not execute concurrent synthetic tests or run during a real render. Use the existing authorized operator access; no credentials in logs or source. Example from a checkout at the reviewed revision, with working directory on a volume whose available space represents the render storage:

    python -m scripts.diagnostics.motion_baseline --workdir /tmp
    python -m scripts.diagnostics.motion_baseline --workdir /tmp --render 30
    python -m scripts.diagnostics.motion_baseline --workdir /tmp --render 60

Use the existing worker environment/dependencies, not a second server. Default command is read-only. Synthetic rendering creates and removes a temporary bundle; priority is lowered for the trial. It still consumes CPU/RAM. A point-in-time gate is not a continuous resource limit or concurrency lock. Initial conservative admission thresholds: 768 MiB effective available RAM, 1 GiB disk, load below 75% of effective CPU count. These are provisional, not verified production limits. Do not bypass blocked admission. Observe API health, latency and worker queue before/during/after. Record host/container limits and compare with ordinary operation.

Report wall time, process CPU, child CPU, process peak RSS and largest individual child peak RSS separately (not summed or interpreted as aggregate concurrent peak), file size, actual duration, and host/container snapshot. Synthetic shapes and tones are not a representative worst case; later compare with cached real materials after authorization. Container v2 counters are best-effort; absent counters mean unknown limits, not proof of unlimited capacity. The 30s and 60s runs use the same production renderer defaults: 720x1280, 20fps, FFmpeg two encoding threads. No additional paid calls.

Acceptance: measured reserve on actual host plus baseline 30/60 runs and no observed degradation of other services. Until then do not enable Motion Lite in production or claim a verified resource budget. Subsequent stage: a separate renderer using the same assets and existing queue, validated bounded effects, no change to legacy jobs.
