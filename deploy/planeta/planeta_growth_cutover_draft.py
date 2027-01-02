#!/usr/bin/env python3
"""Growth API-only signed cutover transaction draft. No live activation in this PR."""
import base64,datetime as dt,hashlib,json,pathlib,sys
import planeta_servgo_release_guard as guard
import planeta_servgo_signed_gate as signed
import planeta_servgo_transaction as tx

LIVE_EXECUTION_ENABLED=False
SERVICE="growth-api"
FENCED={"growth-api","growth-telegram","growth-video-worker"}
CANDIDATE="sha256:9981fc110a398825dd6976e82ad75e17cffb68bb2e91c8523f5ad12e6e52dc6b"
CONFIG="sha256:ad234f9dbfae6d4f2ada5812f8cdb83528c3eb4bdbda8f01a0198c93ab842622"
ROLLBACK="sha256:16d1f7064ecaa3036e26406f3b25401cc3539604dda870bcfa84e53f74529d60"
BASE="042b1e76e0c43e5f9e66850fb8c2d11413daaacc"
CORRECTION="78f462125b0db8e94768c4d45f57151d754dc8b5"
BLOBS={"alembic/versions/0001_initial_foundation.py":"8b83abdb7221af36c16ac0d1f7caf24a4ac6be15","app/db/migration_foundation_0001.py":"73fb2bd8346879b5a3d4a7e0d9498a2f0aa07529"}
SOURCE="6e3489fdbcbb2cab36335cfc1c0abc9d880947c96cb820e8a5113081efb31694"
MANIFEST="ab9c150a19e69fdf66f0ae2a666bb44b5ec407fbc55f303e03cb1e1a6ff48c73"
RAW="0ff0eb2f4f972295865d0cd972536c421c43cec04b8fefe1611fb8a405b9e7d5"
COMPRESSED="6dae64c36618ee3f0a8514b1a1bba826e0c8edcaa55c5044ba503a28570646bf"
PG="sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084"
SCHEMAS={"growth-db":"2c9451e8a4cc4c513ab7d2bd3cc75587576b3d69ae86183c88048e2369f23d30","booking-db":"a4fe4cd7bee1ef5ccc324644a1005a665dd79012959b220c120cf109f00ecaf4"}
ROOT=pathlib.Path(guard.PIN_COMPOSE).parent
APPLY_FILE=str(ROOT/"compose.growth-api-corrected-held.yaml")
ROLLBACK_FILE=str(ROOT/"compose.growth-api-held-rollback.yaml")
def need(x,msg):guard.need(x,msg)
def canon(x):return signed.canonical(x)
def digest(x):return hashlib.sha256(x).hexdigest()
def keys(obj,expected,msg):guard.keys(obj,expected,msg)
def sha(x):return guard.pinned_digest(x,guard.SHA)
def verify_candidate(c,contract):
    guard.verify_contract(contract);need(contract["source"]["base_commit"]==BASE,"current base contract drift")
    keys(c,{"schema_version","status","service","target","source","image","rollback_image_id","real_clone","receipt","production_apply"},"candidate fields")
    need(type(c["schema_version"]) is int and c["schema_version"]==1 and c["status"]=="held-not-production-authorized" and c["service"]==SERVICE and c["target"]==contract["target"] and c["production_apply"] is False,"held candidate scope")
    need(c["source"]=={"base":BASE,"correction":CORRECTION,"runtime_blobs":BLOBS,"artifact_sha256":SOURCE,"manifest_sha256":MANIFEST},"corrected source identity")
    need(c["image"].get("production_eligible_label") is False and c["image"].get("untagged") is True and all(type(c["image"].get(k)) is int for k in ("raw_bytes","compressed_bytes","layer_count")),"candidate boolean/size types")
    need(c["image"]=={"runner_config_digest":CONFIG,"target_manifest_digest":CANDIDATE,"raw_sha256":RAW,"raw_bytes":1158853120,"compressed_sha256":COMPRESSED,"compressed_bytes":545483841,"layer_count":18,"production_eligible_label":False,"untagged":True},"verified config/manifest mapping")
    need(c["rollback_image_id"]==ROLLBACK==contract["services"][SERVICE]["current_image_id"],"exact rollback identity")
    need(all(c["real_clone"].get(k) is True for k in ("candidate_health200","rollback_health200","read_only_role","network_none","schema_and_row_counts_unchanged")) and type(c["real_clone"].get("public_tables")) is int,"clone evidence types")
    need(c["real_clone"]=={"pg_image":PG,"growth_schema_sha256":SCHEMAS["growth-db"],"public_tables":40,"candidate_health200":True,"rollback_health200":True,"read_only_role":True,"network_none":True,"schema_and_row_counts_unchanged":True},"actual clone receipt drift")
    need(c["receipt"]=={"repo":"grunvald91/mnebyvpn-backups","commit":"abd6fdcdde34ca775e63e799cb1c31fd09ff8dd5","path":"receipts/PLANETA-GROWTH-HELD-V2-20270102.md","run_id":53313693996},"private evidence receipt pin")
    return c
