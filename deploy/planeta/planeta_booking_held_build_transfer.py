#!/usr/bin/env python3
"""One owner-approved held Booking API + static dist candidate; no production apply."""
import datetime as dt,hashlib,json,os,pathlib,re,subprocess,sys,time,shutil,tarfile,gzip,stat
import planeta_disposable_locked_build as build
import planeta_servgo_release_guard as guard
import planeta_servgo_artifact as artifact
import planeta_growth_held_sender as original
import planeta_booking_chunked_receiver as rec
import planeta_booking_chunked_policy_log as policy_log
BRANCH="refs/heads/ops/booking-pwa-held-transfer-20270102"
PR="611981fa30e12776fb8b7f195b35bef6e4765a63"
BOOKING="8b3b3063e6e59ed0f6248b35ec323dcf80046289"
GROWTH="9970b05fd421105b326859d645c32ce934c519e1"
MEDIA="b2348e7468a68e75adf22fc5edd00602fa4cf06d"
FIX="78f462125b0db8e94768c4d45f57151d754dc8b5"
def need(x,msg):guard.need(x,msg)
def gate(path):
 g=guard.read_json(path)
 need(set(g)=={"schema_version","approved","operation","pr309_head","nonce","approved_at","production_apply","public_artifact"},"gate fields")
 need(g["schema_version"]==2 and g["approved"] is True and g["operation"]=="held-booking-build-transfer-only" and g["pr309_head"]==PR and g["production_apply"] is False and g["public_artifact"] is False,"gate drift")
 need(rec.NONCE.fullmatch(g["nonce"]) and set(g["nonce"])!={"0"},"nonce drift")
 need(0<=(original.now()-rec.stamp(g["approved_at"])).total_seconds()<1800,"gate age")
 return g
def git(root,*a):return subprocess.check_output(["git","-C",str(root),*a]).decode().strip()
def proof(source,out):
 p=source/"services/booking_bot"; rows=[]
 for f in sorted(p.rglob("*")):
  st=f.lstat()
  if stat.S_ISDIR(st.st_mode):continue
  need(stat.S_ISREG(st.st_mode) and not f.is_symlink(),"nonregular source member")
  rows.append({"path":str(f.relative_to(p)),"bytes":st.st_size,"sha256":artifact.hashfile(f)})
 raw=artifact.canonical_json({"pr309":PR,"booking":BOOKING,"growth":GROWTH,"media":MEDIA,"foundation":FIX,"files":rows})
 manifest=out/"source-manifest.json";manifest.write_bytes(raw)
 tar=out/"source.tar"
 with tarfile.open(tar,"x") as t:
  for row in rows:
   f=p/row["path"];info=t.gettarinfo(str(f),arcname=row["path"]);info.uid=info.gid=0;info.uname=info.gname="";info.mtime=0
   with f.open("rb") as r:t.addfile(info,r)
 result={"artifact_sha256":artifact.hashfile(tar),"manifest_sha256":artifact.hashfile(manifest)}
 tar.unlink();return result
