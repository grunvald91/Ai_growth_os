"""Guarded interim STT switch. No live booking mutation. Roll back on failed checks."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

HOME=Path("/opt/ai_growth_os/deploy")
BLOB="6dadc80cba1c3c93c839ea85398b0a9db11f607a"
API="ai-growth-os-api-1"
OTHERS=("ai-growth-os-worker-1","ai-growth-os-telegram-1")
OLD="openai/whisper-large-v3"
NEW="openai/whisper-large-v3-turbo"
STAGE="preflight"

# Run inside the existing API. Two known Russian utterances synthesized via
# the already configured Speechify adapter. Never upload real customer audio.
CANDIDATE=r"""
import asyncio,base64,json,re,subprocess,sys,wave,io
from app.core.config import get_settings
from app.api.voice import get_stt
from app.voice.silence import speech_text,precheck_audio
from app.content.whiteboard.speechify import SpeechifySpeechProvider
from urllib.parse import urlsplit
from app.voice.stt import OpenAICompatibleSTT

PHRASES=(("catalogue","Покажи список услуг","wav"),
         ("correction","Нет, не отменяй запись, перенеси на шестнадцать сорок пять","webm"))
def norm(text):
    text=text.casefold().replace("ё","е")
    # Equivalent written times only; do not infer missing digits or negation.
    text=re.sub(r"\b16\s*(?:[:.\-]\s*|\s+)45\b","шестнадцать сорок пять",text)
    text=re.sub(r"\b16\s+час(?:ов|а)?\s+45(?:\s+минут[ы]?)?\b","шестнадцать сорок пять",text)
    text=re.sub(r"\bшестнадцать\s+часов\s+сорок\s+пять(?:\s+минут)?\b","шестнадцать сорок пять",text)
    return " ".join(re.findall(r"\w+",text))
def phrase_check(label,text):
    value=norm(text)
    if label=="catalogue":
        ok=bool(re.fullmatch(r"(?:покажи|покажите|покажи мне|покажите мне) список услуг",value))
        return {"pass":ok,"catalogue":ok,"empty":not value}
    cancel=r"(?:не (?:отменяй|отменяйте|отменять|отмени|отмените)|не надо отменять|не нужно отменять)"
    move=r"(?:перенеси|перенесите|перенести)"
    time=r"шестнадцать сорок пять"
    # Anchored, deliberately narrow grammar. Unknown additions are rejected.
    ok=bool(re.fullmatch(r"(?:нет )?"+cancel+r" запись "+move+r"(?: ее| запись)? на "+time,value))
    return {"pass":ok,"negated_cancel":bool(re.search(r"\b"+cancel+r"\b",value)),
            "move":bool(re.search(r"\b"+move+r"\b",value)),
            "time_1645":bool(re.search(r"\b"+time+r"\b",value)),
            "empty":not value}
