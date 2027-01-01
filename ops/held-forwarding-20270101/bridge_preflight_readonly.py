"""Read-only exact old source bridge preflight; no source service changes or mail DATA."""
import json,os,shutil,socket,ssl,subprocess,pwd,grp
from pathlib import Path
import activate as a
EXPECTED=[{"hostname":"sto.servgo.ru","source_config":"/etc/nginx/conf.d/sto-money.conf","source_config_sha256":"bd8eaea48e551c5159627d2288854322e4c448b4a1fd9232f9ff8ffdd8914865","old_cert_path":"/etc/letsencrypt/live/sto.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/sto.servgo.ru/privkey.pem"},{"hostname":"growth.servgo.ru","source_config":"/etc/nginx/sites-enabled/growth-servgo","source_config_sha256":"2137ec969f4c3b5e6e5e748cb3a44a422964957d4138688c6f75931d64085828","old_cert_path":"/etc/letsencrypt/live/growth.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/growth.servgo.ru/privkey.pem"},{"hostname":"grunvald.qzz.io","source_config":"/etc/nginx/sites-enabled/grunvald.qzz.io","source_config_sha256":"fb1f1312126ff3bd1f0868ff73b465f7bb93902ac6452444db1d4d49b022d8cd","old_cert_path":"/etc/letsencrypt/live/grunvald.qzz.io/fullchain.pem","old_key_path":"/etc/letsencrypt/live/grunvald.qzz.io/privkey.pem"},{"hostname":"mail.servgo.ru","source_config":"/etc/nginx/sites-enabled/mail-servgo","source_config_sha256":"91f7d93d7fabb087f38a7333e0ec2f6ea94ca6d14ce6920129935cf63b165163","old_cert_path":"/etc/letsencrypt/live/mail.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/mail.servgo.ru/privkey.pem"},{"hostname":"promo.servgo.ru","source_config":"/etc/nginx/sites-enabled/servgo-promo","source_config_sha256":"baca2c18db847073feebfd492e64674233fc2d97a4510f30e0697d693a732cae","old_cert_path":"/etc/letsencrypt/live/promo.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/promo.servgo.ru/privkey.pem"},{"hostname":"smena.servgo.ru","source_config":"/etc/nginx/sites-enabled/smena-servgo","source_config_sha256":"d02612cd6ba335c43202084a5cef701eae73c0ba1a9547fd58e9add6aa6aa9a2","old_cert_path":"/etc/letsencrypt/live/smena.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/smena.servgo.ru/privkey.pem"},{"hostname":"gid.servgo.ru","source_config":"/etc/nginx/sites-enabled/sochi-concierge-web","source_config_sha256":"e2d4abd9a4a7181c99cdcb6555753904cceec35be341d9aa7b53ffd658ccdee4","old_cert_path":"/etc/letsencrypt/live/gid.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/gid.servgo.ru/privkey.pem"},{"hostname":"tech.servgo.ru","source_config":"/etc/nginx/sites-enabled/tech-servgo","source_config_sha256":"6acbe0e8ee82e58be3836003b0021cdfad2aead533481279a3cb77cfcb369b43","old_cert_path":"/etc/letsencrypt/live/tech.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/tech.servgo.ru/privkey.pem"},{"hostname":"servgo.ru","source_config":"/etc/nginx/sites-enabled/webapp","source_config_sha256":"ea772de7532d7d21ef05667c19d1783881da1f6ae886dfd1ace3552a01cd4bdb","old_cert_path":"/etc/letsencrypt/live/servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/servgo.ru/privkey.pem"},{"hostname":"www.servgo.ru","source_config":"/etc/nginx/sites-enabled/webapp","source_config_sha256":"ea772de7532d7d21ef05667c19d1783881da1f6ae886dfd1ace3552a01cd4bdb","old_cert_path":"/etc/letsencrypt/live/servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/servgo.ru/privkey.pem"},{"hostname":"yaprotestant.servgo.ru","source_config":"/etc/nginx/sites-enabled/yaprotestant-servgo","source_config_sha256":"b12e30f8a0f8ca3ec32e3c63c976c057b841a445e77e337740a833baa0996877","old_cert_path":"/etc/letsencrypt/live/yaprotestant.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/yaprotestant.servgo.ru/privkey.pem"}]
out={"source":a.SOURCE,"target":a.TARGET,"read_only":True,"no_mail_data_sent":True}
def check(fn):
    try:return {"ok":True,"value":fn()}
    except RuntimeError as e:return {"ok":False,"guard":str(e)}
    except Exception as e:return {"ok":False,"category":type(e).__name__}
def identity():
    ips={x.get("local") for i in json.loads(a.call(["/usr/sbin/ip","-j","-4","addr","show"])) for x in i.get("addr_info",[])}
    a.require(os.geteuid()==0 and a.SOURCE in ips,"wrong old source")
