#!/usr/bin/env python3
"""Runner-side v2 held Growth transfer; retries only bounded exact chunks."""
import datetime as dt,hashlib,json,os,pathlib,re,subprocess,sys,time
import planeta_disposable_locked_build as build
import planeta_servgo_release_guard as guard
import planeta_growth_held_sender as original
import planeta_growth_chunked_receiver as rec
import planeta_growth_chunked_policy_log as policy_log
def need(x,msg):guard.need(x,msg)
def gate(path,check_age=True):
    g=guard.read_json(path)
    guard.keys(g,{"schema_version","approved","operation","source_base","correction_commit","nonce","approved_at","production_apply","public_artifact"},"chunked gate fields")
    need(type(g["schema_version"]) is int and g["schema_version"]==2 and g["approved"] is True and g["operation"]=="held-growth-chunked-transfer-only" and g["production_apply"] is False and g["public_artifact"] is False,"chunked approval drift")
    need(g["source_base"]==original.BASE and g["correction_commit"]==original.FIX and isinstance(g["nonce"],str) and rec.NONCE.fullmatch(g["nonce"]) and set(g["nonce"])!={"0"},"chunked source/nonce drift")
    age=(original.now()-rec.stamp(g["approved_at"])).total_seconds();need(0<=age<(1800 if check_age else 3600),"chunked approval expiry")
    return g
def manifest(path,meta,nonce,start):
    rows=[];whole=hashlib.sha256();total=0
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(rec.CHUNK_BYTES),b""):
            rows.append({"index":len(rows),"bytes":len(chunk),"sha256":hashlib.sha256(chunk).hexdigest()});whole.update(chunk);total+=len(chunk)
    need(total==meta["transfer_bytes"] and whole.hexdigest()==meta["transfer_sha256"],"chunk manifest archive drift")
    p={"schema_version":2,"mode":"held-growth-chunked-image-only","nonce":nonce,"filename":rec.FILE,"bytes":total,"sha256":whole.hexdigest(),"chunk_bytes":rec.CHUNK_BYTES,"chunks":rows,"issued_at":original.fmt(start),"expires_at":original.fmt(start+dt.timedelta(seconds=rec.MAX_SEC)),"production_apply":False}
    rec.verify(p,start);return p
def packet(p,op,index,data=b""):
    return f"GROWTH2 {p['nonce']} {op} {index:04d}\n".encode()+data
def ssh_call(argv,p,op,index,data=b"",timeout=120):
    try:q=subprocess.run(argv,input=packet(p,op,index,data),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout)
    except subprocess.TimeoutExpired:return None
    if q.returncode==255:return None
    need(len(q.stdout)<=4096,"receiver response bound")
    try:r=json.loads(q.stdout)
    except Exception:raise guard.Refused("invalid receiver response; no retry") from None
    if q.returncode==75 and r=={"result":"HELD_CHUNK_RETRYABLE","production_apply":False}:return None
    need(q.returncode==0,"receiver refused; no retry")
    return r
def exact_chunk(p,row,present):
    return rec.receipt(p,row,present)
def exact_final(p):
    return {"result":"HELD_IMAGE_RECEIVED","nonce":p["nonce"],"bytes":p["bytes"],"sha256":p["sha256"],"production_apply":False}
