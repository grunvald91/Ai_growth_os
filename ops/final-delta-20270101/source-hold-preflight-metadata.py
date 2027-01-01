#!/usr/bin/env python3
"""Explicitly gated reversible 155 source quiesce. No automatic deploy/merge.
Never run without approved target hold, verified private baselines and GH deploy freeze.
"""
import argparse,datetime as dt,hashlib,json,os,re,shutil,stat,subprocess,sys,tempfile
from pathlib import Path
SOURCE="155.212.162.47"
MARKER=Path("/var/lib/mneby-migration/servgo155-writer-hold")
DROPIN="99-mneby-cutover-writer-hold.conf"
DROP_CONTENT=b"[Unit]\nConditionPathExists=!/var/lib/mneby-migration/servgo155-writer-hold\n"
TIMERS=("servgo-health-monitor.timer","servgo-sitemap.timer","cron-servgo-sitemapdisabled-root-0.timer","sochi-weekly-plan.timer","sto-money-backup.timer")
SERVICES=("servgo-health-monitor.service","servgo-sitemap.service","cron-servgo-sitemapdisabled-root-0.service","sochi-weekly-plan.service","sto-money-backup.service","bandsongbook-sync.service","booking-bot.service","cityservice_start_bot.service","id-bot.service","mlm_bot.service","servgo-mail-worker.service","elitles-tg-proxy.service","booking-web-api.service","servgo-promo-web.service","sto-money.service","grunvald-form.service","sochi-concierge-web.service","postfix@-.service","dovecot.service","booking-bot-relay89.service")
CONTAINERS=("ai-growth-os-telegram-1","ai-growth-os-worker-1","sushef-bot-1","ai-growth-os-api-1")
RETIRED_SERVICE="sochi-concierge.service";RETIRED_CONTAINER="elitlesbot_app"
POSTGRES=("ai-growth-os-postgres-1","sushef-postgres-1","elitlesbot_db")
HEALTHCHECK="/opt/sochi-concierge/healthcheck.sh"
CRON_MARK="# MNEBY_MIGRATION_HOLD_155 "
MIN_FROZEN={"grunvald91/Ai_growth_os:387895934","grunvald91/Ai_growth_os:423594164","grunvald91/Ai_growth_os:424347533","grunvald91/Ai_growth_os:456814864","grunvald91/Ai_growth_os:424196012","grunvald91/booking_bot:304641945","grunvald91/booking_bot:388214714","grunvald91/booking_bot:395342894","grunvald91/booking_bot:395572530","grunvald91/booking_bot:431527869","grunvald91/booking_bot:393409850","grunvald91/booking_bot:376534516","grunvald91/Sushef:393767428"}
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def call(args,timeout=45,check=True):
    r=subprocess.run(args,capture_output=True,text=True,timeout=timeout,check=check)
    return r.stdout.strip()
def fresh(v):
    t=dt.datetime.fromisoformat(v.replace("Z","+00:00"));require(-30<=(dt.datetime.now(dt.timezone.utc)-t).total_seconds()<=900,"stale approval")
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
def active(unit):return call(["/usr/bin/systemctl","is-active",unit],check=False)
def enabled(unit):return call(["/usr/bin/systemctl","is-enabled",unit],check=False)
def stopped(unit):return active(unit) in {"inactive","failed"}
def docker_state(c):
    o=json.loads(call(["/usr/bin/docker","inspect",c]))[0]
    require(o.get("Name")=="/"+c,"unexpected exact container")
    policy=o["HostConfig"]["RestartPolicy"];name=policy.get("Name","")
    require(name in {"no","always","unless-stopped","on-failure"},"unknown restart policy")
    retries=int(policy.get("MaximumRetryCount",0));require(0<=retries<=1000,"restart count bound")
    return {"running":bool(o["State"]["Running"]),"restart":name+(":"+str(retries) if name=="on-failure" and retries else "")}
def source_check():
    require(os.geteuid()==0,"root source required")
    ips={a.get("local") for i in json.loads(call(["/usr/sbin/ip","-j","-4","addr","show"])) for a in i.get("addr_info",[])}
    require(SOURCE in ips,"wrong source host")
def retired_check():
    require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID bot not held")
    r=docker_state(RETIRED_CONTAINER);require(not r["running"] and r["restart"]=="no","retired Elitles bot not held")