out["source_identity"]=check(identity)
out["writer_hold"]=check(a.check_writers)
out["nginx_config"]=check(a.nginx_test)
out["exact_config_hashes"]={}
for row in EXPECTED:
    p=Path(row["source_config"])
    out["exact_config_hashes"][str(p)]={"matches":p.is_file() and a.digest(p)==row["source_config_sha256"],"sha256":a.digest(p) if p.is_file() else None}
out["old_certificates"]={}
for row in EXPECTED:
    cert=Path(row["old_cert_path"]);key=Path(row["old_key_path"]);host=row["hostname"]
    def certcheck():
        a.require(cert.is_file() and key.is_file(),"cert/key absent")
        a.require("does match certificate" in a.call(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkhost",host]),"hostname mismatch")
        a.call(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkend","14400"])
        return True
    out["old_certificates"][host]=check(certcheck)
out["haproxy_present"]=bool(shutil.which("haproxy"))
try:pwd.getpwnam("haproxy");grp.getgrnam("haproxy");out["haproxy_user_group"]=True
except KeyError:out["haproxy_user_group"]=False
out["old_port25_free"]=not any(len(x.split())>=4 and x.split()[3].rsplit(":",1)[-1]=="25" for x in a.call(["/usr/bin/ss","-ltnH"]).splitlines())
def smtp_protocol():
    raw=socket.create_connection((a.TARGET,2525),timeout=8);raw.settimeout(10)
    try:
        raw.sendall(("PROXY TCP4 192.0.2.10 "+a.TARGET+" 34567 2525\r\n").encode())
        f=raw.makefile("rb")
        result={"greeting":a.smtp_response(f)}
        a.require(result["greeting"]==220,"PROXY SMTP greeting failed")
        raw.sendall(b"EHLO mail.servgo.ru\r\n");result["ehlo"]=a.smtp_response(f);a.require(result["ehlo"]==250,"EHLO failed")
        raw.sendall(b"STARTTLS\r\n");result["starttls"]=a.smtp_response(f);a.require(result["starttls"]==220,"STARTTLS failed");f.close()
        with ssl.create_default_context().wrap_socket(raw,server_hostname="mail.servgo.ru") as tls:
            f=tls.makefile("rb");result["tls_verified"]=True
            tls.sendall(b"EHLO mail.servgo.ru\r\n");result["tls_ehlo"]=a.smtp_response(f);a.require(result["tls_ehlo"]==250,"TLS EHLO failed")
            tls.sendall(b"MAIL FROM:<>\r\n");result["mail_from"]=a.smtp_response(f);a.require(result["mail_from"]==250,"envelope blocked")
            tls.sendall(b"RCPT TO:<migration-no-relay-check@example.com>\r\n");result["external_rcpt"]=a.smtp_response(f);a.require(result["external_rcpt"] in {550,553,554},"external relay not rejected")
            tls.sendall(b"RSET\r\n");result["rset"]=a.smtp_response(f)
            tls.sendall(b"QUIT\r\n");f.close()
            result["no_data_sent"]=True
        return result
    finally:raw.close()
out["source_to_target_2525_protocol"]=check(smtp_protocol)
out["generated_https_exists"]=a.GENERATED.exists() or a.GENERATED.is_symlink()
out["generated_smtp_exists"]=a.SMTP_CONF.exists() or a.SMTP_CONF.is_symlink()
out["smtp_bridge_state"]=subprocess.run(["/usr/bin/systemctl","is-active",a.SMTP_UNIT],capture_output=True,text=True,timeout=10).stdout.strip()
out["source_backup_dirs"]=[str(x) for x in sorted(Path("/var/backups").glob("mneby-cached-forwarding-*"))[-3:]]
g=a.load_gate(Path(__file__).with_name("ACTIVATION-APPROVED.json"))
out["target_https_from_source"]={r["hostname"]:check(lambda r=r:a.http_probe(r,a.TARGET)) for r in g["hosts"]}
out["exact_preflight"]=check(lambda:a.verify_target(g))
out["smtp_preflight_exact"]=check(a.smtp_preflight)
import tempfile
with tempfile.TemporaryDirectory(prefix="mneby-bridge-nginx-test-") as tmp:
 cfg=Path(tmp)/"nginx.conf"
 cfg.write_text("error_log stderr; pid "+tmp+"/nginx.pid; events {} http { access_log off; "+a.render(g)+" }")
 r=subprocess.run(["/usr/sbin/nginx","-t","-c",str(cfg)],capture_output=True,text=True,timeout=20)
 known=["invalid number of arguments","unknown directive","host not found","duplicate","conflicting server name","permission denied","unexpected","is not allowed here","invalid value","no resolver defined","cannot load certificate","directive is not terminated","not terminated by"]
 out["isolated_generated_nginx_syntax"]={"ok":r.returncode==0,"categories":[x for x in known if x in r.stderr.lower()]}
print(json.dumps(out,sort_keys=True))