def npm_candidate(source,base,out):
 # Full module scratch is required for canonical onboarding plugin's ../../webapp/static.
 b=source/"services/booking_bot";shutil.copytree(b,out)
 p=out/"web/frontend";lock=json.loads((p/"package-lock.json").read_text())
 need(lock["lockfileVersion"]==3,"npm lock")
 for name,row in lock["packages"].items():
  if not name:continue
  need(not row.get("link") and row.get("resolved","").startswith("https://registry.npmjs.org/") and row.get("integrity","").startswith("sha512-"),"npm official lock")
 args=["docker","run","--rm","--platform","linux/amd64","-v",str(out)+":/src","-w","/src/web/frontend","-e","npm_config_registry=https://registry.npmjs.org",base["exact_ref"]]
 build.run(args+["npm","ci","--legacy-peer-deps","--no-audit","--no-fund"],"booking_npm_ci_locked",900)
 # Pinned trusted source plugin downloads only immutable public TinyASR assets and validates SHA/size.
 build.run(args+["npm","run","build"],"booking_pwa_build_pinned_public_tinyasr",600)
 dist=p/"dist";need(dist.is_dir(),"dist absent")
 sdk=(p/"src/voice/tinyasr-client.js").read_text()
 assets=dict(re.findall(r"'([^']+)': '([0-9a-f]{64})'",sdk));need(len(assets)==5,"TinyASR pins")
 for name,h in assets.items():
  f=dist/"assets/tinyasr/388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454"/(name if name=="worker.js" else name+".bin")
  need(artifact.hashfile(f)==h,"TinyASR asset drift")
 need("tinyasr/" not in (dist/"offline-assets.json").read_text(),"offline asset scope")
 required={"index.html","pwa-core.js","pwa-controls.css","manifest.webmanifest","sw.js","offline.html","offline-assets.json","icon-192.png","icon-512.png","icon-maskable-512.png","apple-touch-icon.png","favicon.svg"}
 rows={}
 for f in sorted(dist.rglob("*")):
  st=f.lstat()
  if stat.S_ISDIR(st.st_mode):continue
  need(stat.S_ISREG(st.st_mode) and not f.is_symlink(),"dist special file")
  rows[str(f.relative_to(dist))]={"bytes":st.st_size,"sha256":artifact.hashfile(f)}
 need(required<=set(rows) and len(rows)<=5000 and sum(v["bytes"] for v in rows.values())<=512*1024**2,"dist inventory")
 # Same canonical inventory format as private static renderer.
 raw=(json.dumps({"schema_version":1,"source_booking":BOOKING,"source_candidate":PR,"files":rows},sort_keys=True,separators=(",",":"))+"\n").encode()
 receipt={"dist_manifest_sha256":hashlib.sha256(raw).hexdigest(),"dist_files":len(rows),"npm_lock_sha256":artifact.hashfile(p/"package-lock.json"),"tinyasr_hashes_verified":5}
 print("HELD_BOOKING_PWA_PROVENANCE "+json.dumps(receipt,sort_keys=True),flush=True)
 return p,receipt
def make_export(out,receipt):
 need(receipt["service"]=="booking-api-pwa-held" and receipt["production_eligible"] is False and receipt["registry_publication"] is False and receipt["export_config_matches_image"] is True,"held receipt mode")
 image=receipt["image_id"];need(guard.pinned_digest(image,guard.IMAGE),"candidate image identity")
 raw=out/"candidate.tar";gz=out/rec.FILE
 build.run(["docker","save","-o",str(raw),image],"held_booking_reexport",600)
 need(raw.stat().st_size<=rec.MAX_BYTES,"raw export bound")
 cfg=original.export_identity(raw,image);labels=cfg.get("config",{}).get("Labels",{})
 need(all(labels.get(k)==v for k,v in receipt["labels"].items()) and cfg.get("architecture")=="amd64" and cfg.get("os")=="linux","reexport label/platform drift")
 rs=artifact.hashfile(raw);rb=raw.stat().st_size
 with raw.open("rb") as r,gz.open("xb") as f,gzip.GzipFile(filename="",mode="wb",fileobj=f,mtime=0,compresslevel=6) as z:shutil.copyfileobj(r,z,1024*1024)
 raw.unlink();need(0<gz.stat().st_size<=rec.MAX_BYTES,"compressed bound")
 return gz,{"candidate_image_id":image,"source_artifact_sha256":receipt["source_artifact_sha256"],"source_manifest_sha256":receipt["source_manifest_sha256"],"reexport_tar_sha256":rs,"reexport_tar_bytes":rb,"transfer_sha256":artifact.hashfile(gz),"transfer_bytes":gz.stat().st_size,"production_apply":False,"public_artifact":False}
