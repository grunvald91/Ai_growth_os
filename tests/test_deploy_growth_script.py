import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("deploy_growth", ROOT / "deploy" / "server" / "deploy_growth.py")
deploy_growth = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy_growth)


def tarball(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_unpack_accepts_git_archive_of_this_repository(tmp_path):
    payload = subprocess.check_output(
        ["git", "archive", "--format=tar.gz", "HEAD", "app", "alembic/versions", "pyproject.toml", "products"],
        cwd=ROOT,
    )
    deploy_growth.unpack(payload, tmp_path)
    assert (tmp_path / "app" / "main.py").is_file()
    assert (tmp_path / "pyproject.toml").is_file()


def test_unpack_rejects_unexpected_paths(tmp_path):
    with pytest.raises(RuntimeError, match="unexpected path"):
        deploy_growth.unpack(tarball({"app/main.py": "", "deploy/x.sh": ""}), tmp_path)


def test_unpack_rejects_path_traversal(tmp_path):
    with pytest.raises(Exception):
        deploy_growth.unpack(tarball({"app/../../escape.py": ""}), tmp_path / "release")
    assert not (tmp_path / "escape.py").exists()


def test_unpack_requires_app(tmp_path):
    with pytest.raises(RuntimeError, match="no app/"):
        deploy_growth.unpack(tarball({"pyproject.toml": ""}), tmp_path)


def test_incompatibilities_only_for_dependency_or_schema_changes(tmp_path):
    deploy_growth.unpack(tarball({
        "app/main.py": "",
        "pyproject.toml": "",
        "alembic/versions/0001_a.py": "",
    }), tmp_path)
    assert deploy_growth.incompatibilities(tmp_path, {"unmet": [], "migrations": ["0001_a.py"]}) == []

    problems = deploy_growth.incompatibilities(tmp_path, {"unmet": ["x>=2 (installed 1)"], "migrations": []})
    assert any("lacks dependencies: x>=2" in p for p in problems)
    assert any("added ['0001_a.py']" in p for p in problems)


def test_base_facts_script_checks_installed_dependencies(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["pytest>=1", "pytest<1", "no-such-package-zz>=1"]\n')
    facts = json.loads(subprocess.run(
        [sys.executable, "-c", deploy_growth.BASE_FACTS], input=(tmp_path / "pyproject.toml").read_text(),
        capture_output=True, text=True, check=True).stdout)
    assert [u.split(" ")[0] for u in facts["unmet"]] == ["pytest<1", "no-such-package-zz>=1"]

    project = (ROOT / "pyproject.toml").read_text()
    facts = json.loads(subprocess.run(
        [sys.executable, "-c", deploy_growth.BASE_FACTS], input=project,
        capture_output=True, text=True, check=True).stdout)
    assert facts["unmet"] == []


def test_deploy_rejects_bad_input_before_touching_the_server():
    with pytest.raises(SystemExit, match="40 lowercase hex"):
        deploy_growth.deploy("HEAD", b"x")
    with pytest.raises(SystemExit, match="no source archive"):
        deploy_growth.deploy("a" * 40, b"")


def test_sso_secrets_are_created_once_and_never_changed(tmp_path):
    env_file, handoff = tmp_path / ".env", tmp_path / "deploy" / "servgo_sso.env"
    env_file.write_text("ANTHROPIC_API_KEY=keep-me\nSERVGO_INTERNAL_KEY=\n")
    env_file.chmod(0o640)
    created = deploy_growth.provision_sso_secrets(env_file, handoff)
    assert created == ["SERVGO_SSO_SECRET", "SERVGO_INTERNAL_KEY"]
    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    assert values["ANTHROPIC_API_KEY"] == "keep-me"
    assert len(values["SERVGO_SSO_SECRET"]) == len(values["SERVGO_INTERNAL_KEY"]) == 64
    assert values["SERVGO_SSO_SECRET"] != values["SERVGO_INTERNAL_KEY"]
    assert env_file.read_text().count("SERVGO_INTERNAL_KEY") == 1          # the empty placeholder was replaced
    assert oct(env_file.stat().st_mode & 0o777) == "0o640"                 # the file's mode is kept
    # ServGo gets the same values under its own names, in a root-only file.
    given = dict(line.split("=", 1) for line in handoff.read_text().splitlines())
    assert given == {"STUDIO_SSO_SECRET": values["SERVGO_SSO_SECRET"], "STUDIO_INTERNAL_KEY": values["SERVGO_INTERNAL_KEY"]}
    assert oct(handoff.stat().st_mode & 0o777) == "0o600"
    # A second deploy changes nothing.
    before = env_file.read_text()
    assert deploy_growth.provision_sso_secrets(env_file, handoff) == []
    assert env_file.read_text() == before


def test_sso_provisioning_works_without_an_env_file_and_does_not_print(tmp_path, capsys):
    env_file, handoff = tmp_path / ".env", tmp_path / "servgo_sso.env"
    deploy_growth.provision_sso_secrets(env_file, handoff)
    assert oct(env_file.stat().st_mode & 0o777) == "0o600"
    secret = dict(line.split("=", 1) for line in env_file.read_text().splitlines())["SERVGO_SSO_SECRET"]
    assert secret not in capsys.readouterr().out


def test_sso_provisioning_leaves_the_env_file_whole_if_writing_fails(tmp_path, monkeypatch):
    env_file, handoff = tmp_path / ".env", tmp_path / "servgo_sso.env"
    env_file.write_text("ANTHROPIC_API_KEY=keep-me\n")
    monkeypatch.setattr(deploy_growth.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        deploy_growth.provision_sso_secrets(env_file, handoff)
    assert env_file.read_text() == "ANTHROPIC_API_KEY=keep-me\n"
    assert not (tmp_path / ".env.sso-tmp").exists()


def test_overlay_passes_the_sign_in_secrets_as_references_not_values():
    overlay = deploy_growth.overlay_document({"overlay_env": {"FLAG": "true"}}, "img:1", "abc")
    for service in deploy_growth.SERVICES:
        env = overlay["services"][service]["environment"]
        assert env["SERVGO_SSO_SECRET"] == "${SERVGO_SSO_SECRET:-}"
        assert env["SERVGO_INTERNAL_KEY"] == "${SERVGO_INTERNAL_KEY:-}"
        assert env["FLAG"] == "true" and env["RELEASE_SHA"] == "abc"
        assert overlay["services"][service]["image"] == "img:1"


def test_voice_key_is_created_once_kept_and_handed_over_root_only(tmp_path, capsys):
    env_file, handoff = tmp_path / ".env", tmp_path / "deploy" / "voice_api_key.env"
    env_file.write_text("OPENROUTER_API_KEY=keep-me\nVOICE_API_KEY=\n")
    env_file.chmod(0o640)
    assert deploy_growth.provision_voice_key(env_file, handoff) == ["VOICE_API_KEY"]
    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    assert values["OPENROUTER_API_KEY"] == "keep-me" and len(values["VOICE_API_KEY"]) == 64
    assert env_file.read_text().count("VOICE_API_KEY") == 1 and oct(env_file.stat().st_mode & 0o777) == "0o640"
    assert handoff.read_text() == f"VOICE_API_KEY={values['VOICE_API_KEY']}\n"
    assert oct(handoff.stat().st_mode & 0o777) == "0o600"
    before = env_file.read_text()
    assert deploy_growth.provision_voice_key(env_file, handoff) == [] and env_file.read_text() == before
    assert values["VOICE_API_KEY"] not in capsys.readouterr().out


def test_overlay_passes_the_voice_key_as_a_reference():
    overlay = deploy_growth.overlay_document({"overlay_env": {}}, "img:1", "abc")
    for service in deploy_growth.SERVICES:
        assert overlay["services"][service]["environment"]["VOICE_API_KEY"] == "${VOICE_API_KEY:-}"


def test_overlay_passes_consistent_seo_rollout_configuration():
    overlay = deploy_growth.overlay_document({"overlay_env": {}}, "img:1", "abc")
    for service in deploy_growth.SERVICES:
        env = overlay["services"][service]["environment"]
        assert env["SEO_AUTORUN_ENABLED"] == "${SEO_AUTORUN_ENABLED:-false}"
        assert env["SEO_SERVGO_AUTORUN_ENABLED"] == "${SEO_SERVGO_AUTORUN_ENABLED:-true}"
        for key in ("SEO_SCHEMA_RECOVERY_ENABLED", "SEO_HELD_REPAIR_ENABLED",
                    "SEO_MODEL_AVAILABILITY_ENABLED", "SEO_RESERVE_ENABLED", "SEO_WATCHDOG_ENABLED"):
            assert env[key] == "${" + key + ":-true}"
        assert env["LLM_AVAILABILITY_ENABLED"] == "${LLM_AVAILABILITY_ENABLED:-false}"


@pytest.mark.parametrize("mode,read,prepare,native", [
    ("disabled", "rest", "false", "false"),
    ("staged", "rest", "false", "false"),
    ("read", "mcp", "false", "false"),
    ("prepare", "mcp", "true", "false"),
    ("native", "mcp", "true", "true"),
])
def test_booking_mcp_rollout_overlay(mode, read, prepare, native):
    overlay = deploy_growth.overlay_document({"overlay_env": {}, "booking_mcp_mode": mode}, "image", "sha")
    api = overlay["services"]["api"]
    env = api["environment"]
    assert env["SERVGO_BOOKING_READ_TRANSPORT"] == read
    assert env["SERVGO_BOOKING_MCP_PREPARE_ENABLED"] == prepare
    assert env["SERVGO_BOOKING_NATIVE_TOOLS_ENABLED"] == native
    assert env["SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"] == str(mode != "disabled").lower()
    if mode == "disabled":
        assert "volumes" not in api
        assert all(env[key] == "" for key in deploy_growth.BOOKING_KEYS)
    else:
        assert api["volumes"] == [{"type": "bind", "source": deploy_growth.BOOKING_SOCKET_DIR,
                                   "target": deploy_growth.BOOKING_SOCKET_DIR, "read_only": True,
                                   "bind": {"create_host_path": False}}]
        assert all(env[key] == "${" + key + ":?Booking MCP key required}" for key in deploy_growth.BOOKING_KEYS)
    for name in ("worker", "telegram"):
        service = overlay["services"][name]
        assert "volumes" not in service
        assert service["environment"]["SERVGO_BOOKING_READ_TRANSPORT"] == "rest"
        assert all(service["environment"][key] == "" for key in deploy_growth.BOOKING_KEYS)


def test_booking_mcp_rollout_rejects_ambiguous_config():
    with pytest.raises(ValueError):
        deploy_growth.overlay_document({"overlay_env": {}, "booking_mcp_mode": "unknown"}, "image", "sha")
    with pytest.raises(ValueError):
        deploy_growth.overlay_document({"overlay_env": {"SERVGO_BOOKING_READ_TRANSPORT": "mcp"}}, "image", "sha")
    with pytest.raises(ValueError):
        deploy_growth.overlay_document({"overlay_env": {"SERVGO_BOOKING_MCP_SIGNING_KEY": "secret"}}, "image", "sha")


def test_booking_mcp_key_provisioning_is_idempotent_and_private(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("OTHER_KEY=keep\n")
    env.chmod(0o600)
    handoff = tmp_path / "deploy" / "booking_mcp.env"
    deploy_growth.provision_booking_mcp_keys(env, handoff)
    values = dict(line.split("=", 1) for line in env.read_text().splitlines())
    assert values["OTHER_KEY"] == "keep"
    assert len({values[k] for k in deploy_growth.BOOKING_KEYS}) == 2
    assert all(len(values[k]) == 64 for k in deploy_growth.BOOKING_KEYS)
    assert handoff.stat().st_mode & 0o777 == 0o600
    before = (env.read_bytes(), handoff.read_bytes())
    deploy_growth.provision_booking_mcp_keys(env, handoff)
    assert before == (env.read_bytes(), handoff.read_bytes())
    assert all(values[k] not in capsys.readouterr().out for k in deploy_growth.BOOKING_KEYS)
    handoff.write_text("mismatch")
    with pytest.raises(ValueError, match="does not match"):
        deploy_growth.provision_booking_mcp_keys(env, handoff)
    assert env.read_bytes() == before[0]


@pytest.mark.parametrize("line", ["SERVGO_BOOKING_MCP_SIGNING_KEY=short\n",
                                "SERVGO_BOOKING_MCP_SIGNING_KEY=\nSERVGO_BOOKING_MCP_SIGNING_KEY=\n"])
def test_booking_mcp_key_provisioning_rejects_bad_existing_values(tmp_path, line):
    env = tmp_path / ".env"
    env.write_text(line)
    env.chmod(0o600)
    with pytest.raises(ValueError):
        deploy_growth.provision_booking_mcp_keys(env, tmp_path / "handoff")
    assert env.read_text() == line


def test_booking_mcp_key_provisioning_refuses_readable_secret_files(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER_KEY=keep\n")
    env.chmod(0o644)
    handoff = tmp_path / "handoff"
    with pytest.raises(ValueError, match="environment permissions"):
        deploy_growth.provision_booking_mcp_keys(env, handoff)
    assert not handoff.exists()
    assert env.read_text() == "OTHER_KEY=keep\n"
    env.chmod(0o600)
    deploy_growth.provision_booking_mcp_keys(env, handoff)
    handoff.chmod(0o400)
    with pytest.raises(ValueError, match="handoff permissions"):
        deploy_growth.provision_booking_mcp_keys(env, handoff)


def test_tinyasr_prepares_new_image_and_rechecks_without_network(monkeypatch):
    commands = []
    monkeypatch.setattr(deploy_growth, "run", lambda args, **kw: commands.append(args))
    monkeypatch.setattr(deploy_growth, "cap", lambda args: "0")
    monkeypatch.setattr(deploy_growth.subprocess, "run", lambda args, **kw: None)
    deploy_growth.prepare_tinyasr_image("servgo-growth:new")
    assert commands[0][:4] == ["docker", "create", "--name", "growth-tinyasr-prepare"]
    assert commands[1] == ["docker", "start", "-a", "growth-tinyasr-prepare"]
    assert commands[2][:2] == ["docker", "commit"]
    assert "--network" in commands[3] and "none" in commands[3]
    assert all(".env" not in " ".join(c) for c in commands)


def test_tinyasr_failed_preflight_cannot_commit_image(monkeypatch):
    commands = []
    monkeypatch.setattr(deploy_growth, "run", lambda args, **kw: commands.append(args))
    monkeypatch.setattr(deploy_growth, "cap", lambda args: "1")
    monkeypatch.setattr(deploy_growth.subprocess, "run", lambda args, **kw: None)
    with pytest.raises(RuntimeError, match="TinyASR preparation failed"):
        deploy_growth.prepare_tinyasr_image("servgo-growth:new")
    assert not any(c[:2] == ["docker", "commit"] for c in commands)
