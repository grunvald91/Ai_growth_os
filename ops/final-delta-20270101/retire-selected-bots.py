import json,re,subprocess
from pathlib import Path
def run(*a):return subprocess.run(a,check=True,capture_output=True,text=True,timeout=45).stdout.strip()
ip=json.loads(run("/usr/sbin/ip","-j","-4","addr","show"));assert "155.212.162.47" in {a.get("local") for i in ip for a in i.get("addr_info",[])}
# Both exact identities independently confirmed against trusted source; no web listener.
name="elitlesbot_app";obj=json.loads(run("/usr/bin/docker","inspect",name))[0];cfg=obj["Config"];labels=cfg.get("Labels") or {}
assert cfg["Image"]=="elitlesbot-bot" and labels.get("com.docker.compose.service")=="bot" and not (obj.get("NetworkSettings",{}).get("Ports") or {})
assert run("/usr/bin/docker","inspect","--format","{{.State.Running}}","elitlesbot_db")=="true"
subprocess.run(["/usr/bin/docker","update","--restart=no",name],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
subprocess.run(["/usr/bin/docker","stop","--time","20",name],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=35)
assert run("/usr/bin/docker","inspect","--format","{{.State.Running}}",name)=="false"
assert run("/usr/bin/docker","inspect","--format","{{.HostConfig.RestartPolicy.Name}}",name)=="no"
assert run("/usr/bin/docker","inspect","--format","{{.State.Running}}","elitlesbot_db")=="true"
unit="sochi-concierge.service"
assert run("/usr/bin/systemctl","show","-p","WorkingDirectory","--value",unit)=="/opt/sochi-concierge"
assert run("/usr/bin/systemctl","show","-p","FragmentPath","--value",unit)=="/etc/systemd/system/"+unit
assert "bot.py" in run("/usr/bin/systemctl","show","-p","ExecStart","--value",unit)
assert run("/usr/bin/systemctl","is-active","sochi-concierge-web.service")=="active"
# Confirm exact bot unit has no TCP listener; the independently verified web unit stays active.
for line in run("/usr/bin/ss","-ltnpH").splitlines():
 for num in set(re.findall(r"pid=([0-9]+)",line)):
  try:cg=(Path("/proc")/num/"cgroup").read_text()
  except OSError:continue
  assert "/"+unit not in cg
subprocess.run(["/usr/bin/systemctl","disable","--now",unit],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=45)
active=subprocess.run(["/usr/bin/systemctl","is-active",unit],capture_output=True,text=True,timeout=10).stdout.strip()
enabled=subprocess.run(["/usr/bin/systemctl","is-enabled",unit],capture_output=True,text=True,timeout=10).stdout.strip()
assert active=="inactive" and enabled=="disabled"
assert run("/usr/bin/systemctl","is-active","sochi-concierge-web.service")=="active"
assert run("/usr/bin/systemctl","is-active","elitles-tg-proxy.service")=="active"
print(json.dumps({"source":"servgo155","elitles_bot_container_running":False,"elitles_bot_restart":"no","elitles_database_running":True,"elitles_form_proxy_active":True,"gid_bot_active":active,"gid_bot_enabled":enabled,"gid_web_active":True,"data_deleted":False,"other_services_changed":False}))
