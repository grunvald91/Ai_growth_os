import json,subprocess,hashlib,socket
from pathlib import Path
def call(args,timeout=20):
 r=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
 return r.returncode,r.stdout.strip()
p=Path("/var/backups/mnebyvpn-sealed/servgo155-quiesce-20270101T161324Z/state.json")
assert p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()=="068755f255c3126e15857569c24cdd6f854857e80c830e6f1fa832fa1ca51195"
pre=json.loads(p.read_text())
out={"source":"servgo155","readonly":True,"hold_marker_absent":not Path("/var/lib/mneby-migration/servgo155-writer-hold").exists(),"unit_states":{},"containers":{},"https":{},"ports":{}}
for u,v in pre["units"].items():
 if v["active"]=="active":out["unit_states"][u]=call(["/usr/bin/systemctl","is-active",u])[1]
for n,v in pre["containers"].items():
 rc,val=call(["/usr/bin/docker","inspect","--format","{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}",n])
 out["containers"][n]={"status":val if rc==0 else "unverified","expected_running":v["running"],"expected_restart":v["restart"]}
for host,path in (("servgo.ru","/"),("servgo.ru","/booking/"),("growth.servgo.ru","/login"),("mail.servgo.ru","/"),("promo.servgo.ru","/")):
 rc,v=call(["/usr/bin/curl","--silent","--show-error","--max-time","12","--resolve",host+":443:155.212.162.47","-o","/dev/null","-w","%{http_code}","https://"+host+path])
 out["https"][host+path]={"status":v,"tls_ok":rc==0}
for port in (25,465,587,993,8000,8080,8091):
 with socket.socket() as sock:
  sock.settimeout(2);out["ports"][str(port)]=sock.connect_ex(("127.0.0.1",port))==0
out["gid_masked"]=call(["/usr/bin/systemctl","is-enabled","sochi-concierge.service"])[1]=="masked"
out["selected_units"]={}
for u in ("booking-bot.service","booking-web-api.service","servgo-mail-worker.service","servgo-promo-web.service","booking-bot-relay89.service"):
 rc,v=call(["/usr/bin/systemctl","show",u,"--property=ActiveState,SubState,Result,ExecMainStatus,MainPID,NRestarts"])
 out["selected_units"][u]={k:v for k,v in (line.split("=",1) for line in v.splitlines() if "=" in line)}
# Only TCP port numbers, no process arguments or addresses.
rc,v=call(["/usr/bin/ss","-ltnH"])
out["listener_ports"]=sorted({line.split()[3].rsplit(":",1)[-1] for line in v.splitlines() if len(line.split())>=4})
for host,path in (("growth.servgo.ru","/"),("growth.servgo.ru","/auth/login"),("mail.servgo.ru","/login"),("promo.servgo.ru","/")):
 rc,v=call(["/usr/bin/curl","--silent","--show-error","--max-time","12","--resolve",host+":443:155.212.162.47","-o","/dev/null","-w","%{http_code}","https://"+host+path])
 out["https"][host+path]={"status":v,"tls_ok":rc==0}
print(json.dumps(out,sort_keys=True))