async def main():
    s=get_settings()
    assert s.voice_stt_model in ("openai/whisper-large-v3","openai/whisper-large-v3-turbo")
    assert s.servgo_booking_native_tools_enabled and s.servgo_booking_mcp_prepare_enabled
    assert s.dispatcher_llm_model=="kimi-2.7" and s.servgo_booking_read_transport=="mcp"
    assert urlsplit(s.voice_stt_base_url).hostname=="openrouter.ai"
    assert s.speechify_api_key and s.speechify_voice_id
    models=("openai/whisper-large-v3","openai/whisper-large-v3-turbo")
    providers={m:get_stt(s.model_copy(update={"voice_stt_model":m})) for m in models}
    assert all(isinstance(p,OpenAICompatibleSTT) for p in providers.values())
    results={m:[] for m in models}
    tts=SpeechifySpeechProvider(api_key=s.speechify_api_key,voice_override=s.speechify_voice_id)
    samples=[]
    for label,phrase,fmt in PHRASES:
        mp3=await asyncio.wait_for(tts.synthesize(phrase,language="ru",voice=s.speechify_voice_id),timeout=45)
        # Normalize to standard PCM, then use an actual browser audio container.
        raw=subprocess.run(["ffmpeg","-v","error","-nostdin","-i","pipe:0","-ar","16000","-ac","1","-c:a","pcm_s16le","-f","s16le","pipe:1"],
                           input=mp3,capture_output=True,check=True,timeout=20).stdout
        assert len(raw)%2==0 and 16000<=len(raw)<=384000
        buf=io.BytesIO()
        with wave.open(buf,"wb") as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(raw)
        audio=buf.getvalue()
        if fmt=="webm":
            audio=subprocess.run(["ffmpeg","-v","error","-nostdin","-i","pipe:0","-c:a","libopus","-b:a","48k","-f","webm","pipe:1"],
                                 input=audio,capture_output=True,check=True,timeout=20).stdout
        ms=round(len(raw)/32)
        assert 1200<len(audio)<=512000 and 500<=ms<=12000
        for model,provider in providers.items():
            try:
                tr=await asyncio.wait_for(provider.transcribe(audio,filename="sample."+fmt,content_type="audio/"+fmt,language="ru"),timeout=45)
                check=phrase_check(label,speech_text(tr))
                raw_check=phrase_check(label,tr.text)
                ok=check["pass"] and raw_check["pass"]
                diagnostic={"model":model,"case":label,"format":fmt,"filtered":check,"raw":raw_check,"passed":ok}
            except Exception:
                ok=False
                diagnostic={"model":model,"case":label,"format":fmt,"provider_error":True,"passed":False}
            results[model].append(ok)
            print("TURBO_DIAG:"+json.dumps(diagnostic,separators=(",",":")),file=sys.stderr,flush=True)
        samples.append({"label":label,"format":fmt,"audio":base64.b64encode(audio).decode(),"duration_ms":ms})
    assert all(results[models[1]]) and len(results[models[1]])==len(PHRASES), "candidate_semantic_gate_failed"
    print(json.dumps(samples))
try:
    asyncio.run(main())
except Exception as exc:
    # Only emit fixed labels, not response text, credentials, or payloads.
    tag=str(exc) if isinstance(exc,AssertionError) and str(exc) in ("candidate_semantic_gate_failed",) else type(exc).__name__
    print("CANDIDATE_ERROR:"+tag,file=sys.stderr)
    sys.exit(1)
"""

LIVE=r"""
import asyncio,base64,json,re,sys,httpx
from app.core.config import get_settings
from app.api.voice import get_stt
from app.voice.stt import OpenAICompatibleSTT
PHRASES={"catalogue":"Покажи список услуг","correction":"Нет, не отменяй запись, перенеси на шестнадцать сорок пять"}
def norm(text):
    text=text.casefold().replace("ё","е")
    # Equivalent written times only; do not infer missing digits or negation.
    text=re.sub(r"\b16\s*(?:[:.\-]\s*|\s+)45\b","шестнадцать сорок пять",text)
    text=re.sub(r"\b16\s+час(?:ов|а)?\s+45(?:\s+минут[ы]?)?\b","шестнадцать сорок пять",text)
    text=re.sub(r"\bшестнадцать\s+часов\s+сорок\s+пять(?:\s+минут)?\b","шестнадцать сорок пять",text)
    return " ".join(re.findall(r"\w+",text))
def phrase_check(label,text):
    value=norm(text)
    if label=="catalogue":
        ok=bool(re.fullmatch(r"(?:покажи|покажите|покажи мне|покажите мне) список услуг",value))
        return {"pass":ok,"catalogue":ok,"empty":not value}
    cancel=r"(?:не (?:отменяй|отменяйте|отменять|отмени|отмените)|не надо отменять|не нужно отменять)"
    move=r"(?:перенеси|перенесите|перенести)"
    time=r"шестнадцать сорок пять"
    # Anchored, deliberately narrow grammar. Unknown additions are rejected.
    ok=bool(re.fullmatch(r"(?:нет )?"+cancel+r" запись "+move+r"(?: ее| запись)? на "+time,value))
    return {"pass":ok,"negated_cancel":bool(re.search(r"\b"+cancel+r"\b",value)),
            "move":bool(re.search(r"\b"+move+r"\b",value)),
            "time_1645":bool(re.search(r"\b"+time+r"\b",value)),
            "empty":not value}
