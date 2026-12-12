#!/usr/bin/env python3
"""Mode-only staged <-> read cutover of the running Growth API.

No source deployment, migrations, secret provisioning, worker recreation, model
calls or booking writes. Keep the existing Compose overlay for exact rollback.
Run only from the protected production workflow, serialized with Growth deploy.
"""
import json
import hashlib
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from urllib.request import urlopen

CONFIG = Path("/opt/ai_growth_os/deploy/deploy.json")
RELEASES = Path("/opt/servgo-releases/github")
API = "ai-growth-os-api-1"
PROJECT = ["docker", "compose", "--project-name", "ai-growth-os",
           "--env-file", "/opt/ai_growth_os/.env"]
FLAG = "SERVGO_BOOKING_READ_TRANSPORT"
STATIC_FLAGS = {
    "SERVGO_BOOKING_MCP_PREPARE_ENABLED": "false",
    "SERVGO_BOOKING_NATIVE_TOOLS_ENABLED": "false",
    "SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED": "true",
    "SERVGO_BOOKING_MCP_URL": "http://127.0.0.1:8091/mcp",
}
KEYS = ("SERVGO_BOOKING_MCP_SIGNING_KEY", "SERVGO_BOOKING_MCP_APPROVAL_KEY")
# The write path deliberately retains its narrow staged/read transition.
# The read-only audit understands the complete deployed mode hierarchy.
TRANSPORT = {"staged": "rest", "read": "mcp"}
AUDIT_TRANSPORT = {**TRANSPORT, "prepare": "mcp", "native": "mcp"}


def mode_flags(mode):
    if mode not in AUDIT_TRANSPORT:
        raise RuntimeError("invalid_target")
    return {**STATIC_FLAGS,
            "SERVGO_BOOKING_MCP_PREPARE_ENABLED": str(mode in ("prepare", "native")).lower(),
            "SERVGO_BOOKING_NATIVE_TOOLS_ENABLED": str(mode == "native").lower()}

SOCKET = "/run/servgo-booking-mcp"
MOUNT = {"type": "bind", "source": SOCKET, "target": SOCKET,
         "read_only": True, "bind": {"create_host_path": False}}
REFERENCES = {key: "${" + key + ":?Booking MCP key required}" for key in KEYS}
DEFAULTS = {FLAG: "rest", **STATIC_FLAGS, "SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED": "false"}
# Pydantic's actual settings, not guesses from Docker environment. Values are
# fixed enums/booleans or SHA-256 of generated 256-bit secrets; no key is returned.
SETTINGS_PROBE = """import hashlib, json
from app.core.config import get_settings
s = get_settings()
keys = ('SERVGO_BOOKING_MCP_SIGNING_KEY', 'SERVGO_BOOKING_MCP_APPROVAL_KEY')
out = {}
for key in ('SERVGO_BOOKING_READ_TRANSPORT', 'SERVGO_BOOKING_MCP_PREPARE_ENABLED',
            'SERVGO_BOOKING_NATIVE_TOOLS_ENABLED', 'SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED',
            'SERVGO_BOOKING_MCP_URL'):
    if not hasattr(s, key.lower()):
        out[key] = None
        continue
    value = getattr(s, key.lower())
    out[key] = str(value).lower() if isinstance(value, bool) else value
for key in keys:
    if not hasattr(s, key.lower()):
        out[key] = None
        continue
    secret = getattr(s, key.lower())
    value = secret.get_secret_value() if secret else ''
    out[key] = hashlib.sha256(value.encode()).hexdigest() if value else ''
print('booking_runtime_settings=' + json.dumps(out))
"""
# Verify the catalogue used by the live dispatcher without calling a model,
# preparing a booking or approving anything.
NATIVE_CATALOGUE_PROBE = """from app.dispatcher.booking_native_tools import native_tools
try:
    tools = native_tools()
    names = {tool.name for tool in tools}
    expected = {'booking_options', 'find_contacts', 'list_bookings',
                'prepare_admin_booking_draft', 'prepare_reschedule',
                'prepare_cancellation', 'prepare_service_change',
                'open_new_booking_contact', 'edit_booking_draft',
                'edit_booking_card', 'clarify_booking'}
    valid = (names == expected and len(tools) == len(expected)
             and all(isinstance(tool.parameters, dict) for tool in tools))
    draft = next(tool for tool in tools if tool.name == 'prepare_admin_booking_draft')
    valid = valid and 'contact_key' not in draft.parameters.get('properties', {})
    print('booking_native_catalogue=' + ('ok' if valid else 'invalid'))
except Exception:
    print('booking_native_catalogue=invalid')
"""


def verify_native_catalogue():
    output = capture(["docker", "exec", API, "python", "-B", "-c", NATIVE_CATALOGUE_PROBE])
    lines = [line for line in output.splitlines() if line.startswith("booking_native_catalogue=")]
    if lines != ["booking_native_catalogue=ok"]:
        raise RuntimeError("native_catalogue_not_verified")

ID = re.compile(rb"[1-9][0-9]{0,17}")

