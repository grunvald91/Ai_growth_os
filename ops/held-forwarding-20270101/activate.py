#!/usr/bin/env python3
"""Held old155 cached-DNS ingress bridge. Never starts old application writers.
Only exact gate + verified target routes; no source changes before full preflight.
"""
import time
import argparse,datetime as dt,grp,hashlib,json,os,pwd,re,shutil,socket,ssl,stat,subprocess,sys,tempfile
from pathlib import Path
from retired_scope import verify_isolation
TARGET="62.173.154.194";SOURCE="155.212.162.47"
RETIRED_CONFIG={"yaprotestant.servgo.ru":"/etc/nginx/sites-enabled/yaprotestant-servgo"}
HOST_CONFIG={
"servgo.ru":"/etc/nginx/sites-enabled/webapp","www.servgo.ru":"/etc/nginx/sites-enabled/webapp",
"growth.servgo.ru":"/etc/nginx/sites-enabled/growth-servgo","promo.servgo.ru":"/etc/nginx/sites-enabled/servgo-promo",
"mail.servgo.ru":"/etc/nginx/sites-enabled/mail-servgo","smena.servgo.ru":"/etc/nginx/sites-enabled/smena-servgo",
"tech.servgo.ru":"/etc/nginx/sites-enabled/tech-servgo","gid.servgo.ru":"/etc/nginx/sites-enabled/sochi-concierge-web",
"sto.servgo.ru":"/etc/nginx/conf.d/sto-money.conf","grunvald.qzz.io":"/etc/nginx/sites-enabled/grunvald.qzz.io"}
# Provider aliases and expired Elitles are deliberately excluded. Existing yaprotestant redirect unchanged.
REQUIRED_SYSTEMD={"bandsongbook-sync.service","booking-bot-relay89.service","booking-bot.service","booking-web-api.service","cityservice_start_bot.service","dovecot.service","id-bot.service","mlm_bot.service","postfix@-.service","servgo-mail-worker.service","servgo-promo-web.service","sto-money.service","grunvald-form.service","sochi-concierge-web.service","elitles-tg-proxy.service","sochi-concierge.service","sochi-weekly-plan.timer","sochi-weekly-plan.service","sto-money-backup.timer","sto-money-backup.service","servgo-health-monitor.timer","servgo-health-monitor.service","servgo-sitemap.timer","servgo-sitemap.service","cron-servgo-sitemapdisabled-root-0.timer","cron-servgo-sitemapdisabled-root-0.service"}
REQUIRED_DOCKER={"ai-growth-os-api-1","ai-growth-os-telegram-1","ai-growth-os-worker-1","sushef-bot-1"}
GENERATED=Path("/etc/nginx/conf.d/zz-mneby-held-cached-forwarding.conf")
SMTP_CONF=Path("/etc/haproxy/mneby-held-cached-mx.cfg")
SMTP_UNIT="mneby-cached-mx-bridge.service"
class GuardError(RuntimeError):pass
def require(ok,msg):
    if not ok:raise GuardError(msg)
def call(args,timeout=30):
    r=subprocess.run(args,capture_output=True,text=True,timeout=timeout,check=True)
    return r.stdout.strip()
