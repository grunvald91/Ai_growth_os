import hashlib,json,os,re,shutil,subprocess,time
from pathlib import Path
def run(*a):return subprocess.run(a,check=True,capture_output=True,text=True,timeout=35).stdout.strip()
def prop(unit,k):return run("/usr/bin/systemctl","show","-p",k,"--value",unit)
ip=json.loads(run("/usr/sbin/ip","-j","-4","addr","show"));assert "155.212.162.47" in {a.get("local") for i in ip for a in i.get("addr_info",[])}
unit="sochi-concierge.service";web="sochi-concierge-web.service";timer="sochi-weekly-plan.timer";weekly="sochi-weekly-plan.service"
assert prop(unit,"WorkingDirectory")=="/opt/sochi-concierge" and "bot.py" in prop(unit,"ExecStart")
assert prop(unit,"FragmentPath")=="/etc/systemd/system/"+unit
webdeps={k:prop(web,k).split() for k in ("Requires","Wants","BindsTo","PartOf","Requisite")}
assert all(unit not in v for v in webdeps.values())
assert run("/usr/bin/systemctl","is-active",web)=="active"
reverse=run("/usr/bin/systemctl","list-dependencies","--reverse","--plain",unit)
reverse_names=sorted(set(re.findall(r"[A-Za-z0-9_.@-]+\.(?:service|timer|target)",reverse)))
assert web not in reverse_names
timer_trigger=prop(timer,"Triggers").split()
weekly_deps={k:prop(weekly,k).split() for k in ("Requires","Wants","BindsTo","PartOf","Requisite")}
weekly_exec=prop(weekly,"ExecStart")
weekly_programs=sorted(set(re.findall(r"(?:path=|argv\[\]=)(/[A-Za-z0-9_.@/-]{1,200})",weekly_exec)+re.findall(r"(?:^|\s)([A-Za-z0-9_.-]{1,100}\.py)(?:\s|;|$)",weekly_exec)))
# This owner-retired exact bot may be disabled and masked; independent timer remains untouched.
subprocess.run(["/usr/bin/systemctl","disable","--now",unit],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=45)
path=Path("/etc/systemd/system")/unit
assert path.is_file() and not path.is_symlink()
backup=Path("/var/backups/mnebyvpn-sealed/retired-gid-unit-20270101")
backup.mkdir(mode=0o700,exist_ok=True)
original=backup/unit
assert not original.exists()
shutil.copy2(path,original);original.chmod(0o600)
sha=hashlib.sha256(path.read_bytes()).hexdigest()
assert hashlib.sha256(original.read_bytes()).hexdigest()==sha
# Move exact local unit out of systemd search path before mask. Preserve original root-only.
path.unlink()
try:
 subprocess.run(["/usr/bin/systemctl","mask","--now",unit],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=35)
 subprocess.run(["/usr/bin/systemctl","daemon-reload"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
except BaseException:
 if path.is_symlink():path.unlink()
 shutil.copy2(original,path);subprocess.run(["/usr/bin/systemctl","daemon-reload"],capture_output=True,timeout=20)
 raise
time.sleep(60)
active=subprocess.run(["/usr/bin/systemctl","is-active",unit],capture_output=True,text=True,timeout=10).stdout.strip()
enabled=subprocess.run(["/usr/bin/systemctl","is-enabled",unit],capture_output=True,text=True,timeout=10).stdout.strip()
assert active=="inactive" and enabled=="masked" and run("/usr/bin/systemctl","is-active",web)=="active"
print(json.dumps({"source":"servgo155","gid_bot_active":active,"gid_bot_enabled":enabled,"verified_after_seconds":60,"gid_web_active":True,"original_unit_preserved":str(original),"original_unit_sha256":sha,"reverse_unit_names":reverse_names,"weekly_timer_triggers":timer_trigger,"weekly_service_depends_on_bot":any(unit in v for v in weekly_deps.values()),"weekly_program_paths_only":weekly_programs,"timer_changed":False},sort_keys=True))
