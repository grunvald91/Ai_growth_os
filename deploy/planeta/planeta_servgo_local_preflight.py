#!/usr/bin/env python3
"""Local-only, read-only Planeta Compose preflight. Never runs SSH or deployment."""
import argparse,hashlib,json,pathlib,re,subprocess,sys
import planeta_servgo_release_guard as guard

PIN_KEY="AAAAC3NzaC1lZDI1NTE5AAAAICKPg929ZjIGv9QtH7NF9dnoFDvFI31fWFbxRodnCWKh"
ROOT=pathlib.Path(guard.PIN_COMPOSE).parent
DATA=guard.PROTECTED
APP=guard.RELEASE_APPS

def require(ok,label):guard.need(ok,label)
def run(args):
    try:
        return subprocess.check_output(args,stderr=subprocess.DEVNULL,timeout=30,text=True)
    except Exception:raise guard.Refused("local read-only metadata command failed") from None
def compose_args():
    return ["docker","compose","--project-name",guard.PIN_PROJECT,"--project-directory",str(ROOT),"-f",guard.PIN_COMPOSE,"-f",guard.PIN_VIDEO_COMPOSE,"-f",guard.PIN_PROMO_COMPOSE]
def envdict(items):
    if isinstance(items,dict):return items
    out={}
    for item in items or []:
        k,sep,v=item.partition("=")
        require(sep and k not in out,"ambiguous effective environment metadata");out[k]=v
    return out
