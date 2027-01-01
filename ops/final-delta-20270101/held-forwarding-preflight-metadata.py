import hashlib,json,re,subprocess
from pathlib import Path
allow={"servgo.ru","www.servgo.ru","growth.servgo.ru","promo.servgo.ru","mail.servgo.ru","smena.servgo.ru","tech.servgo.ru","gid.servgo.ru","sto.servgo.ru","grunvald.qzz.io","yaprotestant.servgo.ru"}
p=subprocess.run(["/usr/sbin/nginx","-T"],capture_output=True,text=True,timeout=25)
assert p.returncode==0
rows=[];current=None;source=None;depth=0;sd=0
lines=[]
for raw in p.stdout.splitlines():
 if raw.strip().startswith("#"):lines.append(raw);continue
 lines.extend(re.split(r"(?<=[;{}])",raw))
for raw in lines:
 line=raw.strip()
 m=re.fullmatch(r"# configuration file (/etc/nginx/(?:sites-enabled|conf.d)/[A-Za-z0-9_.-]+):",line)
 if m:source=m.group(1);continue
 if line.startswith("# configuration file "):source=None;continue
 if not line or line.startswith("#"):continue
 if re.fullmatch(r"server\s*\{.*",line):
  current={"source_config":source,"server_names":[],"listen":[]};sd=depth+1;rows.append(current)
 if current:
  m=re.match(r"(server_name|listen|ssl_certificate|ssl_certificate_key|client_max_body_size|proxy_read_timeout)\s+(.+?);",line)
  if m:
   k,v=m.groups();v=v.strip()
   if k=="server_name":current["server_names"]+=[a for a in v.split() if a in allow]
   elif k=="listen" and re.fullmatch(r"[0-9A-Za-z_.:\[\] -]{1,80}",v):current[k].append(v)
   elif k in {"ssl_certificate","ssl_certificate_key"} and re.fullmatch(r"/etc/[A-Za-z0-9_./-]{1,250}",v):current[k]=v
   elif k in {"client_max_body_size","proxy_read_timeout"} and re.fullmatch(r"[0-9]{1,5}[mksh]?",v):current[k]=v
 depth+=line.count("{")-line.count("}")
 if current and depth<sd:current=None
out=[]
for r in rows:
 if not r["server_names"] or not r.get("ssl_certificate") or not r.get("ssl_certificate_key") or not r["source_config"]:continue
 cert=Path(r["ssl_certificate"]);key=Path(r["ssl_certificate_key"]);path=Path(r["source_config"])
 if not cert.is_file() or not key.is_file() or not path.is_file():continue
 r["source_config_sha256"]=hashlib.sha256(path.read_bytes()).hexdigest()
 valid=subprocess.run(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkend","14400"],capture_output=True,timeout=10).returncode==0
 r["certificate_valid_4h"]=valid
 for h in r["server_names"]:
  m=subprocess.run(["/usr/bin/openssl","x509","-in",str(cert),"-noout","-checkhost",h],capture_output=True,text=True,timeout=10)
  out.append({"hostname":h,"source_config":r["source_config"],"source_config_sha256":r["source_config_sha256"],"old_cert_path":str(cert),"old_key_path":str(key),"old_cert_valid_4h":valid,"old_cert_hostname_match":"does match certificate" in m.stdout,"client_max_body_size":r.get("client_max_body_size"),"proxy_read_timeout":r.get("proxy_read_timeout")})
print(json.dumps({"source":"servgo155","held_forwarding_preflight_metadata_only":True,"hosts":out,"secret_values_printed":False},sort_keys=True))
