"""Safety contract for the mode-only production rollout (no server access)."""
import copy
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

path = Path(__file__).resolve().parents[1] / "deploy/ops/booking_mcp_read_cutover.py"
spec = importlib.util.spec_from_file_location("booking_mcp_read_cutover", path)
cut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cut)


def overlay(mode="staged"):
    return {"services": {
        "api": {"image": "same-image", "environment": {
            cut.FLAG: cut.TRANSPORT[mode], **cut.STATIC_FLAGS,
            **{k: "${" + k + ":?Booking MCP key required}" for k in cut.KEYS},
            "RELEASE_SHA": "same-sha", "UNRELATED_FLAG": "keep"},
            "volumes": [{"type": "bind", "source": "/run/servgo-booking-mcp",
                         "target": "/run/servgo-booking-mcp", "read_only": True,
                         "bind": {"create_host_path": False}}]},
        **{name: {"image": "same-image", "environment": {
            cut.FLAG: "rest", **{k: "" for k in cut.KEYS},
            **{k: "false" for k in cut.STATIC_FLAGS if k != "SERVGO_BOOKING_MCP_URL"},
        }} for name in ("worker", "telegram")}
    }}


@pytest.mark.parametrize("old,new", [("staged", "read"), ("read", "staged")])
def test_only_api_read_flag_changes(old, new):
    source = overlay(old)
    saved = copy.deepcopy(source)
    result = cut.candidate_overlay(source, old, new)
    assert source == saved
    assert result["services"]["api"]["environment"][cut.FLAG] == cut.TRANSPORT[new]
    result["services"]["api"]["environment"][cut.FLAG] = cut.TRANSPORT[old]
    assert result == source


@pytest.mark.parametrize("field,value", [
    ("SERVGO_BOOKING_MCP_PREPARE_ENABLED", "true"),
    ("SERVGO_BOOKING_NATIVE_TOOLS_ENABLED", "true"),
    ("SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED", "false"),
    ("SERVGO_BOOKING_READ_TRANSPORT", "mcp"),
    ("SERVGO_BOOKING_MCP_SIGNING_KEY", "not-a-reference"),
])
def test_refuse_runtime_overlay_drift(field, value):
    source = overlay()
    source["services"]["api"]["environment"][field] = value
    with pytest.raises(RuntimeError):
        cut.candidate_overlay(source, "staged", "read")


def test_refuse_worker_scope_or_unsafe_socket():
    source = overlay()
    source["services"]["worker"]["environment"][cut.FLAG] = "mcp"
    with pytest.raises(RuntimeError, match="non_api_mode_mismatch"):
        cut.candidate_overlay(source, "staged", "read")
    source = overlay()
    source["services"]["api"]["volumes"][0]["read_only"] = False
    with pytest.raises(RuntimeError, match="overlay_socket_mismatch"):
        cut.candidate_overlay(source, "staged", "read")


@pytest.fixture
def host(tmp_path, monkeypatch):
    cfg = {"booking_mcp_mode": "staged", "base_image": "keep", "overlay_env": {}}
    config = tmp_path / "deploy.json"
    old = tmp_path / "overlay.json"
    old.write_text(json.dumps(overlay()))
    config.write_text(json.dumps(cfg))
    monkeypatch.setattr(cut, "CONFIG", config)
    monkeypatch.setattr(cut, "load_root_json", lambda p: json.loads(p.read_text()))
    monkeypatch.setattr(cut, "actor_scope", lambda: (7, 0))
    monkeypatch.setattr(cut, "healthy", Mock())
    state = {"files": ["base.yml", str(old)]}
    initial = state["files"][:]
    monkeypatch.setattr(cut, "running_set", lambda: (state["files"][:], str(tmp_path), Path(state["files"][-1])))
    def compose(files, cwd, apply):
        if apply:
            state["files"] = files[:]
    monkeypatch.setattr(cut, "compose", Mock(side_effect=compose))
    monkeypatch.setattr(cut, "run_probe", Mock(return_value=17))
    monkeypatch.setattr(cut, "atomic_config", Mock(side_effect=lambda data: config.write_text(json.dumps(data))))
    return cfg, config, old, state, initial


def test_preflight_has_no_production_changes(host):
    cfg, config, old, state, initial = host
    cut.cutover("read")
    assert state["files"] == initial
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()
    assert json.loads(config.read_text()) == cfg
    cut.run_probe.assert_called_once_with("pre", "rest", 7, 0)


def test_cutover_commits_config_only_after_postflight(host):
    cfg, config, old, state, initial = host
    def probe(phase, expected, uid, explicit, selected=0):
        assert json.loads(config.read_text()) == cfg
        if phase == "post":
            assert selected == 17 and expected == "mcp"
            assert json.loads(Path(state["files"][-1]).read_text())["services"]["api"]["environment"][cut.FLAG] == "mcp"
        return 17
    cut.run_probe.side_effect = probe
    cut.cutover("read", apply=True)
    assert json.loads(config.read_text()) == {**cfg, "booking_mcp_mode": "read"}
    assert state["files"] != initial
    assert json.loads(old.read_text()) == overlay()
    assert cut.compose.call_count == 2


def test_postflight_failure_restores_exact_previous_set(host):
    cfg, config, old, state, initial = host
    cut.run_probe.side_effect = [17, RuntimeError("contacts_read_failed")]
    with pytest.raises(RuntimeError, match="contacts_read_failed"):
        cut.cutover("read", apply=True)
    assert state["files"] == initial
    assert json.loads(config.read_text()) == cfg
    assert list(old.parent.glob("overlay-booking-*")) == []
    assert cut.compose.call_count == 3


def test_preflight_failure_blocks_compose(host):
    cut.run_probe.side_effect = RuntimeError("visits_read_failed")
    with pytest.raises(RuntimeError, match="visits_read_failed"):
        cut.cutover("read", apply=True)
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_running_set_drift_aborts_before_apply(host):
    cfg, config, old, state, initial = host
    cut.running_set = Mock(side_effect=[(initial, str(old.parent), old),
                                        (["changed"], str(old.parent), old)])
    with pytest.raises(RuntimeError, match="deployment_changed_during_preflight"):
        cut.cutover("read", apply=True)
    assert cut.compose.call_count == 1
    assert cut.compose.call_args.args[-1] is False
    cut.atomic_config.assert_not_called()


@pytest.mark.parametrize("output", ["booking_read_probe=ok:17\nsecret",
                                    "booking_read_probe=ok:999", "raw secret"])
def test_probe_redacts_and_rejects_scope_change(monkeypatch, output, capsys):
    monkeypatch.setattr(cut, "capture", lambda *a, **k: output)
    with pytest.raises(RuntimeError) as error:
        cut.run_probe("post", "mcp", 7, 0, 17)
    assert "secret" not in str(error.value)
    assert not capsys.readouterr().out


def test_remote_probe_compiles():
    compile(cut.PROBE, "<remote probe>", "exec")
