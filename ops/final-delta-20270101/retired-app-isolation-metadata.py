import json,subprocess,urllib.parse,re
def cmd(a):
 return subprocess.run(a,check=True,capture_output=True,text=True,timeout=15).stdout
def inspect(n):return json.loads(cmd(["/usr/bin/docker","inspect",n]))[0]
def env(o):
 return dict(x.split("=",1) for x in o.get("Config",{}).get("Env",[]) if "=" in x)
def nets(o):return set(o.get("NetworkSettings",{}).get("Networks",{}))
def aliases(o):
 return {o["Name"].lstrip("/")} | {a for n in o.get("NetworkSettings",{}).get("Networks",{}).values() for a in (n.get("Aliases") or [])}
names=set(cmd(["/usr/bin/docker","ps","-a","--format","{{.Names}}"]).splitlines())
old=[n for n in ("elitlesbot_app","elitlesbot_app-retired-20270101") if n in names]
out={"source":"servgo155","readonly":True,"retired_names_present":old}
db=inspect("elitlesbot_db");active=[inspect(n) for n in ("ai-growth-os-postgres-1","sushef-postgres-1")]
dedicated_nets=nets(db);de=env(db);shared_nets=set.union(set(),*(nets(x) for x in active))
out["dedicated_db"]={"running":db["State"]["Running"],"network_names":sorted(dedicated_nets),"active_db_network_overlap":bool(dedicated_nets&shared_nets),"mount_count":len(db["Mounts"])}
for n in old:
 o=inspect(n);e=env(o);h=o["HostConfig"];hosts=[];users=[];passwords=[];databases=[]
 for k,v in e.items():
  u=k.upper()
  if u in {"DATABASE_URL","DB_URL","POSTGRES_URL","SQLALCHEMY_DATABASE_URI"}:
   try:
    q=urllib.parse.urlsplit(v);hosts.append(q.hostname);users.append(urllib.parse.unquote(q.username or ""));passwords.append(urllib.parse.unquote(q.password or ""));databases.append(q.path.lstrip("/"))
   except Exception:pass
  elif u in {"DB_HOST","POSTGRES_HOST","PGHOST","DATABASE_HOST"}:hosts.append(v)
  elif u in {"DB_USER","POSTGRES_USER","PGUSER","DATABASE_USER"}:users.append(v)
  elif u in {"DB_PASSWORD","POSTGRES_PASSWORD","PGPASSWORD","DATABASE_PASSWORD"}:passwords.append(v)
  elif u in {"DB_NAME","POSTGRES_DB","PGDATABASE","DATABASE_NAME"}:databases.append(v)
 def exact(values,expect):return bool(values) and bool(expect) and all(v==expect for v in values)
 # Read computed equality only; address or credential values never emitted.
 dbe=env(db)
 network_peers=[]
 for net in sorted(nets(o)):
  nn=json.loads(cmd(["/usr/bin/docker","network","inspect",net]))[0]
  network_peers.append({"name":net,"peers":sorted(x.get("Name","") for x in (nn.get("Containers") or {}).values()),"internal":bool(nn.get("Internal"))})
 out.setdefault("apps",{})[n]={"running":o["State"]["Running"],"mount_count":len(o["Mounts"]),"network_mode":h.get("NetworkMode"),"networks":network_peers,"dedicated_db_same_network":bool(nets(o)&dedicated_nets),"active_db_network_overlap":bool(nets(o)&shared_nets),"db_host_configured":bool(hosts),"db_hosts_only_dedicated_alias":bool(hosts) and all(x in aliases(db) for x in hosts),"db_user_matches_dedicated":exact(users,dbe.get("POSTGRES_USER","postgres")),"db_password_matches_dedicated":exact(passwords,dbe.get("POSTGRES_PASSWORD")),"db_name_matches_dedicated":exact(databases,dbe.get("POSTGRES_DB",dbe.get("POSTGRES_USER","postgres"))),"db_password_matches_any_active":any(x and x==env(dd).get("POSTGRES_PASSWORD") for x in passwords for dd in active),"db_env_key_names":sorted(k for k in e if re.search(r"DB|POSTGRES|PGHOST|PGUSER|PGPASSWORD|PGDATABASE|DATABASE",k,re.I)),"other_secret_key_names":sorted(k for k in e if re.search(r"TOKEN|KEY|SECRET|PASSWORD",k,re.I) and not re.search(r"DB|POSTGRES|PGPASSWORD|DATABASE",k,re.I)),"privileged":bool(h.get("Privileged")),"pid_mode":h.get("PidMode"),"cap_add_present":bool(h.get("CapAdd")),"extra_hosts_present":bool(h.get("ExtraHosts")),"published_ports":bool(h.get("PortBindings"))}
 # Classify configured DB hostname only; DNSNames/IPAddress are local metadata.
 dbn=db.get("NetworkSettings",{}).get("Networks",{})
 da=aliases(db)|{a for x in dbn.values() for a in (x.get("DNSNames") or [])}|{x.get("IPAddress") for x in dbn.values()}
 extra=h.get("ExtraHosts") or []
 extra_names={x.split(":",1)[0] for x in extra}
 out["apps"][n]["db_host_classification"]=[{"dedicated_alias":v in da,"extra_host_alias":v in extra_names,"loopback":v in {"127.0.0.1","localhost","::1"},"empty":not v,"safe_internal_alias":v if v in da or v in extra_names or v in {"db","postgres","host.docker.internal","localhost","127.0.0.1"} else "other"} for v in hosts]
 out["apps"][n]["extra_host_gateway_only"]=bool(extra) and all(x.endswith(":host-gateway") for x in extra)
 # Check exact role/database existence in host PG by comparing locally, not emitting names.
 try:
  roles=set(cmd(["/usr/sbin/runuser","-u","postgres","--","/usr/bin/psql","-Atqc","SELECT rolname FROM pg_roles"]).splitlines())
  dbs=set(cmd(["/usr/sbin/runuser","-u","postgres","--","/usr/bin/psql","-Atqc","SELECT datname FROM pg_database"]).splitlines())
  out["apps"][n]["host_pg_role_match"]=any(x in roles for x in users if x)
  out["apps"][n]["host_pg_database_match"]=any(x in dbs for x in databases if x)
 except Exception:out["apps"][n]["host_pg_role_check"]="unavailable"
print(json.dumps(out,sort_keys=True))
