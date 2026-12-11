"""Opt-in CPU baseline for Motion Lite; no DB, provider, or customer data.

Run inside the existing Growth worker container on Linux. Default: snapshot only.
Synthetic rendering is explicitly selected with --render 30 or --render 60.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
import time
from uuid import UUID

MIB = 1024 * 1024


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _number(value):
    return int(value) if value and value.isdigit() else None


def snapshot(workdir):
    memory = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        key, _, value = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            memory[key] = int(value.split()[0]) * 1024
    current = _number(_read("/sys/fs/cgroup/memory.current"))
    limit = _number(_read("/sys/fs/cgroup/memory.max"))
    quota = (_read("/sys/fs/cgroup/cpu.max") or "").split()
    cpus = len(os.sched_getaffinity(0))
    if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]) > 0:
        cpus = min(cpus, int(quota[0]) / int(quota[1]))
    available = memory.get("MemAvailable")
    if limit is not None:
        available = min(available, max(0, limit - current)) if available is not None and current is not None else None
    load = os.getloadavg()[0]
    return {
        "host_memory_total_bytes": memory.get("MemTotal"),
        "host_memory_available_bytes": memory.get("MemAvailable"),
        "host_swap_total_bytes": memory.get("SwapTotal"),
        "host_swap_free_bytes": memory.get("SwapFree"),
        "cgroup_memory_current_bytes": current,
        "cgroup_memory_limit_bytes": limit,
        "effective_memory_headroom_bytes": available,
        "visible_cpus": os.cpu_count(),
        "effective_cpus": cpus,
        "host_load_1m": round(load, 2),
        "disk_free_bytes": shutil.disk_usage(workdir).free,
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "ffprobe_available": bool(shutil.which("ffprobe")),
    }


def blocked_reasons(info):
    reasons = []
    # Conservative trial gates, not measured capacity or a production SLA.
    if (info["effective_memory_headroom_bytes"] or 0) < 768 * MIB:
        reasons.append("memory_headroom_below_768_mib")
    if info["disk_free_bytes"] < 1024 * MIB:
        reasons.append("disk_free_below_1_gib")
    if not info["effective_cpus"] or info["host_load_1m"] >= info["effective_cpus"] * 0.75:
        reasons.append("cpu_load_too_high")
    if not info["ffmpeg_available"] or not info["ffprobe_available"]:
        reasons.append("media_tools_missing")
    return reasons


def benchmark(seconds, workdir, renderer_kind='marker'):
    from PIL import Image, ImageDraw
    from app.content.whiteboard.contracts import (
        WhiteboardBeat, WhiteboardRegion, WhiteboardRegionPlan, WhiteboardRequest,
        WhiteboardScene, WhiteboardSceneAssets,
    )
    from app.content.whiteboard.render import MarkerSweepRenderer
    from app.content.whiteboard.motion_direction import MotionScene
    from app.content.whiteboard.motion_style import MotionStyledRenderer
    if renderer_kind not in ('marker', 'motion', 'motion_compound'):
        raise ValueError('Unknown renderer')

    tone = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=24000", "-t", "4.0",
         "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"],
        capture_output=True, check=True, timeout=30,
    ).stdout
    scenes = []
    for i in range(seconds // 10):
        scene = WhiteboardScene(title=f"Synthetic scene {i}", beats=[
            WhiteboardBeat(label="First", narration="Synthetic benchmark first beat.", visual="Colored diagram on upper canvas"),
            WhiteboardBeat(label="Second", narration="Synthetic benchmark second beat.", visual="Colored diagram on lower canvas"),
        ])
        image = Image.new("RGB", (720, 1280), "white")
        draw = ImageDraw.Draw(image)
        for j in range(32):
            x = 35 + (j % 8) * 80
            y = 55 + (j // 8) * 130
            color = ((i * 43 + j * 23) % 256, (j * 19) % 256, (i * 71 + j * 31) % 256)
            draw.ellipse((x, y, x + 65, y + 65), fill=color)
            draw.rectangle((x, y + 650, x + 60, y + 715), fill=color)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        plan = WhiteboardRegionPlan(regions=[
            WhiteboardRegion(beat_index=0, box=(20, 20, 480, 480)),
            WhiteboardRegion(beat_index=0, box=(485, 20, 980, 480)),
            WhiteboardRegion(beat_index=1, box=(0, 500, 1000, 1000)),
        ])
        if i == seconds // 10 - 1:
            # Match the locally appended closing beat in production jobs.
            scene = WhiteboardScene(title=scene.title, beats=[*scene.beats,
                WhiteboardBeat(label="Summary", narration="Synthetic benchmark closing beat.",
                               visual="Final geometric illustration")])
            plan = WhiteboardRegionPlan(regions=[
                WhiteboardRegion(beat_index=0, box=(20, 20, 480, 480)),
                WhiteboardRegion(beat_index=0, box=(485, 20, 980, 480)),
                WhiteboardRegion(beat_index=1, box=(0, 500, 1000, 850)),
                WhiteboardRegion(beat_index=2, box=(0, 850, 1000, 1000)),
            ])
        if renderer_kind != "marker":
            # The first beat deliberately has two safely isolated regions.
            # Benchmark the compound path rather than merely timing old effects.
            effects = (("layer_focus", "camera_focus") if renderer_kind == "motion_compound"
                       else ("layer", "camera"))
            scene = MotionScene.model_validate({"title": scene.title, "beats": [
                {**beat.model_dump(), "motion": ("fade" if j == 2 else effects[j])}
                for j, beat in enumerate(scene.beats)]})
        scenes.append(WhiteboardSceneAssets(scene, buf.getvalue(), (tone,) * len(scene.beats), plan))
    request = WhiteboardRequest(product_id=UUID(int=0), topic="Synthetic render capacity test",
                                duration_seconds=seconds, scenes=len(scenes),
                                visual_style='motion_lite' if renderer_kind != 'marker' else 'whiteboard_marker')
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start_cpu = time.process_time()
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="motion-baseline-", dir=workdir) as temp:
        output = Path(temp) / "baseline.mp4"
        renderer = MotionStyledRenderer() if renderer_kind != 'marker' else MarkerSweepRenderer()
        duration = renderer.render_sync(tuple(scenes), output, request)
        elapsed = time.monotonic() - start
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        child_cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        return {
            "renderer": renderer_kind, "requested_seconds": seconds, "actual_seconds": duration,
            "wall_seconds": round(elapsed, 2),
            "python_cpu_seconds": round(time.process_time() - start_cpu, 2),
            "child_cpu_seconds": round(child_cpu, 2),
            "python_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
            "largest_child_peak_rss_bytes": after.ru_maxrss * 1024,
            "output_bytes": output.stat().st_size,
            "width": 720, "height": 1280, "fps": 20,
            "paid_calls": 0,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render", type=int, choices=(30, 60))
    parser.add_argument("--renderer", choices=("marker", "motion", "motion_compound"), default="marker")
    parser.add_argument("--workdir", type=Path, default=Path(tempfile.gettempdir()))
    args = parser.parse_args()
    info = snapshot(args.workdir)
    print(json.dumps({"snapshot": info}, sort_keys=True), flush=True)
    if args.render is None:
        return 0
    reasons = blocked_reasons(info)
    if reasons:
        print(json.dumps({"status": "blocked", "reasons": reasons}), flush=True)
        return 2
    os.nice(10)
    try:
        print(json.dumps({"status": "complete", "benchmark": benchmark(args.render, args.workdir, args.renderer)}), flush=True)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}), flush=True)
        return 1
    print(json.dumps({"after": snapshot(args.workdir)}, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
