#!/usr/bin/env python3
"""Offline-only Planeta ServGo release contract check. Does not run commands or contact hosts.
Only consume deliberately REDACTED projection; never feed raw docker inspect/config or .env.
"""
import argparse, hashlib, json, pathlib, re, sys

PIN_HOST="62.173.154.194"
PIN_PROJECT="planeta-servgo-prod"
PIN_COMPOSE="/root/migration-20270101/staging/servgo-prod-candidate/compose.yaml"
PIN_VIDEO_COMPOSE=PIN_COMPOSE.replace("compose.yaml","compose.video-worker.yaml")
PIN_PROMO_COMPOSE=PIN_COMPOSE.replace("compose.yaml","compose.promo-story.yaml")
PIN_PROMO_IMAGE="sha256:dc0dbe0f53b278403257b49bae6300d11da18df2dd90dedbe7bfbcaffdfb3293"
RELEASE_APPS={"booking-api","booking-bot","growth-api","growth-telegram","promo","growth-video-worker"}
RELEASE_ELIGIBLE=RELEASE_APPS-{"promo"}
PROTECTED={"growth-db","booking-db","booking-redis","legacy-web"}
IMAGE=re.compile(r"sha256:[a-f0-9]{64}")
SHA=re.compile(r"[a-f0-9]{64}")
GIT=re.compile(r"[a-f0-9]{40}")
class Refused(ValueError):pass
def need(ok,label):
    if not ok:raise Refused(label)
def keys(obj,expected,label):
    need(isinstance(obj,dict) and set(obj)==set(expected),label)
def pinned_digest(value,pattern):
    return isinstance(value,str) and pattern.fullmatch(value) is not None and set(value.removeprefix("sha256:"))!={"0"}
def unique_object(pairs):
    out={}
    for k,v in pairs:
        need(k not in out,"duplicate JSON field")
        out[k]=v
    return out

def read_json(path):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size<=262144,"unsafe or oversized redacted input")
    try:return json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=unique_object)
    except Exception:raise Refused("invalid JSON input") from None
