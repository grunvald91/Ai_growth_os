#!/usr/bin/env python3
"""Read-only service data/config/logical DB backup; encrypt before transport.
Only trusted GitHub script executes. No legacy service code is run or restored.
"""
import argparse,datetime as dt,hashlib,io,json,os,pathlib,re,sqlite3,stat,subprocess,sys,tarfile,tempfile
from pathlib import Path
KEY_FP="474f0a9f39ac67c3a51492ea715d0e25e86651260c5c75526d05e270646ae451"
TARGETS={"servgo155":"155.212.162.47","ru188":"188.120.254.223"}
APP_PREFIXES=("ai_growth","servgo","booking","bandbook","bandsong","eunoia","dsh","sushef","elitles","flight","aviation","mneby","telemt","mtproxy","mtproto","xray","hysteria","tproxy")
SKIP={".git",".cache","node_modules",".venv","venv","__pycache__",".npm",".cargo",".rustup","releases","build","dist","target","logs","cache"}
DATA={"data","storage","uploads","media","content","state","database","databases","db","photos","files","private","secrets"}
CONFIG_SUFFIX={".json",".yaml",".yml",".toml",".conf",".ini",".cfg",".env",".service",".socket",".timer",".pem",".key",".crt",".sql",".db",".sqlite",".sqlite3"}
MAX_FILES=100000
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def hash_file(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def call(args,*,timeout=30):
    result=subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout)
    return result.stdout
MAIL_DIRS=("/var/lib/servgo-owner-mail","/var/lib/servgo-photo-cache","/tmp/servgo-photo-cache","/opt/booking_bot/webapp/static/media_cache","/opt/booking-bot/webapp/static/media_cache","/opt/ai_growth_os/services/booking_bot/webapp/static/media_cache","/opt/ai_growth_os/current/services/booking_bot/webapp/static/media_cache","/etc/servgo","/etc/postfix","/etc/dovecot","/etc/opendkim","/etc/rspamd","/etc/exim4","/etc/mail","/var/mail","/var/vmail","/var/spool/mail","/var/lib/dovecot","/var/lib/opendkim")
ENV_FILES=("/opt/ai_growth_os/.env","/opt/booking_bot/.env","/opt/booking-bot/.env","/opt/ai_growth_os/deploy/servgo_sso.env","/opt/ai_growth_os/deploy/booking_mcp.env","/opt/ai_growth_os/deploy/voice_api_key.env","/etc/servgo/mail.env","/etc/servgo/mail-gateway.env")
def root_scope():
    selected=set(Path(x) for x in MAIL_DIRS+ENV_FILES)
    # Read only known override values as data; never source or print env values.
    for f in ENV_FILES:
        p=Path(f)
        if not p.is_file() or p.is_symlink():continue
        try:
            for line in p.read_text(errors="replace").splitlines():
                m=re.fullmatch(r"\s*(?:export\s+)?(?:SERVGO_MAIL_DATA_DIR|SERVGO_PHOTO_CACHE_DIR)\s*=\s*['\"]?(/(?:var/lib/servgo[-_][a-zA-Z0-9_./-]+|opt/(?:ai_growth_os|booking_bot)/[a-zA-Z0-9_./-]+))['\"]?\s*",line)
                if not m:continue
                x=Path(m.group(1))
                if ".." not in x.parts and x.resolve()==x:selected.add(x)
        except OSError:pass
    # Remove nested selected roots to avoid duplicate entries.
    result=[]
    for p in sorted(selected,key=lambda x:(len(x.parts),str(x))):
        if not p.exists() or p.is_symlink() or not (p.is_dir() or p.is_file()):continue
        if any(q.is_dir() and p.is_relative_to(q) for q in result):continue
        result.append(p)
    return sorted(result)
def target_check(name):
    expected=TARGETS[name]
    addresses={a.get("local") for i in json.loads(call(["/usr/sbin/ip","-j","-4","addr","show"])) for a in i.get("addr_info",[])}
    require(expected in addresses,"wrong source host")
def include(root,path):
    lower=path.name.lower()
    # Active lock and temporary cache files are not durable application data.
    if lower.endswith((".lock",".tmp",".pid")) or lower in {"lock","campaign-worker.lock"}:return False
    return True
