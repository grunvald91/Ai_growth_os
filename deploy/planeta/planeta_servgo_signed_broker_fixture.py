#!/usr/bin/env python3
"""Disposable AF_UNIX broker boundary fixture; no service/account/socket installation."""
import json,os,pathlib,socket,stat,struct,time
import planeta_servgo_signed_gate as gate
import planeta_servgo_release_guard as guard
MAX_RESPONSE=128*1024
def need(x,label):guard.need(x,label)
def read_exact(conn,count,deadline):
 need(0<=count<=gate.MAX_ENVELOPE,"bounded broker frame size")
 data=bytearray()
 while len(data)<count:
  remaining=deadline-time.monotonic();need(remaining>0,"broker input deadline")
  conn.settimeout(remaining)
  try:b=conn.recv(count-len(data))
  except (TimeoutError,OSError):raise guard.Refused("broker input deadline or disconnected") from None
  need(bool(b),"truncated broker frame");data.extend(b)
 return bytes(data)
def respond(conn,result):
 body=gate.canonical(result);need(len(body)<=MAX_RESPONSE,"broker response too large")
 try:conn.sendall(struct.pack("!I",len(body))+body)
 except OSError:pass
def serve_one_fixture(root,contract,expected_uid,expected_gid,health_pass,timeout=3):
 gate.forbid_live_host();gate.private_dir(root)
 need(type(expected_uid) is int and expected_uid>=0 and type(expected_gid) is int and expected_gid>=0,"invalid synthetic peer identity")
 need(0<timeout<=5,"bounded fixture deadline")
 path=root/"synthetic-broker.sock";need(not path.exists() and not path.is_symlink(),"fixture socket path already exists")
 with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as server:
  server.bind(str(path));os.chmod(path,0o600);st=path.lstat();need(stat.S_ISSOCK(st.st_mode) and st.st_uid==os.geteuid(),"unsafe fixture socket")
  try:
   server.listen(1);server.settimeout(timeout)
   conn,_=server.accept()
   with conn:
    try:
     raw=conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i"))
     pid,uid,gid=struct.unpack("3i",raw)
     need(pid>0 and uid==expected_uid and gid==expected_gid,"broker peer credentials refused")
     deadline=time.monotonic()+timeout
     size=struct.unpack("!I",read_exact(conn,4,deadline))[0]
     need(0<size<=gate.MAX_ENVELOPE,"broker frame too large")
     body=read_exact(conn,size,deadline)
     remaining=deadline-time.monotonic();need(remaining>0,"broker input deadline");conn.settimeout(remaining)
     try:trailing=conn.recv(1)
     except (TimeoutError,OSError):raise guard.Refused("broker input not terminated") from None
     need(trailing==b"","unexpected trailing broker input")
     pub=gate.safe_read(root/"signer.pub",4096);policy=gate.safe_read(root/"policy.json")
     t,m,q=gate.validate_bound_inputs(root,contract,pub,policy,body,gate.now_utc())
     result=gate.claim_and_rehearse(root,t,m,q,health_pass)
     result.update(peer_credentials_verified=True,broker_fixture_only=True,installed_service=False)
    except guard.Refused as e:result={"result":"BROKER_FIXTURE_REFUSED","reason":str(e),"production_apply":False,"actual_commands_executed":0}
    except Exception:result={"result":"BROKER_FIXTURE_REFUSED","reason":"invalid or unsafe fixture request","production_apply":False,"actual_commands_executed":0}
    respond(conn,result)
    return result
  finally:
   if path.exists() and not path.is_symlink():
    end=path.lstat()
    if stat.S_ISSOCK(end.st_mode) and (end.st_dev,end.st_ino)==(st.st_dev,st.st_ino):path.unlink()
