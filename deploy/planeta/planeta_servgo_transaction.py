#!/usr/bin/env python3
"""Evidence-first, no-execution release and rollback rehearsal model for Planeta."""
import argparse,datetime as dt,json,pathlib,re,sys
import planeta_servgo_release_guard as guard
import planeta_servgo_artifact as artifact
LOCK="/run/lock/planeta-cd-host.lock"
BACKUP_SCOPES={"growth-db","booking-db","booking-redis","products"}
DBS={"growth-db","booking-db"}
def need(ok,label):guard.need(ok,label)
def timestamp(s):
 try:
  x=dt.datetime.fromisoformat(s.replace("Z","+00:00"));need(x.tzinfo is not None,"timezone required");return x.astimezone(dt.timezone.utc)
 except Exception:raise guard.Refused("invalid evidence timestamp") from None
def digest(d):return guard.pinned_digest(d,guard.SHA)
def image(d):return guard.pinned_digest(d,guard.IMAGE)
def exact_digests(o,keys,label):
 guard.keys(o,keys,label);need(all(digest(v) for v in o.values()),label)
def age_ok(value,now,seconds):
 return 0<=(now-timestamp(value)).total_seconds()<=seconds
def evidence(c,p,proof,e,now,verified_receipts=False):
 result=guard.validate(c,p,proof)
 need(len(p["selected_services"])==1,"one service per release transaction")
 service=p["selected_services"][0];release=p["releases"][service];current=release["rollback_image_id"]
 guard.keys(e,{"schema_version","kind","target","service","source_artifact_sha256","source_manifest_sha256","candidate_image_id","rollback_image_id","artifact","backup","schema","rollback","lock","authorization"},"transaction evidence fields")
 need(type(e["schema_version"]) is int and e["schema_version"]==1 and e["kind"] in ("synthetic-fixture","reviewed-offline-rehearsal") and e["target"]==c["target"] and e["service"]==service,"transaction scope drift")
 need(e["source_artifact_sha256"]==release["source_artifact_sha256"] and digest(e["source_manifest_sha256"]) and e["candidate_image_id"]==release["image_id"] and e["rollback_image_id"]==current,"artifact/current/rollback identity drift")
 a=e["artifact"];guard.keys(a,{"full_git_tree_verified","local_image_id_verified","image_receipt_sha256","recipe_sha256","dependency_lock_state","registry_manifest_attested","dependency_artifacts_attested"},"artifact evidence fields")
 need(type(a["full_git_tree_verified"]) is bool and type(a["local_image_id_verified"]) is bool and digest(a["image_receipt_sha256"]) and digest(a["recipe_sha256"]),"artifact proof shape")
 need(a["dependency_lock_state"] in ("unlocked-app-source-only","reviewed-locked") and type(a["registry_manifest_attested"]) is bool and type(a["dependency_artifacts_attested"]) is bool,"dependency proof shape")
 b=e["backup"];guard.keys(b,{"target","captured_at","scopes","ciphertext_sha256","manifest_sha256","encrypted","private_offsite_verified","recipient_recoverability_verified","consistent_checkpoint","authenticated_restore_clone_verified"},"backup evidence fields")
 need(b["target"]==c["target"] and age_ok(b["captured_at"],now,3600),"backup stale or wrong target")
 need(isinstance(b["scopes"],list) and set(b["scopes"])==BACKUP_SCOPES and len(b["scopes"])==len(BACKUP_SCOPES),"backup scope incomplete")
 exact_digests(b["ciphertext_sha256"],BACKUP_SCOPES,"encrypted backup hashes")
 need(digest(b["manifest_sha256"]),"backup manifest digest")
 s=e["schema"];guard.keys(s,{"observed_at","method","current_db_image_ids","clone_db_image_ids","current","restored_clone_before","candidate_start_clone_after","rollback_start_clone_after","candidate_startup_verified","rollback_startup_verified","schema_migrations_disabled","clone_isolated_no_effects"},"schema evidence fields")
 need(age_ok(s["observed_at"],now,900),"schema observation stale")
 need(s["method"]=="normalized-pg-dump-schema-only-v1","schema fingerprint method")
 for k in ("current_db_image_ids","clone_db_image_ids"):
  guard.keys(s[k],DBS,"database image identity inventory");need(all(image(v) for v in s[k].values()),"immutable database image IDs required")
 need(s["current_db_image_ids"]==s["clone_db_image_ids"],"clone database engine image drift")
 for k in ("current","restored_clone_before","candidate_start_clone_after","rollback_start_clone_after"):exact_digests(s[k],DBS,"schema fingerprint inventory")
 need(s["current"]==s["restored_clone_before"]==s["candidate_start_clone_after"]==s["rollback_start_clone_after"],"schema drift or startup DDL; app-only release prohibited")
 r=e["rollback"];guard.keys(r,{"image_id","locally_present_by_id","clone_health_verified","no_database_restore","no_replay"},"rollback evidence fields")
 need(r["image_id"]==current,"rollback image drift")
 need(e["lock"]=={"path":LOCK,"exclusive":True,"scope":"backup-schema-apply-health-rollback"},"per-host lock drift")
 need(e["authorization"]=={"production_apply":False,"separate_live_approval_required":True},"live authority forbidden")
 flags={}
 for name,group,keys in [
  ("artifact",a,("full_git_tree_verified","local_image_id_verified","registry_manifest_attested","dependency_artifacts_attested")),
  ("backup",b,("encrypted","private_offsite_verified","recipient_recoverability_verified","consistent_checkpoint","authenticated_restore_clone_verified")),
  ("schema",s,("candidate_startup_verified","rollback_startup_verified","schema_migrations_disabled","clone_isolated_no_effects")),
  ("rollback",r,("locally_present_by_id","clone_health_verified","no_database_restore","no_replay"))]:
  for k in keys:
   need(type(group[k]) is bool,"evidence booleans must be explicit")
   flags[name+"."+k]=group[k]
 blocked=[k for k,v in flags.items() if not v]
 if a["dependency_lock_state"]!="reviewed-locked":blocked.append("artifact.dependency_lock_state")
 if e["kind"]=="reviewed-offline-rehearsal" and not verified_receipts:blocked.append("actual immutable artifact/image receipts not independently provided")
 # All actions below are inert reviewed descriptions/argv; never executed by this module.
 profile=c["services"][service]["profile"]
 base=["docker","compose","--project-name",guard.PIN_PROJECT,"--project-directory",str(pathlib.Path(guard.PIN_COMPOSE).parent),"-f",guard.PIN_COMPOSE]
 if service=="growth-video-worker":base+=["-f",guard.PIN_VIDEO_COMPOSE]
 command=base+["-f","<ROOT_OWNED_EXACT_IMAGE_OVERRIDE>","--profile",profile,"up","-d","--no-deps","--no-build","--pull","never",service]
 preserved=sorted((guard.RELEASE_APPS|guard.PROTECTED)-{service})
 health={"booking-api":"loopback8000 and external token-free route; booking-bot preserved","booking-bot":"loopback8080 and one authorized poller; effective Growth gateway false","growth-api":"loopback8091 token-free health; workers preserved","growth-telegram":"one authorized poller; no notifications or replay in test","growth-video-worker":"whiteboard-only command/restart/products mount; no general worker; no queued paid-job exercise","promo":"loopback18080 and external token-free route"}[service]
 steps=[
  {"stage":"lock","operation":"exclusive host lock, validate exact Planeta identity and fresh one-time ticket","path":LOCK},
  {"stage":"backup","operation":"under lock, authenticated encrypted consistent checkpoint, private offsite and disposable restore proof; no old source"},
  {"stage":"schema","operation":"compare current and restored clone exact fingerprints; start candidate and rollback on isolated clone; no migration or external effects"},
  {"stage":"apply","operation":"review only: generate exact root-owned service-only image override; verify candidate local immutable ID; capture current images and effective runtime; preserve every other service","argv":command,"image_id":release["image_id"],"preserve":preserved},
  {"stage":"health","operation":health+"; recheck immutable ID, other container IDs, data service/volume identity and schema hashes"},
  {"stage":"rollback","operation":"on failed health only, exact previous image override for same service; no database restore, no second poller, no replay; keep lock","argv":command,"image_id":current,"preserve":preserved},
  {"stage":"receipt","operation":"retain redacted evidence journal, release lock only after health or verified rollback; never commit raw env or secrets"}]
 status="DRY_RUN_BLOCKED" if blocked else ("SYNTHETIC_REHEARSAL_READY" if e["kind"]=="synthetic-fixture" else "OFFLINE_EVIDENCE_READY_FOR_SEPARATE_REVIEW")
 return {"result":status,"blocked":blocked,"target":guard.PIN_HOST,"service":service,"production_enabled":False,"applied":False,"commands_executed":0,"db_actions":0,"network_actions":0,"general_growth_worker":False,"steps":steps,"credential_design":{"one_time_expiring_identity":True,"forced_exact_server_wrapper":True,"no_shell_or_docker_socket":True,"server_validates_reviewed_ticket_and_host_lock":True,"old_credentials_or_fallback":False,"not_installed":True}}
