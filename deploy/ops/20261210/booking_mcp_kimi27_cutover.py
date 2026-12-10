"""Switch the reviewed running Growth API from MCP read to native mode.

Require verified browser release and a successful live synthetic model decision.
No build, database migration, booking write, worker or Telegram restart.
The previous overlay and config remain available for immediate rollback.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

HOME = Path("/opt/ai_growth_os/deploy")
SHA = "069f771ae081c9a05d7664cf34d230ed301788b3"
BLOB = "6dadc80cba1c3c93c839ea85398b0a9db11f607a"
API = "ai-growth-os-api-1"
OTHER = ("ai-growth-os-worker-1", "ai-growth-os-telegram-1")
STAGE = "preflight"
SMOKE = """
import asyncio
import os
import json
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from app.core.config import get_settings
from app.dispatcher.booking_mcp_client import _token, PRIVATE_URL, PRIVATE_SOCKET

async def main():
    s = get_settings()
    assert s.servgo_booking_read_transport == 'mcp'
    assert s.servgo_booking_mcp_unix_socket_enabled
    assert s.servgo_booking_mcp_prepare_enabled
    assert s.servgo_booking_native_tools_enabled
    assert s.dispatcher_llm_model == 'kimi-2.7'
    assert s.servgo_booking_mcp_url == PRIVATE_URL
    assert os.getenv('RELEASE_SHA') == '069f771ae081c9a05d7664cf34d230ed301788b3'
    token = _token(s, 2147483647, 2147483647)
    transport = httpx2.AsyncHTTPTransport(uds=PRIVATE_SOCKET, trust_env=False)
    async with httpx2.AsyncClient(transport=transport, trust_env=False, timeout=10) as http:
        assert (await http.get(PRIVATE_URL)).status_code == 401
        headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json, text/event-stream'}
        # A synthetic scope must never receive booking information.
        req = {'jsonrpc':'2.0','id':1,'method':'tools/call',
               'params':{'name':'booking_options','arguments':{}}}
        response = await http.post(PRIVATE_URL,headers=headers,json=req)
        assert response.status_code == 200
        result = response.json()['result']
        assert result['isError'] is True
        assert json.loads(result['content'][0]['text'])['code'] == 'permission_denied'
    transport = httpx2.AsyncHTTPTransport(uds=PRIVATE_SOCKET, trust_env=False)
    async with httpx2.AsyncClient(transport=transport, trust_env=False, timeout=10,
                                 headers={'Authorization':'Bearer '+token}) as http:
        async with Client(streamable_http_client(PRIVATE_URL,http_client=http)):
            pass
    # The read signing key must not authorize the private approval endpoint.
    import httpx
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=PRIVATE_SOCKET, trust_env=False),
                                 trust_env=False, timeout=10) as approval:
        response = await approval.post('http://127.0.0.1:8091/internal/booking-approval/confirm',
                                       headers={'Authorization':'Bearer '+token}, json={})
        assert response.status_code == 401
    print('booking_mcp_native_container_smoke=ok')
asyncio.run(main())
"""


MODEL_PROBE = """
import asyncio
import re
from app.core.config import get_settings
from app.api.dispatcher import get_dispatcher_llm
from app.dispatcher.booking_native_tools import native_tools, native_prompt, native_message, native_decision
from app.llm.schemas import LLMRequest, LLMMessage
from app.llm import xai

