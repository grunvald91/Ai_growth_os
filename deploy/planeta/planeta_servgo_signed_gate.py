#!/usr/bin/env python3
"""Synthetic-only signed Planeta CD gate. No SSH, sudo, Docker, deployment or live access."""
import argparse,base64,datetime as dt,fcntl,hashlib,json,os,pathlib,re,stat,subprocess,sys,tempfile
import planeta_servgo_release_guard as guard
import planeta_servgo_artifact as artifact
import planeta_servgo_transaction as transaction
MAX_ENVELOPE=64*1024
PIN_HOST_KEY="AAAAC3NzaC1lZDI1NTE5AAAAICKPg929ZjIGv9QtH7NF9dnoFDvFI31fWFbxRodnCWKh"
FILES=("plan.json","compose-proof.json","transaction-evidence.json")
NONCE=re.compile(r"[a-f0-9]{32}")
ED25519_SPKI_PREFIX=bytes.fromhex("302a300506032b6570032100")
def need(ok,label):guard.need(ok,label)
def digest(b):return hashlib.sha256(b).hexdigest()
def now_utc():return dt.datetime.now(dt.timezone.utc)
def canonical(x):return artifact.canonical_json(x)
def parse_canonical(raw,label,limit=262144):
 need(isinstance(raw,bytes) and 0<len(raw)<=limit,label+" size")
 try:o=json.loads(raw,object_pairs_hook=guard.unique_object)
 except Exception:raise guard.Refused(label+" invalid JSON") from None
 need(raw==canonical(o),label+" must be canonical JSON")
 return o
def private_dir(p):
 need(p.is_absolute() and p.resolve()==p and p.is_dir() and not p.is_symlink(),"unsafe fixture directory")
 st=p.lstat();need(st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o700,"fixture directory ownership/mode")
def safe_read(p,max_bytes=262144):
 need(p.is_absolute() and p.resolve()==p,"unsafe fixture path")
 fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
 try:
  st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=max_bytes,"fixture file ownership/mode/size")
  with os.fdopen(fd,"rb",closefd=False) as h:b=h.read(max_bytes+1)
  need(len(b)==st.st_size,"fixture file changed during read");return b
 finally:os.close(fd)
def spki(pub):
 # Exact Ed25519 only; no RSA/EC algorithm substitution.
 try:
  der=subprocess.check_output(["openssl","pkey","-pubin","-outform","DER"],input=pub,stderr=subprocess.DEVNULL,timeout=5)
 except Exception:raise guard.Refused("invalid signer public key") from None
 need(len(der)==44 and der.startswith(ED25519_SPKI_PREFIX),"signer must be Ed25519 SPKI")
 return digest(der)