def db_and_ingress():
    require(active("nginx.service")=="active","old ingress not healthy")
    for c in POSTGRES:require(docker_state(c)["running"],"database container must remain running")
    pg=call(["/usr/bin/pg_lsclusters","--no-header"])
    online=sorted(x.split()[2] for x in pg.splitlines() if len(x.split())>=4 and x.split()[3]=="online")
    require(online,"no online host PG cluster")
    return online
def gate(path,mode):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size<=30000,"missing bounded approval")
    g=json.loads(path.read_text())
    require(g.get("schema_version")==1 and g.get("source")=="servgo155" and g.get("operator_approved") is True,"wrong approval")
    fresh(g["approved_at"])
    if mode=="quiesce":
        require(set(g)=={"schema_version","source","approved_at","operator_approved","target_ready","target_writers_held","private_baselines_verified","github_freeze_confirmed","frozen_workflows","manual_production_dispatch_blocked","no_active_deploy_runs_confirmed"},"invalid quiesce gate")
        require(all(g[k] is True for k in ("target_ready","target_writers_held","private_baselines_verified","github_freeze_confirmed","manual_production_dispatch_blocked","no_active_deploy_runs_confirmed")),"source freeze not fully approved")
        require(isinstance(g["frozen_workflows"],list) and MIN_FROZEN.issubset(set(g["frozen_workflows"])),"mandatory old deployment/paid/source-sync workflows not frozen")
    else:
        require(set(g)=={"schema_version","source","approved_at","operator_approved","state_path","state_sha256","new_writers_confirmed_stopped","new_writers_never_started","reverse_delta_reconciled","old_ingress_restored_or_never_changed"},"invalid rollback gate")
        require(g["new_writers_confirmed_stopped"] is True and g["old_ingress_restored_or_never_changed"] is True and (g["new_writers_never_started"] is True or g["reverse_delta_reconciled"] is True),"rollback would overlap writers or lose new data")
        require(re.fullmatch(r"/var/backups/mnebyvpn-sealed/servgo155-quiesce-[0-9]{8}T[0-9]{6}Z/state.json",g["state_path"]) and re.fullmatch(r"[a-f0-9]{64}",g["state_sha256"]),"state receipt missing")
    return g
def cron_state():
    r=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,timeout=15)
    require(r.returncode==0,"root crontab unavailable")
    require(len(r.stdout)<=1024*1024,"root crontab too large")
    lines=r.stdout.splitlines(keepends=True)
    changed=[]
    matches=0
    for line in lines:
        if not line.lstrip().startswith(b"#") and HEALTHCHECK.encode() in line:
            require(line.count(HEALTHCHECK.encode())==1,"ambiguous healthcheck cron")
            changed.append(CRON_MARK.encode()+line);matches+=1
        else:changed.append(line)
    require(matches==1,"exact healthcheck cron inventory changed")
    return r.stdout,b"".join(changed)
def generated_healthcheck_units():
    # Exact generated root-cron units whose ExecStart references only this reviewed healthcheck.
    out=call(["/usr/bin/systemctl","list-unit-files","--type=service","--no-legend","--plain"])
    found=[]
    for line in out.splitlines():
        unit=line.split()[0] if line.split() else ""
        if not re.fullmatch(r"cron-root-[A-Za-z0-9_.@-]+\.service",unit):continue
        raw=call(["/usr/bin/systemctl","show","-p","ExecStart","--value",unit])
        if HEALTHCHECK in raw:
            found.append(unit)
            for timer in call(["/usr/bin/systemctl","show","-p","TriggeredBy","--value",unit]).split():
                require(re.fullmatch(r"cron-root-[A-Za-z0-9_.@-]+\.timer",timer),"unexpected cron trigger");found.append(timer)
    return sorted(set(found))
def drop_path(u):return Path("/etc/systemd/system")/(u+".d")/DROPIN
def write_new(p,b,mode=0o600):
    require(not p.exists() and not p.is_symlink(),"preexisting migration hold file")
    p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with p.open("xb") as f:f.write(b);os.fchmod(f.fileno(),mode);f.flush();os.fsync(f.fileno())