def simulate_rehearsal(model,proof,health_pass):
 need(model["result"]=="SYNTHETIC_REHEARSAL_READY" and type(health_pass) is bool,"synthetic complete evidence required for simulation")
 service=model["service"];state={n:a.get("current_image_id",a.get("state")) for n,a in proof["services"].items()}
 original=state.copy();apply=next(x for x in model["steps"] if x["stage"]=="apply");rollback=next(x for x in model["steps"] if x["stage"]=="rollback")
 need(original[service]==rollback["image_id"],"synthetic baseline drift")
 journal=["LOCK","BACKUP_EVIDENCE","SCHEMA_CLONE_EVIDENCE","APP_ONLY_APPLY_SIMULATED"]
 state[service]=apply["image_id"]
 if health_pass:journal+=["HEALTH_PASS_SIMULATED","RECEIPT"]
 else:state[service]=rollback["image_id"];journal+=["HEALTH_FAILURE_SIMULATED","APP_ONLY_ROLLBACK_SIMULATED","ROLLBACK_HEALTH_PASS_SIMULATED","RECEIPT"]
 need(all(state[n]==v for n,v in original.items() if n!=service),"unselected simulated service drift")
 return {"result":"SYNTHETIC_REHEARSAL_SUCCESS" if health_pass else "SYNTHETIC_REHEARSAL_ROLLED_BACK","journal":journal,"final_image":state[service],"preserved":sorted(set(state)-{service}),"production_enabled":False,"actual_commands_executed":0,"db_actions":0,"network_actions":0}
