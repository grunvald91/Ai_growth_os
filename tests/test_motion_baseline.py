from scripts.diagnostics.motion_baseline import MIB, blocked_reasons, snapshot


def healthy():
    return dict(effective_memory_headroom_bytes=1024 * MIB, disk_free_bytes=2048 * MIB,
                effective_cpus=2, host_load_1m=0.5, ffmpeg_available=True,
                ffprobe_available=True)


def test_trial_gate():
    assert blocked_reasons(healthy()) == []
    for field, value, reason in [
        ("effective_memory_headroom_bytes", None, "memory_headroom_below_768_mib"),
        ("effective_memory_headroom_bytes", 767 * MIB, "memory_headroom_below_768_mib"),
        ("disk_free_bytes", 100 * MIB, "disk_free_below_1_gib"),
        ("host_load_1m", 1.5, "cpu_load_too_high"),
        ("ffprobe_available", False, "media_tools_missing"),
    ]:
        assert reason in blocked_reasons(healthy() | {field: value})


def test_snapshot_is_read_only(tmp_path):
    result = snapshot(tmp_path)
    assert result["disk_free_bytes"] > 0
    assert result["effective_cpus"] > 0
    assert list(tmp_path.iterdir()) == []