# Execute inside the actual live API container. Only fixed outcome codes leave it.
PROBE = """import sys
try:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from sqlalchemy import select
    from app.core.config import get_settings
    from app.db.session import SessionLocal
    from app.sso.access import servgo_business_roles
    from app.sso.models import StudioBusinessLink
    from app.models.domain import Product, Task, TaskStatus
    from app.schedule.source import linked_business_ids
    from app.dispatcher import booking_options, booking_contacts, booking_move
except (ImportError, AttributeError):
    print('booking_read_probe=probe_import_failed')
    sys.exit(0)
except Exception:
    print('booking_read_probe=probe_setup_failed')
    sys.exit(0)

def probe():
    phase, expected, uid, explicit, selected, target, mode = sys.argv[1:]
    uid, explicit, selected = map(int, (uid, explicit, selected))
    cfg = get_settings()
    if mode not in ('staged', 'read', 'prepare', 'native'):
        return 'runtime_mode_mismatch'
    if phase != 'audit' and mode not in ('staged', 'read'):
        return 'runtime_mode_mismatch'
    if (cfg.servgo_booking_read_transport != expected
            or expected != ('rest' if mode == 'staged' else 'mcp')
            or not cfg.servgo_booking_mcp_unix_socket_enabled
            or cfg.servgo_booking_mcp_prepare_enabled != (mode in ('prepare', 'native'))
            or cfg.servgo_booking_native_tools_enabled != (mode == 'native')
            or cfg.servgo_booking_mcp_url != 'http://127.0.0.1:8091/mcp'
            or not cfg.servgo_booking_mcp_signing_key or not cfg.servgo_booking_mcp_approval_key):
        return 'runtime_mode_mismatch'
    roles = servgo_business_roles(cfg, uid)
    if roles is None:
        return 'owner_scope_unavailable'
    ids = sorted(bid for bid, role in roles.items() if role in ('owner', 'co_owner'))
    if explicit and explicit not in ids:
        return 'configured_business_not_owned'
    if explicit:
        ids = [explicit]
    if selected:
        if selected not in ids:
            return 'selected_business_not_owned'
        ids = [selected]
    if not ids or len(ids) > 100:
        return 'owner_scope_missing_or_too_large'
    with SessionLocal() as db:
        if phase == 'pre' and db.scalar(select(Task.id).where(Task.status == TaskStatus.RUNNING).limit(1)) is not None:
            return 'agent_jobs_running'
        bid = None
        for candidate in ids:
            link = db.scalar(select(StudioBusinessLink).where(
                StudioBusinessLink.servgo_business_id == candidate))
            if link and db.get(Product, link.product_id) is not None and linked_business_ids(db, link.product_id) == [candidate]:
                bid = candidate
                break
        if bid is None:
            return 'unique_owner_link_missing'

    # Preflight candidate transport on the currently running image without
    # changing any configuration. Postflight uses actual runtime settings.
    if phase in ('pre', 'audit'):
        if target not in ('mcp', 'rest'):
            return 'runtime_mode_mismatch'
        cfg = cfg.model_copy(update={'servgo_booking_read_transport': target})
    errors = []
    try:
        code, options = booking_options._fetch(cfg, uid, bid, {})
        if code != 200 or options is None or options.business_id != bid:
            errors.append('options_read_failed')
    except Exception:
        errors.append('options_read_failed')
    try:
        code, contacts = booking_contacts._fetch(cfg, uid, bid, {'q': 'servgo-smoke-no-match-7fbe', 'page': 1})
        if code != 200 or contacts is None or contacts.business_id != bid or contacts.page != 1:
            errors.append('contacts_read_failed')
    except Exception:
        errors.append('contacts_read_failed')
    try:
        day = datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
        code, data = booking_move._get(cfg, (uid, bid), {'day': day})
        if code != 200:
            errors.append('visits_read_failed')
        else:
            page = booking_move.VisitPage.model_validate(data)
            if page.business_id != bid or any(visit.day != day for visit in page.bookings):
                errors.append('visits_scope_mismatch')
    except Exception:
        errors.append('visits_read_failed')
    if errors:
        return 'failed:' + ','.join(errors)
    return 'ok:' + str(bid)

try:
    result = probe()
except Exception:
    result = 'probe_failed'
print('booking_read_probe=' + result)
"""
ERRORS = frozenset({
    "runtime_mode_mismatch", "owner_scope_unavailable", "configured_business_not_owned",
    "selected_business_not_owned", "owner_scope_missing_or_too_large", "agent_jobs_running",
    "unique_owner_link_missing", "options_read_failed", "contacts_read_failed",
    "visits_read_failed", "visits_scope_mismatch", "probe_failed",
    "probe_import_failed", "probe_setup_failed",
})


def capture(args, timeout=90, cwd=None):
    # No subprocess stdout/stderr (which may contain private configuration).
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("production_command_failed") from None
    if result.returncode:
        raise RuntimeError("production_command_failed")
    return result.stdout.strip()


def actor_scope():
    pid = capture(["systemctl", "show", "-p", "MainPID", "--value", "booking-web-api.service"])
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError("booking_api_not_running")
    allowed = {b"SERVGO_VOICE_SMOKE_USER_ID", b"SERVGO_MAIL_OWNER_USER_ID", b"SERVGO_VOICE_SMOKE_BUSINESS_ID"}
    env = {}
    for entry in Path("/proc", pid, "environ").read_bytes().split(b"\x00"):
        key, sep, value = entry.partition(b"=")
        if sep and key in allowed:
            if key in env:
                raise RuntimeError("duplicate_scope_setting")
            env[key] = value
    actor = env.get(b"SERVGO_VOICE_SMOKE_USER_ID") or env.get(b"SERVGO_MAIL_OWNER_USER_ID", b"")
    explicit = env.get(b"SERVGO_VOICE_SMOKE_BUSINESS_ID", b"")
    if not ID.fullmatch(actor) or (explicit and not ID.fullmatch(explicit)):
        raise RuntimeError("configured_owner_scope_invalid")
    return int(actor), int(explicit or b"0")


