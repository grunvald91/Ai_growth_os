"""Exact bounded final reconciliation supplement, only missing data from authenticated final manifest."""
import datetime as dt,hashlib,importlib.util,io,json,os,re,stat,subprocess,sys,tarfile
from pathlib import Path
here=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("delta",here/"final-delta.py");d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
PRESTATE="9f69afac3a6884e5b7ff3ff121a18bf9e1bfddd9fd38c79e87891d23930e9450"
FINAL_SHA="272f9654da9ce681bae0f1e949c379f33c287ed85dc951acc95f24015972c76c"
def gate(path):
    d.require(path.is_file() and not path.is_symlink() and path.stat().st_size<=16000,"missing reconcile approval")
    g=json.loads(path.read_text())
    d.require(set(g)=={"schema_version","source","approved_at","operator_approved","target_writers_held","source_final_ciphertext_sha256","prestate_sha256","items"} and g["schema_version"]==1 and g["source"]=="servgo155" and g["operator_approved"] is True and g["target_writers_held"] is True and g["source_final_ciphertext_sha256"]==FINAL_SHA and g["prestate_sha256"]==PRESTATE,"wrong reconcile authority")
    d.require(-30<=(dt.datetime.now(dt.timezone.utc)-d.parse_time(g["approved_at"])).total_seconds()<=900,"stale reconcile approval")
    d.require(isinstance(g["items"],list) and 1<=len(g["items"])<=3,"exact missing set bound")
    names=set();total=0
    for x in g["items"]:
        d.require(set(x)=={"name","size","sha256"} and isinstance(x["name"],str) and x["name"].startswith("rootfs/") and not Path(x["name"]).is_absolute() and ".." not in Path(x["name"]).parts and re.fullmatch(r"[0-9a-f]{64}",x["sha256"]) and type(x["size"]) is int and 0<=x["size"]<=128*1024**2,"invalid exact missing reference")
        d.require(x["name"] not in names,"duplicate missing reference");names.add(x["name"]);total+=x["size"]
    d.require(total<=128*1024**2,"missing file byte bound")
    return g
def held():
    marker=Path("/var/lib/mneby-migration/servgo155-writer-hold")
    d.require(marker.is_file() and not marker.is_symlink() and json.loads(marker.read_text()).get("state_sha256")==PRESTATE,"hold receipt mismatch")
    d.target_check("servgo155");d.gate_check("servgo155",here/"QUIESCED.json")
def backup(g):
    os.umask(0o077);d.require(os.geteuid()==0,"root required");held()
    from cryptography.hazmat.primitives import serialization
    from mnebyvpn_seal import public_fp
    d.require(public_fp(serialization.load_pem_public_key((here/"mnebyvpn-recovery-public.pem").read_bytes()))==d.KEY_FP,"wrong recovery recipient")
    inventory,_,_,_,_=d.selected_files("servgo155")
    chosen=[]
    for x in g["items"]:
        e=inventory.get(x["name"]);d.require(e is not None and e["size"]==x["size"] and e["sha256"]==x["sha256"] and not e.get("sqlite"),"missing data no longer matches final exact inventory")
        p=Path("/"+x["name"].removeprefix("rootfs/"));d.require(p.is_file() and not p.is_symlink() and p.resolve()==p and stat.S_ISREG(p.lstat().st_mode),"unsafe exact file")
        chosen.append((p,x))
    stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output=Path("/var/backups/mnebyvpn-sealed")/("servgo155-final-delta-"+stamp+".tar.gz.mnebak")
    d.require(not output.exists() and not output.is_symlink(),"refuse overwrite")
    manifest={"format":4,"source":"servgo155","created_utc":stamp,"scope":"exact missing-only supplemental files from authenticated final inventory; no replacement full snapshot","source_final_ciphertext_sha256":FINAL_SHA,"prestate_sha256":PRESTATE,"entries":[]}
    proc=subprocess.Popen([sys.executable,str(here/"mnebyvpn_seal.py"),"encrypt","--public-key",str(here/"mnebyvpn-recovery-public.pem"),"--output",str(output)],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdin,mode="w|gz",dereference=False) as tar:
            for p,x in chosen:
                d.require(d.hash_file(p)==x["sha256"] and p.stat().st_size==x["size"],"source file changed")
                d.archive_one(tar,p,x["name"],manifest)
            raw=json.dumps(manifest,sort_keys=True).encode();info=tarfile.TarInfo("MANIFEST.json");info.size=len(raw);info.mode=0o600;tar.addfile(info,io.BytesIO(raw))
        proc.stdin.close();d.require(proc.wait(timeout=180)==0,"supplement encryption failed");held()
    except BaseException:
        if proc.poll() is None:proc.kill();proc.wait()
        output.unlink(missing_ok=True);raise
    print(json.dumps({"backup_filename":output.name,"ciphertext_bytes":output.stat().st_size,"ciphertext_sha256":d.hash_file(output),"ciphertext_only":True,"exact_missing_items":len(chosen),"quiesced_writers_rechecked":True,"source_final_ciphertext_sha256":FINAL_SHA},sort_keys=True))
if __name__=="__main__":
    try:backup(gate(here/"RECONCILE-APPROVED.json"))
    except d.GuardError as exc:print("RECONCILE_BLOCKED guard="+str(exc),file=sys.stderr);raise SystemExit(2)
    except Exception as exc:print("RECONCILE_BLOCKED category="+type(exc).__name__,file=sys.stderr);raise SystemExit(2)
