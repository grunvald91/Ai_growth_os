import datetime as dt,hashlib,json,os,re,sys,time,subprocess
from pathlib import Path
import freeze as f
OLD="elitlesbot_app"; NEW="elitlesbot_app-retired-20270101"
STATE=Path("/var/backups/mnebyvpn-sealed/servgo155-quiesce-20270101T161324Z/state.json")
SHA="068755f255c3126e15857569c24cdd6f854857e80c830e6f1fa832fa1ca51195"
def gate(p):
    f.require(p.is_file() and not p.is_symlink() and p.stat().st_size<2000,"missing exact repair approval")
    g=json.loads(p.read_text())
    f.require(set(g)=={"schema_version","source","approved_at","operator_approved","state_sha256","exact_retired_rename","target_writers_held"},"invalid repair gate")
    f.require(g["schema_version"]==1 and g["source"]=="servgo155" and g["operator_approved"] is True and g["target_writers_held"] is True and g["state_sha256"]==SHA and g["exact_retired_rename"]==OLD+"->"+NEW,"wrong repair approval")
    f.fresh(g["approved_at"])
def names():
    return set(f.call(["/usr/bin/docker","ps","-a","--format","{{.Names}}"]).splitlines())
def held():
    f.source_check()
    f.require(STATE.is_file() and not STATE.is_symlink() and f.digest(STATE)==SHA,"prestate mismatch")
    f.require(f.MARKER.is_file() and not f.MARKER.is_symlink() and json.loads(f.MARKER.read_text())=={"source":"servgo155","state_path":str(STATE),"state_sha256":SHA},"marker mismatch")
    state=json.loads(STATE.read_text())
    for u in list(f.TIMERS)+list(f.SERVICES):
        p=f.drop_path(u);f.require(f.stopped(u) and p.is_file() and not p.is_symlink() and f.digest(p)==state["dropin_sha256"],"writer/hold drift "+u)
    for c in f.CONTAINERS:
        d=f.docker_state(c);f.require(not d["running"] and d["restart"]=="no","container hold drift "+c)
    f.require(f.stopped(f.RETIRED_SERVICE) and f.enabled(f.RETIRED_SERVICE)=="masked","GID hold drift")
    raw=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,check=True,timeout=15).stdout
    f.require(hashlib.sha256(raw).hexdigest()==state["cron_held_sha256"],"held cron mismatch")
    f.require(f.db_and_ingress()==state["host_pg_online_ports"],"database/ingress drift")
def rename_once():
    held()
    n=names();f.require(OLD in n and NEW not in n,"unexpected retired container identity")
    r=f.docker_state(OLD);f.require(r["restart"]=="no","retired restart drift")
    if r["running"]:f.call(["/usr/bin/docker","stop","--time","30",OLD],timeout=45)
    f.require(not f.docker_state(OLD)["running"],"retired container stop failed")
    f.call(["/usr/bin/docker","rename",OLD,NEW],timeout=30)
    for _ in range(3):
        n=names();f.require(OLD not in n and NEW in n,"retired original recreated or renamed missing")
        r=f.docker_state(NEW);f.require(not r["running"] and r["restart"]=="no","renamed retired bot running")
        time.sleep(5)
    held()
    n=names();f.require(OLD not in n and NEW in n,"retired identity drift")
    r=f.docker_state(NEW);f.require(not r["running"] and r["restart"]=="no","renamed retired bot drift")
    print(json.dumps({"source":"servgo155","quiesced_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"stopped_systemd":sorted(list(f.TIMERS)+list(f.SERVICES)),"stopped_docker":sorted(f.CONTAINERS),"prestate_path":str(STATE),"prestate_sha256":SHA,"postgres_and_nginx_alive":True,"retired_bots_still_held":True,"retired_container_renamed":NEW,"original_name_absent":True},sort_keys=True),flush=True)
if __name__=="__main__":
    try:
        gate(Path(sys.argv[1]));rename_once()
    except RuntimeError as exc:
        print("EXACT_RETIRED_HOLD_BLOCKED",str(exc),file=sys.stderr);raise SystemExit(2)
    except Exception as exc:
        print("EXACT_RETIRED_HOLD_BLOCKED",type(exc).__name__,file=sys.stderr);raise SystemExit(2)
