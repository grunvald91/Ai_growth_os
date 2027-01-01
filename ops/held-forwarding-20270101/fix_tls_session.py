"""Exact generated-only TLS session reuse correction; no old writers or SMTP changes."""
import datetime as dt,hashlib,json,os,stat,subprocess,tempfile,time
from pathlib import Path
import activate as a
BASE=Path(__file__).resolve().parent
BACKUP=Path("/var/backups/mneby-cached-forwarding-20270101T171954Z/session-reuse.original.conf")
def gate():
 p=BASE/"TLS-SESSION-FIX-APPROVED.json";a.require(p.is_file() and not p.is_symlink() and p.stat().st_size<3000,"missing exact TLS repair approval")
 g=json.loads(p.read_text())
 a.require(set(g)=={"schema_version","source","target","approved_at","operator_approved","generated_only","target_restore_receipt_sha256"} and g["schema_version"]==1 and g["source"]==a.SOURCE and g["target"]==a.TARGET and g["operator_approved"] is True and g["generated_only"] is True and g["target_restore_receipt_sha256"]=="e8d1290b7e81d80bd602f68cd76913848fac498bd0389ea23ec481d3f351d01b","exact TLS repair approval mismatch")
 a.require(-30<=(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(g["approved_at"].replace("Z","+00:00"))).total_seconds()<=900,"stale TLS repair approval")
def new_text(old,n):
 needle="proxy_ssl_server_name on; proxy_ssl_name "
 a.require(old.count(needle)==n and "proxy_ssl_session_reuse" not in old,"generated TLS pattern mismatch")
 candidate=old.replace(needle,"proxy_ssl_session_reuse off;\n  "+needle)
 a.require(candidate.count("proxy_ssl_session_reuse off;")==n and candidate.replace("proxy_ssl_session_reuse off;\n  ","")==old,"unexpected generated config diff")
 return candidate
def atomic_replace(text):
 p=a.GENERATED;fd,tmp=tempfile.mkstemp(prefix=".mneby-tls-fix-",dir=p.parent)
 try:
  with os.fdopen(fd,"w") as f:f.write(text);f.flush();os.fsync(f.fileno())
  os.chmod(tmp,0o600);os.replace(tmp,p)
 finally:
  if os.path.exists(tmp):os.unlink(tmp)
def repair():
 os.umask(0o077);gate()
 ips={x.get("local") for i in json.loads(a.call(["/usr/sbin/ip","-j","-4","addr","show"])) for x in i.get("addr_info",[])}
 a.require(os.geteuid()==0 and a.SOURCE in ips,"wrong source host");a.check_writers()
 a.require(a.call(["/usr/bin/systemctl","is-active",a.SMTP_UNIT])=="active","existing SMTP bridge not active")
 g=a.load_gate(BASE/"ACTIVATION-APPROVED.json")
 p=a.GENERATED;st=p.lstat();a.require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not p.is_symlink(),"unexpected generated file")
 old=p.read_text();a.require(old==a.render(g),"generated config changed from reviewed exact render")
 candidate=new_text(old,len(g["hosts"]))
 a.require(BACKUP.parent.is_dir() and not BACKUP.exists() and not BACKUP.is_symlink(),"unexpected repair backup")
 with BACKUP.open("x") as f:f.write(old);f.flush();os.fsync(f.fileno())
 changed=False
 try:
  atomic_replace(candidate);changed=True;a.nginx_test()
  a.call(["/usr/bin/systemctl","reload","nginx"])
  for row in g["hosts"]:a.wait_exact_probe(lambda row=row:a.http_probe(row,a.SOURCE))
  # Repeat all exact routes twice, no status or certificate relaxation.
  for _ in range(2):
   for row in g["hosts"]:a.http_probe(row,a.SOURCE)
  a.check_writers();a.require(a.call(["/usr/bin/systemctl","is-active",a.SMTP_UNIT])=="active","SMTP bridge changed")
 except BaseException:
  if changed:atomic_replace(old);a.nginx_test();a.call(["/usr/bin/systemctl","reload","nginx"])
  raise
 print(json.dumps({"source":a.SOURCE,"target":a.TARGET,"generated_tls_session_reuse_disabled":len(g["hosts"]),"exact_routes_repeated":len(g["hosts"])*3,"old_writers_held":True,"smtp_bridge_unchanged":True,"rollback_backup_sha256":hashlib.sha256(old.encode()).hexdigest(),"new_generated_sha256":hashlib.sha256(candidate.encode()).hexdigest(),"dns_changed":False},sort_keys=True))
if __name__=="__main__":
 try:repair()
 except a.GuardError as e:print("TLS_SESSION_FIX_BLOCKED guard="+str(e));raise SystemExit(2)
 except Exception as e:print("TLS_SESSION_FIX_BLOCKED category="+type(e).__name__);raise SystemExit(2)
