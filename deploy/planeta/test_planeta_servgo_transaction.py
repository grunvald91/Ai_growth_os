import copy,datetime as dt,unittest
import planeta_servgo_transaction as x
from test_planeta_servgo_release_guard import fixture
NOW=dt.datetime(2027,1,2,11,15,tzinfo=dt.timezone.utc)
def one():
 c,p,q=fixture();p["selected_services"]=["growth-video-worker"];p["releases"]={n:p["releases"][n] for n in p["selected_services"]};r=p["releases"]["growth-video-worker"]
 db={"growth-db":"e"*64,"booking-db":"f"*64}
 e={"schema_version":1,"kind":"synthetic-fixture","target":copy.deepcopy(c["target"]),"service":"growth-video-worker","source_artifact_sha256":r["source_artifact_sha256"],"source_manifest_sha256":"b"*64,"candidate_image_id":r["image_id"],"rollback_image_id":r["rollback_image_id"],
 "artifact":{"full_git_tree_verified":True,"local_image_id_verified":True,"image_receipt_sha256":"c"*64,"recipe_sha256":"d"*64,"dependency_lock_state":"reviewed-locked","registry_manifest_attested":True,"dependency_artifacts_attested":True},
 "backup":{"target":copy.deepcopy(c["target"]),"captured_at":NOW.isoformat(),"scopes":sorted(x.BACKUP_SCOPES),"ciphertext_sha256":{k:"a"*64 for k in x.BACKUP_SCOPES},"manifest_sha256":"b"*64,"encrypted":True,"private_offsite_verified":True,"recipient_recoverability_verified":True,"consistent_checkpoint":True,"authenticated_restore_clone_verified":True},
 "schema":{"observed_at":NOW.isoformat(),"method":"normalized-pg-dump-schema-only-v1","current_db_image_ids":{k:"sha256:"+"8"*64 for k in db},"clone_db_image_ids":{k:"sha256:"+"8"*64 for k in db},"current":db.copy(),"restored_clone_before":db.copy(),"candidate_start_clone_after":db.copy(),"rollback_start_clone_after":db.copy(),"candidate_startup_verified":True,"rollback_startup_verified":True,"schema_migrations_disabled":True,"clone_isolated_no_effects":True},
 "rollback":{"image_id":r["rollback_image_id"],"locally_present_by_id":True,"clone_health_verified":True,"no_database_restore":True,"no_replay":True},
 "lock":{"path":x.LOCK,"exclusive":True,"scope":"backup-schema-apply-health-rollback"},"authorization":{"production_apply":False,"separate_live_approval_required":True}}
 return c,p,q,e
class TransactionTests(unittest.TestCase):
 def test_success_is_inert(self):
  r=x.evidence(*one(),NOW);self.assertEqual(r["result"],"SYNTHETIC_REHEARSAL_READY");self.assertFalse(r["applied"]);self.assertEqual(r["commands_executed"],0)
  apply=next(s for s in r["steps"] if s["stage"]=="apply");rollback=next(s for s in r["steps"] if s["stage"]=="rollback")
  self.assertIn("--no-deps",apply["argv"]);self.assertIn("--pull",apply["argv"]);self.assertEqual(apply["argv"][-1],"growth-video-worker");self.assertEqual(rollback["argv"],apply["argv"]);self.assertNotEqual(rollback["image_id"],apply["image_id"]);self.assertIn("growth-api",apply["preserve"])
 def test_success_and_failed_health_rollback_simulated(self):
  c,p,q,e=one();m=x.evidence(c,p,q,e,NOW);ok=x.simulate_rehearsal(m,q,True);bad=x.simulate_rehearsal(m,q,False)
  self.assertEqual(ok["final_image"],e["candidate_image_id"]);self.assertEqual(bad["final_image"],e["rollback_image_id"]);self.assertIn("APP_ONLY_ROLLBACK_SIMULATED",bad["journal"]);self.assertEqual(bad["actual_commands_executed"],0);self.assertIn("growth-db",bad["preserved"])
 def test_unlocked_candidate_and_backup_blocked(self):
  c,p,q,e=one();e["artifact"]["dependency_lock_state"]="unlocked-app-source-only";e["artifact"]["registry_manifest_attested"]=False;e["backup"]["private_offsite_verified"]=False
  r=x.evidence(c,p,q,e,NOW);self.assertEqual(r["result"],"DRY_RUN_BLOCKED");self.assertEqual(len(r["blocked"]),3)
 def bad(self,fn):
  c,p,q,e=one();fn(c,p,q,e)
  with self.assertRaises(x.guard.Refused):x.evidence(c,p,q,e,NOW)
 def test_expired_backup(self):self.bad(lambda c,p,q,e:e["backup"].update(captured_at=(NOW-dt.timedelta(hours=2)).isoformat()))
 def test_stale_schema(self):self.bad(lambda c,p,q,e:e["schema"].update(observed_at=(NOW-dt.timedelta(minutes=16)).isoformat()))
 def test_db_drift(self):self.bad(lambda c,p,q,e:e["schema"]["candidate_start_clone_after"].update({"booking-db":"a"*64}))
 def test_clone_db_engine_drift(self):self.bad(lambda c,p,q,e:e["schema"]["clone_db_image_ids"].update({"booking-db":"sha256:"+"a"*64}))
 def test_missing_products(self):self.bad(lambda c,p,q,e:e["backup"]["scopes"].remove("products"))
 def test_wrong_rollback(self):self.bad(lambda c,p,q,e:e["rollback"].update(image_id="sha256:"+"a"*64))
 def test_live_authority_forbidden(self):self.bad(lambda c,p,q,e:e["authorization"].update(production_apply=True))
 def test_other_lock_forbidden(self):self.bad(lambda c,p,q,e:e["lock"].update(path="/tmp/other"))
 def test_general_worker_forbidden(self):self.bad(lambda c,p,q,e:q.update(general_growth_worker_present=True))
if __name__=="__main__":unittest.main()