def run_probe(phase, expected, actor, explicit, selected=0, *, target_transport=None, expected_mode=None):
    output = capture(["docker", "exec", API, "python", "-B", "-c", PROBE,
                      phase, expected, str(actor), str(explicit), str(selected), target_transport or expected,
                      expected_mode or ("staged" if expected == "rest" else "read")], timeout=105)
    prefix = "booking_read_probe="
    lines = [line[len(prefix):] for line in output.splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        raise RuntimeError("unexpected_probe_output")
    value = lines[0]
    if value in ERRORS:
        raise RuntimeError(value)
    if value.startswith("failed:"):
        codes = value.removeprefix("failed:").split(",")
        allowed = {"options_read_failed", "contacts_read_failed", "visits_read_failed", "visits_scope_mismatch"}
        if not codes or len(codes) > 3 or len(set(codes)) != len(codes) or not set(codes) <= allowed:
            raise RuntimeError("unexpected_probe_output")
        for code in codes:
            print("booking_read_adapter=" + code, flush=True)
        raise RuntimeError("read_adapters_failed")
    if not re.fullmatch(r"ok:[1-9][0-9]{0,17}", value):
        raise RuntimeError("unexpected_probe_output")
    business = int(value[3:])
    if selected and business != selected:
        raise RuntimeError("probe_scope_changed")
    print("booking_read_" + phase + "=ok", flush=True)
    return business


def load_root_json(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("unsafe_deployment_file")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise RuntimeError("invalid_deployment_document")
    return data


def running_set(service="api"):
    if service not in ("api", "worker", "telegram"):
        raise RuntimeError("invalid_target")
    container = "ai-growth-os-" + service + "-1"
    labels = json.loads(capture(["docker", "inspect", "--format", "{{json .Config.Labels}}", container]))
    if labels.get("com.docker.compose.project") != "ai-growth-os" or labels.get("com.docker.compose.service") != service:
        raise RuntimeError("unexpected_compose_project")
    files = labels["com.docker.compose.project.config_files"].split(",")
    cwd = labels["com.docker.compose.project.working_dir"]
    overlays = [Path(f) for f in files if f.startswith(str(RELEASES) + "/")]
    if not overlays or not Path(cwd).is_absolute() or len(set(files)) != len(files):
        raise RuntimeError("unexpected_running_overlay")
    # Keep every original layer, including an independently installed staging
    # layer. New overrides live in the active release so normal deploy removes
    # them when it generates a fresh canonical overlay.
    root = overlays[-1].parent
    if root.parent != RELEASES or not re.fullmatch(r"[a-f0-9]{40}", root.name):
        raise RuntimeError("unexpected_running_overlay")
    info = root.lstat()
    if (root.resolve() != root or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o022):
        raise RuntimeError("unsafe_release_directory")
    for filename in files:
        p = Path(filename)
        info = p.lstat()
        if (not p.is_absolute() or p.resolve() != p or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise RuntimeError("unsafe_compose_file")
    return files, cwd, overlays[-1]


def resolved_compose(files, cwd, *, profiles=False):
    command = PROJECT + (["--profile", "*"] if profiles else []) + sum((["-f", f] for f in files), [])
    try:
        result = subprocess.run(command + ["config", "--format", "json"], cwd=cwd,
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError("compose_resolution_failed")
        document = json.loads(result.stdout)
        if not isinstance(document.get("services"), dict):
            raise RuntimeError("compose_resolution_failed")
        return document
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("compose_resolution_failed") from None


def runtime_facts(name):
    # docker inspect stays on the server; neither secret values nor the
    # resolved Compose document are written to files or CI logs.
    raw = json.loads(capture(["docker", "inspect", name]))
    if not isinstance(raw, list) or len(raw) != 1:
        raise RuntimeError("unexpected_runtime_inspection")
    obj = raw[0]
    env = {}
    watched = set(STATIC_FLAGS) | {FLAG, *KEYS}
    for line in obj["Config"].get("Env") or []:
        key, sep, value = line.partition("=")
        if sep and key in watched:
            if key in env:
                raise RuntimeError("duplicate_runtime_setting")
            env[key] = value
    raw_settings = capture(["docker", "exec", name, "python", "-B", "-c", SETTINGS_PROBE])
    lines = [line.removeprefix("booking_runtime_settings=") for line in raw_settings.splitlines()
             if line.startswith("booking_runtime_settings=")]
    if len(lines) != 1:
        raise RuntimeError("unexpected_runtime_settings_output")
    effective = json.loads(lines[0])
    if not isinstance(effective, dict) or set(effective) != watched:
        raise RuntimeError("unexpected_runtime_settings")
    for key in sorted(watched):
        if effective[key] is None:
            print("booking_read_missing_setting=" + name.removeprefix("ai-growth-os-").removesuffix("-1")
                  + ":" + key.lower(), flush=True)
    if any(not isinstance(value, str) for value in effective.values()):
        raise RuntimeError("runtime_settings_schema_mismatch")
    return {"env": env, "settings": effective, "mounts": obj.get("Mounts") or [], "image": obj["Config"]["Image"],
            "hash": (obj["Config"].get("Labels") or {}).get("com.docker.compose.config-hash"),
            "running": obj["State"]["Running"] and not obj["State"]["Restarting"]}


def socket_mount_ok(mounts, *, runtime=False):
    path = "/run/servgo-booking-mcp"
    if runtime:
        matches = [m for m in mounts if m.get("Destination") == path]
        return (len(matches) == 1 and matches[0].get("Type") == "bind"
                and matches[0].get("Source") == path and matches[0].get("RW") is False)
    matches = [m for m in mounts if m.get("target") == path]
    return (len(matches) == 1 and matches[0].get("type") == "bind"
            and matches[0].get("source") == path and matches[0].get("read_only") is True)


def effective(values, key):
    value = values.get(key, DEFAULTS[key])
    if key.endswith("_ENABLED") and isinstance(value, str):
        value = value.lower()
        if value in ("1", "yes", "on", "true"):
            return "true"
        if value in ("0", "no", "off", "false"):
            return "false"
    return value


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest() if isinstance(value, str) and value else ""


def configuration_differences(document, facts, *, partial=False):
    """Report every known MCP inconsistency using field names only."""
    differences = []
    for name in ("api", "worker", "telegram"):
        if partial and name not in facts:
            continue
        if name not in document["services"]:
            differences.append(name + ":compose_service_missing")
            continue
        expected = document["services"][name]
        actual = facts[name]
        env = expected.get("environment") or {}
        settings = actual["settings"]
        if not actual["running"]:
            differences.append(name + ":not_running")
        if actual["image"] != expected["image"]:
            differences.append(name + ":image")
        for key in DEFAULTS:
            if effective(env, key) != settings[key]:
                differences.append(name + ":" + key.lower() + ":compose_vs_app")
            if key in actual["env"] and effective(actual["env"], key) != settings[key]:
                differences.append(name + ":" + key.lower() + ":env_vs_app")
        for key in KEYS:
            if digest(env.get(key)) != settings[key]:
                differences.append(name + ":" + key.lower() + ":compose_vs_app")
            if key in actual["env"] and digest(actual["env"][key]) != settings[key]:
                differences.append(name + ":" + key.lower() + ":env_vs_app")
        if socket_mount_ok(expected.get("volumes", [])) != socket_mount_ok(actual["mounts"], runtime=True):
            differences.append(name + ":socket")
    return differences


def live_mode(facts, *, audit=False):
    """Only accept independently verified settings; never widen mutation modes."""
    modes = AUDIT_TRANSPORT if audit else TRANSPORT
    api = facts["api"]
    values = api["settings"]
    errors = []
    if not api["running"]:
        errors.append("api_not_running")
    matching = [mode for mode, transport in modes.items()
                if values.get(FLAG) == transport
                and all(values.get(key) == value for key, value in mode_flags(mode).items())]
    if len(matching) != 1:
        if audit:
            errors.append("api:unsupported_mode_combination")
        else:
            for key, value in STATIC_FLAGS.items():
                if values.get(key) != value:
                    errors.append("api:" + key.lower())
            if values.get(FLAG) not in TRANSPORT.values():
                errors.append("api:transport")
    if (any(not re.fullmatch(r"[a-f0-9]{64}", values.get(key, "")) for key in KEYS)
            or values.get(KEYS[0]) == values.get(KEYS[1])):
        errors.append("api:keys")
    if not socket_mount_ok(api["mounts"], runtime=True):
        errors.append("api:socket")
    for name in ("worker", "telegram"):
        other = facts[name]
        expected = {FLAG: "rest", **{k: "false" for k in STATIC_FLAGS if k != "SERVGO_BOOKING_MCP_URL"},
                    **{k: "" for k in KEYS}}
        if not other["running"]:
            errors.append(name + ":not_running")
        for key, value in expected.items():
            if other["settings"].get(key) != value:
                errors.append(name + ":" + key.lower())
        if any(m.get("Destination") == SOCKET for m in other["mounts"]):
            errors.append(name + ":socket")
    if errors:
        for error in errors:
            print("booking_read_unsafe=" + error, flush=True)
        raise RuntimeError("runtime_mode_not_safe")
    return matching[0]


def observed_mode(document, facts):
    # Strict check for the resulting canonical configuration.
    differences = configuration_differences(document, facts)
    if differences:
        for item in differences:
            print("booking_read_mismatch=" + item, flush=True)
        raise RuntimeError("runtime_compose_mismatch")
    mode = live_mode(facts)
    api = document["services"]["api"]
    env = api.get("environment") or {}
    if (any(not isinstance(env.get(k), str) or not re.fullmatch(r"[0-9a-f]{64}", env[k]) for k in KEYS)
            or env[KEYS[0]] == env[KEYS[1]]):
        raise RuntimeError("runtime_key_mismatch")
    if not socket_mount_ok(api.get("volumes", [])):
        raise RuntimeError("runtime_socket_mismatch")
    for name in ("worker", "telegram"):
        service = document["services"][name]
        if (any((service.get("environment") or {}).get(k, "") for k in KEYS)
                or any(m.get("target") == SOCKET for m in service.get("volumes", []))):
            raise RuntimeError("non_api_mode_mismatch")
    return mode


def compose_hash(files, cwd, *, service="api", profiles=False):
    if service not in ("api", "worker", "telegram"):
        raise RuntimeError("invalid_target")
    command = PROJECT + (["--profile", "*"] if profiles else []) + sum((["-f", f] for f in files), [])
    value = capture(command + ["config", "--hash", service], timeout=60, cwd=cwd)
    match = re.fullmatch(service + r"\s+([0-9a-f]{64})", value)
    if not match:
        raise RuntimeError("compose_hash_unavailable")
    return match.group(1)


def canonical_override(target):
    return {"services": {"api": {
        "environment": {FLAG: TRANSPORT[target], **STATIC_FLAGS, **REFERENCES},
        "volumes": [MOUNT]}}}


def rollback_override(document, facts):
    """Reconstruct only MCP-owned differences; require exact Compose hash later."""
    env = document["services"]["api"].get("environment") or {}
    actual = facts["api"]["env"]
    changes = {}
    for key in (*DEFAULTS, *KEYS):
        if env.get(key) == actual.get(key):
            continue
        if key not in actual:
            # Do not silently substitute an absent runtime value.
            raise RuntimeError("rollback_runtime_value_missing")
        if key in KEYS:
            if actual[key] and not re.fullmatch(r"[a-f0-9]{64}", actual[key]):
                raise RuntimeError("rollback_key_invalid")
            changes[key] = REFERENCES[key] if actual[key] else ""
        else:
            if key == FLAG and actual[key] not in TRANSPORT.values():
                raise RuntimeError("rollback_transport_invalid")
            if key != FLAG and effective(actual, key) != STATIC_FLAGS[key]:
                raise RuntimeError("rollback_flag_invalid")
            changes[key] = actual[key]
    api = {"environment": changes}
    if not socket_mount_ok(document["services"]["api"].get("volumes", [])):
        api["volumes"] = [MOUNT]
    return {"services": {"api": api}}


def write_override(directory, kind, document):
    fd, name = tempfile.mkstemp(prefix="overlay-booking-" + kind + "-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(document, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return name


def all_facts():
    return {name: runtime_facts("ai-growth-os-" + name + "-1") for name in ("api", "worker", "telegram")}


def reconciled_config(settings, observed, target):
    import copy
    saved = settings.get("booking_mcp_mode")
    if saved not in (None, "disabled", "staged", "read"):
        raise RuntimeError("unsupported_saved_mode")
    if saved in TRANSPORT and saved != observed:
        # Could be an interrupted previous cutover. We only accept the
        # independently verified running mode; never infer it from defaults.
        print("booking_read_config=verified_runtime_differs", flush=True)
    elif saved != observed:
        print("booking_read_config=legacy_runtime_verified", flush=True)
    result = copy.deepcopy(settings)
    overlay = result.get("overlay_env")
    if not isinstance(overlay, dict):
        raise RuntimeError("invalid_overlay_settings")
    for key in KEYS:
        if key in overlay:
            if overlay[key] not in ("", REFERENCES[key]):
                raise RuntimeError("legacy_secret_in_overlay")
            del overlay[key]
    # The stale saved overlay may still explicitly disable the socket. It is
    # not an authority on live state. Discard only known legacy values; never
    # silently discard a request for higher-risk modes or arbitrary endpoints.
    for key in (FLAG, *STATIC_FLAGS):
        if key not in overlay:
            continue
        value = overlay[key]
        if isinstance(value, bool):
            value = str(value).lower()
        if key == FLAG:
            safe = value in TRANSPORT.values()
        elif key == "SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED":
            safe = effective({key: value}, key) in ("true", "false")
        else:
            safe = effective({key: value}, key) == STATIC_FLAGS[key]
        if not safe:
            raise RuntimeError("legacy_overlay_flag_conflict")
        del overlay[key]
    result["booking_mcp_mode"] = target
    return result


def verify_deploy_generator(settings):
    # Verify the installed normal deployment helper, without invoking deploy,
    # against the intended settings. No changes to the helper or production.
    import runpy
    script = CONFIG.parent / "deploy_growth.py"
    info = script.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("unsafe_installed_deploy_helper")
    try:
        generate = runpy.run_path(str(script), run_name="booking_mode_preflight")["overlay_document"]
        document = generate(settings, "booking-mode-check", "0" * 40)
        services = document["services"]
        env = services["api"]["environment"]
        mode = settings["booking_mcp_mode"]
        if (env.get(FLAG) != AUDIT_TRANSPORT[mode]
                or any(env.get(k) != v for k, v in mode_flags(mode).items())
                or any(env.get(k) != "${" + k + ":?Booking MCP key required}" for k in KEYS)
                or not socket_mount_ok(services["api"].get("volumes", []))):
            raise ValueError
        for name in ("worker", "telegram"):
            other = services[name]["environment"]
            if (other.get(FLAG) != "rest" or any(other.get(k) != "" for k in KEYS)
                    or any(other.get(k) != "false" for k in STATIC_FLAGS if k != "SERVGO_BOOKING_MCP_URL")):
                raise ValueError
    except Exception:
        raise RuntimeError("installed_deploy_helper_not_mode_aware") from None


def verify_minimal_diff(before, after, target, *, repair=False):
    import copy
    expected = copy.deepcopy(before)
    api = expected["services"]["api"]
    if repair:
        if api.get("environment") is None:
            api["environment"] = {}
        # Only the reviewed MCP flags, key references and socket target may
        # differ. All other Compose fields must match exactly.
        env = after["services"]["api"]["environment"]
        for key in (*DEFAULTS, *KEYS):
            if key in env:
                api["environment"][key] = env[key]
            else:
                api["environment"].pop(key, None)
        candidate_mounts = after["services"]["api"].get("volumes", [])
        other = [m for m in api.get("volumes", []) if m.get("target") != SOCKET]
        if [m for m in candidate_mounts if m.get("target") != SOCKET] != other:
            raise RuntimeError("compose_candidate_changes_unrelated_settings")
        if "volumes" in after["services"]["api"]:
            api["volumes"] = candidate_mounts
        else:
            api.pop("volumes", None)
    else:
        api["environment"][FLAG] = TRANSPORT[target]
    if expected != after:
        raise RuntimeError("compose_candidate_changes_unrelated_settings")
    if repair:
        env = after["services"]["api"]["environment"]
        if (env.get(FLAG) != TRANSPORT[target] or any(env.get(k) != v for k,v in STATIC_FLAGS.items())
                or not socket_mount_ok(after["services"]["api"].get("volumes", []))):
            raise RuntimeError("canonical_candidate_mode_mismatch")

def atomic_config(data, path=None):
    path = CONFIG if path is None else path
    old = path.stat()
    fd, temporary = tempfile.mkstemp(prefix=".booking-mode-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), stat.S_IMODE(old.st_mode))
            os.fchown(stream.fileno(), old.st_uid, old.st_gid)
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def compose(files, cwd, apply):
    command = PROJECT + sum((["-f", f] for f in files), [])
    args = ["up", "-d", "--no-deps", "--no-build", "api"] if apply else ["config", "--quiet"]
    try:
        result = subprocess.run(command + args, cwd=cwd, capture_output=True, timeout=180)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("compose_failed") from None
    if result.returncode:
        raise RuntimeError("compose_failed")


def healthy():
    for _ in range(60):
        try:
            with urlopen("http://127.0.0.1:8091/health", timeout=5) as reply:
                if reply.status == 200 and capture(["docker", "inspect", "--format",
                        "{{.State.Running}} {{.State.Restarting}}", API]) == "true false":
                    return
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError("api_health_failed")


def cutover(target, apply=False):
    if target not in TRANSPORT:
        raise RuntimeError("invalid_target")
    settings = load_root_json(CONFIG)
    files, cwd, overlay = running_set()
    original = resolved_compose(files, cwd)
    facts = all_facts()
    differences = configuration_differences(original, facts)
    for item in differences:
        print("booking_read_mismatch=" + item, flush=True)
    before = live_mode(facts)
    desired = reconciled_config(settings, before, target)
    verify_deploy_generator(desired)
    actor, explicit = actor_scope()
    # Do not recreate an already canonical and verified API solely to repair
    # the saved mode. Otherwise prove rollback before changing the container.
    if not differences and before == target:
        observed_mode(original, facts)
        run_probe("post", TRANSPORT[target], actor, explicit)
        if apply and desired != settings:
            if load_root_json(CONFIG) != settings or running_set()[:2] != (files, cwd):
                raise RuntimeError("deployment_changed_during_preflight")
            if observed_mode(resolved_compose(files, cwd), all_facts()) != target:
                raise RuntimeError("runtime_transport_mismatch")
            atomic_config(desired)
            print("booking_read_mode=config_reconciled", flush=True)
        else:
            print("booking_read_mode=already_verified", flush=True)
        return
    selected = run_probe("pre", TRANSPORT[before], actor, explicit, target_transport=TRANSPORT[target])
    rollback_files = files[:]
    old_hash = facts["api"].get("hash")
    if not isinstance(old_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", old_hash):
        raise RuntimeError("runtime_compose_hash_missing")
    rollback_name = None
    name = None
    attempted = False
    keep_rollback = False
    keep_candidate = False
    try:
        # Docker's original service hash is a guard against replaying a stale
        # Compose file with unrelated changes. If necessary reconstruct only
        # known MCP fields and require the exact original hash.
        if compose_hash(files, cwd) != old_hash:
            print("booking_read_config=compose_hash_drift", flush=True)
            rollback_name = write_override(overlay.parent, "rollback", rollback_override(original, facts))
            rollback_files = files + [rollback_name]
            if compose_hash(rollback_files, cwd) != old_hash:
                raise RuntimeError("rollback_configuration_not_reproducible")
        print("booking_read_config=rollback_hash_verified", flush=True)
        # All values written to disk are fixed settings or secret references,
        # never the expanded Compose environment or credential digests.
        repair = bool(differences)
        override = canonical_override(target) if repair else {
            "services": {"api": {"environment": {FLAG: TRANSPORT[target]}}}}
        name = write_override(overlay.parent, target, override)
        next_files = files + [name]
        candidate = resolved_compose(next_files, cwd)
        verify_minimal_diff(original, candidate, target, repair=repair)
        env = candidate["services"]["api"]["environment"]
        if (any(not isinstance(env.get(k), str) or not re.fullmatch(r"[a-f0-9]{64}", env[k])
                or digest(env[k]) != facts["api"]["settings"][k] for k in KEYS)
                or env[KEYS[0]] == env[KEYS[1]]):
            raise RuntimeError("candidate_keys_do_not_match_verified_runtime")
        # Candidate worker/telegram must be unchanged and safe. Only API will
        # be recreated; verify predicted API settings before that point.
        import copy
        predicted = copy.deepcopy(facts)
        predicted["api"]["settings"] = {FLAG: TRANSPORT[target], **STATIC_FLAGS,
                                       **{k: digest(env[k]) for k in KEYS}}
        predicted["api"]["env"] = {k: env[k] for k in (*DEFAULTS, *KEYS) if k in env}
        predicted["api"]["mounts"] = [{"Destination": SOCKET, "Source": SOCKET,
                                       "Type": "bind", "RW": False}]
        observed_mode(candidate, predicted)
        expected_hash = compose_hash(next_files, cwd)
        if not apply:
            print("booking_read_mode=preflight_ok_no_changes", flush=True)
            return
        compose(next_files, cwd, False)
        if load_root_json(CONFIG) != settings or running_set()[:2] != (files, cwd):
            raise RuntimeError("deployment_changed_during_preflight")
        fresh = all_facts()
        if (resolved_compose(files, cwd) != original or fresh != facts
                or compose_hash(rollback_files, cwd) != old_hash
                or compose_hash(next_files, cwd) != expected_hash):
            raise RuntimeError("deployment_changed_during_preflight")
        attempted = True
        compose(next_files, cwd, True)
        healthy()
        run_probe("post", TRANSPORT[target], actor, explicit, selected)
        if running_set()[:2] != (next_files, cwd):
            raise RuntimeError("unexpected_active_compose_set")
        final_document = resolved_compose(next_files, cwd)
        final_facts = all_facts()
        if final_document != candidate or final_facts["api"].get("hash") != expected_hash:
            raise RuntimeError("deployment_changed_during_postflight")
        if observed_mode(final_document, final_facts) != target:
            raise RuntimeError("runtime_transport_mismatch")
        atomic_config(desired)
        keep_candidate = True
    except BaseException:
        if attempted:
            try:
                compose(rollback_files, cwd, True)
                healthy()
                restored = all_facts()
                if (running_set()[:2] != (rollback_files, cwd)
                        or restored["api"].get("hash") != old_hash
                        or live_mode(restored) != before):
                    raise RuntimeError("rollback_set_mismatch")
                run_probe("post", TRANSPORT[before], actor, explicit, selected)
                atomic_config(settings)
                keep_rollback = True
                print("booking_read_mode=rollback_ok", flush=True)
            except BaseException:
                # A partially recreated container may still refer to either
                # override. Preserve both for the operator's recovery.
                keep_rollback = keep_candidate = True
                print("booking_read_mode=rollback_failed_operator_required", flush=True)
                raise RuntimeError("rollback_failed") from None
        raise
    finally:
        if name and not keep_candidate:
            Path(name).unlink(missing_ok=True)
        if rollback_name and not keep_rollback:
            Path(rollback_name).unlink(missing_ok=True)
    print("booking_read_mode=" + target + "_verified", flush=True)


# Audit uses only reviewed fixed stage/function names, exception categories and
# source line numbers. It never prints exception messages, paths, local vars,
# Compose JSON, tenant identities, hashes or subprocess output.
ERROR_CODES = ERRORS | frozenset(["api_health_failed","audit_blocked","audit_drift_detected","booking_api_not_running","candidate_keys_do_not_match_verified_runtime","canonical_candidate_mode_mismatch","compose_candidate_changes_unrelated_settings","compose_failed","compose_hash_unavailable","compose_resolution_failed","configured_owner_scope_invalid","cutover_interrupted","deployment_changed_during_postflight","deployment_changed_during_preflight","duplicate_runtime_setting","duplicate_scope_setting","host_socket_not_private","installed_deploy_helper_not_mode_aware","invalid_audit_stage","invalid_deployment_document","invalid_overlay_settings","invalid_target","legacy_overlay_flag_conflict","legacy_secret_in_overlay","native_catalogue_not_verified","non_api_mode_mismatch","probe_scope_changed","production_command_failed","profile_service_hash_mismatch","profile_service_missing","read_adapters_failed","rollback_configuration_not_reproducible","rollback_failed","rollback_flag_invalid","rollback_key_invalid","rollback_runtime_value_missing","rollback_set_mismatch","rollback_transport_invalid","runtime_compose_hash_missing","runtime_compose_mismatch","runtime_key_mismatch","runtime_mode_not_safe","runtime_settings_schema_mismatch","runtime_socket_mismatch","runtime_transport_mismatch","saved_advanced_mode_mismatch","unexpected_active_compose_set","unexpected_compose_project","unexpected_probe_output","unexpected_running_overlay","unexpected_runtime_inspection","unexpected_runtime_settings","unexpected_runtime_settings_output","unsafe_compose_file","unsafe_deployment_file","unsafe_installed_deploy_helper","unsafe_release_directory","unsupported_saved_mode"])
SAFE_EXCEPTIONS = {
    RuntimeError: "runtime", KeyError: "missing_field", TypeError: "wrong_type",
    AttributeError: "missing_attribute", ValueError: "invalid_value",
    json.JSONDecodeError: "invalid_json", FileNotFoundError: "missing_file",
    PermissionError: "permission", OSError: "os_error",
    subprocess.TimeoutExpired: "timeout", IndexError: "invalid_index",
    ImportError: "import_error", ModuleNotFoundError: "missing_module",
    SystemExit: "system_exit", KeyboardInterrupt: "interrupted",
}
SAFE_FRAMES = frozenset({
    "main", "cutover", "audit", "attempt", "load_root_json", "running_set",
    "resolved_compose", "runtime_facts", "configuration_differences", "live_mode",
    "observed_mode", "compose_hash", "rollback_override", "reconciled_config",
    "verify_deploy_generator", "verify_minimal_diff", "actor_scope", "run_probe",
    "capture", "all_facts", "compose", "healthy", "atomic_config", "write_override",
})
AUDIT_STAGES = frozenset({
    "saved_config", "compose_set", "compose_resolved", "api_settings", "worker_settings",
    "telegram_settings", "differences", "live_mode", "saved_mode_reconciliation",
    "installed_generator", "owner_scope", "read_adapters", "compose_hash",
    "rollback_reconstruction", "socket", "health", "worker_profile", "telegram_profile", "native_catalogue",
})


def error_location(exc):
    frames = traceback.extract_tb(exc.__traceback__)
    # This script is streamed via stdin in production. In tests it is a file.
    own = [frame for frame in frames
           if frame.filename == __file__ and frame.name in SAFE_FRAMES]
    if own:
        return own[-1].name + ":" + str(own[-1].lineno)
    return "external"


def report_error(exc, stage=None):
    kind = SAFE_EXCEPTIONS.get(type(exc), "other")
    value = str(exc) if type(exc) is RuntimeError else ""
    # Only codes appearing as fixed literals in this reviewed script are allowed.
    # No arbitrary exception string (even if it happens to be lowercase).
    safe = value if value in ERROR_CODES else "unexpected_exception"
    if stage is not None:
        if stage not in AUDIT_STAGES:
            raise RuntimeError("invalid_audit_stage")
        print("booking_read_audit=" + stage + ":failed:" + safe + ":" + kind
              + ":" + error_location(exc), flush=True)
    else:
        print("booking_read_error=" + safe, flush=True)
        print("booking_read_exception=" + kind + ":" + error_location(exc), flush=True)


def audit(target="read"):
    # Independent read-only checks: a failed stage must not hide information
    # from unrelated stages. No temporary overrides, config writes or restarts.
    if target not in AUDIT_TRANSPORT:
        raise RuntimeError("invalid_target")
    failed, skipped, drift = [], [], []
    def attempt(stage, fn):
        try:
            result = fn()
        except Exception as exc:
            failed.append(stage)
            report_error(exc, stage)
            return None
        print("booking_read_audit=" + stage + ":ok", flush=True)
        return result

    def skip(stage):
        skipped.append(stage)
        print("booking_read_audit=" + stage + ":skipped:dependency_unavailable", flush=True)

    def difference(item):
        drift.append(item)
        print("booking_read_mismatch=" + item, flush=True)

    settings = attempt("saved_config", lambda: load_root_json(CONFIG))
    if settings is not None:
        saved = settings.get("booking_mcp_mode")
        label = "missing" if saved is None else saved if saved in ("disabled", "staged", "read", "prepare", "native") else "invalid"
        print("booking_read_saved_mode=" + label, flush=True)
    layout = attempt("compose_set", running_set)
    document = None
    if layout is not None:
        files, cwd, _ = layout
        document = attempt("compose_resolved", lambda: resolved_compose(files, cwd))
    else:
        skip("compose_resolved")
    facts = {}
    for service in ("api", "worker", "telegram"):
        info = attempt(service + "_settings", lambda: runtime_facts("ai-growth-os-" + service + "-1"))
        if info is not None:
            facts[service] = info
            values = info["settings"]
            print("booking_read_runtime=" + service + ":transport:"
                  + (values[FLAG] if values[FLAG] in TRANSPORT.values() else "invalid"), flush=True)
            flags = STATIC_FLAGS
            if service == "api":
                candidates = [m for m, transport in AUDIT_TRANSPORT.items()
                              if values[FLAG] == transport
                              and all(values[k] == v for k,v in mode_flags(m).items())]
                if len(candidates) == 1:
                    flags = mode_flags(candidates[0])
            for key, wanted in flags.items():
                if service != "api" and key == "SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED":
                    wanted = "false"
                print("booking_read_runtime=" + service + ":" + key.lower() + ":"
                      + ("canonical" if values[key] == wanted else "noncanonical"), flush=True)
            for key in KEYS:
                print("booking_read_runtime=" + service + ":" + key.lower() + ":"
                      + ("present" if values[key] else "absent"), flush=True)
            socket_ok = (socket_mount_ok(info["mounts"], runtime=True) if service == "api"
                         else not any(m.get("Destination") == SOCKET for m in info["mounts"]))
            print("booking_read_runtime=" + service + ":socket:"
                  + ("verified" if socket_ok else "not_verified"), flush=True)
    # A running service may belong to a profile (telegram) or its own compose
    # invocation. Inspect its actual labels, not the API's default profile.
    if document is not None and facts:
        import copy
        document = copy.deepcopy(document)
        for service in ("worker", "telegram"):
            if service in facts and service not in document["services"]:
                def resolve_profile():
                    service_files, service_cwd, _ = running_set(service)
                    service_doc = resolved_compose(service_files, service_cwd, profiles=True)
                    if service not in service_doc["services"]:
                        raise RuntimeError("profile_service_missing")
                    service_hash = compose_hash(service_files, service_cwd, service=service, profiles=True)
                    if service_hash != facts[service].get("hash"):
                        raise RuntimeError("profile_service_hash_mismatch")
                    return service_doc["services"][service]
                service_document = attempt(service + "_profile", resolve_profile)
                if service_document is not None:
                    document["services"][service] = service_document
                    print("booking_read_profile=" + service + ":verified", flush=True)
        differences = attempt("differences", lambda: configuration_differences(document, facts, partial=True))
        if differences is not None:
            for item in differences:
                difference(item)
    else:
        skip("differences")
    mode = attempt("live_mode", lambda: live_mode(facts, audit=True)) if len(facts) == 3 else None
    if mode is not None:
        print("booking_read_live_mode=" + mode, flush=True)
    if mode == "native":
        attempt("native_catalogue", verify_native_catalogue)
    if len(facts) != 3:
        skip("live_mode")
    if settings is not None and mode is not None:
        # Audit checks the installed generator for the actual active mode.
        # It never proposes or applies a downgrade from prepare/native.
        if mode in ("prepare", "native"):
            def verify_saved():
                if settings.get("booking_mcp_mode") != mode:
                    raise RuntimeError("saved_advanced_mode_mismatch")
                return settings
            desired = attempt("saved_mode_reconciliation", verify_saved)
        else:
            desired = attempt("saved_mode_reconciliation", lambda: reconciled_config(settings, mode, target))
        if settings.get("booking_mcp_mode") != mode:
            difference("saved_mode:runtime_differs")
        if desired is not None:
            attempt("installed_generator", lambda: verify_deploy_generator(desired))
        else:
            skip("installed_generator")
    else:
        skip("saved_mode_reconciliation")
        skip("installed_generator")
    if layout is not None:
        current_hash = attempt("compose_hash", lambda: compose_hash(files, cwd))
        if current_hash is not None and "api" in facts:
            actual_hash = facts["api"].get("hash")
            if not isinstance(actual_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", actual_hash):
                difference("api:runtime_hash_missing")
                skip("rollback_reconstruction")
            elif actual_hash == current_hash:
                print("booking_read_hash=matches", flush=True)
            else:
                print("booking_read_hash=differs", flush=True)
                difference("api:compose_hash")
                if document is not None:
                    attempt("rollback_reconstruction", lambda: rollback_override(document, facts))
                    # Exact rollback equality needs a temporary override; audit
                    # intentionally does not create one. Cutover still requires it.
                    print("booking_read_hash=rollback_reproduction_not_tested", flush=True)
                else:
                    skip("rollback_reconstruction")
        else:
            skip("rollback_reconstruction")
    else:
        skip("compose_hash")
        skip("rollback_reconstruction")
    def socket_check():
        info = Path(SOCKET).lstat()
        sock = (Path(SOCKET) / "mcp.sock").lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o700
                or not stat.S_ISSOCK(sock.st_mode) or sock.st_uid != 0
                or stat.S_IMODE(sock.st_mode) != 0o600):
            raise RuntimeError("host_socket_not_private")
    attempt("socket", socket_check)
    def health_check():
        with urlopen("http://127.0.0.1:8091/health", timeout=5) as response:
            if response.status != 200:
                raise RuntimeError("api_health_failed")
    attempt("health", health_check)
    actor = attempt("owner_scope", actor_scope)
    # This is read-only and uses the configured owner's real scope. Do not
    # require all worker settings to be valid merely to diagnose the API.
    if actor is not None and "api" in facts and facts["api"]["settings"].get(FLAG) in TRANSPORT.values():
        transport = facts["api"]["settings"][FLAG]
        if mode in ("prepare", "native"):
            # Read with the actual application configuration. Never turn off
            # prepare/native flags or call a mutation during this audit.
            attempt("read_adapters", lambda: run_probe("audit", transport, *actor,
                                                       target_transport=transport, expected_mode=mode))
        else:
            attempt("read_adapters", lambda: run_probe("audit", transport, *actor,
                                                       target_transport=AUDIT_TRANSPORT[target]))
    else:
        skip("read_adapters")
    # Successful collection is not proof of rollout readiness. Drift and
    # missing dependent checks must never look like an all-green audit.
    status = "blocked" if failed or skipped else "drift_detected" if drift else "completed"
    print("booking_read_audit_result=" + status + ":failed_stages=" + str(len(failed))
          + ":skipped_stages=" + str(len(skipped)) + ":drift_items=" + str(len(drift)), flush=True)
    if failed or skipped:
        raise RuntimeError("audit_blocked")
    if drift:
        raise RuntimeError("audit_drift_detected")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 3 or sys.argv[2] not in ("true", "false"):
        raise SystemExit("invalid protected invocation")
    def terminate(*_):
        raise RuntimeError("cutover_interrupted")
    signal.signal(signal.SIGTERM, terminate)
    try:
        if sys.argv[1] == "audit":
            if sys.argv[2] != "false":
                raise RuntimeError("invalid_audit_stage")
            audit()
        else:
            cutover(sys.argv[1], sys.argv[2] == "true")
    except BaseException as exc:
        report_error(exc)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
