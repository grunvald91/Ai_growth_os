#!/usr/bin/env python3
"""Isolated corrected Growth-only candidate; production contract remains unchanged."""
import argparse,gzip,hashlib,io,json,os,pathlib,subprocess,sys,tarfile,time
import planeta_servgo_artifact as a
import planeta_servgo_release_guard as guard
import planeta_disposable_locked_build as b
BASE="042b1e76e0c43e5f9e66850fb8c2d11413daaacc"
CORRECTION="78f462125b0db8e94768c4d45f57151d754dc8b5"
RUNTIME={
 "alembic/versions/0001_initial_foundation.py":"8b83abdb7221af36c16ac0d1f7caf24a4ac6be15",
 "app/db/migration_foundation_0001.py":"73fb2bd8346879b5a3d4a7e0d9498a2f0aa07529",
}
REVIEW_ONLY={
 ".github/workflows/growth-foundation-fresh-migration.yml":"a38cca83af0dc6e885009bf41b5a8f4ca6c9ed26",
 "scripts/diagnostics/test_growth_foundation_fresh.py":"c0ef66e5c1a9d0962521d6d59724661679693e67",
 "tests/test_foundation_migration_snapshot.py":"b8c2837b562f37cda551b781ea546970e8855029",
}
EXPECTED_SCHEMA="ae001e52164eeb0107b0d56d3d05551d04ceeabaeb854ee9be4b4dfb38d7c5fb"
def need(x,msg):guard.need(x,msg)
def reviewed_inventory(c,base,fix):
 need(c["source"]["base_commit"]==BASE,"production source contract pin changed")
 # Build from exact previous Growth source plus only two reviewed migration runtime files.
 orig=a.inventory(c,"growth-video-worker",base,{})
 corrected=a.tree(fix,CORRECTION)
 diff={p for p in set(orig)|set(corrected) if {k:v for k,v in orig.get(p,{}).items() if k!="origin"}!=corrected.get(p,{})}
 need(diff==set(RUNTIME)|set(REVIEW_ONLY),"corrected PR contains unexpected source changes")
 for p,blob in {**RUNTIME,**REVIEW_ONLY}.items():
  need(corrected[p]["git_blob"]==blob and corrected[p]["mode"]==0o644,"reviewed correction blob/mode drift")
 for p in RUNTIME:orig[p]={**corrected[p],"origin":"correction"}
 # No PR workflow or fixture code enters the actual candidate runtime artifact.
 return orig
def build_artifact(c,base,fix,out,extract):
 entries=reviewed_inventory(c,base,fix);need(not out.exists() and not extract.exists(),"fresh corrected artifact paths")
 out.mkdir(mode=0o700);archive=out/"source.tar.gz";rows=[];total=0
 readers={"base":a.Blobs(base),"correction":a.Blobs(fix)}
 try:
  with archive.open("xb") as raw,gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0,compresslevel=6) as gz,tarfile.open(fileobj=gz,mode="w|",format=tarfile.PAX_FORMAT) as tf:
   for p,v in sorted(entries.items()):
    data=readers[v["origin"]].get(v["git_blob"]);total+=len(data);need(total<=a.MAX_TOTAL,"corrected archive size bound")
    tf.addfile(a.canonical_info(p,v["mode"],len(data)),io.BytesIO(data));rows.append({"path":p,**v,"size":len(data),"sha256":hashlib.sha256(data).hexdigest()})
 finally:
  for r in readers.values():r.close()
 m={"schema_version":1,"intent":"isolated-growth-correction-rehearsal","source_base":BASE,"correction_commit":CORRECTION,"runtime_overlay_blobs":RUNTIME,"excluded_review_only_blobs":REVIEW_ONLY,"entries":rows,"archive_sha256":a.hashfile(archive)}
 manifest=out/"source-manifest.json";manifest.write_bytes(a.canonical_json(m))
 # Independent complete archive verification: rebuild expected Git inventory and canonical bytes.
 expected=reviewed_inventory(c,base,fix);need(expected==entries,"Git inventory changed")
 extract.mkdir(mode=0o700);sink=a.HashSink()
 with tarfile.open(archive,"r|gz") as tf,gzip.GzipFile(filename="",mode="wb",fileobj=sink,mtime=0,compresslevel=6) as gz,tarfile.open(fileobj=gz,mode="w|",format=tarfile.PAX_FORMAT) as canonical:
  it=iter(tf)
  for row in rows:
   p=row["path"];v=expected[p];a.safe_path(p);member=next(it,None)
   need(member and member.isfile() and member.name==p and member.mode==v["mode"] and member.uid==member.gid==member.mtime==0 and member.size==row["size"],"corrected archive member drift")
   data=tf.extractfile(member).read();need(guard.blob_sha(data)==v["git_blob"] and hashlib.sha256(data).hexdigest()==row["sha256"],"corrected archive blob differs from reviewed Git")
   canonical.addfile(a.canonical_info(p,v["mode"],len(data)),io.BytesIO(data))
   f=extract/p;f.parent.mkdir(parents=True,exist_ok=True);need(f.parent.resolve()==f.parent,"unsafe corrected extraction path")
   fd=os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,v["mode"])
   with os.fdopen(fd,"wb") as h:h.write(data)
  need(next(it,None) is None,"extra corrected archive member")
 need(sink.hexdigest()==m["archive_sha256"],"noncanonical corrected archive")
 proof={"artifact_sha256":m["archive_sha256"],"manifest_sha256":a.hashfile(manifest),"entries":len(rows),"source_bytes":total,"full_git_tree_verified":True,"correction_commit":CORRECTION}
 print("CORRECTED_SOURCE_PROOF "+json.dumps(proof,sort_keys=True),flush=True)
 return proof