async def main():
    import os
    from datetime import datetime
    from zoneinfo import ZoneInfo
    s = get_settings()
    assert s.llm_provider == 'xai'
    if os.getenv('BOOKING_PROBE_CANDIDATE') == 'true':
        s = s.model_copy(update={'dispatcher_llm_model':'kimi-2.7'})
    assert s.dispatcher_llm_model == 'kimi-2.7'
    assert s.servgo_booking_read_transport == 'mcp'
    llm = get_dispatcher_llm(s)
    assert llm is not None
    # Limit provider retries in this diagnostic process only. The real
    # provider, model router and privacy gateway remain in the request path.
    xai._RETRY_DELAYS_SECONDS = (0.25,)
    context = {'surface':'admin_schedule','today':datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat(),
               'selection':{'selected_date':None,'employee_id':None},'pending_booking_cards':[],
               'pending_draft': None, 'recent_booking_choices': []}
    request = LLMRequest(system_prompt=native_prompt(),
        messages=[LLMMessage(role='user', content=native_message(context, 'Покажи список услуг'))],
        model=s.dispatcher_llm_model, max_tokens=900, tools=native_tools(),
        metadata={'team_role':'dispatcher','task_type':'dispatcher','reasoning_effort':'low'})
    reply = await asyncio.wait_for(llm.generate(request), timeout=45)
    decision = native_decision(reply, context)
    assert len(reply.tool_calls) == 1 and reply.tool_calls[0].name == 'booking_options'
    assert decision.intent == 'execute' and decision.capability == 'find_booking_options' and not decision.params
    context['pending_draft'] = {'client_name':'Тестовый клиент','service_query':'Стрижка','time':'14:00'}
    edit_request = request.model_copy(update={'messages':[LLMMessage(role='user',content=native_message(context,'Нет, лучше в 15:30'))]})
    reply = await asyncio.wait_for(llm.generate(edit_request), timeout=45)
    decision = native_decision(reply, context)
    assert len(reply.tool_calls)==1 and reply.tool_calls[0].name=='edit_booking_draft'
    assert decision.intent=='execute' and decision.capability=='prepare_admin_booking_draft'
    assert decision.params.get('time')=='15:30' and decision.params.get('client_name')=='Тестовый клиент' and decision.params.get('service_query')=='Стрижка'
    print('booking_mcp_native_model=ok;model=kimi-2.7;scenarios=2;executed_tools=0')
