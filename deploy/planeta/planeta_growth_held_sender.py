#!/usr/bin/env python3
"""Public standard-runner-only corrected Growth archive transfer, gated held staging only."""
import datetime as dt,gzip,hashlib,json,os,pathlib,re,shutil,subprocess,sys,tarfile,time
import planeta_disposable_locked_build as build
import planeta_servgo_release_guard as guard
import planeta_servgo_artifact as artifact
import planeta_growth_held_receiver as rec
TARGET="62.173.154.194"
USER="planeta-growth-receiver"
HOSTLINE="62.173.154.194 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICKPg929ZjIGv9QtH7NF9dnoFDvFI31fWFbxRodnCWKh\n"
BRANCH="refs/heads/ops/planeta-servgo-release-contract-draft"
BASE="042b1e76e0c43e5f9e66850fb8c2d11413daaacc"
FIX="78f462125b0db8e94768c4d45f57151d754dc8b5"
SOURCE_SHA="6e3489fdbcbb2cab36335cfc1c0abc9d880947c96cb820e8a5113081efb31694"
MANIFEST_SHA="ab9c150a19e69fdf66f0ae2a666bb44b5ec407fbc55f303e03cb1e1a6ff48c73"
def need(x,msg):guard.need(x,msg)
def now():return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
def fmt(t):return t.isoformat().replace("+00:00","Z")
def gate(path,check_age=True):
    g=guard.read_json(path)
    guard.keys(g,{"schema_version","approved","operation","source_base","correction_commit","nonce","approved_at","production_apply","public_artifact"},"transfer gate fields")
    need(type(g["schema_version"]) is int and g["schema_version"]==1 and g["approved"] is True and g["operation"]=="held-growth-transfer-only" and g["production_apply"] is False and g["public_artifact"] is False,"transfer approval drift")
    need(g["source_base"]==BASE and g["correction_commit"]==FIX and isinstance(g["nonce"],str) and rec.NONCE.fullmatch(g["nonce"]) and set(g["nonce"])!={"0"},"transfer source/nonce drift")
    age=(now()-rec.stamp(g["approved_at"])).total_seconds()
    need(0<=age<(1800 if check_age else 3600),"transfer approval expiry")
    return g
def export_identity(path,image):
    # Never extract paths to filesystem; require one exact Docker manifest/config.
    with tarfile.open(path,"r:") as t:
        manifests=[m for m in t if m.name=="manifest.json"]
        need(len(manifests)==1 and manifests[0].isfile() and 0<manifests[0].size<65536,"image manifest inventory")
        rows=json.loads(t.extractfile(manifests[0]).read())
        need(isinstance(rows,list) and len(rows)==1 and rows[0].get("RepoTags") in (None,[]),"one untagged image export")
        cfg=rows[0].get("Config")
        need(isinstance(cfg,str) and re.fullmatch(r"(?:blobs/sha256/)?[a-f0-9]{64}(?:\.json)?",cfg),"image config path")
        members=[m for m in t.getmembers() if m.name==cfg]
        need(len(members)==1 and members[0].isfile() and members[0].size<2*1024*1024,"image config inventory")
        cfgdata=t.extractfile(members[0]).read();need("sha256:"+hashlib.sha256(cfgdata).hexdigest()==image,"image config digest")
        return json.loads(cfgdata)
def make_export(out,receipt):
    need(receipt["service"]=="growth-corrected-rehearsal" and receipt["production_eligible"] is False and receipt["registry_publication"] is False and receipt["export_config_matches_image"] is True,"candidate receipt mode")
    image=receipt["image_id"];need(guard.pinned_digest(image,guard.IMAGE) and receipt["source_artifact_sha256"]==SOURCE_SHA and receipt["source_manifest_sha256"]==MANIFEST_SHA,"exact correction source receipt")
    raw=out/"candidate.tar";gz=out/rec.FILE
    build.run(["docker","save","-o",str(raw),image],"held_candidate_reexport",600)
    need(raw.stat().st_size<=rec.MAX_BYTES,"raw export bound")
    cfg=export_identity(raw,image)
    labels=cfg.get("config",{}).get("Labels",{})
    need(all(labels.get(k)==v for k,v in receipt["labels"].items()) and cfg.get("architecture")=="amd64" and cfg.get("os")=="linux","re-export label/platform drift")
    raw_sha=artifact.hashfile(raw);raw_bytes=raw.stat().st_size
    with raw.open("rb") as r,gz.open("xb") as f,gzip.GzipFile(filename="",mode="wb",fileobj=f,mtime=0,compresslevel=6) as z:shutil.copyfileobj(r,z,1024*1024)
    raw.unlink()
    need(0<gz.stat().st_size<=rec.MAX_BYTES,"compressed transfer bound")
    return gz,{"candidate_image_id":image,"source_artifact_sha256":SOURCE_SHA,"source_manifest_sha256":MANIFEST_SHA,"reexport_tar_sha256":raw_sha,"reexport_tar_bytes":raw_bytes,"transfer_sha256":artifact.hashfile(gz),"transfer_bytes":gz.stat().st_size,"production_apply":False,"public_artifact":False}