def rehearsal(pg,corrected,baseline):
 name="planeta-growth-corrected-synthetic-pg";app="planeta-growth-corrected-synthetic-web";pw="synthetic-only-growth-corrected";dsn="postgresql+psycopg://fixture:"+pw+"@127.0.0.1:5432/growth"
 def run(args,label,timeout=180):return b.run(["docker",*args],label,timeout)
 def clean(n):subprocess.run(["docker","rm","-f",n],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
 def fingerprint():return b.schema_hash(name,"growth")
 def start(image):
  clean(app)
  run(["run","-d","--name",app,"--network","container:"+name,"-e","DATABASE_URL="+dsn,image,"uvicorn","app.main:app","--host","127.0.0.1","--port","8091"],"synthetic_growth_web_start")
  for _ in range(45):
   p=subprocess.run(["docker","exec",app,"python","-c","import json,urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8091/health',timeout=2); assert r.status==200 and json.load(r)['status']=='ok'"],capture_output=True,timeout=5)
   if p.returncode==0:return
   time.sleep(1)
  # Synthetic-only error categories, no raw response bodies.
  log=subprocess.run(["docker","logs","--tail","40",app],capture_output=True,text=True,timeout=10)
  lines=[x[:300] for x in (log.stdout+"\n"+log.stderr).splitlines() if any(q in x.lower() for q in ("error","exception","traceback","failed","permission denied","not found"))]
  print("SYNTHETIC_GROWTH_HEALTH_FAILURE "+json.dumps([x.replace(pw,"<fixture>") for x in lines[-10:]]),flush=True)
  raise guard.Refused("synthetic Growth web health unavailable")
 try:
  run(["run","-d","--name",name,"--network","none","-e","POSTGRES_USER=fixture","-e","POSTGRES_PASSWORD="+pw,"-e","POSTGRES_DB=growth",pg["exact_ref"]],"synthetic_growth_pg_start")
  for _ in range(45):
   p=subprocess.run(["docker","exec",name,"pg_isready","-h","127.0.0.1","-U","fixture","-d","growth"],capture_output=True,timeout=5)
   if p.returncode==0:break
   time.sleep(1)
  else:raise guard.Refused("synthetic PG unavailable")
  need(json.loads(run(["inspect",name],"synthetic_pg_isolation"))[0]["HostConfig"]["NetworkMode"]=="none","network-none PG isolation")
  run(["run","--rm","--network","container:"+name,"-e","DATABASE_URL="+dsn,corrected["image_id"],"alembic","upgrade","head"],"synthetic_corrected_growth_migrate")
  head=run(["exec",name,"psql","-X","-qAt","-U","fixture","-d","growth","-c","SELECT version_num FROM alembic_version"],"synthetic_growth_head").decode().strip()
  need(head=="0021","corrected migration head drift")
  before=fingerprint();need(before==EXPECTED_SCHEMA,"corrected schema differs from independently verified PR729 synthetic schema")
  start(corrected["image_id"]);after=fingerprint();need(after==before,"corrected Growth startup changed schema");clean(app)
  start(baseline["image_id"]);rollback=fingerprint();need(rollback==before,"baseline Growth rollback startup changed schema")
  print("CORRECTED_GROWTH_REHEARSAL "+json.dumps({"network_none":True,"migration_head":head,"schema_sha256":before,"corrected_candidate_health200":True,"baseline_candidate_rollback_health200":True,"schema_unchanged_after_both":True,"actual_production_rollback_proven":False,"worker_or_poller_started":False,"production_access":False}),flush=True)
 finally:clean(app);clean(name)
def main():
 b.runner_guard();p=argparse.ArgumentParser();p.add_argument("--base-repo",required=True,type=pathlib.Path);p.add_argument("--correction-repo",required=True,type=pathlib.Path);p.add_argument("--out",required=True,type=pathlib.Path);x=p.parse_args()
 need(not x.out.exists(),"fresh output required");x.out.mkdir(mode=0o700)
 c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"))
 original=x.out/"baseline-source";ar=x.out/"baseline-artifact";a.make(c,"growth-video-worker",x.base_repo,{},ar);oldproof=a.verify(c,"growth-video-worker",x.base_repo,{},ar/"source.tar.gz",ar/"source-manifest.json",original)
 fixed=x.out/"corrected-source";newproof=build_artifact(c,x.base_repo,x.correction_repo,x.out/"corrected-artifact",fixed)
 pin=json.loads(pathlib.Path(__file__).resolve().with_name("registry-manifests.lock.json").read_text())
 py=b.official_manifest(*b.PYTHON,pin["python"]);pg=b.official_manifest(*b.POSTGRES,pin["postgres"])
 deps=x.out/"growth-deps";apt=x.out/"growth-apt"
 b.wheel_lock(fixed,"growth",py,deps);b.apt_lock(py,apt)
 old=b.build_image("growth",original,oldproof,py,deps,None,apt,x.out/"baseline-build","growth-baseline-rehearsal")
 new=b.build_image("growth",fixed,newproof,py,deps,None,apt,x.out/"corrected-build","growth-corrected-rehearsal")
 rehearsal(pg,new,old)
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("CORRECTED_GROWTH_BLOCKED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception as e:print("CORRECTED_GROWTH_BLOCKED: "+type(e).__name__,file=sys.stderr);sys.exit(2)