asyncio.run(main())
"""


def verify_frontend():
    root = Path("/opt/booking_bot/web/frontend")
    expected = "releases/servgo-1c0400b85884a394-1796918720"
    require((root / "dist").is_symlink() and os.readlink(root / "dist") == expected, "frontend_release_drift")
    sw = hashlib.sha256((root / expected / "sw.js").read_bytes()).hexdigest()
    live = subprocess.run(["curl", "-fsS", "--max-time", "12", "--resolve", "servgo.ru:443:127.0.0.1",
                           "https://servgo.ru/sw.js"], check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=15).stdout
    require(hashlib.sha256(live).hexdigest() == sw, "frontend_checksum_mismatch")
    print("booking_mcp_frontend_verified=ok", flush=True)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def execute(args, cwd=None, input=None, timeout=90):
    return subprocess.run(args, cwd=cwd, input=input, text=True, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout).stdout.strip()


def atomic(path, content, mode):
    fd, temporary = tempfile.mkstemp(prefix=".mcp-mode-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def inspect_container(name):
    data = json.loads(execute(["docker", "inspect", name]))[0]
    return data["Id"], data["Config"]["Image"], data["State"]["Running"], dict(x.split("=", 1) for x in data["Config"]["Env"])


def compose(d, files, cwd):
    args = d.PROJECT + sum((["-f", x] for x in files), [])
    execute(args + ["config", "--quiet"], cwd=cwd)
    execute(args + ["up", "-d", "--no-deps", "--no-build", "api"], cwd=cwd, timeout=180)


def main():
    global STAGE
    require(os.geteuid() == 0, "root_required")
    script = HOME / "deploy_growth.py"
    info = script.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, "unsafe_deploy_script")
    content = script.read_bytes()
    require(hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest() == BLOB, "deploy_script_drift")
    sys.path.insert(0, str(HOME))
    import deploy_growth as d
    config_info = d.CONFIG.lstat()
    require(stat.S_ISREG(config_info.st_mode) and config_info.st_uid == 0 and not config_info.st_mode & 0o022, "unsafe_config")
    old_config = d.CONFIG.read_bytes()
    settings = d.config()
    previous = d.running_set()
    _, image, running, env = inspect_container(API)
    require(running and env.get("RELEASE_SHA") == SHA and image == "servgo-growth:" + SHA[:12], "growth_release_drift")
    require(d.busy_jobs() == 0, "growth_has_running_jobs")
    require(d.status("http://127.0.0.1:8091/health") == 200 and d.status("http://127.0.0.1:8000/health") == 200, "backend_health")
    require(execute(["systemctl", "is-active", "servgo-booking-mcp.socket"]) == "active", "socket_inactive")
    endpoint = Path(d.BOOKING_SOCKET_DIR) / "mcp.sock"
    sock = endpoint.lstat()
    directory = endpoint.parent.lstat()
    require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == 0 and stat.S_IMODE(directory.st_mode) == 0o700, "unsafe_directory")
    require(stat.S_ISSOCK(sock.st_mode) and sock.st_uid == 0 and stat.S_IMODE(sock.st_mode) == 0o600, "unsafe_socket")
    d.provision_booking_mcp_keys()
    verify_frontend()
    if settings.get("booking_mcp_mode", "disabled") == "native":
        STAGE = "already_native_smoke"
        print(execute(["docker", "exec", "-i", API, "python", "-"], input=SMOKE))
        print("booking_mcp_native_cutover=already_ready")
        return
    require(settings.get("booking_mcp_mode", "disabled") == "read", "unexpected_current_mode")
    require(env.get("SERVGO_BOOKING_READ_TRANSPORT") == "mcp" and env.get("SERVGO_BOOKING_MCP_SIGNING_KEY") and env.get("SERVGO_BOOKING_MCP_PREPARE_ENABLED") == "false" and env.get("SERVGO_BOOKING_NATIVE_TOOLS_ENABLED") == "false", "unexpected_runtime_mode")
    expected = d.RELEASES / SHA / "overlay.json"
    require(previous["files"][-1] == str(expected), "unexpected_current_overlay")
    require(json.loads(expected.read_text()) == d.overlay_document(settings, image, SHA), "overlay_drift")
    others = {name: inspect_container(name)[0] for name in OTHER}
    target = expected.parent / "overlay-booking-mcp-native-kimi27.json"
    updated = {**settings, "booking_mcp_mode": "native",
               "overlay_env": {**settings["overlay_env"], "DISPATCHER_LLM_MODEL": "kimi-2.7"}}
    overlay = json.dumps(d.overlay_document(updated, image, SHA), indent=2).encode()
    if target.exists():
        require(not target.is_symlink() and target.read_bytes() == overlay, "target_overlay_drift")
    else:
        atomic(target, overlay, 0o600)
    # Store only config/overlay references, never environment values or keys.
    backup = expected.parent / "booking-mcp-native-kimi27-previous.json"
    snapshot = json.dumps({"config": settings, "compose": previous}, indent=2).encode()
    if backup.exists():
        require(not backup.is_symlink() and backup.read_bytes() == snapshot, "rollback_snapshot_drift")
    else:
        atomic(backup, snapshot, 0o600)
    print("booking_mcp_native_preflight=ok", flush=True)
    if os.environ.get("APPLY") != "true":
        return
    STAGE = "model_probe"
    model = execute(["docker", "exec", "-e", "BOOKING_PROBE_CANDIDATE=true", "-i", API, "python", "-"], input=MODEL_PROBE, timeout=110)
    require(model == "booking_mcp_native_model=ok;model=kimi-2.7;scenarios=2;executed_tools=0", "native_model_probe_failed")
    print(model, flush=True)
    verify_frontend()
    STAGE = "apply"
    require(d.CONFIG.read_bytes() == old_config and d.running_set() == previous and d.busy_jobs() == 0, "state_changed")
    try:
        atomic(d.CONFIG, json.dumps(updated, indent=2).encode(), stat.S_IMODE(config_info.st_mode))
        compose(d, previous["files"][:-1] + [str(target)], previous["cwd"])
        d.wait_healthy(tries=30)
        STAGE = "container_smoke"
        result = execute(["docker", "exec", "-i", API, "python", "-"], input=SMOKE, timeout=60)
        require(result == "booking_mcp_native_container_smoke=ok", "smoke_failed")
        require(all(inspect_container(name)[0] == identity for name, identity in others.items()), "other_containers_changed")
        require(d.status("http://127.0.0.1:8000/health") == 200, "booking_api_health")
        print(result, flush=True)
        STAGE = "live_model_smoke"
        live_model = execute(["docker", "exec", "-i", API, "python", "-"], input=MODEL_PROBE, timeout=110)
        require(live_model == "booking_mcp_native_model=ok;model=kimi-2.7;scenarios=2;executed_tools=0", "live_model_probe_failed")
        print(live_model, flush=True)
    except Exception:
        atomic(d.CONFIG, old_config, stat.S_IMODE(config_info.st_mode))
        compose(d, previous["files"], previous["cwd"])
        d.wait_healthy(tries=30)
        print("booking_mcp_native_rollback=ok", flush=True)
        raise
    print("booking_mcp_native_cutover=ready;prepare=true;native=true;model=kimi-2.7", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never output subprocess output or exception values that may contain credentials.
        reason = str(exc) if type(exc) is RuntimeError and str(exc).replace("_", "").isalnum() and len(str(exc)) < 80 else type(exc).__name__
        print("booking_mcp_native_failure=" + STAGE + ":" + reason, flush=True)
        sys.exit(1)
