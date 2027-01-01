"""Read-only exact retired Elitles app scope isolation; never execute old app code or emit credentials."""
import json,re,subprocess,urllib.parse
OLD="elitlesbot_app";RENAMED="elitlesbot_app-retired-20270101";DB="elitlesbot_db";NETWORK="elitlesbot_default"
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def call(args):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=20).stdout
def inspect(name):return json.loads(call(["/usr/bin/docker","inspect",name]))[0]
def env(o):return dict(x.split("=",1) for x in o.get("Config",{}).get("Env",[]) if "=" in x)
def nets(o):return set(o.get("NetworkSettings",{}).get("Networks",{}))
def db_fields(e):
    hosts=[];users=[];passwords=[];databases=[]
    for k,v in e.items():
        u=k.upper()
        if u in {"DATABASE_URL","DB_URL","POSTGRES_URL","SQLALCHEMY_DATABASE_URI"}:
            q=urllib.parse.urlsplit(v)
            hosts.append(q.hostname);users.append(urllib.parse.unquote(q.username or ""));passwords.append(urllib.parse.unquote(q.password or ""));databases.append(q.path.lstrip("/"))
        elif u in {"DB_HOST","POSTGRES_HOST","PGHOST","DATABASE_HOST"}:hosts.append(v)
        elif u in {"DB_USER","POSTGRES_USER","PGUSER","DATABASE_USER"}:users.append(v)
        elif u in {"DB_PASSWORD","POSTGRES_PASSWORD","PGPASSWORD","DATABASE_PASSWORD"}:passwords.append(v)
        elif u in {"DB_NAME","POSTGRES_DB","PGDATABASE","DATABASE_NAME"}:databases.append(v)
    return hosts,users,passwords,databases
def exact(values,expected):return bool(values) and bool(expected) and all(v==expected for v in values)
def verify_isolation():
    names=set(call(["/usr/bin/docker","ps","-a","--format","{{.Names}}"]).splitlines())
    apps=names & {OLD,RENAMED}
    require(len(apps)<=1,"multiple retired app identities")
    db=inspect(DB);require(db["Name"]=="/"+DB and db["State"]["Running"] is True and nets(db)=={NETWORK},"dedicated retired database identity drift")
    db_env=env(db);active=[inspect("ai-growth-os-postgres-1"),inspect("sushef-postgres-1")]
    require(all(NETWORK not in nets(x) for x in active),"retired network overlaps active DB")
    net=json.loads(call(["/usr/bin/docker","network","inspect",NETWORK]))[0]
    peers={v.get("Name") for v in (net.get("Containers") or {}).values()}
    require(DB in peers and peers.issubset({DB}|apps),"retired network has unrelated peer")
    # The exact retired DB role/database cannot overlap host PG roles/databases.
    roles=set(call(["/usr/sbin/runuser","-u","postgres","--","/usr/bin/psql","-Atqc","SELECT rolname FROM pg_roles"]).splitlines())
    dbs=set(call(["/usr/sbin/runuser","-u","postgres","--","/usr/bin/psql","-Atqc","SELECT datname FROM pg_database"]).splitlines())
    user=db_env.get("POSTGRES_USER","postgres");password=db_env.get("POSTGRES_PASSWORD");dbname=db_env.get("POSTGRES_DB",user)
    require(user and password and dbname and user not in roles and dbname not in dbs,"retired DB credentials overlap host PG")
    require(all(password!=env(x).get("POSTGRES_PASSWORD") for x in active),"retired DB password overlaps active DB")
    for name in apps:
        o=inspect(name);h=o["HostConfig"];e=env(o)
        require(o["Name"]=="/"+name and not o["Mounts"] and nets(o)=={NETWORK} and h.get("NetworkMode")==NETWORK,"retired app mount/network drift")
        require(not h.get("Privileged") and not h.get("CapAdd") and not h.get("PidMode") and not h.get("PortBindings"),"retired app gained host access")
        hosts,users,passwords,databases=db_fields(e)
        allowed={"localhost","127.0.0.1","::1",DB}
        for entry in db.get("NetworkSettings",{}).get("Networks",{}).values():
            allowed.update(entry.get("Aliases") or []);allowed.update(entry.get("DNSNames") or [])
            if entry.get("IPAddress"):allowed.add(entry["IPAddress"])
        require(bool(hosts) and all(x in allowed for x in hosts),"retired app DB host drift")
        require(exact(users,user) and exact(passwords,password) and exact(databases,dbname),"retired app DB identity drift")
        extras={k for k in e if re.search(r"TOKEN|KEY|SECRET|PASSWORD",k,re.I) and not re.search(r"DB|POSTGRES|PGPASSWORD|DATABASE",k,re.I)}
        require(extras.issubset({"GPG_KEY","TELEGRAM_BOT_TOKEN"}),"retired app gained unrelated credential")
    return {"retired_db_excluded":DB,"retired_app_present":bool(apps),"dedicated_only":True,"no_active_data_scope_overlap":True}

try:print(json.dumps(verify_isolation(),sort_keys=True))
except RuntimeError as exc:print("RETIRED_SCOPE_GUARD_BLOCKED",str(exc));raise SystemExit(2)
except Exception as exc:print("RETIRED_SCOPE_GUARD_BLOCKED",type(exc).__name__);raise SystemExit(2)
