#!/usr/bin/env python3
"""Read-only exact ServGo product volume data snapshot, sealed before transport.
No database engine volumes, no executable/code copying. Container association metadata encrypted.
"""
import datetime as dt,hashlib,io,json,os,pathlib,re,stat,subprocess,sys,tarfile
from pathlib import Path
HOST="155.212.162.47"
VOLUME="ai-growth-os_company_products"
ROOT=Path("/var/lib/docker/volumes")/VOLUME/"_data"
KEY_FP="474f0a9f39ac67c3a51492ea715d0e25e86651260c5c75526d05e270646ae451"
SAFE_EXT={".jpg",".jpeg",".png",".webp",".gif",".avif",".bmp",".tif",".tiff",".heic",".heif",".pdf",".csv",".json",".txt",".md",".docx",".xlsx",".pptx",".mp4",".mov",".m4a",".mp3",".wav",".ogg",".webm",".ico"}
CODE_EXT={".sh",".bash",".zsh",".py",".pyc",".js",".mjs",".cjs",".ts",".tsx",".jsx",".php",".rb",".pl",".pm",".go",".rs",".c",".h",".cpp",".java",".class",".jar",".dll",".so",".dylib",".exe",".msi",".bat",".cmd",".ps1",".wasm",".html",".htm",".svg",".desktop",".service"}
ENGINE_MARKERS={"PG_VERSION","pg_wal","dump.rdb","appendonlydir","WiredTiger","ibdata1","collections"}
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def call(args,timeout=30):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout).stdout
def hash_file(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def scope_entry(path,st):
    if not stat.S_ISREG(st.st_mode):return "nonregular"
    if st.st_mode&0o111:return "executable"
    ext=path.suffix.lower()
    if ext in CODE_EXT:return "code"
    if ext in SAFE_EXT:return "data"
    with path.open("rb") as f:b=f.read(32)
    if b.startswith((b"\xff\xd8\xff",b"\x89PNG\r\n\x1a\n",b"GIF87a",b"GIF89a",b"%PDF-",b"BM",b"II*\x00",b"MM\x00*")) or b[:4]==b"RIFF" and b[8:12] in (b"WEBP",b"WAVE") or b[4:8]==b"ftyp":return "data"
    return "unknown"
def opaque_type(path):
    with path.open("rb") as f:b=f.read(4096)
    if b.startswith((b"\x7fELF",b"MZ",b"#!",b"\xfe\xed\xfa\xce",b"\xfe\xed\xfa\xcf",b"\xcf\xfa\xed\xfe",b"\xca\xfe\xba\xbe",b"\x00asm")):
        return "suspected_executable"
    if b.startswith(b"PK\x03\x04"):return "zip_container"
    if b.startswith(b"SQLite format 3\x00"):return "sqlite_candidate"
    if b.startswith(b"glTF"):return "gltf_binary"
    if b.startswith(b"OggS"):return "ogg_audio"
    if b.startswith(b"ID3"):return "mp3_audio"
    if b.startswith(b"\x1f\x8b"):return "gzip_container"
    if b.startswith(b"7z\xbc\xaf\x27\x1c"):return "7z_container"
    if b.startswith(b"Rar!"):return "rar_container"
    if not b:return "empty_data"
    try:
        text=b.decode("utf-8").lstrip("\ufeff \t\r\n")
        if not text:return "utf8_text"
        if re.search(r"(?im)^\s*(?:#!|<\?php|<script\b|import\s+\S+\s+from\s+|from\s+\S+\s+import\s+|def\s+\w+\s*\(|function\s+\w+\s*\()",text):return "suspected_code"
        if text[0] in "{[":return "json_candidate"
        if text.startswith("<?xml"):return "xml_candidate"
        if "\x00" not in text:return "utf8_text"
    except UnicodeDecodeError:pass
    return "opaque_binary"
def inventory():
    names=call(["/usr/bin/docker","volume","ls","--format","{{.Name}}"]).splitlines()
    container_ids=call(["/usr/bin/docker","ps","-a","--format","{{.ID}}"]).splitlines()
    associations={}
    # Format only names/image/status/mounts; never inspect environment or command.
    for cid in container_ids:
        require(re.fullmatch(r"[0-9a-f]{12,64}",cid),"invalid container ID")
        line=call(["/usr/bin/docker","inspect","--format","{{.Name}}\t{{.Config.Image}}\t{{.State.Status}}\t{{json .Mounts}}",cid]).strip()
        fields=line.split("\t",3);require(len(fields)==4,"invalid container mount inventory")
        mounts=json.loads(fields[3])
        for x in mounts:
            if x.get("Type")!="volume":continue
            name=x.get("Name")
            associations.setdefault(name,[]).append({"container":fields[0],"image":fields[1],"status":fields[2],"destination":x.get("Destination"),"rw":bool(x.get("RW"))})
    rows=[]
    for name in sorted(set(names)):
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}",name),"invalid volume name")
        fields=call(["/usr/bin/docker","volume","inspect","--format","{{.Driver}}\t{{.Mountpoint}}",name]).strip().split("\t")
        require(len(fields)==2,"invalid volume metadata")
        driver,mount=fields;path=Path(mount);expected=Path("/var/lib/docker/volumes")/name/"_data"
        mapped=associations.get(name,[])
        engine=any(re.search(r"(postgres|postgis|pgvector|redis|qdrant|mysql|mariadb|mongo|elastic)",x["image"],re.I) or re.search(r"/(postgresql|pgdata|redis|qdrant|mysql|mongodb)(/|$)",x["destination"] or "",re.I) for x in mapped)
        if path==expected and path.is_dir() and not path.is_symlink():
            engine=engine or any((path/x).exists() for x in ENGINE_MARKERS)
        status="engine_excluded" if engine else "exact_product_volume" if name==VOLUME else "unclassified_not_copied"
        rows.append({"name":name,"driver":driver,"mount":mount,"associations":mapped,"status":status})
    return rows