def digest(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def check_writers():
    marker=Path("/var/lib/mneby-migration/servgo155-writer-hold")
    require(marker.is_file() and not marker.is_symlink() and marker.stat().st_uid==0 and not marker.stat().st_mode&0o077,"persistent old writer hold absent")
    hold=json.loads(marker.read_text());require(hold.get("source")=="servgo155" and re.fullmatch(r"/var/backups/mnebyvpn-sealed/servgo155-quiesce-[0-9]{8}T[0-9]{6}Z/state.json",hold.get("state_path","")) and re.fullmatch(r"[a-f0-9]{64}",hold.get("state_sha256","")),"invalid hold receipt")
    state=Path(hold["state_path"]);require(state.is_file() and not state.is_symlink() and digest(state)==hold["state_sha256"],"old hold prestate changed")
    cron=subprocess.run(["/usr/bin/crontab","-l"],capture_output=True,check=True,timeout=10).stdout
    require(not any(b"/opt/sochi-concierge/healthcheck.sh" in l and not l.lstrip().startswith(b"#") for l in cron.splitlines()),"old root healthcheck cron active")
    for u in REQUIRED_SYSTEMD:
        r=subprocess.run(["/usr/bin/systemctl","is-active",u],capture_output=True,text=True,timeout=10)
        require(r.stdout.strip() in {"inactive","failed"},"old writer still active or unverified")
    for c in REQUIRED_DOCKER:
        require(call(["/usr/bin/docker","inspect","--format","{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}",c])=="false no","old active-scope container writer not held")
    gid=subprocess.run(["/usr/bin/systemctl","is-enabled","sochi-concierge.service"],capture_output=True,text=True,timeout=10,check=False)
    require(gid.stdout.strip()=="masked","retired GID mask drift")
    require(verify_isolation().get("no_active_data_scope_overlap") is True,"retired Elitles active data scope overlap")
def load_gate(p):
    require(p.is_file() and not p.is_symlink() and p.stat().st_size<=30000,"missing activation gate")
    g=json.loads(p.read_text())
    require(set(g)=={"schema_version","source","target","approved_at","operator_approved","final_restore_verified","no_dual_writers","final_archive_sha256","target_restore_receipt_sha256","hosts","retired_hosts","source_config_sha256","smtp"},"bad gate fields")
    require(g["schema_version"]==1 and g["source"]==SOURCE and g["target"]==TARGET and g["operator_approved"] is True and g["final_restore_verified"] is True and g["no_dual_writers"] is True,"gate not approved")
    t=dt.datetime.fromisoformat(g["approved_at"].replace("Z","+00:00"))
    require(-30<=(dt.datetime.now(dt.timezone.utc)-t).total_seconds()<=900,"stale activation approval")
    for k in ("final_archive_sha256","target_restore_receipt_sha256"):require(re.fullmatch(r"[a-f0-9]{64}",g[k]),"missing final recovery receipt")
    hosts=g["hosts"];require(isinstance(hosts,list) and hosts,"no verified host")
    seen=set();paths=set()
    for row in hosts:
        require(set(row)=={"hostname","old_cert_path","old_key_path","probe_path","expected_http_statuses","client_max_body_size","proxy_read_timeout_seconds"},"bad host fields")
        h=row["hostname"];require(h in HOST_CONFIG and h not in seen,"unapproved/duplicate hostname");seen.add(h);paths.add(HOST_CONFIG[h])
        for k in ("old_cert_path","old_key_path"):
            v=row[k];require(isinstance(v,str) and re.fullmatch(r"/etc/(?:letsencrypt/live|nginx/ssl)/[A-Za-z0-9_./-]{1,220}",v) and ".." not in Path(v).parts,"bad TLS path")
        require(re.fullmatch(r"/[A-Za-z0-9_./~-]{0,200}",row["probe_path"]) and ".." not in Path(row["probe_path"]).parts,"unsafe probe path")
        vals=row["expected_http_statuses"];require(isinstance(vals,list) and vals and len(vals)<=8 and all(type(x) is int and (200<=x<400 or x in {401,403}) for x in vals),"invalid target status")
        require(re.fullmatch(r"(?:[1-9][0-9]{0,3})[mk]",row["client_max_body_size"]),"explicit reviewed body limit required")
        require(type(row["proxy_read_timeout_seconds"]) is int and 10<=row["proxy_read_timeout_seconds"]<=86400,"explicit bounded timeout required")
    retired=g["retired_hosts"];require(isinstance(retired,list) and len(retired)<=1,"invalid retired hostname gate")
    for row in retired:
        require(set(row)=={"hostname","old_cert_path","old_key_path"} and row["hostname"] in RETIRED_CONFIG,"unapproved retired hostname")
        for k in ("old_cert_path","old_key_path"):
            v=row[k];require(isinstance(v,str) and re.fullmatch(r"/etc/(?:letsencrypt/live|nginx/ssl)/[A-Za-z0-9_./-]{1,220}",v) and ".." not in Path(v).parts,"bad retired TLS path")
        paths.add(RETIRED_CONFIG[row["hostname"]])
    require(("servgo.ru" in seen)==("www.servgo.ru" in seen),"shared main webapp hosts must migrate together")
    require(set(g["source_config_sha256"])==paths and all(re.fullmatch(r"[a-f0-9]{64}",v) for v in g["source_config_sha256"].values()),"old config SHA approval missing")
    smtp=g["smtp"];require(set(smtp)=={"enabled","new_proxy_listener_verified","firewall_only_old_ip","relay_rejection_verified"} and type(smtp["enabled"]) is bool,"invalid SMTP gate")
    if smtp["enabled"]:require(all(smtp[k] is True for k in ("new_proxy_listener_verified","firewall_only_old_ip","relay_rejection_verified")),"SMTP listener not reviewed")
    return g
def http_probe(row,ip):
    h=row["hostname"];result=call(["/usr/bin/curl","--silent","--show-error","--output","/dev/null","--write-out","%{http_code}","--connect-timeout","5","--max-time","20","--resolve",h+":443:"+ip,"https://"+h+row["probe_path"]],25)
    require(result.isdigit() and int(result) in row["expected_http_statuses"],"HTTPS route/certificate preflight failed")
def wait_exact_probe(fn):
    # Old nginx workers may still briefly respond while the exact configuration reload drains.
    for attempt in range(5):
        try:fn();return
        except (GuardError,subprocess.CalledProcessError,subprocess.TimeoutExpired):
            if attempt==4:raise
            time.sleep(2)
def verify_target(g):
    for p,sha in g["source_config_sha256"].items():
        f=Path(p);require(f.is_file() and digest(f)==sha,"old config changed since review")
    for row in g["hosts"]+g["retired_hosts"]:
        cert=Path(row["old_cert_path"]);key=Path(row["old_key_path"])
        require(cert.is_file() and key.is_file(),"old certificate/key missing")
        require("does match certificate" in call(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkhost",row["hostname"]]),"old cert hostname mismatch")
        call(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkend","14400"])
        if row in g["hosts"]:http_probe(row,TARGET)
def render(g):
    conf=['# Clean temporary fixed-host forwarding; generated from explicit gate.','map $http_upgrade $mneby_migration_conn { default upgrade; "" close; }']
    for r in g["hosts"]:
        h=r["hostname"];cert=r["old_cert_path"];key=r["old_key_path"]
        retire_locations="location = /dating { return 410; } location ^~ /dating/ { return 410; }" if h in {"servgo.ru","www.servgo.ru"} else ""
        conf.append(f"""server {{
 listen 80; listen [::]:80; server_name {h};
 if ($host != {h}) {{ return 421; }}
 return 301 https://{h}$request_uri;
}}
server {{
 listen 443 ssl; listen [::]:443 ssl; server_name {h};
 ssl_certificate {cert}; ssl_certificate_key {key};
 if ($ssl_server_name != {h}) {{ return 421; }}
 if ($host != {h}) {{ return 421; }}
 client_max_body_size {r["client_max_body_size"]};
 {retire_locations}
 location / {{
  proxy_pass https://{TARGET};
  proxy_ssl_server_name on; proxy_ssl_name {h}; proxy_ssl_verify on; proxy_ssl_verify_depth 4;
  proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
  proxy_set_header Host {h}; proxy_set_header X-Forwarded-Host {h}; proxy_set_header X-Forwarded-Proto https;
  proxy_set_header X-Real-IP $remote_addr; proxy_set_header X-Forwarded-For $remote_addr; proxy_set_header X-Forwarded-Port 443;
  proxy_set_header Forwarded ""; proxy_set_header X-Original-URL ""; proxy_set_header X-Rewrite-URL "";
  proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection $mneby_migration_conn;
  proxy_connect_timeout 5s; proxy_read_timeout {r["proxy_read_timeout_seconds"]}s;
  proxy_next_upstream off; proxy_intercept_errors off; proxy_redirect off; proxy_buffering off; proxy_cache off;
 }}
}}""")
    for r in g["retired_hosts"]:
        h=r["hostname"];cert=r["old_cert_path"];key=r["old_key_path"]
        conf.append(f"""server {{
 listen 80; listen [::]:80; server_name {h};
 return 410;
}}
server {{
 listen 443 ssl; listen [::]:443 ssl; server_name {h};
 ssl_certificate {cert}; ssl_certificate_key {key};
 return 410;
}}""")
    return "\n".join(conf)+"\n"
def smtp_response(f):
    line=f.readline(8192);require(len(line)>=4 and line[:3].isdigit(),"invalid SMTP response")
    code=int(line[:3])
    while line[3:4]==b"-":
        line=f.readline(8192);require(len(line)>=4 and line[:3].isdigit(),"invalid SMTP continuation")
    return code
def smtp_preflight():
    require(shutil.which("haproxy"),"HAProxy package must be separately prepared and approved")
    pwd.getpwnam("haproxy");grp.getgrnam("haproxy")
    sockets=call(["/usr/bin/ss","-ltnH"])
    require(not any(len(x.split())>=4 and x.split()[3].rsplit(":",1)[-1]=="25" for x in sockets.splitlines()),"old port25 not free")
    # Dedicated firewall-restricted listener expects a PROXY v1 header. Never send DATA.
    raw=socket.create_connection((TARGET,2525),timeout=8)
    try:
        raw.sendall(("PROXY TCP4 192.0.2.10 "+TARGET+" 34567 2525\r\n").encode())
        f=raw.makefile("rb")
        require(smtp_response(f)==220,"target SMTP greeting failed")
        raw.sendall(b"EHLO mail.servgo.ru\r\n");require(smtp_response(f)==250,"target EHLO failed")
        raw.sendall(b"STARTTLS\r\n");require(smtp_response(f)==220,"target STARTTLS failed");f.close()
        with ssl.create_default_context().wrap_socket(raw,server_hostname="mail.servgo.ru") as tls:
            f=tls.makefile("rb")
            tls.sendall(b"EHLO mail.servgo.ru\r\n");require(smtp_response(f)==250,"target TLS EHLO failed")
            tls.sendall(b"MAIL FROM:<>\r\n");require(smtp_response(f)==250,"SMTP envelope preflight blocked")
            tls.sendall(b"RCPT TO:<migration-no-relay-check@example.com>\r\n");require(smtp_response(f) in {550,553,554},"target relay rejection not proven")
            tls.sendall(b"QUIT\r\n");f.close()
    finally:raw.close()
def nginx_test():
    r=subprocess.run(["/usr/sbin/nginx","-t"],capture_output=True,text=True,timeout=20)
    require(r.returncode==0 and "conflicting server name" not in r.stderr.lower(),"nginx validation failed")
def copy_reference(src,dst):
    if src.is_symlink():dst.symlink_to(os.readlink(src))
    else:shutil.copy2(src,dst,follow_symlinks=False)
def atomic_text(p,text):
    require(not p.exists() and not p.is_symlink(),"generated configuration already present")
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix=".mneby-bridge-")
    with os.fdopen(fd,"w") as f:f.write(text);f.flush();os.fsync(f.fileno())
    os.chmod(tmp,0o600);os.replace(tmp,p)
def activate(g):
    require(os.geteuid()==0,"root required")
    addrs={a.get("local") for i in json.loads(call(["/usr/sbin/ip","-j","-4","addr","show"])) for a in i.get("addr_info",[])}
    require(SOURCE in addrs,"wrong source host")
    check_writers();nginx_test();verify_target(g)
    print('BRIDGE_SOURCE_TARGET_PREFLIGHT_VERIFIED',flush=True)
    if g["smtp"]["enabled"]:smtp_preflight()
    print('BRIDGE_SMTP_PREFLIGHT_VERIFIED',flush=True)
    require(not GENERATED.exists() and not GENERATED.is_symlink(),"existing bridge config")
    if g["smtp"]["enabled"]:require(not SMTP_CONF.exists() and not SMTP_CONF.is_symlink(),"existing SMTP bridge")
    backup=Path("/var/backups")/("mneby-cached-forwarding-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"));backup.mkdir(mode=0o700)
    originals=[]
    for raw in sorted(g["source_config_sha256"]):
        src=Path(raw);dst=backup/(str(len(originals))+".conf");copy_reference(src,dst);originals.append((src,dst))
    (backup/"manifest.json").write_text(json.dumps({"paths":[{"source":str(a),"backup":str(b),"sha256":g["source_config_sha256"][str(a)]} for a,b in originals],"target":TARGET,"final_archive_sha256":g["final_archive_sha256"],"target_restore_receipt_sha256":g["target_restore_receipt_sha256"]},sort_keys=True))
    print('BRIDGE_ORIGINAL_REFERENCES_BACKED_UP',flush=True)
    changed=False;smtp_started=False;smtp_written=False
    try:
        changed=True
        for src,dst in originals:src.unlink()
        atomic_text(GENERATED,render(g));print('BRIDGE_GENERATED_CONFIG_WRITTEN',flush=True);nginx_test()
        print('BRIDGE_NGINX_SYNTAX_VERIFIED',flush=True)
        check_writers()
        call(["/usr/bin/systemctl","reload","nginx"])
        print("BRIDGE_NGINX_RELOAD_REQUESTED",flush=True)
        for row in g["hosts"]:
            wait_exact_probe(lambda row=row:http_probe(row,SOURCE))
        print("BRIDGE_CACHED_HTTPS_ROUTES_VERIFIED",flush=True)
        for row in g["retired_hosts"]:
            h=row["hostname"]
            def probe_retired():
                status=call(["/usr/bin/curl","--silent","--show-error","--output","/dev/null","--write-out","%{http_code}","--connect-timeout","5","--max-time","20","--resolve",h+":443:"+SOURCE,"https://"+h+"/"],25)
                require(status=="410","retired cached hostname did not return gone")
            wait_exact_probe(probe_retired)
        print("BRIDGE_RETIRED_CACHED_ROUTE_VERIFIED",flush=True)
        if g["smtp"]["enabled"]:
            atomic_text(SMTP_CONF,"global\n    maxconn 200\n    user haproxy\n    group haproxy\ndefaults\n    mode tcp\n    timeout connect 5s\n    timeout client 5m\n    timeout server 5m\nfrontend cached_mx\n    bind 0.0.0.0:25\n    default_backend verified_new_mx\nbackend verified_new_mx\n    server new "+TARGET+":2525 send-proxy\n")
            smtp_written=True
            call(["/usr/sbin/haproxy","-c","-f",str(SMTP_CONF)])
            print('BRIDGE_SMTP_SYNTAX_VERIFIED',flush=True)
            call(["/usr/bin/systemd-run","--unit=mneby-cached-mx-bridge","--property=Restart=no","--property=NoNewPrivileges=yes","/usr/sbin/haproxy","-db","-f",str(SMTP_CONF)])
            smtp_started=True
            require(call(["/usr/bin/systemctl","is-active",SMTP_UNIT])=="active","SMTP bridge not active")
            print('BRIDGE_SMTP_ACTIVE',flush=True)
        check_writers()
    except BaseException:
        if smtp_started:subprocess.run(["/usr/bin/systemctl","stop",SMTP_UNIT],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=20)
        if smtp_written and SMTP_CONF.exists():SMTP_CONF.unlink()
        if changed:
            if GENERATED.exists():GENERATED.unlink()
            for src,dst in originals:
                if src.exists() or src.is_symlink():src.unlink()
                copy_reference(dst,src)
            nginx_test();call(["/usr/bin/systemctl","reload","nginx"])
            print('BRIDGE_AUTOMATIC_ROLLBACK_RELOADED',flush=True)
        raise
    print(json.dumps({"source":SOURCE,"target":TARGET,"hosts":[r["hostname"] for r in g["hosts"]],"retired_hosts":[r["hostname"] for r in g["retired_hosts"]],"smtp_bridge":smtp_started,"old_writers_stopped":True,"source_config_backup":str(backup),"dns_changed":False},sort_keys=True),flush=True)
def main():
    os.umask(0o077);p=argparse.ArgumentParser();p.add_argument("--gate",type=Path,required=True);a=p.parse_args()
    try:activate(load_gate(a.gate));return 0
    except GuardError as e:print("CACHED_FORWARDING_BLOCKED guard="+str(e),file=sys.stderr);return 2
    except Exception as e:print("CACHED_FORWARDING_BLOCKED category="+type(e).__name__,file=sys.stderr);return 2
if __name__=="__main__":raise SystemExit(main())