def verify_receipts(e,p,source_archive,source_manifest,image_receipt):
 for f in (source_archive,source_manifest,image_receipt):need(f.is_file() and not f.is_symlink(),"unsafe receipt input")
 need(artifact.hashfile(source_archive)==e["source_artifact_sha256"] and artifact.hashfile(source_manifest)==e["source_manifest_sha256"] and artifact.hashfile(image_receipt)==e["artifact"]["image_receipt_sha256"],"receipt digest drift")
 # Only the generated disposable local-build receipt can substantiate a candidate ID.
 i=guard.read_json(image_receipt)
 need(i.get("result")=="DISPOSABLE_APP_SOURCE_VERIFIED_IMAGE" and i.get("build_executed") is True and i.get("publication") is False and i.get("production_eligible") is False,"image receipt not a nonproduction build")
 need(i.get("service")==e["service"] and i.get("source_base")==p["source_base"] and i.get("source_artifact_sha256")==e["source_artifact_sha256"] and i.get("source_manifest_sha256")==e["source_manifest_sha256"] and i.get("recipe_sha256")==e["artifact"]["recipe_sha256"] and i.get("image_id")==e["candidate_image_id"],"image receipt correspondence drift")
 need(i.get("dependency_lock_state")==e["artifact"]["dependency_lock_state"],"dependency review contradicts immutable build receipt")
 return True
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument("--plan",required=True,type=pathlib.Path);p.add_argument("--compose-proof",required=True,type=pathlib.Path);p.add_argument("--evidence",required=True,type=pathlib.Path);p.add_argument("--source-archive",type=pathlib.Path);p.add_argument("--source-manifest",type=pathlib.Path);p.add_argument("--image-receipt",type=pathlib.Path);a=p.parse_args()
 c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"))
 plan=guard.read_json(a.plan);proof=guard.read_json(a.compose_proof);e=guard.read_json(a.evidence)
 receipts=(a.source_archive,a.source_manifest,a.image_receipt);verified=False
 if any(v is not None for v in receipts):
  need(all(v is not None for v in receipts),"all immutable receipt inputs required");verified=verify_receipts(e,plan,*receipts)
 r=evidence(c,plan,proof,e,dt.datetime.now(dt.timezone.utc),verified)
 print(json.dumps(r,indent=2))
 if r["blocked"]:sys.exit(3)
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("PLANETA_TRANSACTION_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception:print("PLANETA_TRANSACTION_REFUSED: invalid input",file=sys.stderr);sys.exit(2)
