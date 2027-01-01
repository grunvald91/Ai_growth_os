"""Install only official HAProxy package for approved old cached SMTP bridge, no default daemon."""
import datetime as dt,json,os,pwd,grp,re,shutil,subprocess
from pathlib import Path
import activate as a
def check_gate():
 p=Path(__file__).with_name("HAPROXY-INSTALL-APPROVED.json")
 a.require(p.is_file() and not p.is_symlink() and p.stat().st_size<3000,"missing exact package approval")
 g=json.loads(p.read_text());a.require(set(g)=={"schema_version","source","approved_at","operator_approved","package","default_daemon_forbidden","target_restore_receipt_sha256"} and g["schema_version"]==1 and g["source"]==a.SOURCE and g["operator_approved"] is True and g["package"]=="haproxy" and g["default_daemon_forbidden"] is True and g["target_restore_receipt_sha256"]=="e8d1290b7e81d80bd602f68cd76913848fac498bd0389ea23ec481d3f351d01b","exact package approval mismatch")
 a.require(-30<=(dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(g["approved_at"].replace("Z","+00:00"))).total_seconds()<=900,"stale approval")
def run(args,timeout=60):
 r=subprocess.run(args,capture_output=True,text=True,timeout=timeout,check=True,env={**os.environ,"DEBIAN_FRONTEND":"noninteractive","NEEDRESTART_MODE":"l","LC_ALL":"C"})
 return r.stdout
def prepare():
 os.umask(0o077);check_gate()
 ips={x.get("local") for i in json.loads(a.call(["/usr/sbin/ip","-j","-4","addr","show"])) for x in i.get("addr_info",[])}
 a.require(os.geteuid()==0 and a.SOURCE in ips,"wrong source")
 a.check_writers()
 a.require(shutil.disk_usage("/").free>=256*1024**2,"insufficient disk for minimal package")
 a.require(not run(["/usr/bin/dpkg","--audit"]).strip(),"existing dpkg state unhealthy")
 a.require(not shutil.which("haproxy"),"HAProxy already present, no install required")
 # Existing signed distro index must supply the exact HAProxy candidate. No third-party source accepted.
 os_release=dict(x.split("=",1) for x in Path("/etc/os-release").read_text().splitlines() if "=" in x)
 distro=os_release.get("ID","").strip('"');a.require(distro in {"debian","ubuntu"},"unsupported official distro")
 policy=run(["/usr/bin/apt-cache","policy","haproxy"]);m=re.search(r"(?m)^  Candidate: (\S+)$",policy);a.require(m is not None and m.group(1)!="(none)","official package candidate unavailable")
 version=m.group(1)
 # apt-cache policy repository rows under candidate, require official signed distro family origin.
 global_policy=run(["/usr/bin/apt-cache","policy"])
 a.require(("o=Ubuntu" if distro=="ubuntu" else "o=Debian") in global_policy,"official distro origin not in apt metadata")
 official_release=False
 for l in policy.splitlines():
  if re.search(r"https?://(?:[^ /]+\.)?(?:ubuntu\.com|debian\.org)(?:[:/]|$)",l) or (distro=="ubuntu" and "ubuntu" in l and "Packages" in l) or (distro=="debian" and "debian" in l and "Packages" in l):official_release=True
 a.require(official_release,"official HAProxy package index not identified")
 opts=["-o","Acquire::AllowInsecureRepositories=false","-o","Acquire::AllowDowngradeToInsecureRepositories=false","--no-install-recommends"]
 sim=run(["/usr/bin/apt-get","-s",*opts,"install","haproxy="+version])
 a.require(re.search(r"0 upgraded, \d+ newly installed, 0 to remove",sim) is not None and not re.search(r"(?m)^Remv ",sim),"package simulation would alter unrelated installed packages")
 planned=re.findall(r"(?m)^Inst ([A-Za-z0-9+_.:-]+) ",sim)
 a.require("haproxy" in planned and len(planned)<=15,"unexpected minimal package set")
 mask=Path("/etc/systemd/system/haproxy.service")
 a.require(not mask.exists() and not mask.is_symlink(),"unexpected existing default service override")
 run(["/usr/bin/systemctl","mask","haproxy.service"])
 a.require(mask.is_symlink() and os.readlink(mask)=="/dev/null","default daemon mask failed")
 policy_rc=Path("/usr/sbin/policy-rc.d");made=False
 if not policy_rc.exists() and not policy_rc.is_symlink():
  with policy_rc.open("x") as f:f.write("#!/bin/sh\ncase \"$1\" in haproxy|haproxy.service) exit 101;; *) exit 0;; esac\n")
  policy_rc.chmod(0o755);made=True
 try:run(["/usr/bin/apt-get","-y",*opts,"install","haproxy="+version],timeout=180)
 finally:
  if made:policy_rc.unlink()
 a.require(mask.is_symlink() and os.readlink(mask)=="/dev/null","default daemon mask changed")
 code=subprocess.run(["/usr/bin/systemctl","is-active","haproxy.service"],capture_output=True,text=True,timeout=10).stdout.strip()
 a.require(code in {"inactive","failed"},"default HAProxy daemon active")
 a.require(shutil.which("haproxy") and pwd.getpwnam("haproxy") and grp.getgrnam("haproxy"),"HAProxy binary/user/group missing")
 a.check_writers();a.smtp_preflight()
 installed=run(["/usr/bin/dpkg-query","-W","-f=${Version}","haproxy"]).strip()
 a.require(installed==version,"unexpected installed package version")
 print(json.dumps({"source":a.SOURCE,"package":"haproxy","installed_version":installed,"new_package_names":planned,"default_daemon_masked":True,"smtp_protocol_preflight":True,"source_writers_held":True,"no_mail_data_sent":True},sort_keys=True))
if __name__=="__main__":
 try:prepare()
 except RuntimeError as e:print("HAPROXY_PREPARE_BLOCKED guard="+str(e));raise SystemExit(2)
 except Exception as e:print("HAPROXY_PREPARE_BLOCKED category="+type(e).__name__);raise SystemExit(2)
