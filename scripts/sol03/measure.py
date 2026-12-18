"""Linux probe: measure wall time and sampled process-tree RSS around the full render."""
import json
import os
from pathlib import Path
import subprocess
import time


def descendants_rss(root):
    processes = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            rest = stat.read_text().rsplit(")", 1)[1].split()
            processes[int(stat.parent.name)] = (int(rest[1]), int(rest[21]))
        except (OSError, ValueError, IndexError):
            continue
    seen = {root}
    while True:
        expanded = seen | {pid for pid, (parent, _) in processes.items() if parent in seen}
        if expanded == seen:
            break
        seen = expanded
    page_size = os.sysconf("SC_PAGE_SIZE")
    return sum(max(0, processes.get(pid, (0, 0))[1]) for pid in seen) * page_size


def main():
    directory = Path(__file__).resolve().parent
    output = Path(os.environ.get("SOL03_OUTPUT", directory / "artifacts")).resolve()
    output.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, SOL03_OUTPUT=str(output))
    if not env.get("SOL03_SOURCE_SHA"):
        env["SOL03_SOURCE_SHA"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=directory, text=True
        ).strip()
    start = time.monotonic()
    process = subprocess.Popen(["node", "render.mjs"], cwd=directory, env=env)
    peak, samples = 0, 0
    while process.poll() is None:
        peak = max(peak, descendants_rss(process.pid))
        samples += 1
        time.sleep(0.1)
    report = {
        "source_sha": env["SOL03_SOURCE_SHA"],
        "wall_seconds": round(time.monotonic() - start, 3),
        "sampled_peak_tree_rss_mib": round(peak / (1024**2), 2),
        "poll_interval_seconds": 0.1,
        "samples": samples,
        "method": "Linux /proc stat RSS, summed over Node and live descendants; "
                  "shared pages can be counted more than once, and spikes between samples can be missed",
        "cpu_count": os.cpu_count(),
        "exit_code": process.returncode,
    }
    text = json.dumps(report, indent=2) + "\n"
    (output / "performance.json").write_text(text)
    print(text, flush=True)
    return process.returncode


if __name__ == "__main__":
    raise SystemExit(main())