def verify_contract(c):
    keys(c,{"schema_version","status","target","source","services","protected_services","excluded_projects","policy","runtime_overlays"},"contract fields")
    need(type(c["schema_version"]) is int and c["schema_version"]==1 and c["status"]=="draft-offline-only","not draft offline contract")
    need(c["target"]=={"host":PIN_HOST,"project":PIN_PROJECT,"compose_file":PIN_COMPOSE},"contract target drift")
    need(c["excluded_projects"]==["GID","Tech","Dating","Mishkin","old-EUNOIA-domain"],"excluded project drift")
    need(set(c["services"])==RELEASE_APPS and set(c["protected_services"])==PROTECTED,"contract service scope drift")
    need(c["protected_services"]=={"growth-db":"data","booking-db":"data","booking-redis":"data","legacy-web":"legacy-only"},"protected profile drift")
    need(c["policy"]=={"production_enabled":False,"apply":False,"allow_old_fallback":False,"no_deps":True,"allow_db_recreate":False,"allow_db_migrate":False,"shared_growth_gateway_enabled":True,"allow_general_growth_worker":False},"unsafe policy")
    source=c["source"]
    keys(source,{"repo","base_commit","overlays"},"source contract fields")
    need(source["repo"]=="grunvald91/Ai_growth_os" and pinned_digest(source["base_commit"],GIT),"source not immutable")
    for name,overlay in source["overlays"].items():
        keys(overlay,{"pr","head","status","files"},"overlay fields")
        need(pinned_digest(overlay["head"],GIT) and overlay["files"] and all(pinned_digest(v,GIT) for v in overlay["files"].values()),"overlay not immutable")
        need(all(path.startswith("services/booking_bot/webapp/") and ".." not in pathlib.PurePosixPath(path).parts for path in overlay["files"]),"overlay scope drift")
    need(set(source["overlays"])=={"media","pilot"} and source["overlays"]["media"]["pr"]==725 and source["overlays"]["pilot"]["pr"]==726,"migration provenance drift")
    need(all(pinned_digest(s.get("current_image_id"),IMAGE) and s.get("network_mode")=="host" for s in c["services"].values()),"current exact image or host network missing")
    runtime=c["runtime_overlays"]
    keys(runtime,{"base_compose_sha256","video_worker","promo_story"},"runtime overlay fields")
    need(pinned_digest(runtime["base_compose_sha256"],SHA),"base compose immutable hash")
    v=runtime["video_worker"]
    keys(v,{"repo","commit","path","git_blob","sha256","local_path"},"runtime overlay provenance fields")
    need(v["repo"]=="grunvald91/mnebyvpn-backups" and v["path"]=="migration/20270102/compose.video-worker.yaml" and v["local_path"]==PIN_VIDEO_COMPOSE and pinned_digest(v["commit"],GIT) and pinned_digest(v["git_blob"],GIT) and pinned_digest(v["sha256"],SHA),"video worker overlay provenance drift")
    promo=runtime["promo_story"]
    need(promo=={"repo":"grunvald91/mnebyvpn-backups","commit":"cafc9d95e88956cb6eece17246d546d48149f217","path":"migration/20270102/compose.promo-story.yaml","git_blob":"7cdd11908bfba53ad6f005e2d08eeb6c2f1e3cdd","sha256":"c2ab6139b174ca428a4da50c4e0f4e8e0d669a7280cf15dbcd1185f30548e92b","local_path":"/root/migration-20270101/staging/servgo-prod-candidate/compose.promo-story.yaml","receipt_commit":"e824d5ebe6c76174868f595af8cab19d23afc141","receipt_path":"receipts/PLANETA-PROMO-STORY-20270102.md","reviewed_source":"abe47d87a23fe71bec9faa99236c83ee7fc9ecd5","base_source":"b2348e7468a68e75adf22fc5edd00602fa4cf06d","previous_image_id":"sha256:2533546b93ca3f70ac468b9b194cd9fd23583e1efcc628ad14e1863ad566f90d"},"promo story provenance drift")
    ps=c["services"]["promo"]
    keys(ps,{"profile","network_mode","loopback_port","overlays","current_image_id","runtime","release_held"},"promo contract fields")
    need(ps["release_held"] is True and ps["profile"]=="web" and ps["loopback_port"]==18080 and ps["network_mode"]=="host" and ps["current_image_id"]==PIN_PROMO_IMAGE and ps["runtime"]=={"compose_files":[PIN_COMPOSE,PIN_VIDEO_COMPOSE,PIN_PROMO_COMPOSE],"restart_policy":"unless-stopped","pull_policy":"never"},"live promo story protection drift")
    w=c["services"]["growth-video-worker"]
    keys(w,{"profile","network_mode","loopback_port","overlays","current_image_id","runtime"},"video worker contract fields")
    need(w["profile"]=="workers" and w["loopback_port"] is None and w["overlays"]==[] and w["current_image_id"]==c["services"]["growth-api"]["current_image_id"],"video worker image/profile drift")
    expected_runtime={"compose_files":[PIN_COMPOSE,PIN_VIDEO_COMPOSE],"restart_policy":"unless-stopped","command_sha256":"6680c354c00a88ab94bf1f0e641dfb6ce5e6924d590bee777a836f2719f4c092","mounts":[{"type":"volume","name":"planeta-servgo-prod_products","destination":"/app/company_products","rw":True}]}
    need(w["runtime"]==expected_runtime,"video-only worker runtime drift")
    need(c["services"]["booking-bot"]["effective_growth_gateway_enabled"] is False,"booking-bot gateway must remain false")
    need(c["services"]["booking-bot"]["overlays"]==["media","pilot"] and c["services"]["booking-api"]["overlays"]==["media"] and c["services"]["promo"]["overlays"]==["media"] and c["services"]["growth-api"]["overlays"]==[] and c["services"]["growth-telegram"]["overlays"]==[],"draft pilot scope drift")
    return c
