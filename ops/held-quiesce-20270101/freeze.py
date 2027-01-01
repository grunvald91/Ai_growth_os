#!/usr/bin/env python3
"""Explicitly gated reversible 155 source quiesce. No automatic deploy/merge.
Never run without approved target hold, verified private baselines and GH deploy freeze.
"""
import argparse,datetime as dt,hashlib,json,os,re,shutil,stat,subprocess,sys,tempfile
from pathlib import Path
from retired_scope import verify_isolation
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
def retired_identity():
    require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID bot not held")
    r=docker_state(RETIRED_CONTAINER);require(r["restart"]=="no","retired Elitles bot restart policy changed")
    return r
def retired_check():
    require(not retired_identity()["running"],"retired Elitles bot not held")
def repair_retired_after_monitor_hold():
    # User retired this bot; no restart even on rollback. The independent form and DB are not touched here.
    require(active("elitles-tg-proxy.service")=="active" and docker_state("elitlesbot_db")["running"],"independent Elitles form/database not healthy")
    r=retired_identity()
    if r["running"]:call(["/usr/bin/docker","stop","--time","30",RETIRED_CONTAINER],timeout=45)
    retired_check()
    require(active("elitles-tg-proxy.service")=="active" and docker_state("elitlesbot_db")["running"],"independent Elitles form/database changed during retired bot stop")
    print("EXACT_RETIRED_ELITLES_HELD_AFTER_MONITORS",flush=True)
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
def quiesce(g):
    source_check();require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID mask drift");scope=verify_isolation();pg_online=db_and_ingress()
    require(active("elitles-tg-proxy.service")=="active","independent Elitles form not active")
    require(not MARKER.exists() and not MARKER.is_symlink(),"existing writer hold marker")
    original_cron,held_cron=cron_state();generated=generated_healthcheck_units()
    units=list(TIMERS)+list(SERVICES)
    pre={}
    for u in units+generated:
        a=active(u);require(a in {"active","inactive","failed"},"required unit missing/unverified")
        pre[u]={"active":a,"enabled":enabled(u),"generated_cron":u in generated}
        if u not in generated:require(not drop_path(u).exists() and not drop_path(u).is_symlink(),"existing writer hold drop-in")
    docker={c:docker_state(c) for c in CONTAINERS}
    stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    folder=Path("/var/backups/mnebyvpn-sealed")/("servgo155-quiesce-"+stamp);folder.mkdir(mode=0o700)
    write_new(folder/"root-crontab.original",original_cron)
    write_new(folder/"root-crontab.held",held_cron)
    state={"format":1,"source":"servgo155","created_utc":stamp,"units":pre,"containers":docker,"host_pg_online_ports":pg_online,"dropin_sha256":hashlib.sha256(DROP_CONTENT).hexdigest(),"cron_original_sha256":hashlib.sha256(original_cron).hexdigest(),"cron_held_sha256":hashlib.sha256(held_cron).hexdigest(),"frozen_workflows":g["frozen_workflows"],"marker":str(MARKER)}
    state_path=folder/"state.json";write_new(state_path,json.dumps(state,sort_keys=True).encode())
    print(json.dumps({"source":"servgo155","prestate_path":str(state_path),"prestate_sha256":digest(state_path),"phase":"prestate_verified_no_changes_yet"},sort_keys=True),flush=True)
    # Reversible persistent hold condition prevents service restart by monitor/dependency/reboot.
    write_new(MARKER,json.dumps({"source":"servgo155","state_path":str(state_path),"state_sha256":digest(state_path)},sort_keys=True).encode())
    for u in units:
        p=drop_path(u);p.parent.mkdir(mode=0o755,parents=True,exist_ok=True);write_new(p,DROP_CONTENT,0o644)
    call(["/usr/bin/systemctl","daemon-reload"])
    for u in list(TIMERS)+[x for x in generated if x.endswith(".timer")]:
        if active(u)=="active":call(["/usr/bin/systemctl","stop",u])
    for u in [x for x in generated if x.endswith(".service")]:
        if active(u)=="active":call(["/usr/bin/systemctl","stop",u])
    install_cron(held_cron,folder);call(["/usr/bin/systemctl","daemon-reload"])
    # Stop exact active monitor service before re-stopping the user-retired container.
    if active("servgo-health-monitor.service")=="active":call(["/usr/bin/systemctl","stop","servgo-health-monitor.service"],timeout=45)
    require(stopped("servgo-health-monitor.service"),"health monitor still running")
    verify_isolation()
    # Async pollers/workers first, then web APIs, mail and relay. DBs never stopped.
    for c in CONTAINERS:
        call(["/usr/bin/docker","update","--restart=no",c])
        if docker_state(c)["running"]:call(["/usr/bin/docker","stop","--time","30",c],timeout=45)
    for u in SERVICES:
        if active(u)=="active":call(["/usr/bin/systemctl","stop",u],timeout=45)
    for u in units:require(stopped(u),"writer/timer did not stop")
    for c in CONTAINERS:require(not docker_state(c)["running"] and docker_state(c)["restart"]=="no","container did not hold")
    require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID mask drift");scope=verify_isolation();require(db_and_ingress()==pg_online,"host PG online clusters changed")
    now=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,check=True,timeout=15).stdout
    require(hashlib.sha256(now).hexdigest()==state["cron_held_sha256"],"crontab hold changed")
    print(json.dumps({"source":"servgo155","quiesced_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"stopped_systemd":sorted(units),"stopped_docker":sorted(CONTAINERS),"prestate_path":str(state_path),"prestate_sha256":digest(state_path),"postgres_and_nginx_alive":True,"retired_gid_held":True,"retired_elitles_scope_isolated":scope,"final_backup_not_started":True},sort_keys=True),flush=True)
def rollback(g):
    source_check();require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID mask drift")
    require(not Path("/etc/nginx/conf.d/zz-mneby-held-cached-forwarding.conf").exists(),"old forwarding still installed")
    require(not Path("/etc/haproxy/mneby-held-cached-mx.cfg").exists(),"old SMTP forwarding still installed")
    p=Path(g["state_path"]);require(p.is_file() and not p.is_symlink() and digest(p)==g["state_sha256"],"prestate receipt mismatch")
    state=json.loads(p.read_text());require(state["source"]=="servgo155" and state["format"]==1 and state["marker"]==str(MARKER),"bad prestate")
    require(MARKER.is_file() and not MARKER.is_symlink(),"hold marker absent")
    marker=json.loads(MARKER.read_text());require(marker=={"source":"servgo155","state_path":str(p),"state_sha256":g["state_sha256"]},"hold marker/state receipt mismatch")
    for u in list(TIMERS)+list(SERVICES):
        d=drop_path(u);require(d.is_file() and not d.is_symlink() and digest(d)==state["dropin_sha256"],"hold drop-in changed")
    current=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,check=True,timeout=15).stdout
    require(hashlib.sha256(current).hexdigest()==state["cron_held_sha256"],"root crontab changed during hold")
    original=p.parent/"root-crontab.original";require(digest(original)==state["cron_original_sha256"],"original cron changed")
    install_cron(original.read_bytes(),p.parent)
    for u in list(TIMERS)+list(SERVICES):drop_path(u).unlink()
    MARKER.unlink();call(["/usr/bin/systemctl","daemon-reload"])
    for c in CONTAINERS:
        old=state["containers"][c]
        call(["/usr/bin/docker","update","--restart="+old["restart"],c])
        if old["running"]:call(["/usr/bin/docker","start",c],timeout=45)
    for u in list(reversed(SERVICES))+list(TIMERS):
        if state["units"][u]["active"]=="active":call(["/usr/bin/systemctl","start",u],timeout=45)
    for u in state["units"]:
        if state["units"][u]["generated_cron"] and state["units"][u]["active"]=="active":call(["/usr/bin/systemctl","start",u],timeout=45)
    require(stopped(RETIRED_SERVICE) and enabled(RETIRED_SERVICE)=="masked","retired GID mask drift");db_and_ingress()
    print(json.dumps({"source":"servgo155","rollback_complete":True,"old_writers_restored_to_prestate":True,"github_workflow_reenable_separate_operator_step":True,"no_dns_change":True,"retired_elitles_not_started_or_enabled_by_rollback":True,"retired_elitles_external_recreation_unresolved":True},sort_keys=True),flush=True)
def main():
    os.umask(0o077);p=argparse.ArgumentParser();p.add_argument("--mode",choices=("quiesce","rollback"),required=True);p.add_argument("--gate",type=Path,required=True);a=p.parse_args()
    try:
        g=gate(a.gate,a.mode)
        if a.mode=="quiesce":quiesce(g)
        else:rollback(g)
        return 0
    except Exception:
        print("SOURCE_HOLD_BLOCKED_OR_PARTIAL_REVIEW_REQUIRED; DO_NOT_START_NEW_WRITERS",file=sys.stderr);return 2
if __name__=="__main__":raise SystemExit(main())
