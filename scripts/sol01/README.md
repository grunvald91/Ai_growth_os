# SOL-01: 3D render feasibility

This folder is an isolated probe, not a feature flag or a new production renderer. The fixture
is original geometry, with no external media, AI, TTS, queue, tenant data, or production calls.

## Existing path (base 50711608220039cc259f9774df09dd452c3b2fd1)

1. `app/api/whiteboard.py`: Studio `studio_create` / API `api_create` call `_queue`.
   The chat path `app/dispatcher/executors.py:whiteboard_video` uses that same queue helper.
2. The live `_queue` calls `app/content/whiteboard/jobs.py:queue_job` /
   `_persist_job` to record the request and product-scoped task. The earlier helper
   `app/content/whiteboard/queue.py:queue_whiteboard` has no caller in the live API. `approve_job` confirms
   the saved digest before work is runnable. `app/team_worker.py` invokes
   `app/content/whiteboard/worker.py:run_whiteboard_once`, which claims the task,
   builds the provider pipeline and calls `produce` with checkpoints and a call ledger.
3. `app/content/whiteboard/pipeline.py:WhiteboardPipeline.produce` plans the storyboard,
   generates images/regions and calls `self.speech.synthesize` per beat.
   Provider implementations are in `adapters.py`; the worker selects the configured adapter.
4. `app/content/whiteboard/render.py:MarkerSweepRenderer.render_sync` synthesizes the
   current whiteboard visual timeline from stills, composes speech and encodes video with FFmpeg.
   For `motion_lite`, the worker instead selects `MotionStyledRenderer`.
   The worker writes `output/video.mp4` under `jobs.py:job_directory` in the
   product/task-scoped storage root. `app/api/whiteboard.py:studio_file` checks the job,
   completion and allowed filenames before returning the private output.
5. Existing controls: `tests/test_whiteboard_jobs.py`, `test_whiteboard_render.py`,
   `test_whiteboard_fish_audio.py`, `test_whiteboard_checkpoints.py` and the standard
   `.github/workflows/ci.yml`. The usual test job is unchanged; the probe adds a separate job.

## Run

On Ubuntu 22.04 x64 with Node 22.16.0, Python 3, Chromium runtime libraries, and
FFmpeg/ffprobe `4.4.2-0ubuntu0.22.04.1`:
```sh
cd scripts/sol01
npm ci --ignore-scripts
./node_modules/.bin/playwright install --only-shell chromium
npm run render
```

The acceptance run is the **ServGo SOL-01 software render** job in GitHub Actions CI on
the PR head SHA, on the standard GitHub-hosted Ubuntu 22.04 x64 image. Node and
all npm dependencies are pinned; the lockfile pins Playwright's browser revision
transitively. The probe refuses to render with a different FFmpeg/ffprobe build.
The GitHub runner image revision is reported rather than assumed immutable. No production secrets
or services are needed. All workflow Actions are pinned by commit.

The stationary camera captures 72 frames at `index / 24` with SwiftShader.
FFmpeg joins them as 720×1280 H.264 with a generated silent AAC track.
The probe asserts ffprobe dimensions, codec, frame count, rate and duration;
checks colors and car movement on **decoded MP4 frames** 0, 36 and 71;
checks the static upper half of the source frames and repeats frame 36 after frame 71
to verify independence of render order. These checks complement, not replace, visual review.

The Actions artifact contains the MP4, decoded PNGs, ffprobe JSON, WebGL strings,
time by stage, subprocess exit status and environment identifiers. Wall time excludes
dependency installation. Linux `/proc` measures sampled peak summed RSS of Node and
live descendants at nominal 100 ms intervals. It may double-count shared pages or miss
short peaks; do not compare or extrapolate it to a VPS. Browser setup/renderer failures
leave Actions logs and (when available) the WebGL report and failure screenshot.
