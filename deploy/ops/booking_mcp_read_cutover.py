#!/usr/bin/env python3
"""Mode-only staged <-> read cutover of the running Growth API.

No source deployment, migrations, secret provisioning, worker recreation, model
calls or booking writes. Keep the existing Compose overlay for exact rollback.
Run only from the protected production workflow, serialized with Growth deploy.
"""
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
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
TRANSPORT = {"staged": "rest", "read": "mcp"}
ID = re.compile(rb"[1-9][0-9]{0,17}")

# Execute inside the actual live API container. Only fixed outcome codes leave it.
PROBE = """import sys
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

def probe():
    phase, expected, uid, explicit, selected = sys.argv[1:]
    uid, explicit, selected = map(int, (uid, explicit, selected))
    cfg = get_settings()
    if (cfg.servgo_booking_read_transport != expected
            or not cfg.servgo_booking_mcp_unix_socket_enabled
            or cfg.servgo_booking_mcp_prepare_enabled
            or cfg.servgo_booking_native_tools_enabled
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
    if phase == 'pre':
        transport = 'mcp' if expected == 'rest' else 'rest'
        cfg = cfg.model_copy(update={'servgo_booking_read_transport': transport})
    code, options = booking_options._fetch(cfg, uid, bid, {})
    if code != 200 or options is None or options.business_id != bid:
        return 'options_read_failed'
    code, contacts = booking_contacts._fetch(cfg, uid, bid, {'q': 'servgo-smoke-no-match-7fbe', 'page': 1})
    if code != 200 or contacts is None or contacts.business_id != bid or contacts.page != 1:
        return 'contacts_read_failed'
    day = datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat()
    code, data = booking_move._get(cfg, (uid, bid), {'day': day})
    if code != 200:
        return 'visits_read_failed'
    page = booking_move.VisitPage.model_validate(data)
    if page.business_id != bid or any(visit.day != day for visit in page.bookings):
        return 'visits_scope_mismatch'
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
})


def capture(args, timeout=90):
    # No subprocess stdout/stderr (which may contain private configuration).
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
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


def run_probe(phase, expected, actor, explicit, selected=0):
    output = capture(["docker", "exec", API, "python", "-B", "-c", PROBE,
                      phase, expected, str(actor), str(explicit), str(selected)], timeout=105)
    prefix = "booking_read_probe="
    if not output.startswith(prefix):
        raise RuntimeError("unexpected_probe_output")
    value = output[len(prefix):]
    if value in ERRORS:
        raise RuntimeError(value)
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
    return json.loads(path.read_text())


def running_set():
    labels = json.loads(capture(["docker", "inspect", "--format", "{{json .Config.Labels}}", API]))
    if labels.get("com.docker.compose.project") != "ai-growth-os" or labels.get("com.docker.compose.service") != "api":
        raise RuntimeError("unexpected_compose_project")
    files = labels["com.docker.compose.project.config_files"].split(",")
    cwd = labels["com.docker.compose.project.working_dir"]
    overlays = [Path(f) for f in files if f.startswith(str(RELEASES) + "/")]
    if len(overlays) != 1 or str(overlays[0]) != files[-1]:
        raise RuntimeError("unexpected_running_overlay")
    overlay = overlays[0]
    if (overlay.parent.parent != RELEASES or not re.fullmatch(r"[a-f0-9]{40}", overlay.parent.name)
            or not re.fullmatch(r"overlay(?:-booking-(?:staged|read)-[a-z0-9_]+)?\.json", overlay.name)
            or overlay.resolve() != overlay):
        raise RuntimeError("unexpected_running_overlay")
    return files, cwd, overlay


def candidate_overlay(document, before, after):
    import copy
    if before not in TRANSPORT or after not in TRANSPORT:
        raise RuntimeError("invalid_mode_transition")
    services = document["services"]
    api = services["api"]
    env = api["environment"]
    if env.get(FLAG) != TRANSPORT[before] or any(env.get(k) != v for k, v in STATIC_FLAGS.items()):
        raise RuntimeError("overlay_mode_mismatch")
    if any(env.get(k) != "${" + k + ":?Booking MCP key required}" for k in KEYS):
        raise RuntimeError("overlay_key_reference_mismatch")
    mount = {"type": "bind", "source": "/run/servgo-booking-mcp",
             "target": "/run/servgo-booking-mcp", "read_only": True, "bind": {"create_host_path": False}}
    if api.get("volumes") != [mount]:
        raise RuntimeError("overlay_socket_mismatch")
    for name in ("worker", "telegram"):
        other = services[name]["environment"]
        if (other.get(FLAG) != "rest" or any(other.get(k) != "" for k in KEYS)
                or any(other.get(k) != "false" for k in STATIC_FLAGS if k != "SERVGO_BOOKING_MCP_URL")):
            raise RuntimeError("non_api_mode_mismatch")
    result = copy.deepcopy(document)
    result["services"]["api"]["environment"][FLAG] = TRANSPORT[after]
    return result


def atomic_config(data, path=CONFIG):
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
    before = settings.get("booking_mcp_mode")
    if before not in TRANSPORT:
        raise RuntimeError("existing_mode_not_staged_or_read")
    files, cwd, overlay = running_set()
    original = load_root_json(overlay)
    candidate = candidate_overlay(original, before, target)
    actor, explicit = actor_scope()
    if before == target:
        run_probe("post", TRANSPORT[target], actor, explicit)
        print("booking_read_mode=already_verified", flush=True)
        return
    selected = run_probe("pre", TRANSPORT[before], actor, explicit)
    if not apply:
        print("booking_read_mode=preflight_ok_no_changes", flush=True)
        return
    fd, name = tempfile.mkstemp(prefix="overlay-booking-" + target + "-", suffix=".json", dir=overlay.parent)
    with os.fdopen(fd, "w") as stream:
        json.dump(candidate, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    next_files = files[:-1] + [name]
    attempted = False
    try:
        compose(next_files, cwd, False)
        # Recheck the live source config and current Compose set before replacing API.
        if load_root_json(CONFIG) != settings or running_set()[:2] != (files, cwd):
            raise RuntimeError("deployment_changed_during_preflight")
        attempted = True
        compose(next_files, cwd, True)
        healthy()
        run_probe("post", TRANSPORT[target], actor, explicit, selected)
        if running_set()[:2] != (next_files, cwd):
            raise RuntimeError("unexpected_active_compose_set")
        atomic_config({**settings, "booking_mcp_mode": target})
    except BaseException:
        if attempted:
            try:
                compose(files, cwd, True)
                healthy()
                if running_set()[:2] != (files, cwd):
                    raise RuntimeError("rollback_set_mismatch")
                atomic_config(settings)
                print("booking_read_mode=rollback_ok", flush=True)
            except BaseException:
                print("booking_read_mode=rollback_failed_operator_required", flush=True)
                raise RuntimeError("rollback_failed") from None
        Path(name).unlink(missing_ok=True)
        raise
    print("booking_read_mode=" + target + "_verified", flush=True)


def main():
    if os.geteuid() != 0 or len(sys.argv) != 3 or sys.argv[2] not in ("true", "false"):
        raise SystemExit("invalid protected invocation")
    def terminate(*_):
        raise RuntimeError("cutover_interrupted")
    signal.signal(signal.SIGTERM, terminate)
    try:
        cutover(sys.argv[1], sys.argv[2] == "true")
    except BaseException as exc:
        # Only known fixed error identifiers are safe; never leak subprocess exceptions.
        value = str(exc)
        safe = value if type(exc) is RuntimeError and re.fullmatch(r"[a-z_]{1,80}", value) else "cutover_failed"
        print("booking_read_error=" + safe, flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
