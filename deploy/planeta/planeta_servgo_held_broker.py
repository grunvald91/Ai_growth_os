#!/usr/bin/env python3
"""Held Planeta metadata broker. No apply, release commands, credentials or shell forwarding."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import socket
import stat
import struct
import subprocess
import sys
import time

import planeta_servgo_signed_gate as signed
import planeta_servgo_signed_broker_fixture as framing
import planeta_servgo_release_guard as guard
import planeta_servgo_local_preflight as local
import planeta_servgo_transaction as transaction

CONF=pathlib.Path("/etc/planeta-cd-held")
STATE=pathlib.Path("/var/lib/planeta-cd-held")
RUNDIR=pathlib.Path("/run/planeta-cd-held")
SOCKET=RUNDIR/"observe.sock"
LOCK=pathlib.Path(transaction.LOCK)
MAX=signed.MAX_ENVELOPE
OP="held-read-only"
HOSTKEY=pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub")
ENV={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C.UTF-8","HOME":"/root","DOCKER_HOST":"unix:///var/run/docker.sock","DOCKER_CONFIG":"/etc/planeta-cd-held/docker-config"}
def need(x,msg):guard.need(x,msg)
def canonical(x):return signed.canonical(x)
def digest(x):return hashlib.sha256(x).hexdigest()

def secure_dir(path,uid,gid,mode):
    need(path.is_absolute() and path.resolve()==path,"unsafe directory path")
    s=path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==uid and s.st_gid==gid and stat.S_IMODE(s.st_mode)==mode,"directory ownership/mode")
def root_ancestors(path):
    for p in path.parents:
        s=p.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and (not stat.S_IMODE(s.st_mode)&0o022 or (p==pathlib.Path("/run/lock") and stat.S_IMODE(s.st_mode)==0o1777)),"untrusted ancestor")
def read_file(path,uid,gid,mode=0o600,limit=262144):
    need(path.is_absolute() and path.resolve()==path,"unsafe protected path")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        s=os.fstat(fd)
        need(stat.S_ISREG(s.st_mode) and s.st_uid==uid and s.st_gid==gid and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==mode and 0<s.st_size<=limit,"protected file ownership/mode/size")
        with os.fdopen(fd,"rb",closefd=False) as f:data=f.read(limit+1)
        need(len(data)==s.st_size,"protected file size changed")
        return data
    finally:os.close(fd)

def parse_policy(raw,contract,pub,planraw):
    p=signed.parse_canonical(raw,"held policy")
    guard.keys(p,{"schema_version","mode","production_apply","target","contract_sha256","signer_spki_sha256","peer_uid","peer_gid","service","plan_sha256","max_ticket_seconds"},"held policy fields")
    guard.verify_contract(contract)
    need(type(p["schema_version"]) is int and p["schema_version"]==1 and p["mode"]==OP and p["production_apply"] is False,"held only")
    need(p["target"]==contract["target"] and p["contract_sha256"]==digest(canonical(contract)),"held contract drift")
    need(p["signer_spki_sha256"]==signed.spki(pub),"signer pin drift")
    need(all(type(p[k]) is int and 0<p[k]<2**31 for k in ("peer_uid","peer_gid")),"dedicated unprivileged peer required")
    need(type(p["max_ticket_seconds"]) is int and 1<=p["max_ticket_seconds"]<=300,"held ticket time bound")
    need(p["service"] in guard.RELEASE_ELIGIBLE and p["plan_sha256"]==digest(planraw),"held exact plan binding")
    plan=signed.parse_canonical(planraw,"held plan")
    need(plan.get("selected_services")==[p["service"]] and plan.get("production_enabled") is False and plan.get("apply") is False,"held single-service plan")
    return p,plan

def verify_request(raw,p,pub,now):
    e=signed.parse_canonical(raw,"held envelope",MAX)
    guard.keys(e,{"ticket","signature_b64"},"held envelope fields")
    t=e["ticket"]
    guard.keys(t,{"schema_version","operation","production_apply","nonce","issued_at","expires_at","target","service","policy_sha256","plan_sha256"},"held ticket fields")
    need(type(t["schema_version"]) is int and t["schema_version"]==1 and t["operation"]==OP and t["production_apply"] is False,"held operation only")
    need(isinstance(t["nonce"],str) and signed.NONCE.fullmatch(t["nonce"]) and set(t["nonce"])!={"0"},"held nonce")
    issued=transaction.timestamp(t["issued_at"]);expires=transaction.timestamp(t["expires_at"])
    need(issued<=now<=expires and 0<(expires-issued).total_seconds()<=p["max_ticket_seconds"],"held ticket expired or premature")
    need(t["target"]==p["target"] and t["service"]==p["service"] and t["plan_sha256"]==p["plan_sha256"] and t["policy_sha256"]==digest(canonical(p)),"held ticket binding drift")
    import base64
    try:sig=base64.b64decode(e["signature_b64"],validate=True)
    except Exception:raise guard.Refused("held signature encoding") from None
    need(base64.b64encode(sig).decode()==e["signature_b64"],"held signature noncanonical")
    signed.verify_signature(pub,canonical(t),sig)
    return t

def fixed_read(args):
    # Internal fixed argv only. No command arguments from ticket, no shell, raw output never logged.
    need(args[0] in ("/usr/bin/docker","/usr/bin/ss"),"collector binary")
    try:
        return subprocess.check_output(args,env=ENV,cwd="/",stderr=subprocess.DEVNULL,timeout=30,text=True)
    except Exception:raise guard.Refused("held local metadata unavailable") from None
def collect(contract,service,plan):
    need(HOSTKEY.read_text().split()[1]==local.PIN_KEY,"not exact Planeta host")
    for f,sha in ((guard.PIN_COMPOSE,contract["runtime_overlays"]["base_compose_sha256"]),(guard.PIN_VIDEO_COMPOSE,contract["runtime_overlays"]["video_worker"]["sha256"]),(guard.PIN_PROMO_COMPOSE,contract["runtime_overlays"]["promo_story"]["sha256"])):
        p=pathlib.Path(f);root_ancestors(p);s=p.lstat()
        need(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and not stat.S_IMODE(s.st_mode)&0o022 and digest(p.read_bytes())==sha,"compose identity or hash drift")
    cmds=local.compose_args();cmds[0]="/usr/bin/docker"
    cfg=json.loads(fixed_read(cmds+["--profile","*","config","--format","json"]))
    ids=fixed_read(["/usr/bin/docker","ps","-aq","--filter","label=com.docker.compose.project="+guard.PIN_PROJECT]).split()
    need(ids and all(re.fullmatch(r"[a-f0-9]{12,64}",x) for x in ids),"container identity drift")
    cs={}
    for entry in json.loads(fixed_read(["/usr/bin/docker","inspect",*ids])):
        name=entry.get("Config",{}).get("Labels",{}).get("com.docker.compose.service")
        need(name in guard.RELEASE_APPS|guard.PROTECTED and name not in cs,"project container inventory drift")
        cs[name]=entry
    # Independently check host-wide names and compose service label. Do not expose inventory.
    rows=fixed_read(["/usr/bin/docker","ps","--format","{{.Names}}|{{.Label \"com.docker.compose.service\"}}"]).splitlines()
    need(not any("growth-team-worker" in row.lower() for row in rows),"forbidden general worker present")
    listen={}
    for row in fixed_read(["/usr/bin/ss","-H","-ltn"]).splitlines():
        f=row.split()
        if len(f)>=5:
            address,sep,port=f[3].rpartition(":")
            if sep and port.isdigit():listen.setdefault(int(port),set()).add(address)
    proof=local.observe(contract,cfg,cs,listen)
    validation=guard.validate(contract,plan,proof)
    # Exact candidate identity is a separate condition; no pulls or image creation.
    candidate=plan["releases"][service]["image_id"]
    need(guard.pinned_digest(candidate,guard.IMAGE),"candidate image digest")
    # Missing candidate returns held refusal. Only exact inspected config ID is accepted.
    image=json.loads(fixed_read(["/usr/bin/docker","image","inspect",candidate]))
    need(len(image)==1 and image[0].get("Id")==candidate,"candidate not present by exact ID")
    return {"projection":proof,"validation":validation,"candidate_image_present":True}

def atomic_create(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    with os.fdopen(fd,"wb") as h:h.write(data);h.flush();os.fsync(h.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)

def observe_once(root,lock,p,plan,contract,pub,body,collector,owner=0):
    t=verify_request(body,p,pub,signed.now_utc())
    fd=os.open(lock,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_uid==owner and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600,"unsafe shared host lock")
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise guard.Refused("shared host lock busy") from None
        nonce=root/(t["nonce"]+".nonce")
        try:atomic_create(nonce,(digest(canonical(t))+"\n").encode())
        except FileExistsError:raise guard.Refused("held ticket replay") from None
        meta=collector(contract,p["service"],plan)
        # Treat only exact verified projected metadata as accepted. No executable commands in receipt.
        need(set(meta)=={"projection","validation","candidate_image_present"} and meta["candidate_image_present"] is True,"held collector receipt")
        verified=guard.validate(contract,plan,meta["projection"])
        need(meta["validation"]==verified,"held collector validation drift")
        # Deadline bounds admission as well as observation; consumed nonce is never reused.
        need(signed.now_utc()<=transaction.timestamp(t["expires_at"]),"held observation expired")
        out={"result":"HELD_METADATA_VERIFIED","production_apply":False,"applied":False,"commands_forwarded":0,"db_mutations":0,"service":p["service"],"ticket_sha256":digest(canonical(t)),"plan_sha256":p["plan_sha256"],"observation":meta["projection"],"inert_plan":verified,"candidate_image_present":True,"live_release_authorized":False}
        atomic_create(root/(t["nonce"]+".receipt.json"),canonical(out))
        # Return no raw metadata or command to peer; root retains full redacted proof.
        return {"result":out["result"],"service":p["service"],"ticket_sha256":out["ticket_sha256"],"receipt_sha256":digest(canonical(out)),"production_apply":False,"live_release_authorized":False}
    finally:os.close(fd)

def handle(conn,p,handler,timeout=5):
    try:
        pid,uid,gid=struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")))
        need(pid>0 and uid==p["peer_uid"] and gid==p["peer_gid"],"held peer refused")
        end=time.monotonic()+timeout
        size=struct.unpack("!I",framing.read_exact(conn,4,end))[0]
        need(0<size<=MAX,"held frame size")
        body=framing.read_exact(conn,size,end)
        remaining=end-time.monotonic();need(remaining>0,"held input deadline");conn.settimeout(remaining)
        need(conn.recv(1)==b"","held trailing input")
        return handler(body)
    except Exception:return {"result":"HELD_REFUSED","production_apply":False,"live_release_authorized":False}

def bind_socket(path,gid,owner=0):
    need(not path.exists() and not path.is_symlink(),"held socket already exists; operator reconcile")
    s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        s.bind(str(path));os.chown(path,owner,gid);os.chmod(path,0o660)
        st=path.lstat();need(stat.S_ISSOCK(st.st_mode) and st.st_uid==owner and st.st_gid==gid and stat.S_IMODE(st.st_mode)==0o660,"held socket permissions")
        s.listen(1);return s,st
    except Exception:s.close();raise

def main():
    need(len(sys.argv)==1 and os.geteuid()==0 and os.getegid()==0,"root-held broker exact entry point")
    for p in (CONF,STATE,RUNDIR,LOCK):root_ancestors(p)
    secure_dir(CONF,0,0,0o700);secure_dir(CONF/"docker-config",0,0,0o700);secure_dir(STATE,0,0,0o700)
    contract=signed.parse_canonical(read_file(CONF/"contract.json",0,0),"contract")
    policy=read_file(CONF/"policy.json",0,0);pub=read_file(CONF/"signer.pub",0,0,limit=4096);planraw=read_file(CONF/"plan.json",0,0)
    p,plan=parse_policy(policy,contract,pub,planraw);secure_dir(RUNDIR,0,p["peer_gid"],0o750)
    need(HOSTKEY.read_text().split()[1]==local.PIN_KEY,"not exact Planeta host")
    s,st=bind_socket(SOCKET,p["peer_gid"])
    # Single request, bounded accept. Restart is an explicit owner operation, not a loop.
    try:
        s.settimeout(300);conn,_=s.accept()
        with conn:
            result=handle(conn,p,lambda body:observe_once(STATE,LOCK,p,plan,contract,pub,body,collect))
            framing.respond(conn,result)
    finally:
        s.close()
        end=SOCKET.lstat()
        if stat.S_ISSOCK(end.st_mode) and (end.st_dev,end.st_ino)==(st.st_dev,st.st_ino):SOCKET.unlink()

if __name__=="__main__":
    try:main()
    except Exception:print("HELD_BROKER_REFUSED",file=sys.stderr);sys.exit(2)
