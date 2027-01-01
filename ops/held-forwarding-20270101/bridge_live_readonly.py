import json,os,re,subprocess,time
from pathlib import Path
import activate as a
g=a.load_gate(Path(__file__).with_name("ACTIVATION-APPROVED.json"))
out={"source":a.SOURCE,"target":a.TARGET,"read_only":True}
def check(fn):
 try:fn();return True
 except Exception:return False
out["writer_hold"]=check(a.check_writers)
out["generated_exists"]=a.GENERATED.is_file()
out["generated_matches_reviewed_render"]=a.GENERATED.is_file() and a.GENERATED.read_text()==a.render(g)
out["nginx_syntax"]=check(a.nginx_test)
out["smtp_bridge_active"]=subprocess.run(["/usr/bin/systemctl","is-active",a.SMTP_UNIT],capture_output=True,text=True,timeout=10).stdout.strip()=="active"
out["proxy_env_key_names"]=[k for k in os.environ if k.lower() in {"http_proxy","https_proxy","all_proxy","no_proxy"}]
out["local_no_proxy_https"]={}
for row in g["hosts"]:
 h=row["hostname"];path=row["probe_path"]
 r=subprocess.run(["/usr/bin/curl","--noproxy","*","--silent","--show-error","--output","/dev/null","--write-out","%{http_code}","--connect-timeout","5","--max-time","15","--resolve",h+":443:"+a.SOURCE,"https://"+h+path],capture_output=True,text=True,timeout=20)
 out["local_no_proxy_https"][h]={"status":r.stdout.strip(),"tls_verified":r.returncode==0}
r=subprocess.run(["/usr/sbin/nginx","-T"],capture_output=True,text=True,timeout=20)
conf=None;names={h:[] for h in [x["hostname"] for x in g["hosts"]]}
for line in r.stdout.splitlines():
 if line.startswith("# configuration file "):conf=line[len("# configuration file "):].rstrip(":")
 if re.search(r"\bserver_name\s+",line):
  for h in names:
   if re.search(r"(?<![A-Za-z0-9_.-])"+re.escape(h)+r"(?![A-Za-z0-9_.-])",line):
    names[h].append("generated" if conf==str(a.GENERATED) else "other")
out["nginx_active_server_name_sources"]=names
out["nginx_process_states"]=[]
p=subprocess.run(["/usr/bin/ps","-C","nginx","-o","etimes=,comm=,args="],capture_output=True,text=True,timeout=10)
out["nginx_process_counts"]={"master":0,"worker":0,"shutting_down":0,"other":0}
for l in p.stdout.splitlines():
 k="shutting_down" if "shutting down" in l else "master" if "master process" in l else "worker" if "worker process" in l else "other"
 out["nginx_process_counts"][k]+=1
# Only count fixed error classes, never output raw log data or client identifiers.
categories={"connection_refused":"connect() failed","upstream_tls_verify":"upstream SSL certificate verify error","upstream_tls_handshake":"SSL_do_handshake() failed","upstream_timeout":"upstream timed out","upstream_closed":"upstream prematurely closed","no_live_upstreams":"no live upstreams","upstream_name_mismatch":"upstream SSL certificate does not match"}
counts={k:0 for k in categories}
for path in Path("/var/log/nginx").glob("*error*.log"):
 if not path.is_file() or path.is_symlink():continue
 try:
  with path.open("rb") as f:
   f.seek(max(0,path.stat().st_size-1024*1024));lines=f.read().decode(errors="replace").splitlines()
  for line in lines[-1000:]:
   if line[:10]!="2027/01/01":continue
   for k,v in categories.items():
    if v in line:counts[k]+=1
 except OSError:pass
out["recent_nginx_error_categories"]=counts
print(json.dumps(out,sort_keys=True))
