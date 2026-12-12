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
            **{k: str(i+1)*64 for i,k in enumerate(cut.KEYS)},
            "RELEASE_SHA": "same-sha", "UNRELATED_FLAG": "keep"},
            "volumes": [{"type": "bind", "source": "/run/servgo-booking-mcp",
                         "target": "/run/servgo-booking-mcp", "read_only": True,
                         "bind": {"create_host_path": False}}]},
        **{name: {"image": "same-image", "environment": {
            cut.FLAG: "rest", **{k: "" for k in cut.KEYS},
            **{k: "false" for k in cut.STATIC_FLAGS if k != "SERVGO_BOOKING_MCP_URL"},
        }} for name in ("worker", "telegram")}
    }}


def facts(document):
    result = {}
    for name, service in document["services"].items():
        env = service["environment"]
        settings = {k: cut.effective(env, k) for k in cut.DEFAULTS}
        settings.update({k: cut.digest(env.get(k)) for k in cut.KEYS})
        result[name] = {"env": copy.deepcopy(env), "settings": settings, "running": True,
                        "hash": "1"*64 if env.get(cut.FLAG) == "rest" else "2"*64,
                        "image": service["image"], "mounts": [
            {"Type": v["type"], "Source": v["source"], "Destination": v["target"],
             "RW": not v["read_only"]} for v in service.get("volumes", [])]}
    return result


@pytest.mark.parametrize("old,new", [("staged", "read"), ("read", "staged")])
def test_only_api_read_flag_changes(old, new):
    source = overlay(old)
    candidate = overlay(new)
    cut.verify_minimal_diff(source, candidate, new)
    candidate["services"]["api"]["environment"]["UNRELATED_FLAG"] = "changed"
    with pytest.raises(RuntimeError, match="compose_candidate_changes_unrelated_settings"):
        cut.verify_minimal_diff(source, candidate, new)


@pytest.mark.parametrize("field,value", [
    ("SERVGO_BOOKING_MCP_PREPARE_ENABLED", "true"),
    ("SERVGO_BOOKING_NATIVE_TOOLS_ENABLED", "true"),
    ("SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED", "false"),
    ("SERVGO_BOOKING_READ_TRANSPORT", "mcp"),
    ("SERVGO_BOOKING_MCP_SIGNING_KEY", "wrong"),
])
def test_refuse_runtime_overlay_drift(field, value):
    source = overlay()
    actual = facts(source)
    actual["api"]["env"][field] = value
    with pytest.raises(RuntimeError):
        cut.observed_mode(source, actual)


def test_refuse_worker_scope_or_unsafe_socket():
    source = overlay()
    actual = facts(source)
    actual["worker"]["env"][cut.FLAG] = "mcp"
    with pytest.raises(RuntimeError):
        cut.observed_mode(source, actual)
    actual = facts(source)
    actual["api"]["mounts"][0]["RW"] = True
    with pytest.raises(RuntimeError):
        cut.observed_mode(source, actual)


@pytest.mark.parametrize("saved", [None, "disabled", "read", "staged"])
def test_legacy_config_reconciles_verified_staged_mode(saved):
    source = {"base_image": "keep", "overlay_env": {"UNRELATED_FLAG": "keep"}}
    if saved is not None:
        source["booking_mcp_mode"] = saved
    original = copy.deepcopy(source)
    assert cut.reconciled_config(source, "staged", "read") == {
        "booking_mcp_mode": "read", "base_image": "keep", "overlay_env": {"UNRELATED_FLAG": "keep"}}
    assert source == original


@pytest.mark.parametrize("mode", ["native", "prepare", "unknown"])
def test_refuse_unsupported_saved_mode(mode):
    with pytest.raises(RuntimeError, match="unsupported_saved_mode"):
        cut.reconciled_config({"booking_mcp_mode": mode, "overlay_env": {}}, "staged", "read")


def test_legacy_flags_removed_only_if_verified_and_secrets_refused():
    cfg = {"overlay_env": {cut.FLAG: "rest", "UNRELATED_FLAG": "keep"}}
    assert cut.reconciled_config(cfg, "staged", "read")["overlay_env"] == {"UNRELATED_FLAG": "keep"}
    cfg["overlay_env"][cut.FLAG] = "unknown"
    with pytest.raises(RuntimeError, match="legacy_overlay_flag_conflict"):
        cut.reconciled_config(cfg, "staged", "read")
    cfg["overlay_env"][cut.KEYS[0]] = "secret"
    with pytest.raises(RuntimeError, match="legacy_secret_in_overlay"):
        cut.reconciled_config(cfg, "staged", "read")


