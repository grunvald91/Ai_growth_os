import json,re,subprocess
from pathlib import Path
def run(*a):return subprocess.run(a,capture_output=True,text=True,timeout=15).stdout.strip()
rows=[]
for line in run("/usr/bin/systemctl","list-units","--type=timer","--all","--no-legend","--plain").splitlines():
 p=line.split()
 if len(p)<4 or not re.fullmatch(r"[A-Za-z0-9_.@-]+\.timer",p[0]):continue
 unit=p[0]
 if not re.search(r"servgo|growth|booking|sochi|sto|sushef|city|grunvald|elitles|band|mlm|id-bot|mail|deploy|sync",unit,re.I):continue
 rows.append({"timer":unit,"active":p[2],"triggers":run("/usr/bin/systemctl","show","-p","Triggers","--value",unit).split(),"next_realtime":run("/usr/bin/systemctl","show","-p","NextElapseUSecRealtime","--value",unit)})
cron=[]
sources=[("root-crontab",run("/usr/bin/crontab","-l"))]
for p in Path("/etc/cron.d").glob("*"):
 if p.is_file() and not p.is_symlink() and p.stat().st_size<65536:
  if re.search(r"servgo|growth|booking|sochi|sto|sushef|city|grunvald|elitles|band|mlm|mail|deploy|sync",p.name,re.I):sources.append((str(p),p.read_text(errors="replace")))
for name,body in sources:
 for line in body.splitlines():
  if not line.strip() or line.lstrip().startswith("#"):continue
  paths=sorted(set(re.findall(r"/(?:opt|root|var/www)/(?:ai_growth_os|booking_bot|sochi-concierge|sto_money|sushef|cityservice_start_bot|grunvald-form|elitles-sochi|bandsongbook-sync|mlm_bot|id-bot)(?:/[A-Za-z0-9_.-]{1,100})?",line,re.I)))
  deploy=bool(re.search(r"\bgit\s+(?:pull|fetch|reset)\b|\bdocker\s+compose\s+(?:up|restart)\b|\bdeploy(?:\.sh|_growth\.py)?\b",line,re.I))
  if paths or deploy:cron.append({"source":name,"project_paths_only":paths,"deployment_like":deploy})
print(json.dumps({"source":"servgo155","scheduler_metadata_only":True,"project_timers":rows,"project_cron_metadata":cron,"no_secret_values_printed":True},sort_keys=True))
