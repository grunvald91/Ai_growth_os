#!/usr/bin/env python3
"""Deterministic source artifact from immutable Git trees only; no working-tree bytes."""
import argparse, gzip, hashlib, io, json, os, pathlib, re, subprocess, sys, tarfile
import planeta_servgo_release_guard as guard
MAX_FILES=50000
MAX_FILE=128*1024*1024
MAX_TOTAL=2*1024*1024*1024
def need(ok,label):guard.need(ok,label)
def git(repo,*args):
 try:
  return subprocess.check_output(["git","--no-replace-objects","-C",str(repo),*args],stderr=subprocess.DEVNULL,timeout=60)
 except Exception:raise guard.Refused("pinned Git object unavailable") from None
def safe_path(p):
 q=pathlib.PurePosixPath(p)
 need(p and not q.is_absolute() and str(q)==p and all(x not in (".","..",".git","") for x in q.parts) and "\\" not in p and not any(ord(x)<32 or ord(x)==127 for x in p),"unsafe tracked path")
def tree(repo,commit):
 need(guard.pinned_digest(commit,guard.GIT),"immutable commit required")
 need(git(repo,"rev-parse",commit+"^{commit}").decode().strip()==commit,"commit mismatch")
 out={}
 for row in git(repo,"ls-tree","-r","-z","--full-tree",commit).split(b"\0"):
  if not row:continue
  meta,raw=row.split(b"\t",1);mode,typ,sha=meta.decode().split();p=raw.decode("utf-8")
  safe_path(p);need(typ=="blob" and mode in ("100644","100755") and guard.pinned_digest(sha,guard.GIT),"nonregular Git entry requires independent review")
  need(p not in out,"duplicate Git path");out[p]={"mode":int(mode[-3:],8),"git_blob":sha}
 need(0<len(out)<=MAX_FILES,"tracked file count bound")
 return out
def inventory(c,service,base_repo,overlay_repos):
 guard.verify_contract(c);need(service in guard.RELEASE_ELIGIBLE,"unknown or held service")
 expected=c["services"][service]["overlays"];need(set(overlay_repos)==set(expected),"overlay repository set drift")
 base=c["source"]["base_commit"]
 entries={p:{**v,"origin":"base"} for p,v in tree(base_repo,base).items()}
 for name in expected:
  o=c["source"]["overlays"][name];t=tree(overlay_repos[name],o["head"])
  for p,sha in o["files"].items():
   need(p in t and t[p]["git_blob"]==sha,"overlay Git tree/blob mismatch")
   entries[p]={**t[p],"origin":name}
 return entries
class Blobs:
 def __init__(self,repo):
  self.p=subprocess.Popen(["git","--no-replace-objects","-C",str(repo),"cat-file","--batch"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
 def get(self,sha):
  self.p.stdin.write(sha.encode()+b"\n");self.p.stdin.flush()
  h=self.p.stdout.readline().strip().split()
  need(len(h)==3 and h[0].decode()==sha and h[1]==b"blob" and h[2].isdigit(),"Git blob unavailable")
  n=int(h[2]);need(n<=MAX_FILE,"tracked file size bound")
  b=self.p.stdout.read(n);need(len(b)==n and self.p.stdout.read(1)==b"\n" and guard.blob_sha(b)==sha,"Git blob integrity")
  return b
 def close(self):
  self.p.stdin.close();self.p.stdout.close();self.p.wait(timeout=10)
class HashSink:
 def __init__(self):self.h=hashlib.sha256();self.n=0
 def write(self,b):self.h.update(b);self.n+=len(b);return len(b)
 def flush(self):pass
 def tell(self):return self.n
 def hexdigest(self):return self.h.hexdigest()
def canonical_info(path,mode,size):
 info=tarfile.TarInfo(path);info.size=size;info.mode=mode;info.uid=info.gid=0;info.uname=info.gname="";info.mtime=0
 return info
def canonical_json(x):return (json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=False)+"\n").encode()
def hashfile(p):
 h=hashlib.sha256()
 with p.open("rb") as f:
  for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
 return h.hexdigest()
def make(c,service,base_repo,overlay_repos,out):
 entries=inventory(c,service,base_repo,overlay_repos)
 need(not out.exists() and out.parent.is_dir() and out.parent.resolve()==out.parent,"artifact output must be new regular directory")
 out.mkdir(mode=0o700)
 archive=out/"source.tar.gz";manifest=out/"source-manifest.json"
 readers={n:Blobs(r) for n,r in {"base":base_repo,**overlay_repos}.items()};total=0;rows=[]
 try:
  with archive.open("xb") as raw,gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0,compresslevel=6) as gz,tarfile.open(fileobj=gz,mode="w|",format=tarfile.PAX_FORMAT) as tf:
   for p,v in sorted(entries.items()):
    b=readers[v["origin"]].get(v["git_blob"]);total+=len(b);need(total<=MAX_TOTAL,"source size bound")
    info=canonical_info(p,v["mode"],len(b))
    tf.addfile(info,io.BytesIO(b));rows.append({"path":p,**v,"size":len(b),"sha256":hashlib.sha256(b).hexdigest()})
 finally:
  for r in readers.values():r.close()
 m={"schema_version":1,"service":service,"source_base":c["source"]["base_commit"],"overlays":c["services"][service]["overlays"],"entries":rows,"archive_sha256":hashfile(archive)}
 manifest.write_bytes(canonical_json(m))
 return {"artifact_sha256":m["archive_sha256"],"manifest_sha256":hashfile(manifest),"entries":len(rows),"source_bytes":total}