def main():
    build.runner_guard()
    need(len(sys.argv)==4 and os.environ.get("GITHUB_REF")==BRANCH and os.environ.get("GITHUB_EVENT_NAME")=="push","exact push runner only")
    marker=pathlib.Path(sys.argv[1]);mode=sys.argv[2];base=pathlib.Path(sys.argv[3])
    if mode=="preflight":gate(marker);return
    need(mode=="transfer","transfer mode")
    g=gate(marker,False)
    receipt=guard.read_json(base/"corrected-build"/"image-receipt.json")
    out=base/"held-transfer";out.mkdir(mode=0o700)
    gz,meta=make_export(out,receipt)
    key=out/"ephemeral";kh=out/"known_hosts";kh.write_text(HOSTLINE);os.chmod(kh,0o600)
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-C","","-f",str(key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
    public=key.with_suffix(".pub").read_text().strip();need(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+",public),"ephemeral public key shape")
    start=now();expires=start+dt.timedelta(seconds=rec.MAX_SEC)
    policy={"schema_version":1,"mode":"held-growth-image-only","nonce":g["nonce"],"filename":rec.FILE,"bytes":meta["transfer_bytes"],"sha256":meta["transfer_sha256"],"issued_at":fmt(start),"expires_at":fmt(expires),"production_apply":False}
    rec.verify(policy,start)
    print("HELD_TRANSFER_METADATA "+json.dumps(meta,sort_keys=True),flush=True)
    print("HELD_RECEIVER_POLICY "+json.dumps(policy,sort_keys=True),flush=True)
    print("HELD_EPHEMERAL_PUBLIC_KEY "+public,flush=True)
    argv=["ssh","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","IdentityAgent=none","-o","ForwardAgent=no","-o","ClearAllForwardings=yes","-o","PreferredAuthentications=publickey","-o","PasswordAuthentication=no","-o","KbdInteractiveAuthentication=no","-o","StrictHostKeyChecking=yes","-o","HostKeyAlgorithms=ssh-ed25519","-o","GlobalKnownHostsFile=/dev/null","-o","UserKnownHostsFile="+str(kh),"-o","ConnectTimeout=10","-o","ConnectionAttempts=1","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2","-F","/dev/null","-i",str(key),USER+"@"+TARGET]
    # No command argument. Retry only SSH access failures during bounded registration window.
    retries_until=start+dt.timedelta(minutes=10)
    try:
        while now()<retries_until:
            remaining=(expires-now()).total_seconds();need(remaining>0,"transfer deadline")
            with gz.open("rb") as f:
                try:p=subprocess.run(argv,stdin=f,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=remaining)
                except subprocess.TimeoutExpired:raise guard.Refused("transfer timeout; reconcile receiver") from None
            if p.returncode==255:
                time.sleep(10);continue
            need(p.returncode==0 and len(p.stdout)<=4096,"receiver refused; no retry")
            expected={"result":"HELD_IMAGE_RECEIVED","nonce":policy["nonce"],"bytes":policy["bytes"],"sha256":policy["sha256"],"production_apply":False}
            need(json.loads(p.stdout)==expected,"receiver receipt mismatch")
            print("HELD_TRANSFER_RECEIPT "+json.dumps(expected,sort_keys=True),flush=True)
            return
        raise guard.Refused("one-time receiver not authorized within registration window")
    finally:
        # Public key can remain in logs, private and archive local ephemeral runner only.
        key.unlink(missing_ok=True);gz.unlink(missing_ok=True)
if __name__=="__main__":
    try:main()
    except guard.Refused as e:print("HELD_TRANSFER_BLOCKED: "+str(e),file=sys.stderr);sys.exit(2)
    except Exception:print("HELD_TRANSFER_BLOCKED",file=sys.stderr);sys.exit(2)
