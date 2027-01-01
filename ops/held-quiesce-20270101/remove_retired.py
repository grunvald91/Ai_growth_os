import datetime as dt,hashlib,json,os,re,shutil,sys,time
from pathlib import Path
import repair_retired as r
import freeze as f
OLD=r.OLD;NEW=r.NEW;SHA=r.SHA
RECEIPT=Path("/var/lib/mneby-migration/servgo155-retired-elitles.json")
TAG="mneby-retired-elitles-20270101:inert-local"
def gate(p):
    f.require(p.is_file() and not p.is_symlink() and p.stat().st_size<2000,"missing exact removal approval")
    g=json.loads(p.read_text())
    f.require(set(g)=={"schema_version","source","approved_at","operator_approved","state_sha256","exact_retired_app_remove","target_writers_held"},"invalid exact removal gate")
    f.require(g["schema_version"]==1 and g["source"]=="servgo155" and g["operator_approved"] is True and g["target_writers_held"] is True and g["state_sha256"]==SHA and g["exact_retired_app_remove"]==NEW,"wrong removal approval")
    f.fresh(g["approved_at"])
def remove_once():
    r.held()
    n=r.names();f.require(OLD not in n and NEW in n and not RECEIPT.exists() and not RECEIPT.is_symlink(),"unexpected retired names or existing receipt")
    o=json.loads(f.call(["/usr/bin/docker","inspect","--size",NEW]))[0]
    ident=o["Id"];f.require(re.fullmatch(r"[0-9a-f]{64}",ident) and o["Name"]=="/"+NEW,"exact retired app identity mismatch")
    f.require(o["HostConfig"]["RestartPolicy"]["Name"]=="no","retired restart changed")
    db=json.loads(f.call(["/usr/bin/docker","inspect","elitlesbot_db"]))[0]
    f.require(db["Id"]!=ident and db["State"]["Running"] is True,"independent Elitles DB not healthy")
    mounts=[{k:m.get(k) for k in ("Type","Name","Source","Destination","RW")} for m in o["Mounts"]]
    db_sources={m.get("Source") for m in db["Mounts"]}
    f.require(all(m["Source"] not in db_sources for m in mounts),"retired app shares actual DB mount")
    f.require(shutil.disk_usage("/var/lib/docker").free>max(512*1024**2,2*int(o.get("SizeRw",0))+128*1024**2),"insufficient space to preserve retired writable layer")
    if f.docker_state(NEW)["running"]:f.call(["/usr/bin/docker","stop","--time","30",ident],timeout=45)
    f.require(not f.docker_state(NEW)["running"],"retired stop failed")
    image=f.call(["/usr/bin/docker","commit",ident,TAG],timeout=90).strip()
    f.require(re.fullmatch(r"sha256:[0-9a-f]{64}",image),"local inert commit missing")
    # Preserve all mounts; never remove volumes or an unrelated/new container.
    n=r.names();f.require(OLD not in n and NEW in n,"retired original recreated before removal")
    o2=json.loads(f.call(["/usr/bin/docker","inspect",NEW]))[0]
    f.require(o2["Id"]==ident,"retired app identity changed")
    if o2["State"]["Running"]:f.call(["/usr/bin/docker","stop","--time","30",ident],timeout=45)
    f.call(["/usr/bin/docker","rm",ident],timeout=30)
    for _ in range(4):
        n=r.names();f.require(OLD not in n and NEW not in n,"retired app recreated")
        time.sleep(5)
    r.held();f.require(OLD not in r.names() and NEW not in r.names(),"retired app recreated")
    f.require(f.call(["/usr/bin/docker","image","inspect","--format","{{.Id}}",TAG]).strip()==image,"local inert recovery image missing")
    receipt={"schema_version":1,"source":"servgo155","prestate_sha256":SHA,"original_name":OLD,"retired_name":NEW,"container_id":ident,"local_inert_image_id":image,"local_inert_image_tag":TAG,"mount_inventory":mounts,"volumes_preserved":True,"removed_exact_retired_app_only":True,"original_and_retired_names_absent":True}
    f.write_new(RECEIPT,json.dumps(receipt,sort_keys=True).encode())
    print(json.dumps({"source":"servgo155","quiesced_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"stopped_systemd":sorted(list(f.TIMERS)+list(f.SERVICES)),"stopped_docker":sorted(f.CONTAINERS),"prestate_path":str(r.STATE),"prestate_sha256":SHA,"postgres_and_nginx_alive":True,"retired_bots_still_held":True,"retired_app_removed":True,"retirement_receipt_sha256":f.digest(RECEIPT),"mount_count":len(mounts),"local_inert_image_preserved":True},sort_keys=True),flush=True)
if __name__=="__main__":
    try:gate(Path(sys.argv[1]));remove_once()
    except RuntimeError as exc:print("EXACT_RETIRED_REMOVAL_BLOCKED",str(exc),file=sys.stderr);raise SystemExit(2)
    except Exception as exc:print("EXACT_RETIRED_REMOVAL_BLOCKED",type(exc).__name__,file=sys.stderr);raise SystemExit(2)
