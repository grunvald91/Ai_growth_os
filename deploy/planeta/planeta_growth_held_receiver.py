#!/usr/bin/env python3
"""One-shot nonroot Growth image receiver; no shell, Docker, network or command execution."""
import datetime as dt,hashlib,json,os,pathlib,re,select,stat,sys,time
CONF=pathlib.Path("/etc/planeta-growth-receiver")
DEST=pathlib.Path("/var/lib/planeta-growth-receiver")
FILE="growth-candidate.tar.gz"
MAX_BYTES=2*1024**3
MAX_SEC=20*60
HEX=re.compile(r"[0-9a-f]{64}")
NONCE=re.compile(r"[0-9a-f]{32}")
def need(ok):
    if not ok:raise ValueError("receiver refused")
def unique(pairs):
    d={}
    for k,v in pairs:need(k not in d);d[k]=v
    return d
def stamp(s):
    need(isinstance(s,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",s))
    return dt.datetime.fromisoformat(s.replace("Z","+00:00"))
def read_policy(path,uid,gid):
    need(path.is_absolute() and path.resolve()==path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        s=os.fstat(fd);need(stat.S_ISREG(s.st_mode) and s.st_uid==uid and s.st_gid==gid and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o640 and 0<s.st_size<=4096)
        with os.fdopen(fd,"rb",closefd=False) as f:raw=f.read(4097)
        need(len(raw)==s.st_size);return json.loads(raw,object_pairs_hook=unique)
    finally:os.close(fd)
def verify(p,now):
    need(isinstance(p,dict) and set(p)=={"schema_version","mode","nonce","filename","bytes","sha256","issued_at","expires_at","production_apply"})
    need(type(p["schema_version"]) is int and p["schema_version"]==1 and p["mode"]=="held-growth-image-only" and p["production_apply"] is False and p["filename"]==FILE)
    need(isinstance(p["nonce"],str) and NONCE.fullmatch(p["nonce"]) and set(p["nonce"])!={"0"})
    need(type(p["bytes"]) is int and 0<p["bytes"]<=MAX_BYTES and isinstance(p["sha256"],str) and HEX.fullmatch(p["sha256"]) and set(p["sha256"])!={"0"})
    start,end=stamp(p["issued_at"]),stamp(p["expires_at"]);need(start<=now<end and 0<(end-start).total_seconds()<=MAX_SEC)
    return end
def sync_dir(dfd):os.fsync(dfd)
def receive(p,dest,srcfd,uid,gid,now=None):
    now=now or dt.datetime.now(dt.timezone.utc);end=verify(p,now)
    need(dest.is_absolute() and dest.resolve()==dest)
    dfd=os.open(dest,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        s=os.fstat(dfd);need(s.st_uid==uid and s.st_gid==gid and stat.S_IMODE(s.st_mode)==0o700)
        # No overwrite and one attempt only, even a failed partial stream. Never remove claim.
        for name in (FILE,FILE+".part",p["nonce"]+".claim"):
            try:os.stat(name,dir_fd=dfd,follow_symlinks=False)
            except FileNotFoundError:continue
            raise ValueError("receiver refused")
        claim=os.open(p["nonce"]+".claim",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=dfd)
        with os.fdopen(claim,"wb") as f:f.write(b"claimed\n");f.flush();os.fsync(f.fileno())
        sync_dir(dfd)
        part=FILE+".part";out=os.open(part,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=dfd)
        try:
            digest=hashlib.sha256();left=p["bytes"]
            deadline=time.monotonic()+(end-now).total_seconds()
            with os.fdopen(out,"wb") as f:
                while left:
                    rem=deadline-time.monotonic();need(rem>0)
                    ready,_,_=select.select([srcfd],[],[],rem);need(ready)
                    b=os.read(srcfd,min(1024*1024,left));need(b)
                    f.write(b);digest.update(b);left-=len(b)
                rem=deadline-time.monotonic();need(rem>0)
                ready,_,_=select.select([srcfd],[],[],rem);need(ready and not os.read(srcfd,1))
                need(time.monotonic()<=deadline and digest.hexdigest()==p["sha256"]);f.flush();os.fsync(f.fileno())
            # Link fails if destination exists, unlike rename-overwrite. Both names same directory.
            os.link(part,FILE,src_dir_fd=dfd,dst_dir_fd=dfd,follow_symlinks=False);os.unlink(part,dir_fd=dfd);sync_dir(dfd)
        except Exception:
            try:os.unlink(part,dir_fd=dfd)
            except FileNotFoundError:pass
            raise
        return {"result":"HELD_IMAGE_RECEIVED","nonce":p["nonce"],"bytes":p["bytes"],"sha256":p["sha256"],"production_apply":False}
    finally:os.close(dfd)
def main():
    need(len(sys.argv)==1 and os.geteuid()!=0 and os.getegid()!=0 and not os.environ.get("SSH_ORIGINAL_COMMAND"))
    # Installation root creates config dir; nonroot receiver can read, not modify.
    c=CONF.lstat();need(stat.S_ISDIR(c.st_mode) and c.st_uid==0 and c.st_gid==os.getegid() and stat.S_IMODE(c.st_mode)==0o750)
    for path in (CONF,DEST):
        for parent in path.parents:
            s=parent.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not stat.S_IMODE(s.st_mode)&0o022)
    policy=read_policy(CONF/"policy.json",0,os.getegid())
    result=receive(policy,DEST,0,os.geteuid(),os.getegid())
    print(json.dumps(result,sort_keys=True))
if __name__=="__main__":
    try:main()
    except Exception:print("HELD_IMAGE_RECEIVER_REFUSED",file=sys.stderr);sys.exit(2)
