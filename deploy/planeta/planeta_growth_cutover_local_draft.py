#!/usr/bin/env python3
"""Local Growth cutover metadata projection and fixed executor DRAFT (OFF)."""
import hashlib,json,os,pathlib,re,stat,subprocess,sys
import planeta_growth_cutover_draft as release
import planeta_servgo_release_guard as guard
import planeta_servgo_local_preflight as local
import planeta_servgo_held_broker as held
import planeta_servgo_schema_readonly as schema
def need(x,msg):guard.need(x,msg)
def h(b):return hashlib.sha256(b).hexdigest()
def mount_projection(c):
    out=[]
    for m in c.get("Mounts",[]):
        source=m.get("Source","")
        out.append({"type":m.get("Type"),"name":m.get("Name"),"source_sha256":h(source.encode()) if isinstance(source,str) else None,"destination":m.get("Destination"),"rw":m.get("RW")})
    return sorted(out,key=lambda x:(x["destination"] or "",x["name"] or ""))
def redact(contract,entries,listen,host_names):
    guard.verify_contract(contract)
    q={"schema_version":1,"target":contract["target"],"general_growth_worker_present":any("growth-team-worker" in x.lower() for x in host_names),"services":{},"growth_api_loopback":sorted(listen.get(8091,set()))}
    for c in entries:
        cfg=c.get("Config",{});labels=cfg.get("Labels",{});host=c.get("HostConfig",{})
        n=labels.get("com.docker.compose.service")
        need(labels.get("com.docker.compose.project")==guard.PIN_PROJECT and n in guard.RELEASE_APPS|guard.PROTECTED and n not in q["services"],"unexpected project container")
        files=labels.get("com.docker.compose.project.config_files","").split(",")
        mounts=mount_projection(c)
        video=None
        if n=="growth-video-worker":
            cmd=cfg.get("Cmd");need(isinstance(cmd,list),"video command metadata")
            video={"compose_files":files,"restart_policy":host.get("RestartPolicy",{}).get("Name"),"command_sha256":h(json.dumps(cmd,separators=(",",":"),ensure_ascii=False).encode()),"mounts":[{"type":m.get("Type"),"name":m.get("Name"),"destination":m.get("Destination"),"rw":m.get("RW")} for m in c.get("Mounts",[])]}
        gateway=None
        if n=="booking-bot":
            need(local.envdict(cfg.get("Env",[])).get("SERVGO_GROWTH_GATEWAY_ENABLED","").lower()=="false","Booking bot gateway drift")
            gateway=False
        q["services"][n]={"id":c.get("Id"),"image_id":c.get("Image"),"running":c.get("State",{}).get("Running"),"network_mode":host.get("NetworkMode"),"compose_files":files,"restart_policy":host.get("RestartPolicy",{}).get("Name"),"mounts_sha256":h(release.canon(mounts)),"command_sha256":h(release.canon({"entrypoint":cfg.get("Entrypoint"),"cmd":cfg.get("Cmd")})),"booking_gateway":gateway,"video_runtime":video}
    # Legacy-only stopped container may not exist; selected API may be absent after a failed recreate.
    for n in ("legacy-web",release.SERVICE):q["services"].setdefault(n,None)
    release.verify_snapshot_shape(q,contract);return q
def check_root_host(contract):
    need(os.geteuid()==0 and os.getegid()==0,"root-only local metadata")
    need(pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[1]==local.PIN_KEY,"pinned Planeta identity")
    for f,sha in ((guard.PIN_COMPOSE,contract["runtime_overlays"]["base_compose_sha256"]),(guard.PIN_VIDEO_COMPOSE,contract["runtime_overlays"]["video_worker"]["sha256"]),(guard.PIN_PROMO_COMPOSE,contract["runtime_overlays"]["promo_story"]["sha256"])):
        p=pathlib.Path(f);held.root_ancestors(p);s=p.lstat()
        need(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and not stat.S_IMODE(s.st_mode)&0o022 and h(p.read_bytes())==sha,"exact Compose file identity")
def fixed_read(args):
    need(args[0] in ("/usr/bin/docker","/usr/bin/ss"),"local metadata binary")
    try:return subprocess.check_output(args,env=held.ENV,cwd="/",stderr=subprocess.DEVNULL,timeout=30,text=True)
    except Exception:raise guard.Refused("local metadata command failed") from None
def collect(contract):
    check_root_host(contract)
    ids=fixed_read(["/usr/bin/docker","ps","-aq","--filter","label=com.docker.compose.project="+guard.PIN_PROJECT]).split()
    need(ids and all(re.fullmatch(r"[a-f0-9]{12,64}",x) for x in ids),"project container IDs")
    entries=json.loads(fixed_read(["/usr/bin/docker","inspect",*ids]))
    names=fixed_read(["/usr/bin/docker","ps","--format","{{.Names}}|{{.Label \"com.docker.compose.service\"}}"]).splitlines()
    listen={}
    for row in fixed_read(["/usr/bin/ss","-H","-ltn"]).splitlines():
        f=row.split()
        if len(f)>=5:
            address,sep,port=f[3].rpartition(":")
            if sep and port.isdigit():listen.setdefault(int(port),set()).add(address)
    return redact(contract,entries,listen,names)
class FixedGrowthExecutorDraft:
    """Fixed command construction only: disabled until separate reviewed installation."""
    fixture_only=False
    def __init__(self,contract):
        need(release.LIVE_EXECUTION_ENABLED,"live executor disabled in draft")
        self.contract=contract;check_root_host(contract)
    def invoke(self,kind):
        # No argv, path, service, image or environment arguments accepted from caller.
        need(release.LIVE_EXECUTION_ENABLED,"live executor disabled in draft")
        check_root_host(self.contract)
        path=pathlib.Path(release.APPLY_FILE if kind=="candidate" else release.ROLLBACK_FILE)
        payload=release.overlay(kind);argv=release.command(kind)
        held.root_ancestors(path)
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        with os.fdopen(fd,"wb") as f:f.write(payload);f.flush();os.fsync(f.fileno())
        need(path.resolve()==path and path.read_bytes()==payload,"override drift")
        try:p=subprocess.run(argv,env=held.ENV,cwd="/",stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
        except Exception:raise guard.Refused("app-only execution failed") from None
        need(p.returncode==0,"app-only command failed")
def main():
    # No actual mutation mode or remote key in this draft.
    need(len(sys.argv)==1,"local draft accepts no commands or apply")
    print(json.dumps({"result":"LOCAL_GROWTH_EXECUTOR_DRAFT_OFF","production_apply":False,"live_executor_enabled":release.LIVE_EXECUTION_ENABLED}))
if __name__=="__main__":
    try:main()
    except Exception:print("LOCAL_GROWTH_DRAFT_REFUSED",file=sys.stderr);sys.exit(2)
