"""Full-resolution, offline A/B media verification on isolated CI runners."""
import shutil
import json
import subprocess
import sys

import pytest

def isolated_benchmark(seconds, workdir, renderer):
    result = subprocess.run([sys.executable, '-c',
        'import json,sys; from pathlib import Path; from scripts.diagnostics.motion_baseline import benchmark; '
        'print(json.dumps(benchmark(int(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])))',
        str(seconds), str(workdir), renderer], capture_output=True, text=True, check=True, timeout=300)
    return json.loads(result.stdout)


@pytest.mark.parametrize("seconds", [30, 60])
def test_same_synthetic_assets_render_both_formats(tmp_path, seconds, pytestconfig):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Local media tools required")
    # These are comparative CI measurements, never production resource claims.
    old = isolated_benchmark(seconds, tmp_path, "marker")
    legacy_motion = isolated_benchmark(seconds, tmp_path, "motion")
    new = isolated_benchmark(seconds, tmp_path, "motion_compound")
    report = pytestconfig.pluginmanager.getplugin("terminalreporter")
    if report is not None:
        report.write_line("Synthetic renderer A/B (CI only): " + json.dumps([old, legacy_motion, new], sort_keys=True))
    for result in (old, legacy_motion, new):
        assert result["requested_seconds"] == result["actual_seconds"] == seconds
        assert (result["width"], result["height"], result["fps"]) == (720, 1280, 20)
        assert result["output_bytes"] > 0
        assert result["paid_calls"] == 0
    assert list(tmp_path.iterdir()) == []