def verify_signature(pub,payload,sig):
 need(len(sig)==64,"Ed25519 signature size")
 # Only public key, signed nonsecret ticket and signature in private temporary files.
 with tempfile.TemporaryDirectory(prefix="planeta-cd-synthetic-") as d:
  root=pathlib.Path(d)
  for n,b in (("public.pem",pub),("ticket.json",payload),("signature.bin",sig)):
   fd=os.open(root/n,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
   with os.fdopen(fd,"wb") as f:f.write(b)
  p=subprocess.run(["openssl","pkeyutl","-verify","-pubin","-inkey",str(root/"public.pem"),"-rawin","-in",str(root/"ticket.json"),"-sigfile",str(root/"signature.bin")],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
  need(p.returncode==0,"ticket signature invalid")
def verify_policy(raw,contract,pub):
 p=parse_canonical(raw,"policy")
 guard.keys(p,{"schema_version","mode","target","contract_sha256","signer_spki_sha256","allowed_service","source_base","review_commit","candidate_image_id","rollback_image_id","approved_plan_sha256","approved_compose_proof_sha256","approved_evidence_sha256","max_ticket_seconds","host_lock","production_apply"},"policy fields")
 need(type(p["schema_version"]) is int and p["schema_version"]==1 and p["mode"]=="synthetic-only" and p["production_apply"] is False,"live policy forbidden")
 guard.verify_contract(contract)
 need(p["target"]==contract["target"] and p["contract_sha256"]==digest(canonical(contract)),"policy target/contract pin drift")
 need(p["signer_spki_sha256"]==spki(pub),"policy signer pin drift")
 need(p["allowed_service"] in guard.RELEASE_ELIGIBLE and p["allowed_service"]!="growth-team-worker","single approved service")
 need(p["source_base"]==contract["source"]["base_commit"] and guard.pinned_digest(p["review_commit"],guard.GIT),"reviewed immutable source required")
 need(guard.pinned_digest(p["candidate_image_id"],guard.IMAGE) and p["rollback_image_id"]==contract["services"][p["allowed_service"]]["current_image_id"] and p["candidate_image_id"]!=p["rollback_image_id"],"candidate/rollback image policy drift")
 for k in ("approved_plan_sha256","approved_compose_proof_sha256","approved_evidence_sha256"):
  need(guard.pinned_digest(p[k],guard.SHA),"policy approved digest missing")
 need(type(p["max_ticket_seconds"]) is int and 1<=p["max_ticket_seconds"]<=300 and p["host_lock"]==transaction.LOCK,"policy time/host lock drift")
 return p
def verify_envelope(raw,policy,pub,now):
 e=parse_canonical(raw,"request envelope",MAX_ENVELOPE)
 guard.keys(e,{"ticket","signature_b64"},"request envelope fields")
 t=e["ticket"];guard.keys(t,{"schema_version","operation","nonce","issued_at","expires_at","target","service","source_base","review_commit","candidate_image_id","rollback_image_id","policy_sha256","plan_sha256","compose_proof_sha256","evidence_sha256","production_apply"},"ticket fields")
 need(type(t["schema_version"]) is int and t["schema_version"]==1 and t["operation"]=="synthetic-dry-run" and t["production_apply"] is False,"only synthetic dry-run operation")
 need(isinstance(t["nonce"],str) and NONCE.fullmatch(t["nonce"]) and set(t["nonce"])!={"0"},"ticket nonce")
 issued=transaction.timestamp(t["issued_at"]);expires=transaction.timestamp(t["expires_at"])
 need(issued<=now<=expires and 0<(expires-issued).total_seconds()<=policy["max_ticket_seconds"],"ticket expired, premature or too long")
 need(now-issued<=dt.timedelta(seconds=policy["max_ticket_seconds"]),"ticket stale")
 exact={"target":"target","service":"allowed_service","source_base":"source_base","review_commit":"review_commit","candidate_image_id":"candidate_image_id","rollback_image_id":"rollback_image_id","plan_sha256":"approved_plan_sha256","compose_proof_sha256":"approved_compose_proof_sha256","evidence_sha256":"approved_evidence_sha256"}
 need(all(t[k]==policy[v] for k,v in exact.items()) and t["policy_sha256"]==digest(canonical(policy)),"ticket/policy binding drift")
 try:sig=base64.b64decode(e["signature_b64"],validate=True)
 except Exception:raise guard.Refused("signature encoding invalid") from None
 need(base64.b64encode(sig).decode()==e["signature_b64"],"noncanonical signature encoding")
 verify_signature(pub,canonical(t),sig)
 return t
def validate_bound_inputs(root,contract,pub,policy_raw,envelope,now):
 private_dir(root)
 p=verify_policy(policy_raw,contract,pub);t=verify_envelope(envelope,p,pub,now)
 objects=[]
 for file,k in zip(FILES,("plan_sha256","compose_proof_sha256","evidence_sha256")):
  raw=safe_read(root/file);need(digest(raw)==t[k],"signed evidence file digest mismatch");objects.append(parse_canonical(raw,"bound evidence"))
 plan,proof,e=objects
 need(plan["selected_services"]==[t["service"]] and plan["source_base"]==t["source_base"],"signed single service/source mismatch")
 rel=plan["releases"][t["service"]]
 need(rel["image_id"]==t["candidate_image_id"] and rel["rollback_image_id"]==t["rollback_image_id"],"signed release/rollback mismatch")
 need(e["kind"]=="synthetic-fixture","actual production evidence not accepted by this prototype")
 model=transaction.evidence(contract,plan,proof,e,now)
 need(model["result"]=="SYNTHETIC_REHEARSAL_READY" and not model["applied"] and model["commands_executed"]==0,"synthetic prerequisite blocked")
 return t,model,proof
def claim_and_rehearse(root,t,model,proof,health_pass):
 # Entire lock/replay model runs only under private disposable fixture directory.
 # Never create the real shared lock or a production nonce ledger.
 forbid_live_host();private_dir(root)
 lock=root/"synthetic-host.lock";ledger=root/"synthetic-nonces";private_dir(ledger)
 fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
 try:
  st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o600,"unsafe synthetic lock")
  try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except BlockingIOError:raise guard.Refused("synthetic host lock busy") from None
  nonce=ledger/t["nonce"];need(not nonce.exists(),"synthetic ticket replay")
  try:v=os.open(nonce,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
  except FileExistsError:raise guard.Refused("synthetic ticket replay") from None
  with os.fdopen(v,"wb") as f:f.write((digest(canonical(t))+"\n").encode());f.flush();os.fsync(f.fileno())
  # fsync directory ensures model demonstrates persistent replay claim.
  dfd=os.open(ledger,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
  try:os.fsync(dfd)
  finally:os.close(dfd)
  r=transaction.simulate_rehearsal(model,proof,health_pass)
  return {"result":"SIGNED_SYNTHETIC_GATE_PASS","service":t["service"],"ticket_sha256":digest(canonical(t)),"signature_verified":True,"one_time_nonce_claimed_in_fixture":True,"shared_lock_design":transaction.LOCK,"synthetic_lock_only":True,"rehearsal":r,"production_apply":False,"actual_commands_executed":0}
 finally:os.close(fd)
def forbid_live_host():
 p=pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub")
 if p.is_file():need(PIN_HOST_KEY not in p.read_text(),"prototype forbidden on production host")
def main():
 # No caller-supplied command, service, arbitrary path or live policy can execute.
 p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False);p.add_argument("--synthetic-fixture-dir",required=True,type=pathlib.Path);p.add_argument("--simulate-health",required=True,choices=("pass","fail"));a=p.parse_args()
 forbid_live_host();root=a.synthetic_fixture_dir;private_dir(root)
 contract=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"))
 pub=safe_read(root/"signer.pub",4096);raw=safe_read(root/"policy.json")
 envelope=sys.stdin.buffer.read(MAX_ENVELOPE+1);t,m,q=validate_bound_inputs(root,contract,pub,raw,envelope,now_utc())
 print(json.dumps(claim_and_rehearse(root,t,m,q,a.simulate_health=="pass"),sort_keys=True))
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("PLANETA_SIGNED_GATE_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception:print("PLANETA_SIGNED_GATE_REFUSED: invalid or unsafe fixture",file=sys.stderr);sys.exit(2)