def overlay(kind):
    need(kind in ("candidate","rollback"),"unknown image role")
    image=CANDIDATE if kind=="candidate" else ROLLBACK
    return ("services:\n  growth-api:\n    image: "+image+"\n    pull_policy: never\n").encode()
def command(kind):
    need(kind in ("candidate","rollback"),"unknown image role")
    path=APPLY_FILE if kind=="candidate" else ROLLBACK_FILE
    # Fixed argv. Neither ticket, policy, request nor caller supplies commands or paths.
    return ["/usr/bin/docker","compose","--project-name",guard.PIN_PROJECT,"--project-directory",str(ROOT),"-f",guard.PIN_COMPOSE,"-f",path,"--profile","web","up","-d","--no-deps","--no-build","--pull","never","--force-recreate",SERVICE]
def verify_snapshot_shape(q,contract):
    keys(q,{"schema_version","target","general_growth_worker_present","services","growth_api_loopback"},"snapshot fields")
    need(type(q["schema_version"]) is int and q["schema_version"]==1 and q["target"]==contract["target"] and q["general_growth_worker_present"] is False,"target or forbidden worker drift")
    keys(q["services"],guard.RELEASE_APPS|guard.PROTECTED,"project service inventory")
    seen=set()
    for name,r in q["services"].items():
        if r is None:
            need(name in ("legacy-web",SERVICE),"unexpected missing service")
            continue
        keys(r,{"id","image_id","running","network_mode","compose_files","restart_policy","mounts_sha256","command_sha256","booking_gateway","video_runtime"},"redacted container fields")
        need(guard.pinned_digest(r["id"],guard.SHA) and r["id"] not in seen and guard.pinned_digest(r["image_id"],guard.IMAGE) and type(r["running"]) is bool,"container identity")
        seen.add(r["id"])
        need(isinstance(r["network_mode"],str) and isinstance(r["compose_files"],list) and all(isinstance(x,str) for x in r["compose_files"]) and isinstance(r["restart_policy"],str) and sha(r["mounts_sha256"]) and sha(r["command_sha256"]),"runtime metadata")
        need(r["booking_gateway"] is False if name=="booking-bot" else r["booking_gateway"] is None,"effective Booking gateway")
        need(r["video_runtime"]==contract["services"]["growth-video-worker"]["runtime"] if name=="growth-video-worker" else r["video_runtime"] is None,"whiteboard-only worker runtime")
    need(q["growth_api_loopback"] in ([],["127.0.0.1"]),"growth API listener drift")
def verify_fence_snapshot(q,contract):
    verify_snapshot_shape(q,contract)
    need(q["growth_api_loopback"]==[],"growth API not fenced")
    for name,r in q["services"].items():
        if name=="legacy-web" and r is None:continue
        need(r is not None and r["running"] is (name not in FENCED and name!="legacy-web"),"writer fence or protected service state")
        if name in guard.RELEASE_APPS:
            s=contract["services"][name];files=s.get("runtime",{}).get("compose_files",[guard.PIN_COMPOSE])
            need(r["image_id"]==s["current_image_id"] and r["network_mode"]==s["network_mode"] and r["compose_files"]==files,"current app identity/config")
            if name in ("promo","growth-video-worker"):need(r["restart_policy"]==s["runtime"]["restart_policy"],"protected restart policy drift")
        if name in tx.DBS:need(r["image_id"]==PG,"protected PG engine drift")
    return q
