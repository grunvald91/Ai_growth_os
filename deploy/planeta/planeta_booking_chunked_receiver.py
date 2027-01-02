#!/usr/bin/env python3
"""Held Booking v2 bounded chunk receiver. No shell, Docker, network or command execution."""
import datetime as dt,fcntl,hashlib,json,os,pathlib,re,select,stat,sys,time
CONF=pathlib.Path("/etc/planeta-booking-receiver-v2")
DEST=pathlib.Path("/var/lib/planeta-booking-receiver-v2")
FILE="booking-candidate.tar.gz"
CHUNK_BYTES=16*1024**2
MAX_BYTES=2*1024**3
MAX_SEC=45*60
DISK_RESERVE=1024**3
HEX=re.compile(r"[0-9a-f]{64}")
NONCE=re.compile(r"[0-9a-f]{32}")
HEADER=re.compile(rb"BOOKING2 ([a-f0-9]{32}) (PUT|STATUS|FINALIZE) ([0-9]{4})\n")
class Refused(ValueError):pass
class Retry(Exception):pass
def need(ok):
    if not ok:raise Refused("receiver refused")
def unique(pairs):
    d={}
    for k,v in pairs:need(k not in d);d[k]=v
    return d
def canon(p):return json.dumps(p,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()
def sha(data):return hashlib.sha256(data).hexdigest()
def stamp(s):
    need(isinstance(s,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",s))
    return dt.datetime.fromisoformat(s.replace("Z","+00:00"))
def read_policy(path,uid,gid):
    need(path.is_absolute() and path.resolve()==path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_gid==gid and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o640 and 0<st.st_size<=65536)
        with os.fdopen(fd,"rb",closefd=False) as f:raw=f.read(65537)
        need(len(raw)==st.st_size);return json.loads(raw,object_pairs_hook=unique)
    finally:os.close(fd)
def valid_hash(s):return isinstance(s,str) and HEX.fullmatch(s) and set(s)!={"0"}
def verify(p,now):
    need(isinstance(p,dict) and set(p)=={"schema_version","mode","nonce","filename","bytes","sha256","chunk_bytes","chunks","issued_at","expires_at","production_apply"})
    need(type(p["schema_version"]) is int and p["schema_version"]==2 and p["mode"]=="held-booking-chunked-image-only" and p["production_apply"] is False and p["filename"]==FILE)
    need(isinstance(p["nonce"],str) and NONCE.fullmatch(p["nonce"]) and set(p["nonce"])!={"0"})
    need(type(p["bytes"]) is int and 0<p["bytes"]<=MAX_BYTES and valid_hash(p["sha256"]) and type(p["chunk_bytes"]) is int and p["chunk_bytes"]==CHUNK_BYTES)
    rows=p["chunks"];need(isinstance(rows,list) and len(rows)==(p["bytes"]+CHUNK_BYTES-1)//CHUNK_BYTES and 0<len(rows)<=128)
    for i,row in enumerate(rows):
        need(isinstance(row,dict) and set(row)=={"index","bytes","sha256"} and type(row["index"]) is int and row["index"]==i and type(row["bytes"]) is int and row["bytes"]==min(CHUNK_BYTES,p["bytes"]-i*CHUNK_BYTES) and valid_hash(row["sha256"]))
    start,end=stamp(p["issued_at"]),stamp(p["expires_at"]);need(start<=now<end and 0<(end-start).total_seconds()<=MAX_SEC)
    return end
def read_wait(fd,n,deadline):
    rem=deadline-time.monotonic()
    if rem<=0:raise Retry()
    ready,_,_=select.select([fd],[],[],rem)
    if not ready:raise Retry()
    return os.read(fd,n)
def read_header(fd,deadline):
    out=bytearray()
    while len(out)<80:
        b=read_wait(fd,1,deadline)
        if not b:raise Retry()
        out+=b
        if b==b"\n":break
    m=HEADER.fullmatch(out);need(m)
    return m.group(1).decode(),m.group(2).decode(),int(m.group(3))
def eof(fd,deadline):
    need(not read_wait(fd,1,deadline))
def safe_stat(dfd,name,uid,gid):
    try:st=os.stat(name,dir_fd=dfd,follow_symlinks=False)
    except FileNotFoundError:return None
    need(stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_gid==gid and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600)
    return st
def open_read(dfd,name,uid,gid):
    expected=safe_stat(dfd,name,uid,gid);need(expected)
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=dfd)
    st=os.fstat(fd)
    try:need((st.st_dev,st.st_ino,st.st_size)==(expected.st_dev,expected.st_ino,expected.st_size))
    except Exception:os.close(fd);raise
    return os.fdopen(fd,"rb")
def exists_exact(dfd,name,row,uid,gid):
    st=safe_stat(dfd,name,uid,gid)
    if st is None:return False
    need(st.st_size==row["bytes"])
    h=hashlib.sha256()
    with open_read(dfd,name,uid,gid) as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    need(h.hexdigest()==row["sha256"]);return True
def fresh(dfd,name):
    return os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=dfd)
def publish(dfd,part,name):
    os.link(part,name,src_dir_fd=dfd,dst_dir_fd=dfd,follow_symlinks=False)
    os.unlink(part,dir_fd=dfd);os.fsync(dfd)
def remove_part(dfd,name,uid,gid):
    # Exact incomplete private file only, under exclusive policy lock. Never remove verified chunks/final.
    if safe_stat(dfd,name,uid,gid):os.unlink(name,dir_fd=dfd);os.fsync(dfd)
def require_space(dfd,needed):
    fs=os.fstatvfs(dfd);need(fs.f_bavail*fs.f_frsize>=needed+DISK_RESERVE)
def claim(dfd,p,uid,gid):
    name="transfer.claim";payload=sha(canon(p)).encode()+b"\n"
    if safe_stat(dfd,name,uid,gid) is None:
        require_space(dfd,2*p["bytes"])
        with os.fdopen(fresh(dfd,name),"wb") as f:f.write(payload);f.flush();os.fsync(f.fileno())
        os.fsync(dfd)
    else:
        with open_read(dfd,name,uid,gid) as f:need(f.read(66)==payload)
def bounded_attempt(dfd,op,index,uid,gid):
    cap={"PUT":8,"STATUS":16,"FINALIZE":4}[op]
    for i in range(cap):
        name=f"attempt-{op.lower()}-{index:04d}-{i:02d}"
        if safe_stat(dfd,name,uid,gid) is not None:continue
        with os.fdopen(fresh(dfd,name),"wb") as f:f.write(b"attempt\n");f.flush();os.fsync(f.fileno())
        os.fsync(dfd);return
    raise Refused("receiver attempt cap")
def chunkname(i):return f"chunk-{i:04d}.bin"
def receipt(p,row,present=True):
    return {"result":"HELD_CHUNK_PRESENT" if present else "HELD_CHUNK_MISSING","nonce":p["nonce"],"index":row["index"],"bytes":row["bytes"],"sha256":row["sha256"],"production_apply":False}
def put(dfd,p,row,src,uid,gid,deadline):
    name=chunkname(row["index"]);part=name+".part"
    present=exists_exact(dfd,name,row,uid,gid)
    remove_part(dfd,part,uid,gid)
    out=None
    try:
        if not present:
            require_space(dfd,row["bytes"]);out=os.fdopen(fresh(dfd,part),"wb")
        left=row["bytes"];h=hashlib.sha256()
        while left:
            b=read_wait(src,min(1024*1024,left),deadline)
            if not b:raise Retry()
            left-=len(b);h.update(b)
            if out:out.write(b)
        eof(src,deadline);need(time.monotonic()<=deadline and h.hexdigest()==row["sha256"])
        if out:
            out.flush();os.fsync(out.fileno());out.close();out=None
            publish(dfd,part,name)
        return receipt(p,row)
    except Exception:
        if out:out.close()
        remove_part(dfd,part,uid,gid)
        raise
def finalize(dfd,p,uid,gid,deadline):
    row={"bytes":p["bytes"],"sha256":p["sha256"]}
    final={"result":"HELD_IMAGE_RECEIVED","nonce":p["nonce"],"bytes":p["bytes"],"sha256":p["sha256"],"production_apply":False}
    if exists_exact(dfd,FILE,row,uid,gid):need(time.monotonic()<=deadline);return final
    part=FILE+".part";remove_part(dfd,part,uid,gid)
    require_space(dfd,p["bytes"])
    try:
        h=hashlib.sha256();total=0
        with os.fdopen(fresh(dfd,part),"wb") as out:
            for r in p["chunks"]:
                name=chunkname(r["index"]);need(exists_exact(dfd,name,r,uid,gid))
                with open_read(dfd,name,uid,gid) as f:
                    for b in iter(lambda:f.read(1024*1024),b""):
                        need(time.monotonic()<=deadline);h.update(b);out.write(b);total+=len(b)
            need(total==p["bytes"] and h.hexdigest()==p["sha256"] and time.monotonic()<=deadline)
            out.flush();os.fsync(out.fileno())
        publish(dfd,part,FILE);return final
    except Exception:
        remove_part(dfd,part,uid,gid);raise
def receive(p,dest,srcfd,uid,gid,now=None):
    now=now or dt.datetime.now(dt.timezone.utc);end=verify(p,now)
    deadline=time.monotonic()+(end-now).total_seconds()
    # Header read only before locking/claim; invalid requests never create transfer files.
    nonce,op,index=read_header(srcfd,min(deadline,time.monotonic()+10))
    need(nonce==p["nonce"] and (index<len(p["chunks"]) if op!="FINALIZE" else index==0))
    need(dest.is_absolute() and dest.resolve()==dest)
    dfd=os.open(dest,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        s=os.fstat(dfd);need(s.st_uid==uid and s.st_gid==gid and stat.S_IMODE(s.st_mode)==0o700)
        lf=os.open("transfer.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,0o600,dir_fd=dfd)
        try:
            st=os.fstat(lf);need(stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_gid==gid and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600)
            try:fcntl.flock(lf,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise Retry() from None
            claim(dfd,p,uid,gid)
            need(op=="FINALIZE" or safe_stat(dfd,FILE,uid,gid) is None)
            bounded_attempt(dfd,op,index,uid,gid)
            if op=="FINALIZE":
                eof(srcfd,deadline);return finalize(dfd,p,uid,gid,deadline)
            row=p["chunks"][index]
            if op=="STATUS":
                eof(srcfd,deadline);return receipt(p,row,exists_exact(dfd,chunkname(index),row,uid,gid))
            return put(dfd,p,row,srcfd,uid,gid,deadline)
        finally:os.close(lf)
    finally:os.close(dfd)
def main():
    need(len(sys.argv)==1 and os.geteuid()!=0 and os.getegid()!=0 and not os.environ.get("SSH_ORIGINAL_COMMAND"))
    c=CONF.lstat();need(stat.S_ISDIR(c.st_mode) and c.st_uid==0 and c.st_gid==os.getegid() and stat.S_IMODE(c.st_mode)==0o750)
    for path in (CONF,DEST):
        for parent in path.parents:
            s=parent.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not stat.S_IMODE(s.st_mode)&0o022)
    policy=read_policy(CONF/"policy.json",0,os.getegid())
    print(json.dumps(receive(policy,DEST,0,os.geteuid(),os.getegid()),sort_keys=True))
if __name__=="__main__":
    try:main()
    except Retry:print('{"result":"HELD_CHUNK_RETRYABLE","production_apply":false}');sys.exit(75)
    except Exception:print("HELD_IMAGE_RECEIVER_REFUSED",file=sys.stderr);sys.exit(2)
