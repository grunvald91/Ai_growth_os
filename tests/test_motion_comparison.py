"""Full-resolution, offline A/B media verification on isolated CI runners."""
import shutil

import pytest

from scripts.diagnostics.motion_baseline import benchmark


@pytest.mark.parametrize("seconds", [30, 60])
def test_same_synthetic_assets_render_both_formats(tmp_path, seconds):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Local media tools required")
    # These are comparative CI measurements, never production resource claims.
    old = benchmark(seconds, tmp_path, "marker")
    new = benchmark(seconds, tmp_path, "motion")
    print({"comparison": [old, new]})
    for result in (old, new):
        assert result["requested_seconds"] == result["actual_seconds"] == seconds
        assert (result["width"], result["height"], result["fps"]) == (720, 1280, 20)
        assert result["output_bytes"] > 0
        assert result["paid_calls"] == 0
    assert list(tmp_path.iterdir()) == []