def verify_evidence(e,contract,candidate,now):
    keys(e,{"schema_version","kind","target","service","candidate_contract_sha256","release_contract_sha256","backup","schema","fence","snapshot_sha256","artifact","lock","authorization"},"cutover evidence fields")
    need(type(e["schema_version"]) is int and e["schema_version"]==1 and e["kind"]=="reviewed-growth-api-cutover" and e["target"]==contract["target"] and e["service"]==SERVICE,"cutover evidence scope")
    need(e["candidate_contract_sha256"]==digest(canon(candidate)) and e["release_contract_sha256"]==digest(canon(contract)) and sha(e["snapshot_sha256"]),"evidence contract/snapshot pin")
    a=e["artifact"];keys(a,{"source_review_approved","held_candidate_explicitly_approved","immutable_local_image_verified","oci_mapping_receipt_sha256","real_clone_receipt_sha256","source_artifact_sha256","source_manifest_sha256","target_manifest_digest","runner_config_digest","rollback_image_id"},"artifact evidence")
    need(all(a[x] is True for x in ("source_review_approved","held_candidate_explicitly_approved","immutable_local_image_verified")) and all(sha(a[x]) for x in ("oci_mapping_receipt_sha256","real_clone_receipt_sha256")) and a["source_artifact_sha256"]==SOURCE and a["source_manifest_sha256"]==MANIFEST and a["target_manifest_digest"]==CANDIDATE and a["runner_config_digest"]==CONFIG and a["rollback_image_id"]==ROLLBACK,"reviewed exact held image evidence")
    b=e["backup"];keys(b,{"target","captured_at","scopes","ciphertext_sha256","manifest_sha256","private_receipt_sha256","encrypted","private_offsite_verified","owner_recovery_verified","consistent_checkpoint","authenticated_restore_clone_verified"},"checkpoint evidence")
    need(b["target"]==contract["target"] and tx.age_ok(b["captured_at"],now,3600) and isinstance(b["scopes"],list) and set(b["scopes"])==tx.BACKUP_SCOPES and len(b["scopes"])==len(tx.BACKUP_SCOPES),"stale or incomplete checkpoint")
    tx.exact_digests(b["ciphertext_sha256"],tx.BACKUP_SCOPES,"ciphertext digest inventory")
    need(sha(b["manifest_sha256"]) and sha(b["private_receipt_sha256"]) and all(b[k] is True for k in ("encrypted","private_offsite_verified","owner_recovery_verified","consistent_checkpoint","authenticated_restore_clone_verified")),"encrypted offsite restore proof missing")
    s=e["schema"];keys(s,{"observed_at","method","db_image_ids","current","restore_clone","candidate_clone","rollback_clone","no_migrations","network_none","read_only_probe","no_replay"},"schema evidence")
    need(tx.age_ok(s["observed_at"],now,900) and s["method"]=="normalized-pg-dump-schema-only-v1" and s["db_image_ids"]=={k:PG for k in tx.DBS} and tx.timestamp(s["observed_at"])>=tx.timestamp(b["captured_at"]),"fresh schema/engine evidence")
    need(s["current"]==s["restore_clone"]==s["candidate_clone"]==s["rollback_clone"]==SCHEMAS and all(s[k] is True for k in ("no_migrations","network_none","read_only_probe","no_replay")),"schema/clone mismatch")
    f=e["fence"];keys(f,{"fenced_at","services","checkpoint_manifest_sha256","paid_jobs_idle","cross_scope_consistency_verified","cross_scope_receipt_sha256","general_worker_absent","no_dual_writers","restore_previous_writers_separate"},"writer fence evidence")
    need(tx.age_ok(f["fenced_at"],now,3600) and tx.timestamp(f["fenced_at"])<=tx.timestamp(b["captured_at"]) and isinstance(f["services"],list) and set(f["services"])==FENCED and len(f["services"])==len(FENCED) and f["checkpoint_manifest_sha256"]==b["manifest_sha256"],"exact growth writer fence/checkpoint order")
    need(sha(f["cross_scope_receipt_sha256"]) and all(f[k] is True for k in ("paid_jobs_idle","cross_scope_consistency_verified","general_worker_absent","no_dual_writers","restore_previous_writers_separate")),"writer fence consistency missing")
    need(e["lock"]=={"path":tx.LOCK,"exclusive":True,"scope":"backup-schema-apply-health-rollback"},"shared host lock")
    need(e["authorization"]=={"production_apply":True,"single_service":SERVICE,"no_database_restore":True,"no_replay":True,"other_writer_resume_separate":True},"exact separate live approval required")
    return e