def backup():
    os.umask(0o077);require(os.geteuid()==0,"root source required")
    addresses={a.get("local") for i in json.loads(call(["/usr/sbin/ip","-j","-4","addr","show"])) for a in i.get("addr_info",[])}
    require(HOST in addresses,"wrong source host")
    here=Path(__file__).resolve().parent
    from cryptography.hazmat.primitives import serialization
    from mnebyvpn_seal import public_fp
    require(public_fp(serialization.load_pem_public_key((here/"mnebyvpn-recovery-public.pem").read_bytes()))==KEY_FP,"wrong public recovery key")
    rows=inventory();match=[x for x in rows if x["name"]==VOLUME]
    require(len(match)==1 and match[0]["driver"]=="local" and match[0]["mount"]==str(ROOT) and match[0]["status"]=="exact_product_volume","untrusted product volume scope")
    require(ROOT.is_dir() and not ROOT.is_symlink() and ROOT.resolve()==ROOT and not any((ROOT/x).exists() for x in ENGINE_MARKERS),"unsafe volume path")
    base=Path("/var/backups/mnebyvpn-sealed");st=base.lstat();require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077,"unsafe backup directory")
    stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output=base/("servgo155-products-quarantine-"+stamp+".tar.gz.mnebak")
    counters={"data":0,"nonregular":0,"executable":0,"code":0,"unknown":0,"quarantined":0,"suspected_code":0,"suspected_executable":0}
    unknown_types={};unknown_extensions={}
    manifest={"format":3,"created_utc":stamp,"source":"servgo155","scope":"exact product volume previously unknown nonexecutable data quarantine; never deploy without review; excludes executable/code, no old DB engines","entries":[],"postgresql":[],"sqlite_snapshots":[],"limitations":[],"docker_volumes":rows,"service_inventory":[],"exclusions":counters,"unknown_types":unknown_types,"unknown_extensions":unknown_extensions}
    proc=subprocess.Popen([sys.executable,str(here/"mnebyvpn_seal.py"),"encrypt","--public-key",str(here/"mnebyvpn-recovery-public.pem"),"--output",str(output)],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdin,mode="w|gz",dereference=False) as tar:
            for folder,dirs,files in os.walk(ROOT,followlinks=False):
                kept=[]
                for d in sorted(dirs):
                    p=Path(folder)/d
                    if p.is_symlink():counters["nonregular"]+=1
                    elif d.lower() in {".git","node_modules","__pycache__",".venv","cache","build","dist"}:counters["code"]+=1
                    else:kept.append(d)
                dirs[:]=kept
                for f in sorted(files):
                    p=Path(folder)/f;st=p.lstat();status=scope_entry(p,st);counters[status]+=1
                    require(sum(counters.values())<=100000,"file count limit")
                    if status!="unknown":continue
                    kind=opaque_type(p)
                    ext=p.suffix.lower()
                    ext=ext if re.fullmatch(r"\.[a-z0-9]{1,12}",ext) else ("<none>" if not ext else "<other>")
                    unknown_types[kind]=unknown_types.get(kind,0)+1;unknown_extensions[ext]=unknown_extensions.get(ext,0)+1
                    if kind in {"suspected_executable","suspected_code"}:counters[kind]+=1;continue
                    counters["quarantined"]+=1
                    require(p.resolve()==p and p.is_relative_to(ROOT),"unsafe file path")
                    h=hash_file(p);name="rootfs/"+str(p).lstrip("/");info=tar.gettarinfo(str(p),arcname=name)
                    require(info.isreg(),"nonregular data member")
                    with p.open("rb") as src:tar.addfile(info,src)
                    after=p.stat();require((st.st_ino,st.st_size,st.st_mtime_ns)==(after.st_ino,after.st_size,after.st_mtime_ns) and hash_file(p)==h,"data changed during backup")
                    manifest["entries"].append({"name":name,"size":info.size,"sha256":h})
            for k in ("nonregular","executable","code","suspected_code","suspected_executable"):
                if counters[k]:manifest["limitations"].append("Excluded "+k+" entries: "+str(counters[k]))
            for row in rows:
                if row["status"]=="unclassified_not_copied":manifest["limitations"].append("Other unclassified volume requires review")
            raw=json.dumps(manifest,sort_keys=True).encode();info=tarfile.TarInfo("MANIFEST.json");info.size=len(raw);info.mode=0o600;tar.addfile(info,io.BytesIO(raw))
        proc.stdin.close();require(proc.wait(timeout=300)==0,"encryption failed")
    except BaseException:
        if proc.poll() is None:proc.kill();proc.wait()
        output.unlink(missing_ok=True);raise
    print(json.dumps({"backup_filename":output.name,"ciphertext_bytes":output.stat().st_size,"ciphertext_sha256":hash_file(output),"recipient_fingerprint":KEY_FP,"previous_allowlisted_data_files":counters["data"],"quarantined_unknown_files":counters["quarantined"],"unknown_types":unknown_types,"unknown_extensions":dict(sorted(unknown_extensions.items(),key=lambda x:(-x[1],x[0]))[:30]),"excluded_suspected_code":counters["suspected_code"],"excluded_suspected_executable":counters["suspected_executable"],"excluded_nonregular":counters["nonregular"],"excluded_executable":counters["executable"],"excluded_code":counters["code"],"unknown_candidates":counters["unknown"],"docker_volumes_detected":len(rows),"engine_volumes_excluded":sum(x["status"]=="engine_excluded" for x in rows),"unclassified_not_copied":sum(x["status"]=="unclassified_not_copied" for x in rows),"product_associations":len(match[0]["associations"]),"ciphertext_only":True},sort_keys=True),flush=True)
if __name__=="__main__":
    try:backup()
    except Exception:
        print("SERVGO_PRODUCT_VOLUME_BACKUP_BLOCKED",file=sys.stderr);sys.exit(2)