def entries(roots):
    result=[]
    for root in roots:
        if root.is_file():result.append(root);continue
        for folder,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=sorted(x for x in dirs if x.lower() not in SKIP)
            for n in dirs+sorted(files):
                p=Path(folder)/n
                st=p.lstat()
                if stat.S_ISLNK(st.st_mode) and include(root,p):result.append(p)
                elif stat.S_ISREG(st.st_mode) and include(root,p):result.append(p)
            require(len(result)<=MAX_FILES,"file count limit")
    return sorted(set(result))
def pg_cmds():
    clusters=[]
    try:
        out=call(["/usr/bin/pg_lsclusters","--no-header"])
        for line in out.splitlines():
            fields=line.split()
            if len(fields)>=4 and fields[3]=="online" and fields[2].isdigit():
                port=fields[2];base=["/usr/sbin/runuser","-u","postgres","--"]
                clusters.append(("host-"+port,base+["psql","-p",port,"-d","postgres","-XAt"],lambda db,b=base,p=port:b+["pg_dump","-p",p,"-Fc","--dbname="+db],base+["pg_dumpall","-p",port,"--globals-only"],base+["pg_restore","-l"]))
    except (FileNotFoundError,subprocess.CalledProcessError):pass
    try:
        out=call(["/usr/bin/docker","ps","--format","{{.Names}}\t{{.Image}}"])
        for line in out.splitlines():
            fields=line.split("\t")
            if len(fields)!=2 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}",fields[0]):continue
            name,image=fields
            if not re.match(r"^(?:docker\.io/(?:library/)?)?postgres(?::|@|$)",image):continue
            base=["/usr/bin/docker","exec","-i",name]
            psql=base+["sh","-c",'exec psql -XAt -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"']
            dump=lambda db,b=base:b+["sh","-c",'exec pg_dump -Fc -U "${POSTGRES_USER:-postgres}" --dbname="$1"',"_",db]
            globals_cmd=base+["sh","-c",'exec pg_dumpall -U "${POSTGRES_USER:-postgres}" --globals-only']
            clusters.append(("docker-"+name,psql,dump,globals_cmd,base+["pg_restore","-l"]))
    except (FileNotFoundError,subprocess.CalledProcessError):pass
    return clusters
def run_dump(args,path):
    with path.open("xb") as f:
        subprocess.run(args,stdout=f,stderr=subprocess.PIPE,check=True,timeout=900)
        f.flush();os.fsync(f.fileno())
    require(path.stat().st_size>0,"empty database dump")
def pg_snapshots(work):
    out=[];inventory=[]
    q="SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY datname;"
    for i,(name,psql,dump,globals_cmd,restore) in enumerate(pg_cmds()):
        rows=subprocess.run(psql,input=q+"\n",capture_output=True,text=True,check=True,timeout=20).stdout.splitlines()
        require(rows and len(rows)<=100 and all(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}",x) for x in rows),"invalid database inventory")
        glob=work/f"pg-{i}-globals.sql";run_dump(globals_cmd,glob);out.append((glob,"postgres/"+str(i)+"/globals.sql"))
        for j,db in enumerate(rows):
            dst=work/f"pg-{i}-{j}.dump";run_dump(dump(db),dst)
            with dst.open("rb") as source:
                subprocess.run(restore,stdin=source,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=120)
            out.append((dst,"postgres/"+str(i)+"/"+str(j)+".dump"));inventory.append({"cluster":name,"database":db,"archive":"postgres/"+str(i)+"/"+str(j)+".dump","sha256":hash_file(dst),"structural_check":"pg_restore-list"})
    return out,inventory
def sqlite_snapshots(paths,work):
    out={}
    for i,p in enumerate(paths):
        if p.is_symlink() or not p.is_file():continue
        with p.open("rb") as f:magic=f.read(16)
        if magic!=b"SQLite format 3\x00":continue
        dst=work/f"sqlite-{i}.db"
        with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=30) as src,sqlite3.connect(dst) as db:
            src.backup(db)
            require(db.execute("PRAGMA integrity_check").fetchall()==[("ok",)],"SQLite integrity failed")
        out[p]=dst
    return out