def validate(c,p,proof):
    verify_contract(c)
    keys(p,{"schema_version","intent","target","source_base","production_enabled","apply","no_deps","db_recreate","db_migrate","selected_services","releases"},"plan fields; no secrets or commands accepted")
    need(type(p["schema_version"]) is int and p["schema_version"]==1 and p["intent"]=="offline-dry-run" and p["target"]==c["target"],"wrong release intent/target; old fallback forbidden")
    need(p["source_base"]==c["source"]["base_commit"],"unreviewed mutable source base")
    need(p["production_enabled"] is False and p["apply"] is False and p["no_deps"] is True and p["db_recreate"] is False and p["db_migrate"] is False,"production or database mutation forbidden")
    selected=p["selected_services"]
    need(isinstance(selected,list) and len(selected)>0 and all(isinstance(n,str) for n in selected) and len(set(selected))==len(selected) and set(selected)<=RELEASE_ELIGIBLE,"unknown/excluded/duplicate service")
    keys(p["releases"],selected,"release inventory must match selected services")
    keys(proof,{"schema_version","target","shared_growth_gateway_enabled","services","general_growth_worker_present"},"redacted compose projection fields")
    need(type(proof["schema_version"]) is int and proof["schema_version"]==1 and proof["target"]==c["target"] and proof["shared_growth_gateway_enabled"] is True,"target/shared env drift")
    need(proof["general_growth_worker_present"] is False,"general Growth team worker forbidden")
    keys(proof["services"],RELEASE_APPS|PROTECTED,"compose inventory drift")
    for n,expected in c["services"].items():
        a=proof["services"][n]
        extra={"effective_growth_gateway_enabled"} if n=="booking-bot" else ({"runtime"} if n in ("growth-video-worker","promo") else set())
        keys(a,{"profile","network_mode","loopback_port","current_image_id"}|extra,"app proof contains extra/missing fields")
        need(a["profile"]==expected["profile"] and a["loopback_port"]==expected["loopback_port"],"app profile/port drift")
        if expected["network_mode"] is not None:need(a["network_mode"]==expected["network_mode"],"required host networking drift")
        else:need(a["network_mode"] in ("host","bridge","default"),"unreviewed poller network")
        need(pinned_digest(a["current_image_id"],IMAGE) and a["current_image_id"]==expected["current_image_id"],"mutable, missing or changed current image; review new snapshot")
        if n=="growth-video-worker":need(a["runtime"]==expected["runtime"],"approved whiteboard-only worker runtime drift")
        if n=="promo":need(a["runtime"]==expected["runtime"],"live promo story runtime drift")
        if n=="booking-bot":need(a["effective_growth_gateway_enabled"] is False and a["current_image_id"]==expected["current_image_id"],"booking-bot effective flag or live pilot image drift")
    for n,profile in c["protected_services"].items():
        a=proof["services"][n]
        keys(a,{"profile","state"},"protected-service proof fields")
        need(a["profile"]==profile and a["state"]==("stopped" if n=="legacy-web" else "running"),"protected service state drift")
    checked=[]
    for n in selected:
        release=p["releases"][n];expected=c["services"][n]
        keys(release,{"image_id","rollback_image_id","source_artifact_sha256","overlays","overlay_blobs"},"release artifact fields")
        need(pinned_digest(release["image_id"],IMAGE) and pinned_digest(release["rollback_image_id"],IMAGE) and pinned_digest(release["source_artifact_sha256"],SHA),"immutable candidate/rollback/artifact hashes required")
        need(release["rollback_image_id"]==proof["services"][n]["current_image_id"],"rollback image must equal observed current image")
        need(release["overlays"]==expected["overlays"],"unreviewed service overlay or draft pilot scope")
        blobs={}
        for name in expected["overlays"]:blobs.update(c["source"]["overlays"][name]["files"])
        need(release["overlay_blobs"]==blobs,"overlay exact blob provenance drift")
        checked.append({"service":n,"profile":expected["profile"],"candidate":release["image_id"],"rollback":release["rollback_image_id"],"scope":"app-only/no-deps","preserve_other_services":sorted((RELEASE_APPS|PROTECTED)-{n}),"general_growth_worker":False})
    return {"result":"DRY_RUN_VALIDATED","production_enabled":False,"applied":False,"target":PIN_HOST,"project":PIN_PROJECT,"selected":checked,"source_base":p["source_base"],"requires_separate_review":["verified source archive/image correspondence","backup and schema compatibility","single owner deployment lock","actual loopback and external health","rollback proof"],"db_actions":0,"network_actions":0}
def blob_sha(data):return hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
def verify_artifact(p,service,archive,source_root):
    need(service in p["selected_services"],"artifact service not selected")
    a=p["releases"][service]
    need(archive.is_file() and not archive.is_symlink(),"unsafe source artifact")
    h=hashlib.sha256()
    with archive.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    need(h.hexdigest()==a["source_artifact_sha256"],"source artifact digest mismatch")
    need(source_root.is_dir() and source_root.resolve()==source_root,"unsafe source root")
    for rel,digest in a["overlay_blobs"].items():
        path=source_root/rel
        need(path.resolve()==path and path.is_file() and path.stat().st_size<16*1024*1024,"unsafe overlay source")
        need(blob_sha(path.read_bytes())==digest,"actual overlay blob mismatch")
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--plan",required=True,type=pathlib.Path);p.add_argument("--compose-proof",required=True,type=pathlib.Path)
    p.add_argument("--artifact-service");p.add_argument("--source-archive",type=pathlib.Path);p.add_argument("--source-root",type=pathlib.Path)
    args=p.parse_args()
    contract=read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"));plan=read_json(args.plan);proof=read_json(args.compose_proof);result=validate(contract,plan,proof)
    artifact_args=(args.artifact_service,args.source_archive,args.source_root)
    if any(x is not None for x in artifact_args):
        need(all(x is not None for x in artifact_args),"all artifact verification inputs required")
        verify_artifact(plan,*artifact_args);result["artifact_bytes_verified"]=True
    else:result["artifact_bytes_verified"]=False
    print(json.dumps(result,indent=2))
if __name__=="__main__":
    try:main()
    except Refused as e:
        # Fixed labels only; never print input values, raw env or stack traces.
        print("PLANETA_DRY_RUN_REFUSED: "+str(e),file=sys.stderr);raise SystemExit(2)
    except Exception:
        print("PLANETA_DRY_RUN_REFUSED: invalid or unsafe input",file=sys.stderr);raise SystemExit(2)