def verify_policy(raw,pub,candidate,contract,e):
    p=signed.parse_canonical(raw,"cutover policy")
    keys(p,{"schema_version","mode","production_apply","target","service","candidate_contract_sha256","release_contract_sha256","evidence_sha256","signer_spki_sha256","max_ticket_seconds"},"cutover policy fields")
    need(type(p["schema_version"]) is int and p["schema_version"]==1 and p["mode"]=="growth-api-apply" and p["production_apply"] is True and p["service"]==SERVICE and p["target"]==contract["target"],"future apply policy scope")
    need(p["candidate_contract_sha256"]==digest(canon(candidate)) and p["release_contract_sha256"]==digest(canon(contract)) and p["evidence_sha256"]==digest(canon(e)) and p["signer_spki_sha256"]==signed.spki(pub),"policy binding")
    need(type(p["max_ticket_seconds"]) is int and 1<=p["max_ticket_seconds"]<=300,"ticket max expiry")
    return p
def verify_ticket(raw,p,pub,now):
    env=signed.parse_canonical(raw,"cutover envelope",signed.MAX_ENVELOPE)
    keys(env,{"ticket","signature_b64"},"cutover envelope fields")
    t=env["ticket"];keys(t,{"schema_version","operation","production_apply","nonce","issued_at","expires_at","target","service","candidate_manifest","rollback_image","policy_sha256","evidence_sha256"},"cutover ticket fields")
    need(type(t["schema_version"]) is int and t["schema_version"]==1 and t["operation"]=="growth-api-apply" and t["production_apply"] is True and t["service"]==SERVICE and t["target"]==p["target"] and t["candidate_manifest"]==CANDIDATE and t["rollback_image"]==ROLLBACK,"single app ticket scope")
    need(isinstance(t["nonce"],str) and signed.NONCE.fullmatch(t["nonce"]) and set(t["nonce"])!={"0"},"ticket nonce")
    issued=tx.timestamp(t["issued_at"]);expires=tx.timestamp(t["expires_at"])
    need(issued<=now<=expires and 0<(expires-issued).total_seconds()<=p["max_ticket_seconds"],"ticket expired or premature")
    need(t["policy_sha256"]==digest(canon(p)) and t["evidence_sha256"]==p["evidence_sha256"],"ticket evidence binding")
    try:sig=base64.b64decode(env["signature_b64"],validate=True)
    except Exception:raise guard.Refused("ticket signature encoding") from None
    need(base64.b64encode(sig).decode()==env["signature_b64"],"noncanonical signature")
    signed.verify_signature(pub,canon(t),sig);return t
def prepare(candidate,contract,e,snapshot,policy_raw,pub,ticket_raw,now):
    verify_candidate(candidate,contract);verify_evidence(e,contract,candidate,now);verify_fence_snapshot(snapshot,contract)
    need(e["snapshot_sha256"]==digest(canon(snapshot)),"fenced live snapshot digest")
    p=verify_policy(policy_raw,pub,candidate,contract,e);t=verify_ticket(ticket_raw,p,pub,now)
    return {"result":"SIGNED_CUTOVER_PLAN_DRAFT","production_apply":False,"live_executor_enabled":LIVE_EXECUTION_ENABLED,"service":SERVICE,"ticket":t,"evidence_sha256":p["evidence_sha256"],"held_snapshot_sha256":e["snapshot_sha256"],"candidate_argv":command("candidate"),"rollback_argv":command("rollback"),"candidate_override_sha256":digest(overlay("candidate")),"rollback_override_sha256":digest(overlay("rollback"))}
def safe_other(before,after,contract,schema):
    try:verify_snapshot_shape(after,contract)
    except (guard.Refused,TypeError,KeyError):return False
    return schema==SCHEMAS and all(after["services"][n]==r for n,r in before["services"].items() if n!=SERVICE)
def selected_ok(before,after,kind):
    r=after["services"][SERVICE];old=before["services"][SERVICE]
    if r is None:return False
    image=CANDIDATE if kind=="candidate" else ROLLBACK
    file=APPLY_FILE if kind=="candidate" else ROLLBACK_FILE
    return r["running"] is True and r["id"]!=old["id"] and r["image_id"]==image and r["compose_files"]==[guard.PIN_COMPOSE,file] and after["growth_api_loopback"]==["127.0.0.1"] and all(r[k]==old[k] for k in ("network_mode","restart_policy","mounts_sha256","command_sha256"))