async def main():
    s=get_settings()
    assert s.voice_stt_model=="openai/whisper-large-v3-turbo"
    assert s.dispatcher_llm_model=="kimi-2.7" and s.servgo_booking_read_transport=="mcp"
    assert s.servgo_booking_native_tools_enabled and s.servgo_booking_mcp_prepare_enabled
    assert s.servgo_booking_mcp_unix_socket_enabled
    assert isinstance(get_stt(s),OpenAICompatibleSTT)
    assert len(s.voice_api_key or "")>=32
    samples=json.load(sys.stdin)
    assert [x["label"] for x in samples]==["catalogue","correction"]
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000",trust_env=False,timeout=75) as http:
        for i,sample in enumerate(samples):
            data=base64.b64decode(sample["audio"],validate=True)
            fmt=sample["format"];assert fmt in ("wav","webm")
            files={"audio":("sample."+fmt,data,"audio/"+fmt)}
            fields={"user":"ops-stt-turbo-smoke","language":"ru","duration_ms":str(sample["duration_ms"])}
            if i==0:
                rejected=await http.post("/studio/voice/service/dictate",files=files,data=fields)
                assert rejected.status_code==401
            response=await http.post("/studio/voice/service/dictate",files=files,data=fields,headers={"X-Voice-Key":s.voice_api_key})
            assert response.status_code==200
            body=response.json()
            assert body.get("empty") is False
            assert phrase_check(sample["label"],body.get("raw_text",""))["pass"],"raw_mismatch:"+sample["label"]
            assert phrase_check(sample["label"],body.get("text",""))["pass"],"cleaned_mismatch:"+sample["label"]
            print("turbo_live_phrase=ok;case="+sample["label"]+";format="+fmt,flush=True)
    print("turbo_live_voice=ok;unauthorized_rejected=true;booking_writes=0")
try:
    asyncio.run(main())
except Exception as exc:
    tag=str(exc) if isinstance(exc,AssertionError) and str(exc) in ("raw_mismatch:catalogue","raw_mismatch:correction","cleaned_mismatch:catalogue","cleaned_mismatch:correction") else type(exc).__name__
    print("LIVE_ERROR:"+tag,file=sys.stderr)
    sys.exit(1)
"""
MODEL_PROBE=r"""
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

def require(value,reason):
    if not value:
        raise RuntimeError(reason)

def execute(args,*,cwd=None,input=None,timeout=90,tag=None):
    p=subprocess.run(args,cwd=cwd,input=input,text=True,capture_output=True,timeout=timeout)
    # Log only structured diagnostics with fixed names and boolean values.
    if tag=="candidate_failed":
        for line in p.stderr.splitlines():
            if not line.startswith("TURBO_DIAG:") or len(line)>1000:
                continue
            try:
                obj=json.loads(line[len("TURBO_DIAG:"):])
                if obj.get("model") not in (OLD,NEW) or obj.get("case") not in ("catalogue","correction") or obj.get("format") not in ("wav","webm") or type(obj.get("passed")) is not bool:
                    continue
                safe={k:obj[k] for k in ("model","case","format","passed")}
                if obj.get("provider_error") is True:
                    safe["provider_error"]=True
                else:
                    for side in ("raw","filtered"):
                        safe[side]={k:v for k,v in obj.get(side,{}).items() if k in ("pass","catalogue","empty","negated_cancel","move","time_1645") and type(v) is bool}
                print("turbo_semantic_diagnostic="+json.dumps(safe),flush=True)
            except (ValueError,TypeError,AttributeError,KeyError):
                continue
    if p.returncode:
        # Fixed allowlist of in-container diagnostic tags only.
        if tag:
            for line in p.stderr.splitlines():
                if re.fullmatch(r"(?:CANDIDATE|LIVE)_ERROR:(?:[A-Za-z][A-Za-z0-9_]{0,40}|(?:candidate_phrase_mismatch|raw_mismatch|cleaned_mismatch):(?:catalogue|correction))",line):
                    print("turbo_probe="+line,flush=True)
        raise RuntimeError(tag or "command_failed")
    return p.stdout.strip()

def atomic(path,content,mode):
    fd,temp=tempfile.mkstemp(prefix=".stt-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(content);f.flush();os.fsync(f.fileno())
        os.chmod(temp,mode)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def trusted_file(path):
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and not info.st_mode&0o022,"unsafe_file")
    return info

def inspect(name):
    c=json.loads(execute(["docker","inspect",name]))[0]
    return c["Id"],c["Config"]["Image"],c["State"]["Running"],dict(x.split("=",1) for x in c["Config"]["Env"])