def observe(contract,cfg,containers,listen):
    require(cfg.get("name")==guard.PIN_PROJECT,"unexpected compose project")
    services=cfg.get("services",{})
    require(set(services)==APP|DATA,"unexpected compose service inventory")
    require(set(containers)==APP|DATA-{"legacy-web"} or set(containers)==APP|DATA,"unexpected container inventory")
    result={"schema_version":1,"target":contract["target"],"shared_growth_gateway_enabled":True,"general_growth_worker_present":False,"services":{}}
    shared=envdict(services["booking-api"].get("environment",{}))
    require(shared.get("SERVGO_GROWTH_GATEWAY_ENABLED","").lower()=="true","shared gateway not verified")
    for name,profile in contract["protected_services"].items():
        require(services[name].get("profiles")==[profile],"protected profile drift")
        state=containers.get(name,{}).get("State",{}).get("Running",False)
        require(state is (name!="legacy-web"),"protected runtime state drift")
        result["services"][name]={"profile":profile,"state":"running" if state else "stopped"}
    for name,expected in contract["services"].items():
        c=containers[name];s=services[name]
        require(s.get("profiles")==[expected["profile"]],"app profile drift")
        require(c.get("State",{}).get("Running") is True,"app not running")
        labels=c.get("Config",{}).get("Labels",{})
        require(labels.get("com.docker.compose.project")==guard.PIN_PROJECT and labels.get("com.docker.compose.service")==name,"compose identity drift")
        expected_files=expected.get("runtime",{}).get("compose_files",[guard.PIN_COMPOSE])
        require(labels.get("com.docker.compose.project.config_files")==",".join(expected_files),"actual compose config file drift")
        net=c.get("HostConfig",{}).get("NetworkMode")
        p=expected["loopback_port"]
        require(p is None or listen.get(p)=={"127.0.0.1"},"required exact loopback bind not verified")
        a={"profile":expected["profile"],"network_mode":net,"loopback_port":p,"current_image_id":c.get("Image")}
        if name=="growth-video-worker":
            cmd=c.get("Config",{}).get("Cmd");require(isinstance(cmd,list) and cmd==s.get("command"),"video worker command does not match reviewed compose")
            digest=hashlib.sha256(json.dumps(cmd,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            mounts=[{"type":m.get("Type"),"name":m.get("Name"),"destination":m.get("Destination"),"rw":m.get("RW")} for m in c.get("Mounts",[])]
            a["runtime"]={"compose_files":expected_files,"restart_policy":c.get("HostConfig",{}).get("RestartPolicy",{}).get("Name"),"command_sha256":digest,"mounts":mounts}
            require(s.get("restart")==a["runtime"]["restart_policy"] and a["runtime"]==expected["runtime"],"approved whiteboard-only worker runtime drift")
        if name=="promo":
            a["runtime"]={"compose_files":expected_files,"restart_policy":c.get("HostConfig",{}).get("RestartPolicy",{}).get("Name"),"pull_policy":s.get("pull_policy")}
            require(s.get("image")==guard.PIN_PROMO_IMAGE and s.get("restart")==a["runtime"]["restart_policy"] and a["runtime"]==expected["runtime"],"live promo story runtime drift")
        if name=="booking-bot":a["effective_growth_gateway_enabled"]=envdict(c.get("Config",{}).get("Env",[])).get("SERVGO_GROWTH_GATEWAY_ENABLED","").lower()=="true";require(envdict(c.get("Config",{}).get("Env",[])).get("SERVGO_GROWTH_GATEWAY_ENABLED","").lower()=="false","booking gateway not explicit false")
        result["services"][name]=a
    return result
def collect(contract):
    require(pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[1]==PIN_KEY,"not pinned Planeta host")
    require(pathlib.Path(guard.PIN_COMPOSE).is_file() and pathlib.Path(guard.PIN_COMPOSE).resolve()==pathlib.Path(guard.PIN_COMPOSE),"compose path not pinned regular file")
    for path,digest in ((guard.PIN_COMPOSE,contract["runtime_overlays"]["base_compose_sha256"]),(guard.PIN_VIDEO_COMPOSE,contract["runtime_overlays"]["video_worker"]["sha256"]),(guard.PIN_PROMO_COMPOSE,contract["runtime_overlays"]["promo_story"]["sha256"])):
        f=pathlib.Path(path);require(f.is_file() and f.resolve()==f and hashlib.sha256(f.read_bytes()).hexdigest()==digest,"exact compose file digest drift")
    cfg=json.loads(run(compose_args()+["--profile","*","config","--format","json"]))
    ids=run(["docker","ps","-aq","--filter","label=com.docker.compose.project="+guard.PIN_PROJECT]).split()
    require(ids and all(re.fullmatch(r"[a-f0-9]{12,64}",x) for x in ids),"unexpected container identity")
    containers={}
    for c in json.loads(run(["docker","inspect",*ids])):
        n=c.get("Config",{}).get("Labels",{}).get("com.docker.compose.service")
        require(n in APP|DATA and n not in containers,"duplicate or unexpected service")
        containers[n]=c
    listen={}
    for line in run(["ss","-H","-ltn"]).splitlines():
        fields=line.split()
        if len(fields)<5:continue
        address,sep,port=fields[3].rpartition(":")
        if sep and port.isdigit():listen.setdefault(int(port),set()).add(address)
    return observe(contract,cfg,containers,listen)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--plan",required=True,type=pathlib.Path);p.add_argument("--source-archive",required=True,type=pathlib.Path);p.add_argument("--source-root",required=True,type=pathlib.Path);a=p.parse_args()
    c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"));plan=guard.read_json(a.plan);proof=collect(c)
    result=guard.validate(c,plan,proof);require(len(plan["selected_services"])==1,"one service per release")
    service=plan["selected_services"][0];guard.verify_artifact(plan,service,a.source_archive,a.source_root)
    candidate=plan["releases"][service]["image_id"];check=json.loads(run(["docker","image","inspect",candidate]));require(len(check)==1 and check[0].get("Id")==candidate,"candidate image not available by exact ID")
    result.update(local_target_metadata_verified=True,artifact_bytes_verified=True,candidate_image_present=True,apply_command_generated=False)
    print(json.dumps(result,indent=2))
if __name__=="__main__":
    try:main()
    except guard.Refused as e:print("PLANETA_PREFLIGHT_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
    except Exception:print("PLANETA_PREFLIGHT_REFUSED: invalid local metadata",file=sys.stderr);sys.exit(2)
