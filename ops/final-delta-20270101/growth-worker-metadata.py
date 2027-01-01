import json,re,shlex,subprocess
def run(*a):return subprocess.run(a,check=True,capture_output=True,text=True,timeout=20).stdout.strip()
def safe_arg(a):
 if re.fullmatch(r"/[A-Za-z0-9_.@/-]{1,200}",a):return a
 if re.fullmatch(r"(?:python[0-9.]*|node|npm|pnpm|bash|sh|ssh|uvicorn|celery|[A-Za-z0-9_.-]+\.py|[A-Za-z0-9_.-]+\.js|[A-Za-z0-9_.-]+\.ts|[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_.]*)",a):return a
 if re.fullmatch(r"--?[A-Za-z][A-Za-z0-9-]{0,60}",a):return a
 if re.fullmatch(r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0):[0-9]{1,5}:(?:127\.0\.0\.1|localhost|0\.0\.0\.0):[0-9]{1,5}",a):return a
 if re.fullmatch(r"(?:root|ubuntu|debian)@[0-9.]{7,15}",a):return a
 if re.fullmatch(r"(?:StrictHostKeyChecking|ServerAliveInterval|ServerAliveCountMax|ExitOnForwardFailure|BatchMode|UserKnownHostsFile|ConnectTimeout)=[A-Za-z0-9_./-]{1,180}",a):return a
 return None
def safe_argv(argv):
 out=[];prev=""
 for a in argv:
  val=safe_arg(a)
  if val is None and prev in {"-m","-p","--port","--workers","--log-level","--queue","--queues"} and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",a):val=a
  if val is None:val="<redacted-argument>"
  out.append(val);prev=a
 return out
obj=json.loads(run("/usr/bin/docker","inspect","ai-growth-os-worker-1"))[0];cfg=obj["Config"]
argv=(cfg.get("Entrypoint") or [])+(cfg.get("Cmd") or [])
flags={}
for item in cfg.get("Env",[]):
 k,sep,v=item.partition("=")
 if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}",k):continue
 if re.search(r"(?:_ENABLED|_DRY_RUN|_AUTORUN|_AUTO_PUBLISH|_AUTO_RUN|_DISABLED|_ALLOW_[A-Z_]+)$",k) and v.lower() in {"true","false","0","1","yes","no","on","off"}:flags[k]=v
 elif re.search(r"(?:_PUBLISH_LIMIT|_DAILY_LIMIT|_MAX_JOBS|_CONCURRENCY)$",k) and re.fullmatch(r"[0-9]{1,5}",v):flags[k]=v
units=[]
for u in ("booking-bot-relay89.service","servgo-mail-worker.service"):
 raw=run("/usr/bin/systemctl","show","-p","ExecStart","--value",u)
 m=re.search(r"argv\[\]=(.*?)(?:\s*;\s*ignore_errors=|\s*;\s*start_time=|\s*\})",raw)
 args=shlex.split(m.group(1)) if m else []
 units.append({"unit":u,"working_directory":run("/usr/bin/systemctl","show","-p","WorkingDirectory","--value",u),"argv":safe_argv(args),"active":run("/usr/bin/systemctl","is-active",u)})
print(json.dumps({"source":"servgo155","growth_worker":{"image":cfg.get("Image"),"working_directory":cfg.get("WorkingDir"),"argv":safe_argv(argv),"boolean_numeric_policy_flags":flags},"unit_commands":units,"secrets_not_printed":True},sort_keys=True))