def install_cron(data,folder):
    p=folder/"cron-install.tmp";p.write_bytes(data);p.chmod(0o600)
    subprocess.run(["/usr/bin/crontab",str(p)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=20)
    p.unlink()

def report(label,func):
    try:
        value=func()
        return {"result":"ok","value":value}
    except RuntimeError as exc:
        # Only our own static reviewed require() messages.
        return {"result":"failed","guard":str(exc)}
    except Exception as exc:
        return {"result":"failed","exception":type(exc).__name__}
out={"source":SOURCE,"readonly":True}
out["source_check"]=report("source",source_check)
out["retired_check"]=report("retired",retired_check)
out["retired_service"]={"active":active(RETIRED_SERVICE),"enabled":enabled(RETIRED_SERVICE)}
out["retired_container"]=report("retired_container",lambda:docker_state(RETIRED_CONTAINER))
out["db_and_ingress"]=report("db",db_and_ingress)
out["nginx"]=active("nginx.service")
out["db_containers"]={c:report(c,lambda c=c:docker_state(c)) for c in POSTGRES}
out["marker"]={"present":MARKER.exists(),"is_symlink":MARKER.is_symlink()}
out["cron"]=report("cron",lambda:{"exact":bool(cron_state()[0])})
out["generated"]=report("generated",generated_healthcheck_units)
out["unit_states"]={u:{"active":active(u),"enabled":enabled(u),"dropin":drop_path(u).exists()} for u in list(TIMERS)+list(SERVICES)}
out["writer_containers"]={c:report(c,lambda c=c:docker_state(c)) for c in CONTAINERS}
out["backup_dir"]={"exists":Path("/var/backups/mnebyvpn-sealed").is_dir()}
out["partial_marker_receipt_verified"]=False
expected=Path("/var/backups/mnebyvpn-sealed/servgo155-quiesce-20270101T161324Z/state.json")
if MARKER.is_file() and not MARKER.is_symlink() and expected.is_file() and not expected.is_symlink():
    marker=json.loads(MARKER.read_text())
    state=json.loads(expected.read_text())
    out["partial_marker_receipt_verified"]=digest(expected)=="068755f255c3126e15857569c24cdd6f854857e80c830e6f1fa832fa1ca51195" and marker=={"source":"servgo155","state_path":str(expected),"state_sha256":digest(expected)}
    out["dropin_hash_match"]={u:drop_path(u).is_file() and not drop_path(u).is_symlink() and digest(drop_path(u))==state["dropin_sha256"] for u in list(TIMERS)+list(SERVICES)}
    cr=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,timeout=15)
    out["cron_held_hash_match"]=cr.returncode==0 and hashlib.sha256(cr.stdout).hexdigest()==state["cron_held_sha256"]
    out["prestate_units"]={u:v["active"] for u,v in state["units"].items()}
now=dt.datetime.now(dt.timezone.utc).isoformat()
def events():
    raw=call(["/usr/bin/docker","events","--since","2027-01-01T16:10:00Z","--until",now,"--filter","container="+RETIRED_CONTAINER,"--format","{{json .}}"],timeout=15)
    return [{k:v for k,v in json.loads(line).items() if k in {"Action","time","timeNano","Type"}} for line in raw.splitlines() if line][:100]
out["retired_events"]=report("retired_events",events)
out["retired_container_metadata"]=report("retired_container_metadata",lambda: {k:v for k,v in json.loads(call(["/usr/bin/docker","inspect",RETIRED_CONTAINER]))[0]["State"].items() if k in {"Status","Running","StartedAt","FinishedAt","Restarting","ExitCode"}})
new="elitlesbot_app-retired-20270101"
out["renamed_state"]=report("renamed",lambda:docker_state(new))
out["renamed_meta"]=report("renamed_meta",lambda:{k:v for k,v in json.loads(call(["/usr/bin/docker","inspect",new]))[0]["State"].items() if k in {"Status","Running","StartedAt","FinishedAt","Restarting","ExitCode"}})
containers=call(["/usr/bin/docker","ps","-a","--format","{{.Names}}\t{{.Image}}\t{{.Status}}"]).splitlines()
out["autoheal_candidates"]=[l for l in containers if any(x in l.lower() for x in ("heal","watch","monitor","portainer","elitles"))]
out["autoheal_units"]=[l.split()[0] for l in call(["/usr/bin/systemctl","list-unit-files","--type=service","--no-legend","--plain"]).splitlines() if l.split() and any(x in l.split()[0].lower() for x in ("heal","watch","monitor","portainer","elitles"))]
def meta(c):
    o=json.loads(call(["/usr/bin/docker","inspect",c]))[0]
    labels=o.get("Config",{}).get("Labels",{}) or {}
    return {"labels":sorted(k for k in labels if "heal" in k.lower() or "watch" in k.lower()),"autoheal_true":str(labels.get("autoheal","")).lower()=="true","healthcheck_present":bool(o.get("Config",{}).get("Healthcheck"))}
out["renamed_label_metadata"]=report("label",lambda:meta(new))
print(json.dumps(out,sort_keys=True),flush=True)