def manifest(path,meta,nonce,start):
    rows=[];whole=hashlib.sha256();total=0
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(rec.CHUNK_BYTES),b""):
            rows.append({"index":len(rows),"bytes":len(chunk),"sha256":hashlib.sha256(chunk).hexdigest()});whole.update(chunk);total+=len(chunk)
    need(total==meta["transfer_bytes"] and whole.hexdigest()==meta["transfer_sha256"],"chunk manifest archive drift")
    p={"schema_version":2,"mode":"held-booking-chunked-image-only","nonce":nonce,"filename":rec.FILE,"bytes":total,"sha256":whole.hexdigest(),"chunk_bytes":rec.CHUNK_BYTES,"chunks":rows,"issued_at":original.fmt(start),"expires_at":original.fmt(start+dt.timedelta(seconds=rec.MAX_SEC)),"production_apply":False}
    rec.verify(p,start);return p
def packet(p,op,index,data=b""):
    return f"BOOKING2 {p['nonce']} {op} {index:04d}\n".encode()+data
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
 need(os.environ.get("GITHUB_REF")==BRANCH and os.environ.get("GITHUB_EVENT_NAME")=="push" and os.environ.get("GITHUB_RUN_ATTEMPT")=="1","one exact push attempt")
 need(len(sys.argv)==4,"args");g=gate(pathlib.Path(sys.argv[1]));root=pathlib.Path(sys.argv[2]);out=pathlib.Path(sys.argv[3])
 need(not out.exists(),"fresh build output");out.mkdir(mode=0o700)
 for name,commit in (("check",PR),("booking",BOOKING),("growth",GROWTH),("media",MEDIA),("fix",FIX)):
  need(git(root/name,"rev-parse","HEAD")==commit and not git(root/name,"status","--porcelain","--untracked-files=no"),"trusted checkout drift")
 build.run([sys.executable,str(root/"check/scripts/ci/planeta_tinyasr_candidate.py"),str(root)],"exact_pr309_materializer",120)
 source=root/"candidate";sp=proof(source,out)
 pin=json.loads(pathlib.Path(__file__).with_name("registry-manifests.lock.json").read_text())
 bases={n:build.official_manifest(n,t,pin[n]) for n,t in (build.PYTHON,build.NODE)}
 dep=out/"deps";build.wheel_lock(source,"booking",bases["python"],dep)
 npm,nreceipt=npm_candidate(source,bases["node"],out/"frontend-module")
 receipt=build.build_image("booking",source,sp,bases["python"],dep,npm,None,out/"booking-build","booking-api-pwa-held")
 transfer=out/"transfer";transfer.mkdir(mode=0o700);gz,meta=make_export(transfer,receipt)
 key=transfer/"ephemeral";kh=transfer/"known_hosts";kh.write_text(original.HOSTLINE);os.chmod(kh,0o600)
 subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-C","","-f",str(key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
 pub=key.with_suffix(".pub").read_text().strip();need(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+",pub),"public key shape")
 p=manifest(gz,meta,g["nonce"],original.now())
 print(policy_log.line("HELD_TRANSFER_METADATA",meta),flush=True)
 for record in policy_log.records(p,original.now()):print(record,flush=True)
 print("HELD_EPHEMERAL_PUBLIC_KEY "+pub,flush=True)
 argv=["ssh","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","IdentityAgent=none","-o","ForwardAgent=no","-o","ClearAllForwardings=yes","-o","PreferredAuthentications=publickey","-o","PasswordAuthentication=no","-o","KbdInteractiveAuthentication=no","-o","StrictHostKeyChecking=yes","-o","HostKeyAlgorithms=ssh-ed25519","-o","GlobalKnownHostsFile=/dev/null","-o","UserKnownHostsFile="+str(kh),"-o","ConnectTimeout=10","-o","ConnectionAttempts=1","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=2","-F","/dev/null","-i",str(key),"planeta-booking-receiver@"+original.TARGET]
 try:
  result=send_archive(gz,p,lambda p,op,i,data,timeout:ssh_call(argv,p,op,i,data,timeout))
  print("HELD_TRANSFER_RECEIPT "+json.dumps(result,sort_keys=True),flush=True)
 finally:key.unlink(missing_ok=True);gz.unlink(missing_ok=True)
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("HELD_BOOKING_BLOCKED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception as e:print("HELD_BOOKING_BLOCKED: "+type(e).__name__,file=sys.stderr);sys.exit(2)