def send_archive(path,p,call,now=original.now,sleep=time.sleep):
    deadline=rec.stamp(p["expires_at"]);registration=min(deadline,rec.stamp(p["issued_at"])+dt.timedelta(minutes=10))
    def invoke(op,i,data=b""):
        left=(deadline-now()).total_seconds();need(left>0,"chunked transfer deadline")
        return call(p,op,i,data,min(120,max(1,left)))
    # Auth registration probes carry no archive bytes. Once accepted, status has root policy binding.
    while now()<registration:
        response=invoke("STATUS",0)
        if response is None:sleep(5);continue
        need(response in (exact_chunk(p,p["chunks"][0],True),exact_chunk(p,p["chunks"][0],False)),"initial chunk status mismatch");break
    else:raise guard.Refused("one-time receiver not authorized in registration window")
    with path.open("rb") as f:
        for row in p["chunks"]:
            data=f.read(row["bytes"]);need(len(data)==row["bytes"] and hashlib.sha256(data).hexdigest()==row["sha256"],"local chunk hash drift")
            i=row["index"]
            # On uncertainty, recheck committed status before re-sending just this chunk.
            for attempt in range(5):
                status=invoke("STATUS",i)
                if status is None:sleep(2);continue
                if status==exact_chunk(p,row,True):break
                need(status==exact_chunk(p,row,False),"chunk status mismatch")
                result=invoke("PUT",i,data)
                if result is None:sleep(2);continue
                need(result==exact_chunk(p,row,True),"chunk receipt mismatch");break
            else:raise guard.Refused("chunk retry bound reached; reconcile held transfer")
            print("HELD_CHUNK_VERIFIED "+str(i+1)+"/"+str(len(p["chunks"])),flush=True)
        need(not f.read(1),"local archive has unexpected trailing data")
    for _ in range(3):
        result=invoke("FINALIZE",0)
        if result is None:sleep(2);continue
        need(result==exact_final(p),"whole archive receipt mismatch");return result
    raise guard.Refused("finalization retry bound reached; reconcile held transfer")
def main():
    build.runner_guard()
    need(len(sys.argv)==4 and os.environ.get("GITHUB_REF")==original.BRANCH and os.environ.get("GITHUB_EVENT_NAME")=="push","exact push runner only")
    marker=pathlib.Path(sys.argv[1]);mode=sys.argv[2];base=pathlib.Path(sys.argv[3])
    if mode=="preflight":gate(marker);return
    need(mode=="transfer","chunked transfer mode");g=gate(marker,False)
    receipt=guard.read_json(base/"corrected-build"/"image-receipt.json");out=base/"held-transfer-v2";out.mkdir(mode=0o700)
    gz,meta=original.make_export(out,receipt)
    key=out/"ephemeral";kh=out/"known_hosts";kh.write_text(original.HOSTLINE);os.chmod(kh,0o600)
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-C","","-f",str(key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
    pub=key.with_suffix(".pub").read_text().strip();need(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+",pub),"ephemeral public key shape")
    p=manifest(gz,meta,g["nonce"],original.now())
    print(policy_log.line("HELD_TRANSFER_METADATA",meta),flush=True)
    for record in policy_log.records(p,original.now()):print(record,flush=True)
    print("HELD_EPHEMERAL_PUBLIC_KEY "+pub,flush=True)
    argv=["ssh","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","IdentityAgent=none","-o","ForwardAgent=no","-o","ClearAllForwardings=yes","-o","PreferredAuthentications=publickey","-o","PasswordAuthentication=no","-o","KbdInteractiveAuthentication=no","-o","StrictHostKeyChecking=yes","-o","HostKeyAlgorithms=ssh-ed25519","-o","GlobalKnownHostsFile=/dev/null","-o","UserKnownHostsFile="+str(kh),"-o","ConnectTimeout=10","-o","ConnectionAttempts=1","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2","-F","/dev/null","-i",str(key),original.USER+"@"+original.TARGET]
    try:
        result=send_archive(gz,p,lambda p,op,i,data,timeout:ssh_call(argv,p,op,i,data,timeout))
        print("HELD_TRANSFER_RECEIPT "+json.dumps(result,sort_keys=True),flush=True)
    finally:key.unlink(missing_ok=True);gz.unlink(missing_ok=True)
if __name__=="__main__":
    try:main()
    except guard.Refused as e:print("HELD_TRANSFER_BLOCKED: "+str(e),file=sys.stderr);sys.exit(2)
    except Exception:print("HELD_TRANSFER_BLOCKED",file=sys.stderr);sys.exit(2)