def archive_one(tar,path,name,manifest,original=None):
    st=path.stat();sha=hash_file(path);info=tar.gettarinfo(str(path),arcname=name)
    require(info.isreg(),"nonregular archive source")
    if original:
        meta=original.stat();info.uid=meta.st_uid;info.gid=meta.st_gid;info.mode=stat.S_IMODE(meta.st_mode)
    with path.open("rb") as f:tar.addfile(info,f)
    after=path.stat();require((st.st_size,st.st_mtime_ns,st.st_ino)==(after.st_size,after.st_mtime_ns,after.st_ino) and hash_file(path)==sha,"source changed during backup")
    manifest["entries"].append({"name":name,"size":info.size,"sha256":sha})
def backup(name,here):
    os.umask(0o077);target_check(name)
    from cryptography.hazmat.primitives import serialization
    from mnebyvpn_seal import public_fp
    require(public_fp(serialization.load_pem_public_key((here/"mnebyvpn-recovery-public.pem").read_bytes()))==KEY_FP,"wrong recovery key")
    roots=root_scope();paths=entries(roots)
    base=Path("/var/backups/mnebyvpn-sealed");base.mkdir(mode=0o700,parents=False,exist_ok=True)
    st=base.lstat();require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077,"unsafe backup directory")
    stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output=base/("servgo155-mail-media-"+stamp+".tar.gz.mnebak")
    manifest={"format":2,"created_utc":stamp,"source":name,"scope":"targeted owner mail SQLite/attachments, photo/media caches and exact runtime configs; no old code execution","roots":[str(p) for p in roots],"entries":[],"postgresql":[],"sqlite_snapshots":[],"limitations":[]}
    with tempfile.TemporaryDirectory(prefix="migration-data-",dir="/var/tmp") as folder:
        work=Path(folder);dumps=[];logical=[];manifest["postgresql"]=logical
        manifest["limitations"].append("PostgreSQL intentionally excluded; separate existing ServGo155 logical backup receipts cover it.")
        for engine in ("mysql","redis","mongodb"):
            p=Path("/var/lib")/engine
            if p.is_dir() and any(p.iterdir()):manifest["limitations"].append("Logical backup required for "+engine)
        snaps=sqlite_snapshots(paths,work);manifest["sqlite_snapshots"]=[str(p) for p in snaps]
        proc=subprocess.Popen([sys.executable,str(here/"mnebyvpn_seal.py"),"encrypt","--public-key",str(here/"mnebyvpn-recovery-public.pem"),"--output",str(output)],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=proc.stdin,mode="w|gz",dereference=False) as tar:
                for p in paths:
                    if any(str(p)==str(db)+suffix for db in snaps for suffix in ("-wal","-shm","-journal")):continue
                    name_in="rootfs/"+str(p).lstrip("/")
                    if p.is_symlink():
                        manifest["entries"].append({"name":name_in,"symlink":os.readlink(p)})
                    else:archive_one(tar,snaps.get(p,p),name_in,manifest,original=p if p in snaps else None)
                for p,n in dumps:archive_one(tar,p,n,manifest)
                raw=json.dumps(manifest,sort_keys=True).encode();info=tarfile.TarInfo("MANIFEST.json");info.size=len(raw);info.mode=0o600;tar.addfile(info,io.BytesIO(raw))
            proc.stdin.close();require(proc.wait(timeout=300)==0,"encryption failed")
        except BaseException:
            if proc.poll() is None:proc.kill();proc.wait()
            output.unlink(missing_ok=True);raise
    # Receipt contains no user data or database names. Ciphertext stays on source.
    result={"backup_filename":output.name,"ciphertext_sha256":hash_file(output),"ciphertext_bytes":output.stat().st_size,"recipient_fingerprint":KEY_FP,"postgresql_databases":len(logical),"sqlite_snapshots":len(snaps),"file_count":len(manifest["entries"]),"limitations_count":len(manifest["limitations"]),"owner_mail_path_present":any(str(p).startswith("/var/lib/servgo-owner-mail") for p in roots),"photo_cache_path_present":any("photo-cache" in str(p) for p in roots),"media_cache_path_present":any("media_cache" in str(p) for p in roots),"targeted_roots_detected":len(roots),"ciphertext_only":True}
    print(json.dumps(result,sort_keys=True),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument("--source",choices=sorted(TARGETS),required=True);a=p.parse_args()
    try:require(os.geteuid()==0,"root source needed");backup(a.source,Path(__file__).resolve().parent);return 0
    except Exception:print("MIGRATION_SEALED_BACKUP_BLOCKED=true",file=sys.stderr);return 2
if __name__=="__main__":raise SystemExit(main())