def compose(d,files,cwd):
    args=d.PROJECT+sum((["-f",x] for x in files),[])
    execute(args+["config","--quiet"],cwd=cwd)
    execute(args+["up","-d","--no-deps","--no-build","api"],cwd=cwd,timeout=180)

def main():
    global STAGE
    require(os.geteuid()==0,"root_required")
    script=HOME/"deploy_growth.py"
    trusted_file(script)
    content=script.read_bytes()
    require(hashlib.sha1(b"blob "+str(len(content)).encode()+b"\0"+content).hexdigest()==BLOB,"deploy_script_drift")
    sys.path.insert(0,str(HOME))
    import deploy_growth as d
    config_info=trusted_file(d.CONFIG)
    old_config=d.CONFIG.read_bytes()
    settings=d.config()
    previous=d.running_set()
    old_id,image,running,env=inspect(API)
    sha=env.get("RELEASE_SHA","")
    require(running and re.fullmatch(r"[a-f0-9]{40}",sha) and image=="servgo-growth:"+sha[:12],"release_drift")
    require(settings.get("booking_mcp_mode")=="native" and settings["overlay_env"].get("DISPATCHER_LLM_MODEL")=="kimi-2.7","dispatcher_config_drift")
    # Inspect the actual parsed Pydantic settings, not the spelling of a
    # Compose environment boolean (true/True/1/on are equivalent).
    # All output is restricted to fixed enums and booleans; never dump env.
    runtime=json.loads(execute(["docker","exec",API,"python","-c",
        "import json; from app.core.config import get_settings; s=get_settings(); "
        "print(json.dumps(dict(read_mcp=s.servgo_booking_read_transport=='mcp', "
        "prepare=s.servgo_booking_mcp_prepare_enabled is True, native=s.servgo_booking_native_tools_enabled is True, "
        "uds=s.servgo_booking_mcp_unix_socket_enabled is True, kimi27=s.dispatcher_llm_model=='kimi-2.7')))"]))
    def boolean_form(name):
        value=env.get(name)
        if value is None:
            return "unset"
        if value.casefold() in ("true","1","yes","on","t","y"):
            return "true"
        if value.casefold() in ("false","0","no","off","f","n"):
            return "false"
        return "other"
    print("turbo_runtime_diagnostic="+json.dumps({
        "read_mcp_env":env.get("SERVGO_BOOKING_READ_TRANSPORT")=="mcp",
        "prepare_env":boolean_form("SERVGO_BOOKING_MCP_PREPARE_ENABLED"),
        "native_env":boolean_form("SERVGO_BOOKING_MCP_NATIVE_TOOLS_ENABLED"),
        "uds_env":boolean_form("SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED"),
        "kimi27_env":env.get("DISPATCHER_LLM_MODEL")=="kimi-2.7",
        "parsed":runtime,"config_native":True,
    }),flush=True)
    require(runtime==dict(read_mcp=True,prepare=True,native=True,uds=True,kimi27=True),"dispatcher_runtime_drift")
    require(d.busy_jobs()==0,"growth_has_running_jobs")
    require(d.status("http://127.0.0.1:8091/health")==200 and d.status("http://127.0.0.1:8000/health")==200,"backend_health")
    require(execute(["systemctl","is-active","servgo-booking-mcp.socket"])=="active","mcp_inactive")
    require(len(previous["files"])>=2,"compose_files_missing")
    old_overlay=Path(previous["files"][-1])
    trusted_file(old_overlay)
    overlay_path_ok=old_overlay.parent==d.RELEASES/sha
    overlay_matches=json.loads(old_overlay.read_text())==d.overlay_document(settings,image,sha)
    print("turbo_overlay_diagnostic="+json.dumps({"release_path_matches":overlay_path_ok,"config_matches":overlay_matches}),flush=True)
    require(overlay_path_ok and overlay_matches,"overlay_drift")
    old_model=execute(["docker","exec",API,"python","-c","from app.core.config import get_settings; print(get_settings().voice_stt_model)"])
    require(old_model in (OLD,NEW),"unexpected_active_stt")
    others={name:inspect(name)[0] for name in OTHERS}
    print("turbo_preflight=ok;release="+sha+";active="+old_model,flush=True)
    STAGE="candidate"
    sample_data=execute(["docker","exec","-i",API,"python","-c",CANDIDATE],timeout=330,tag="candidate_failed")
    require(len(sample_data)<1_500_000 and len(json.loads(sample_data))==2,"candidate_payload")
    print("turbo_candidate=ok;known_phrases=2;formats=wav,webm",flush=True)
    updated={**settings,"overlay_env":{**settings["overlay_env"],"VOICE_STT_MODEL":NEW}}
    target=old_overlay.parent/"overlay-stt-turbo.json"
    overlay=json.dumps(d.overlay_document(updated,image,sha),indent=2).encode()
    if old_model==NEW:
        require(settings["overlay_env"].get("VOICE_STT_MODEL")==NEW,"model_not_persistent")
        STAGE="already_active_smoke"
        print(execute(["docker","exec","-i",API,"python","-c",LIVE],input=sample_data,timeout=185,tag="live_failed"),flush=True)
        print(execute(["docker","exec","-i",API,"python","-c",MODEL_PROBE],timeout=110,tag="dispatcher_probe_failed"),flush=True)
        print("turbo_cutover=already_active",flush=True)
        return
    require(settings["overlay_env"].get("VOICE_STT_MODEL",OLD)==OLD,"stt_config_drift")
    if target.exists():
        trusted_file(target);require(target.read_bytes()==overlay,"target_overlay_drift")
    else:
        atomic(target,overlay,0o600)
    backup=old_overlay.parent/"stt-turbo-previous.json"
    snapshot=json.dumps({"config":settings,"compose":previous},indent=2).encode()
    if backup.exists():
        trusted_file(backup);require(backup.read_bytes()==snapshot,"backup_drift")
    else:
        atomic(backup,snapshot,0o600)
    require(d.CONFIG.read_bytes()==old_config and d.running_set()==previous and inspect(API)[0]==old_id and d.busy_jobs()==0,"state_changed")
    STAGE="apply"
    try:
        atomic(d.CONFIG,json.dumps(updated,indent=2).encode(),stat.S_IMODE(config_info.st_mode))
        compose(d,previous["files"][:-1]+[str(target)],previous["cwd"])
        d.wait_healthy(tries=30)
        require(d.status("http://127.0.0.1:8091/health")==200 and d.status("http://127.0.0.1:8000/health")==200,"backend_health")
        new_id,new_image,new_running,new_env=inspect(API)
        require(new_running and new_id!=old_id and new_image==image,"api_recreate_failed")
        require(new_env.get("VOICE_STT_MODEL")==NEW,"model_env_mismatch")
        require({k:v for k,v in new_env.items() if k!="VOICE_STT_MODEL"}=={k:v for k,v in env.items() if k!="VOICE_STT_MODEL"},"unexpected_environment_diff")
        require(all(inspect(name)[0]==ident for name,ident in others.items()),"other_containers_changed")
        STAGE="live_voice"
        result=execute(["docker","exec","-i",API,"python","-c",LIVE],input=sample_data,timeout=185,tag="live_failed")
        require("turbo_live_voice=ok;unauthorized_rejected=true;booking_writes=0" in result,"live_marker_missing")
        print(result,flush=True)
        STAGE="dispatcher"
        result=execute(["docker","exec","-i",API,"python","-c",MODEL_PROBE],timeout=110,tag="dispatcher_probe_failed")
        require(result=="booking_mcp_native_model=ok;model=kimi-2.7;scenarios=2;executed_tools=0","dispatcher_probe_failed")
        print(result,flush=True)
    except Exception:
        atomic(d.CONFIG,old_config,stat.S_IMODE(config_info.st_mode))
        compose(d,previous["files"],previous["cwd"])
        d.wait_healthy(tries=30)
        require(execute(["docker","exec",API,"python","-c","from app.core.config import get_settings; print(get_settings().voice_stt_model)"])==OLD,"rollback_model_mismatch")
        print("turbo_rollback=ok",flush=True)
        raise
    print("turbo_cutover=ready;model="+NEW+";dispatcher=kimi-2.7;api_only=true;booking_writes=0",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        reason=str(exc) if type(exc) is RuntimeError and re.fullmatch(r"[a-z0-9_]{1,80}",str(exc)) else type(exc).__name__
        print("turbo_failure="+STAGE+":"+reason,flush=True)
        sys.exit(1)
