#!/usr/bin/env python3
"""One fixed unprivileged held request gateway, no shell or command forwarding."""
import json,os,pathlib,select,socket,stat,struct,sys,time
SOCKET=pathlib.Path("/run/planeta-cd-held/observe.sock")
MAX=65536
def require(ok):
    if not ok:raise ValueError("held gateway refused")
def read_input(fd,deadline):
    out=bytearray()
    while True:
        remain=deadline-time.monotonic();require(remain>0)
        ready,_,_=select.select([fd],[],[],remain);require(ready)
        chunk=os.read(fd,MAX+1-len(out))
        if not chunk:break
        out.extend(chunk);require(len(out)<=MAX)
    require(out);return bytes(out)
def read_exact(conn,n,deadline):
    out=bytearray()
    while len(out)<n:
        rem=deadline-time.monotonic();require(rem>0);conn.settimeout(rem)
        b=conn.recv(n-len(out));require(b);out.extend(b)
    return bytes(out)
def main():
    require(len(sys.argv)==1 and os.geteuid()!=0 and os.getegid()!=0 and not os.environ.get("SSH_ORIGINAL_COMMAND"))
    # Parent is not writable by gateway; socket must be root-owned exact dedicated group.
    d=SOCKET.parent.lstat();s=SOCKET.lstat()
    require(stat.S_ISDIR(d.st_mode) and d.st_uid==0 and d.st_gid==os.getegid() and stat.S_IMODE(d.st_mode)==0o750)
    require(stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and s.st_gid==os.getegid() and stat.S_IMODE(s.st_mode)==0o660)
    raw=read_input(0,time.monotonic()+5)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(5);conn.connect(str(SOCKET))
        _,uid,gid=struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")));require(uid==0 and gid==0)
        conn.sendall(struct.pack("!I",len(raw))+raw);conn.shutdown(socket.SHUT_WR)
        deadline=time.monotonic()+180
        n=struct.unpack("!I",read_exact(conn,4,deadline))[0];require(0<n<=4096)
        body=read_exact(conn,n,deadline)
        result=json.loads(body)
        require(result.get("production_apply") is False and result.get("live_release_authorized") is False and result.get("result") in ("HELD_METADATA_VERIFIED","HELD_REFUSED"))
        sys.stdout.buffer.write(body+b"\n")
        return 0 if result["result"]=="HELD_METADATA_VERIFIED" else 2
if __name__=="__main__":
    try:sys.exit(main())
    except Exception:print("HELD_GATEWAY_REFUSED",file=sys.stderr);sys.exit(2)