def transaction_rehearsal(candidate,contract,e,before,policy_raw,pub,ticket_raw,adapter,now):
    # This implementation is callable only with a test fixture adapter. No live executor exposed.
    need(getattr(adapter,"fixture_only",False) is True and LIVE_EXECUTION_ENABLED is False,"live executor disabled in draft")
    plan=prepare(candidate,contract,e,before,policy_raw,pub,ticket_raw,now)
    with adapter.exclusive_lock(tx.LOCK):
        need(adapter.snapshot()==before and adapter.schema()==SCHEMAS and adapter.image_present(CANDIDATE) and adapter.image_present(ROLLBACK),"preflight drift under lock")
        need(adapter.now()<=tx.timestamp(plan["ticket"]["expires_at"]),"ticket expired under lock")
        adapter.claim(plan["ticket"]["nonce"],digest(canon(plan["ticket"])))
        journal=["LOCK","SIGNED_EVIDENCE","NONCE"]
        def inspect():
            try:return adapter.snapshot(),adapter.schema()
            except Exception:return None,None
        def hold_reconcile(after,reason):
            r=after.get("services",{}).get(SERVICE) if isinstance(after,dict) and isinstance(after.get("services"),dict) else None
            if isinstance(r,dict) and r.get("running") is True and r.get("image_id")==CANDIDATE and guard.pinned_digest(r.get("id"),guard.SHA):
                try:adapter.stop_exact_candidate(r["id"],CANDIDATE);journal.append("STOP_EXACT_CANDIDATE_FIXTURE")
                except Exception:journal.append("STOP_FAILED_RECONCILE_FIXTURE")
            return {"result":"RECONCILE_REQUIRED","reason":reason,"journal":journal,"production_apply":False,"actual_commands_executed":0,"database_restore":False,"other_writers_resumed":False}
        try:
            adapter.invoke("candidate",command("candidate"),overlay("candidate"));journal.append("APPLY_CANDIDATE_FIXTURE")
        except Exception:journal.append("CANDIDATE_COMMAND_FAILED_FIXTURE")
        def health():
            try:return adapter.health() is True
            except Exception:return False
        after,schema=inspect()
        if not safe_other(before,after,contract,schema):return hold_reconcile(after,"schema or nonselected service drift")
        if selected_ok(before,after,"candidate") and health():
            after,schema=inspect()
            if not safe_other(before,after,contract,schema) or not selected_ok(before,after,"candidate"):return hold_reconcile(after,"post-health drift")
            return {"result":"CANDIDATE_HEALTHY_WRITERS_HELD_FIXTURE","journal":journal+["HEALTH"],"production_apply":False,"actual_commands_executed":0,"database_restore":False,"other_writers_resumed":False}
        current=after["services"][SERVICE]
        if current is not None and current["image_id"] not in (CANDIDATE,ROLLBACK):return hold_reconcile(after,"unexpected selected image")
        journal.append("ROLLBACK_FIXTURE")
        try:adapter.invoke("rollback",command("rollback"),overlay("rollback"))
        except Exception:return hold_reconcile(inspect()[0],"rollback command failed")
        after,schema=inspect()
        if not safe_other(before,after,contract,schema) or not selected_ok(before,after,"rollback") or not health():return hold_reconcile(after,"rollback health or identity failed")
        after,schema=inspect()
        if not safe_other(before,after,contract,schema) or not selected_ok(before,after,"rollback"):return hold_reconcile(after,"rollback post-health drift")
        return {"result":"EXACT_ROLLBACK_HEALTHY_WRITERS_HELD_FIXTURE","journal":journal+["ROLLBACK_HEALTH"],"production_apply":False,"actual_commands_executed":0,"database_restore":False,"other_writers_resumed":False,"rollback_overlay_label_review_required":True}
def main():
    # This draft cannot execute or install production operations.
    if len(sys.argv)!=1:raise guard.Refused("draft accepts no apply or shell commands")
    print(json.dumps({"result":"GROWTH_API_CUTOVER_DRAFT_OFF","production_apply":False,"live_executor_enabled":False,"candidate":CANDIDATE,"rollback":ROLLBACK,"candidate_argv":command("candidate"),"rollback_argv":command("rollback")},sort_keys=True))
if __name__=="__main__":
    try:main()
    except Exception:print("GROWTH_CUTOVER_REFUSED",file=sys.stderr);sys.exit(2)
