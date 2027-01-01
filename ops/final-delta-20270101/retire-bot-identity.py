import json,re,subprocess
from pathlib import Path
def run(*a):return subprocess.run(a,capture_output=True,text=True,timeout=15).stdout.strip()
units=[]
for line in run("/usr/bin/systemctl","list-units","--type=service","--all","--no-legend","--plain").splitlines():
 p=line.split()
 if len(p)>=4 and re.search(r"(?:elitles|sochi|cityservice|gid|bot)",p[0],re.I) and re.fullmatch(r"[A-Za-z0-9_.@-]+\.service",p[0]):
  unit=p[0];row={"unit":unit,"active":p[2],"working_directory":run("/usr/bin/systemctl","show","-p","WorkingDirectory","--value",unit)}
  raw=run("/usr/bin/systemctl","show","-p","ExecStart","--value",unit)
  row["exec_paths_only"]=sorted(set(re.findall(r"(?:path=|argv\[\]=)(/[A-Za-z0-9_.@/-]{1,200})",raw)))
  row["known_entrypoint_names"]=[x for x in re.findall(r"(?:^|\s)([A-Za-z0-9_.-]{1,100}\.py)(?:\s|;|$)",raw)]
  units.append(row)
containers=[]
for line in run("/usr/bin/docker","ps","--format","{{.Names}}").splitlines():
 if not re.search(r"elitles|sochi|gid|cityservice",line,re.I):continue
 raw=run("/usr/bin/docker","inspect",line)
 try:
  o=json.loads(raw)[0];cfg=o["Config"];labels=cfg.get("Labels") or {}
  argv=(cfg.get("Entrypoint") or [])+(cfg.get("Cmd") or [])
  safe=[a for a in argv if re.fullmatch(r"(?:/[A-Za-z0-9_.@/-]+|[A-Za-z0-9_.-]+\.py|python[0-9.]*)",a)]
  containers.append({"name":line,"image":cfg.get("Image"),"compose_service":labels.get("com.docker.compose.service"),"working_directory":cfg.get("WorkingDir"),"program_paths_only":safe,"published_ports":o.get("NetworkSettings",{}).get("Ports"),"restart_policy":o.get("HostConfig",{}).get("RestartPolicy",{}).get("Name")})
 except Exception:pass
print(json.dumps({"source":"servgo155","metadata_only":True,"units":units,"containers":containers,"no_secret_values_printed":True}))