def test_legacy_defaults_and_boolean_spelling():
    source = overlay()
    env = source["services"]["api"]["environment"]
    for key in (cut.FLAG, "SERVGO_BOOKING_MCP_PREPARE_ENABLED",
                "SERVGO_BOOKING_NATIVE_TOOLS_ENABLED", "SERVGO_BOOKING_MCP_URL"):
        del env[key]
    env["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] = "1"
    assert cut.observed_mode(source, facts(source)) == "staged"


def test_mixed_legacy_overlay_does_not_allow_worker_keys():
    source = overlay()
    source["services"]["telegram"]["environment"][cut.KEYS[0]] = "1"*64
    with pytest.raises(RuntimeError, match="runtime_mode_not_safe"):
        cut.observed_mode(source, facts(source))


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
    def resolved(files, cwd):
        doc = json.loads(old.read_text())
        for filename in files[2:]:
            override = json.loads(Path(filename).read_text())["services"]["api"]
            api = doc["services"]["api"]
            for key, value in override.get("environment", {}).items():
                api["environment"][key] = str(cut.KEYS.index(key)+1)*64 if key in cut.KEYS and value == cut.REFERENCES[key] else value
            if "volumes" in override:
                api["volumes"] = [v for v in api.get("volumes", []) if v["target"] != cut.SOCKET] + override["volumes"]
        return doc
    monkeypatch.setattr(cut, "resolved_compose", resolved)
    monkeypatch.setattr(cut, "all_facts", lambda: facts(resolved(state["files"], str(tmp_path))))
    monkeypatch.setattr(cut, "compose_hash", lambda files, cwd:
                        facts(resolved(files, cwd))["api"]["hash"])
    monkeypatch.setattr(cut, "verify_deploy_generator", Mock())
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
    cut.run_probe.assert_called_once_with("pre", "rest", 7, 0, target_transport="mcp")


def test_cutover_commits_config_only_after_postflight(host):
    cfg, config, old, state, initial = host
    def probe(phase, expected, uid, explicit, selected=0, **kwargs):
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
    assert json.loads(Path(state["files"][-1]).read_text()) == {
        "services": {"api": {"environment": {cut.FLAG: "mcp"}}}}


def test_postflight_failure_restores_exact_previous_set(host):
    cfg, config, old, state, initial = host
    cut.run_probe.side_effect = [17, RuntimeError("contacts_read_failed"), 17]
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


@pytest.mark.parametrize("output", ["booking_read_probe=ok:17\nbooking_read_probe=ok:17",
                                    "booking_read_probe=ok:999", "raw secret"])
def test_probe_redacts_and_rejects_scope_change(monkeypatch, output, capsys):
    monkeypatch.setattr(cut, "capture", lambda *a, **k: output)
    with pytest.raises(RuntimeError) as error:
        cut.run_probe("post", "mcp", 7, 0, 17)
    assert "secret" not in str(error.value)
    assert not capsys.readouterr().out


def test_remote_probe_compiles():
    compile(cut.PROBE, "<remote probe>", "exec")
    compile(cut.SETTINGS_PROBE, "<settings probe>", "exec")


def test_missing_saved_mode_is_repaired_only_after_verified_cutover(host):
    cfg, config, old, state, initial = host
    del cfg["booking_mcp_mode"]
    config.write_text(json.dumps(cfg))
    cut.cutover("read", apply=True)
    assert json.loads(config.read_text()) == {**cfg, "booking_mcp_mode": "read"}
    cut.verify_deploy_generator.assert_called_once_with({**cfg, "booking_mcp_mode": "read"})


def test_missing_saved_mode_dry_run_does_not_repair(host):
    cfg, config, old, state, initial = host
    del cfg["booking_mcp_mode"]
    config.write_text(json.dumps(cfg))
    cut.cutover("read", apply=False)
    assert json.loads(config.read_text()) == cfg
    cut.compose.assert_not_called()


def test_already_read_repairs_saved_mode_without_recreate(host):
    cfg, config, old, state, initial = host
    old.write_text(json.dumps(overlay("read")))
    cfg["booking_mcp_mode"] = "disabled"
    config.write_text(json.dumps(cfg))
    cut.cutover("read", apply=True)
    assert json.loads(config.read_text())["booking_mcp_mode"] == "read"
    cut.compose.assert_not_called()


def test_failed_future_deploy_generator_blocks_writes(host):
    cut.verify_deploy_generator.side_effect = RuntimeError("installed_deploy_helper_not_mode_aware")
    with pytest.raises(RuntimeError, match="installed_deploy_helper_not_mode_aware"):
        cut.cutover("read", apply=True)
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_failed_reconciled_cutover_preserves_stale_original(host):
    cfg, config, old, state, initial = host
    cfg["booking_mcp_mode"] = "disabled"
    config.write_text(json.dumps(cfg))
    cut.run_probe.side_effect = [17, RuntimeError("contacts_read_failed"), 17]
    with pytest.raises(RuntimeError, match="contacts_read_failed"):
        cut.cutover("read", apply=True)
    assert state["files"] == initial
    assert json.loads(config.read_text()) == cfg


def test_all_differences_are_reported_without_values(capsys):
    runtime = overlay()
    actual = facts(runtime)
    source = copy.deepcopy(runtime)
    env = source["services"]["api"]["environment"]
    env["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] = "false"
    env["SERVGO_BOOKING_MCP_URL"] = "https://private-value.invalid"
    env[cut.KEYS[0]] = "private-secret"
    del source["services"]["api"]["volumes"]
    differences = cut.configuration_differences(source, actual)
    assert len(differences) == 4
    assert all("private-" not in item for item in differences)
    assert cut.live_mode(actual) == "staged"


def test_repair_candidate_changes_only_owned_fields():
    source = overlay()
    source["services"]["api"]["environment"]["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] = "false"
    del source["services"]["api"]["volumes"]
    cut.verify_minimal_diff(source, overlay("read"), "read", repair=True)
    candidate = overlay("read")
    candidate["services"]["worker"]["environment"]["UNRELATED"] = "changed"
    with pytest.raises(RuntimeError, match="compose_candidate_changes_unrelated_settings"):
        cut.verify_minimal_diff(source, candidate, "read", repair=True)


def test_rollback_override_contains_references_never_key_values():
    runtime = overlay()
    old = copy.deepcopy(runtime)
    old["services"]["api"]["environment"][cut.KEYS[0]] = ""
    old["services"]["api"]["environment"]["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] = "false"
    del old["services"]["api"]["volumes"]
    patch = cut.rollback_override(old, facts(runtime))
    assert patch["services"]["api"]["environment"][cut.KEYS[0]] == cut.REFERENCES[cut.KEYS[0]]
    assert "1"*64 not in json.dumps(patch)
    assert patch["services"]["api"]["volumes"] == [cut.MOUNT]


def test_unreproducible_rollback_blocks_recreation(host, monkeypatch):
    cfg, config, old, state, initial = host
    monkeypatch.setattr(cut, "compose_hash", lambda *a: "9"*64)
    with pytest.raises(RuntimeError, match="rollback_configuration_not_reproducible"):
        cut.cutover("read", apply=True)
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()
    assert not list(old.parent.glob("overlay-booking-*"))


def test_repair_legacy_compose_drift_and_persist_mode(host, monkeypatch):
    cfg, config, old, state, initial = host
    previous_runtime = facts(overlay())
    stale = overlay()
    stale["services"]["api"]["environment"]["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] = "false"
    stale["services"]["api"]["environment"][cut.KEYS[0]] = ""
    stale["services"]["api"]["environment"][cut.KEYS[1]] = ""
    del stale["services"]["api"]["volumes"]
    old.write_text(json.dumps(stale))
    real_facts = cut.all_facts
    monkeypatch.setattr(cut, "all_facts", lambda: previous_runtime if state["files"] == initial else real_facts())
    def compose_hash(files, cwd):
        doc = cut.resolved_compose(files, cwd)
        return ("9"*64 if not cut.socket_mount_ok(doc["services"]["api"].get("volumes", []))
                else facts(doc)["api"]["hash"])
    monkeypatch.setattr(cut, "compose_hash", compose_hash)
    cut.cutover("read", apply=True)
    assert json.loads(config.read_text())["booking_mcp_mode"] == "read"
    assert json.loads(Path(state["files"][-1]).read_text()) == cut.canonical_override("read")
    assert len(list(old.parent.glob("overlay-booking-*"))) == 1


def test_repair_rejects_candidate_keys_that_differ_from_live(host, monkeypatch):
    cfg, config, old, state, initial = host
    base = cut.resolved_compose
    def resolved(files, cwd):
        doc = base(files, cwd)
        if len(files) > 2:
            doc["services"]["api"]["environment"][cut.KEYS[0]] = "9"*64
        return doc
    monkeypatch.setattr(cut, "resolved_compose", resolved)
    with pytest.raises(RuntimeError):
        cut.cutover("read", apply=True)
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_runtime_probe_secret_fingerprints_are_not_raw_values():
    assert "get_secret_value()" in cut.SETTINGS_PROBE
    assert "hashlib.sha256(value.encode()).hexdigest()" in cut.SETTINGS_PROBE


def test_real_compose_resolves_reference_and_hash(tmp_path, monkeypatch):
    # No image pull or container creation: exercise the installed Compose CLI.
    import os
    import subprocess
    if os.getenv("BOOKING_REQUIRE_COMPOSE") != "1":
        pytest.skip("Compose CLI is required in the dedicated CI contract job")
    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{key}={i+1}" + str(i+1)*63 + "\n" for i,key in enumerate(cut.KEYS)))
    base = tmp_path / "base.json"
    initial = overlay()
    for key in cut.KEYS:
        initial["services"]["api"]["environment"][key] = cut.REFERENCES[key]
    base.write_text(json.dumps(initial))
    monkeypatch.setattr(cut, "PROJECT", ["docker", "compose", "--project-name", "booking-contract",
                                        "--env-file", str(env_file)])
    for key in cut.KEYS:
        monkeypatch.delenv(key, raising=False)
    initial_doc = cut.resolved_compose([str(base)], str(tmp_path))
    initial_hash = cut.compose_hash([str(base)], str(tmp_path))
    assert cut.socket_mount_ok(initial_doc["services"]["api"]["volumes"])
    candidate = cut.write_override(tmp_path, "read", cut.canonical_override("read"))
    files = [str(base), candidate]
    after = cut.resolved_compose(files, str(tmp_path))
    cut.verify_minimal_diff(initial_doc, after, "read", repair=True)
    assert cut.compose_hash(files, str(tmp_path)) != initial_hash
    restored = cut.write_override(tmp_path, "rollback", cut.canonical_override("staged"))
    assert cut.compose_hash([str(base), restored], str(tmp_path)) == initial_hash


def test_legacy_disabled_socket_and_empty_references_reconciled():
    cfg = {"overlay_env": {cut.FLAG: "rest", "SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED": False,
                           cut.KEYS[0]: "", cut.KEYS[1]: cut.REFERENCES[cut.KEYS[1]], "OTHER": "keep"}}
    assert cut.reconciled_config(cfg, "staged", "read")["overlay_env"] == {"OTHER": "keep"}
    cfg["overlay_env"]["SERVGO_BOOKING_NATIVE_TOOLS_ENABLED"] = "true"
    with pytest.raises(RuntimeError, match="legacy_overlay_flag_conflict"):
        cut.reconciled_config(cfg, "staged", "read")


def test_runtime_facts_parses_framed_settings_without_leaking_logs(monkeypatch, capsys):
    doc = overlay()
    actual = facts(doc)["api"]
    obj = {"Config": {"Env": [f"{k}={v}" for k,v in actual["env"].items()],
                      "Image": actual["image"], "Labels": {"com.docker.compose.config-hash": actual["hash"]}},
           "Mounts": actual["mounts"], "State": {"Running": True, "Restarting": False}}
    def capture(args, **kw):
        if args[1] == "inspect":
            return json.dumps([obj])
        return "private-startup-log\nbooking_runtime_settings=" + json.dumps(actual["settings"])
    monkeypatch.setattr(cut, "capture", capture)
    result = cut.runtime_facts("ai-growth-os-api-1")
    assert result["settings"] == actual["settings"]
    assert result["hash"] == actual["hash"]
    assert "private-startup-log" not in capsys.readouterr().out


def test_runtime_probe_reports_all_missing_fields(monkeypatch, capsys):
    values = facts(overlay())["api"]["settings"]
    values[cut.FLAG] = None
    values[cut.KEYS[0]] = None
    obj = {"Config": {"Env": None, "Image": "test", "Labels": None},
           "Mounts": None, "State": {"Running": True, "Restarting": False}}
    monkeypatch.setattr(cut, "capture", lambda args, **kw: json.dumps([obj]) if args[1] == "inspect"
                        else "booking_runtime_settings=" + json.dumps(values))
    with pytest.raises(RuntimeError, match="runtime_settings_schema_mismatch"):
        cut.runtime_facts("ai-growth-os-api-1")
    output = capsys.readouterr().out
    assert "api:" + cut.FLAG.lower() in output
    assert "api:" + cut.KEYS[0].lower() in output


def test_compose_omitted_environment_is_diagnosed_not_key_error():
    doc = overlay()
    actual = facts(doc)
    del doc["services"]["api"]["environment"]
    differences = cut.configuration_differences(doc, actual)
    assert any("unix_socket_enabled" in value for value in differences)
    assert any("signing_key" in value for value in differences)


def test_compose_hash_uses_project_working_directory(monkeypatch):
    capture = Mock(return_value="api " + "1"*64)
    monkeypatch.setattr(cut, "capture", capture)
    assert cut.compose_hash(["/opt/a.yml"], "/opt/project") == "1"*64
    assert capture.call_args.kwargs["cwd"] == "/opt/project"


def test_unknown_exception_messages_are_never_printed(capsys):
    try:
        raise KeyError("private-token-value")
    except KeyError as exc:
        cut.report_error(exc)
    cut.report_error(RuntimeError("private_token_value"))
    cut.report_error(RuntimeError("runtime_static_mode_mismatch"))
    output = capsys.readouterr().out
    assert "private-token-value" not in output
    assert "private_token_value" not in output
    assert "missing_field" in output
    assert "unexpected_exception" in output


def test_audit_continues_after_compose_and_worker_failure(host, monkeypatch, capsys):
    all_runtime = facts(overlay())
    monkeypatch.setattr(cut, "resolved_compose", Mock(side_effect=KeyError("private compose data")))
    def info(name):
        if name.endswith("worker-1"):
            raise AttributeError("private worker data")
        return all_runtime["api" if name.endswith("api-1") else "telegram"]
    monkeypatch.setattr(cut, "runtime_facts", Mock(side_effect=info))
    monkeypatch.setattr(cut, "urlopen", Mock(side_effect=OSError("private network error")))
    with pytest.raises(RuntimeError, match="audit_blocked"):
        cut.audit()
    output = capsys.readouterr().out
    assert "compose_resolved:failed:unexpected_exception:missing_field" in output
    assert "worker_settings:failed:unexpected_exception:missing_attribute" in output
    assert "telegram_settings:ok" in output
    assert "owner_scope:ok" in output
    assert "read_adapters:ok" in output
    assert "private" not in output.replace("host_socket_not_private", "")
    cut.run_probe.assert_called_once_with("audit", "rest", 7, 0, target_transport="mcp")
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_read_probe_reports_all_adapter_failures_and_redacts_unknown(monkeypatch, capsys):
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "booking_read_probe=failed:options_read_failed,contacts_read_failed,visits_read_failed")
    with pytest.raises(RuntimeError, match="read_adapters_failed"):
        cut.run_probe("audit", "rest", 7, 0, target_transport="mcp")
    output = capsys.readouterr().out
    assert all("booking_read_adapter=" + code in output for code in (
        "options_read_failed", "contacts_read_failed", "visits_read_failed"))
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "booking_read_probe=failed:options_read_failed,private_secret")
    with pytest.raises(RuntimeError, match="unexpected_probe_output"):
        cut.run_probe("audit", "rest", 7, 0, target_transport="mcp")
    assert not capsys.readouterr().out


def test_main_audit_never_accepts_apply(monkeypatch):
    import sys
    monkeypatch.setattr(cut.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["audit.py", "audit", "true"])
    audit = Mock()
    monkeypatch.setattr(cut, "audit", audit)
    with pytest.raises(SystemExit):
        cut.main()
    audit.assert_not_called()


def test_probe_framing_ignores_startup_noise_but_not_duplicate_results(monkeypatch, capsys):
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "private startup data\nbooking_read_probe=ok:17")
    assert cut.run_probe("audit", "rest", 7, 0) == 17
    assert capsys.readouterr().out == "booking_read_audit=ok\n"
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "booking_read_probe=probe_import_failed")
    with pytest.raises(RuntimeError, match="probe_import_failed"):
        cut.run_probe("audit", "rest", 7, 0)


def test_partial_differences_do_not_hide_available_services():
    document = overlay()
    actual = facts(document)
    del actual["worker"]
    document["services"]["api"]["environment"][cut.FLAG] = "mcp"
    del document["services"]["telegram"]
    differences = cut.configuration_differences(document, actual, partial=True)
    assert "api:" + cut.FLAG.lower() + ":compose_vs_app" in differences
    assert "telegram:compose_service_missing" in differences
    assert not any(item.startswith("worker:") for item in differences)


def test_audit_marks_missing_dependencies_and_checks_remaining_drift(host, monkeypatch, capsys):
    all_runtime = facts(overlay())
    document = overlay()
    document["services"]["api"]["environment"][cut.FLAG] = "mcp"
    monkeypatch.setattr(cut, "resolved_compose", lambda *a: document)
    monkeypatch.setattr(cut, "compose_hash", lambda *a: "1"*64)
    def runtime(name):
        if name.endswith("worker-1"):
            raise RuntimeError("runtime_settings_schema_mismatch")
        return all_runtime["api" if name.endswith("api-1") else "telegram"]
    monkeypatch.setattr(cut, "runtime_facts", runtime)
    with pytest.raises(RuntimeError, match="audit_blocked"):
        cut.audit()
    output = capsys.readouterr().out
    assert "booking_read_mismatch=api:" + cut.FLAG.lower() + ":compose_vs_app" in output
    assert "booking_read_audit=live_mode:skipped:dependency_unavailable" in output
    assert "booking_read_audit=installed_generator:skipped:dependency_unavailable" in output
    assert "booking_read_runtime=telegram:servgo_booking_mcp_unix_socket_enabled:canonical" in output
    assert "booking_read_runtime=telegram:socket:verified" in output
    assert "booking_read_audit_result=blocked:" in output
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_audit_reports_saved_mode_drift_even_if_all_checks_execute(host, monkeypatch, capsys):
    import stat
    all_runtime = facts(overlay())
    cfg, config, old, state, initial = host
    cfg["booking_mcp_mode"] = "disabled"
    config.write_text(json.dumps(cfg))
    monkeypatch.setattr(cut, "runtime_facts", lambda name: all_runtime[name.removeprefix("ai-growth-os-").removesuffix("-1")])
    original_lstat = Path.lstat
    def lstat(path):
        if str(path) == cut.SOCKET:
            return type("Info", (), {"st_mode": stat.S_IFDIR | 0o700, "st_uid": 0})()
        if str(path) == cut.SOCKET + "/mcp.sock":
            return type("Info", (), {"st_mode": stat.S_IFSOCK | 0o600, "st_uid": 0})()
        return original_lstat(path)
    monkeypatch.setattr(Path, "lstat", lstat)
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(cut, "urlopen", lambda *a, **k: Response())
    with pytest.raises(RuntimeError, match="audit_drift_detected"):
        cut.audit()
    output = capsys.readouterr().out
    assert "booking_read_audit_result=drift_detected:failed_stages=0:skipped_stages=0:drift_items=1" in output
    assert "booking_read_mismatch=saved_mode:runtime_differs" in output
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


@pytest.mark.parametrize("mode", ["prepare", "native"])
def test_audit_recognizes_advanced_modes_but_cutover_refuses(mode):
    source = overlay("read")
    source["services"]["api"]["environment"].update(cut.mode_flags(mode))
    actual = facts(source)
    assert cut.live_mode(actual, audit=True) == mode
    with pytest.raises(RuntimeError, match="runtime_mode_not_safe"):
        cut.live_mode(actual)
    with pytest.raises(RuntimeError, match="unsupported_saved_mode"):
        cut.reconciled_config({"booking_mcp_mode": mode, "overlay_env": {}}, "read", "staged")


def test_audit_rejects_native_without_prepare():
    source = overlay("read")
    source["services"]["api"]["environment"]["SERVGO_BOOKING_NATIVE_TOOLS_ENABLED"] = "true"
    with pytest.raises(RuntimeError, match="runtime_mode_not_safe"):
        cut.live_mode(facts(source), audit=True)


def test_native_audit_preserves_flags_and_checks_profiled_telegram(host, monkeypatch, capsys):
    import stat
    cfg, config, old, state, initial = host
    cfg["booking_mcp_mode"] = "native"
    config.write_text(json.dumps(cfg))
    source = overlay("read")
    source["services"]["api"]["environment"].update(cut.mode_flags("native"))
    all_runtime = facts(source)
    api_doc = copy.deepcopy(source)
    del api_doc["services"]["telegram"]
    monkeypatch.setattr(cut, "runtime_facts", lambda name: all_runtime[name.removeprefix("ai-growth-os-").removesuffix("-1")])
    monkeypatch.setattr(cut, "running_set", lambda service="api": (initial, str(old.parent), old))
    monkeypatch.setattr(cut, "resolved_compose", lambda files,cwd,profiles=False: source if profiles else api_doc)
    monkeypatch.setattr(cut, "compose_hash", lambda files,cwd,service="api",profiles=False: all_runtime[service]["hash"])
    monkeypatch.setattr(cut, "verify_native_catalogue", Mock())
    original_lstat = Path.lstat
    def lstat(path):
        if str(path) == cut.SOCKET:
            return type("Info", (), {"st_mode": stat.S_IFDIR | 0o700, "st_uid": 0})()
        if str(path) == cut.SOCKET + "/mcp.sock":
            return type("Info", (), {"st_mode": stat.S_IFSOCK | 0o600, "st_uid": 0})()
        return original_lstat(path)
    monkeypatch.setattr(Path, "lstat", lstat)
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(cut, "urlopen", lambda *a, **k: Response())
    cut.audit()
    output = capsys.readouterr().out
    assert "booking_read_live_mode=native" in output
    assert "booking_read_profile=telegram:verified" in output
    assert "booking_read_audit_result=completed:failed_stages=0:skipped_stages=0:drift_items=0" in output
    cut.verify_deploy_generator.assert_called_once_with(cfg)
    cut.verify_native_catalogue.assert_called_once()
    cut.run_probe.assert_called_once_with("audit", "mcp", 7, 0, target_transport="mcp", expected_mode="native")
    cut.compose.assert_not_called()
    cut.atomic_config.assert_not_called()


def test_native_catalogue_probe_is_framed(monkeypatch):
    compile(cut.NATIVE_CATALOGUE_PROBE, "<native catalogue>", "exec")
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "startup noise\nbooking_native_catalogue=ok")
    cut.verify_native_catalogue()
    monkeypatch.setattr(cut, "capture", lambda *a, **k: "booking_native_catalogue=invalid")
    with pytest.raises(RuntimeError, match="native_catalogue_not_verified"):
        cut.verify_native_catalogue()


def test_real_compose_profile_is_visible_only_when_enabled(tmp_path, monkeypatch):
    import os
    if os.getenv("BOOKING_REQUIRE_COMPOSE") != "1":
        pytest.skip("Compose CLI is required in dedicated CI")
    env_file = tmp_path / ".env"
    env_file.touch()
    base = tmp_path / "base.json"
    document = overlay("read")
    document["services"]["telegram"]["profiles"] = ["telegram"]
    base.write_text(json.dumps(document))
    monkeypatch.setattr(cut, "PROJECT", ["docker", "compose", "--project-name", "booking-contract",
                                        "--env-file", str(env_file)])
    assert "telegram" not in cut.resolved_compose([str(base)], str(tmp_path))["services"]
    assert "telegram" in cut.resolved_compose([str(base)], str(tmp_path), profiles=True)["services"]
    assert cut.compose_hash([str(base)], str(tmp_path)) == cut.compose_hash([str(base)], str(tmp_path), profiles=True)
    assert len(cut.compose_hash([str(base)], str(tmp_path), service="telegram", profiles=True)) == 64