def verify(c,service,base_repo,overlay_repos,archive,manifest,extract=None):
 entries=inventory(c,service,base_repo,overlay_repos)
 need(archive.is_file() and not archive.is_symlink() and manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size<=32*1024*1024,"unsafe artifact input")
 raw=manifest.read_bytes();m=json.loads(raw,object_pairs_hook=guard.unique_object);need(raw==canonical_json(m),"noncanonical manifest")
 guard.keys(m,{"schema_version","service","source_base","overlays","entries","archive_sha256"},"manifest fields")
 need(m["schema_version"]==1 and m["service"]==service and m["source_base"]==c["source"]["base_commit"] and m["overlays"]==c["services"][service]["overlays"],"manifest scope drift")
 need(hashfile(archive)==m["archive_sha256"],"archive hash drift")
 rows=m["entries"];need(isinstance(rows,list) and len(rows)==len(entries),"manifest inventory drift")
 need([r.get("path") for r in rows]==sorted(entries),"manifest exact sorted paths drift")
 if extract is not None:
  need(not extract.exists() and extract.parent.is_dir() and extract.parent.resolve()==extract.parent,"extract must be fresh regular directory")
  extract.mkdir(mode=0o700)
 total=0;sink=HashSink()
 with tarfile.open(archive,"r|gz") as tf,gzip.GzipFile(filename="",mode="wb",fileobj=sink,mtime=0,compresslevel=6) as gz,tarfile.open(fileobj=gz,mode="w|",format=tarfile.PAX_FORMAT) as canonical:
  it=iter(tf)
  for row in rows:
   p=row["path"];safe_path(p);v=entries[p]
   guard.keys(row,{"path","mode","git_blob","origin","size","sha256"},"entry fields")
   need(all(row[k]==v[k] for k in v),"manifest differs from trusted Git tree")
   member=next(it,None);need(member is not None and member.name==p and member.isfile() and member.mode==v["mode"] and member.mtime==0 and member.uid==0 and member.gid==0 and type(row["size"]) is int and member.size==row["size"] and 0<=member.size<=MAX_FILE,"archive member metadata drift")
   b=tf.extractfile(member).read();total+=len(b);need(total<=MAX_TOTAL and len(b)==row["size"] and guard.blob_sha(b)==v["git_blob"] and hashlib.sha256(b).hexdigest()==row["sha256"],"archive member differs from trusted Git blob")
   canonical.addfile(canonical_info(p,v["mode"],len(b)),io.BytesIO(b))
   if extract is not None:
    f=extract/p;f.parent.mkdir(parents=True,exist_ok=True);need(f.parent.resolve()==f.parent,"unsafe extraction parent")
    fd=os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,v["mode"])
    with os.fdopen(fd,"wb") as out:out.write(b)
  need(next(it,None) is None,"extra archive members")
 need(sink.hexdigest()==m["archive_sha256"],"noncanonical archive bytes or hidden trailing content")
 return {"artifact_sha256":m["archive_sha256"],"manifest_sha256":hashfile(manifest),"entries":len(rows),"source_bytes":total,"full_git_tree_verified":True}
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument("mode",choices=("make","verify"));p.add_argument("--service",required=True);p.add_argument("--base-repo",required=True,type=pathlib.Path);p.add_argument("--overlay-repo",action="append",default=[]);p.add_argument("--out",type=pathlib.Path,required=True);p.add_argument("--extract",type=pathlib.Path)
 a=p.parse_args();c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"))
 overlays={}
 for value in a.overlay_repo:
  k,sep,v=value.partition("=");need(sep and k not in overlays,"overlay input format");overlays[k]=pathlib.Path(v)
 if a.mode=="make":need(a.extract is None,"make does not extract");r=make(c,a.service,a.base_repo,overlays,a.out)
 else:r=verify(c,a.service,a.base_repo,overlays,a.out/"source.tar.gz",a.out/"source-manifest.json",a.extract)
 print(json.dumps(r,sort_keys=True))
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("PLANETA_ARTIFACT_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception:print("PLANETA_ARTIFACT_REFUSED: invalid artifact",file=sys.stderr);sys.exit(2)
