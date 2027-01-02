import base64,contextlib,copy,datetime as dt,json,pathlib,subprocess,sys,tempfile,unittest
from unittest.mock import patch
import planeta_growth_cutover_draft as g
import planeta_growth_cutover_local_draft as local
import planeta_servgo_release_guard as guard
import planeta_servgo_signed_gate as signed
import planeta_servgo_transaction as tx
HERE=pathlib.Path(__file__).resolve().parent
def fmt(t):return t.isoformat().replace("+00:00","Z")
def fixture_snapshot(c):
    q={"schema_version":1,"target":c["target"],"general_growth_worker_present":False,"growth_api_loopback":[],"services":{}}
    for i,n in enumerate(sorted(guard.RELEASE_APPS|guard.PROTECTED),1):
        if n=="legacy-web":q["services"][n]=None;continue
        s=c["services"].get(n,{})
        q["services"][n]={"id":format(i,"064x"),"image_id":s.get("current_image_id",g.PG if n in tx.DBS else "sha256:"+"e"*64),"running":n not in g.FENCED,"network_mode":s.get("network_mode","planeta-servgo-prod_default"),"compose_files":s.get("runtime",{}).get("compose_files",[guard.PIN_COMPOSE]),"restart_policy":s.get("runtime",{}).get("restart_policy","unless-stopped"),"mounts_sha256":"a"*64,"command_sha256":"b"*64,"booking_gateway":False if n=="booking-bot" else None,"video_runtime":s.get("runtime") if n=="growth-video-worker" else None}
    return q
def fixture_evidence(c,cand,q,now):
    return {"schema_version":1,"kind":"reviewed-growth-api-cutover","target":c["target"],"service":g.SERVICE,"candidate_contract_sha256":g.digest(g.canon(cand)),"release_contract_sha256":g.digest(g.canon(c)),"snapshot_sha256":g.digest(g.canon(q)),"artifact":{"source_review_approved":True,"held_candidate_explicitly_approved":True,"immutable_local_image_verified":True,"oci_mapping_receipt_sha256":"c"*64,"real_clone_receipt_sha256":"d"*64,"source_artifact_sha256":g.SOURCE,"source_manifest_sha256":g.MANIFEST,"target_manifest_digest":g.CANDIDATE,"runner_config_digest":g.CONFIG,"rollback_image_id":g.ROLLBACK},"backup":{"target":c["target"],"captured_at":fmt(now-dt.timedelta(seconds=120)),"scopes":sorted(tx.BACKUP_SCOPES),"ciphertext_sha256":{k:"a"*64 for k in tx.BACKUP_SCOPES},"manifest_sha256":"b"*64,"private_receipt_sha256":"c"*64,"encrypted":True,"private_offsite_verified":True,"owner_recovery_verified":True,"consistent_checkpoint":True,"authenticated_restore_clone_verified":True},"schema":{"observed_at":fmt(now-dt.timedelta(seconds=10)),"method":"normalized-pg-dump-schema-only-v1","db_image_ids":{k:g.PG for k in tx.DBS},"current":copy.deepcopy(g.SCHEMAS),"restore_clone":copy.deepcopy(g.SCHEMAS),"candidate_clone":copy.deepcopy(g.SCHEMAS),"rollback_clone":copy.deepcopy(g.SCHEMAS),"no_migrations":True,"network_none":True,"read_only_probe":True,"no_replay":True},"fence":{"fenced_at":fmt(now-dt.timedelta(seconds=180)),"services":sorted(g.FENCED),"checkpoint_manifest_sha256":"b"*64,"paid_jobs_idle":True,"cross_scope_consistency_verified":True,"cross_scope_receipt_sha256":"e"*64,"general_worker_absent":True,"no_dual_writers":True,"restore_previous_writers_separate":True},"lock":{"path":tx.LOCK,"exclusive":True,"scope":"backup-schema-apply-health-rollback"},"authorization":{"production_apply":True,"single_service":g.SERVICE,"no_database_restore":True,"no_replay":True,"other_writer_resume_separate":True}}
class Fake:
    fixture_only=True
    def __init__(self,q,now,health=(True,),drift=None,fail=None):
        self.q=copy.deepcopy(q);self.s=copy.deepcopy(g.SCHEMAS);self._now=now;self.healths=list(health);self.calls=[];self.nonces=set();self.drift=drift;self.fail=fail;self.busy=False
    @contextlib.contextmanager
    def exclusive_lock(self,path):
        if self.busy:raise guard.Refused("fixture lock busy")
        assert path==tx.LOCK
        yield
    def snapshot(self):return copy.deepcopy(self.q)
    def schema(self):return copy.deepcopy(self.s)
    def now(self):return self._now
    def image_present(self,i):return i in (g.CANDIDATE,g.ROLLBACK)
    def claim(self,n,d):
        if n in self.nonces:raise guard.Refused("replay")
        self.nonces.add(n);assert guard.pinned_digest(d,guard.SHA)
    def invoke(self,kind,argv,overlay):
        assert argv==g.command(kind) and overlay==g.overlay(kind)
        self.calls.append(kind)
        if kind==self.fail:raise RuntimeError("fixture command refused")
        r=self.q["services"][g.SERVICE];r["id"]=("c" if kind=="candidate" else "d")*64;r["image_id"]=g.CANDIDATE if kind=="candidate" else g.ROLLBACK;r["running"]=True;r["compose_files"]=[guard.PIN_COMPOSE,g.APPLY_FILE if kind=="candidate" else g.ROLLBACK_FILE]
        self.q["growth_api_loopback"]=["127.0.0.1"]
        if kind=="candidate" and self.drift:
            if self.drift=="schema":self.s["growth-db"]="f"*64
            if self.drift=="promo":self.q["services"]["promo"]["id"]="f"*64
    def health(self):return self.healths.pop(0) if self.healths else False
    def stop_exact_candidate(self,i,image):
        assert image==g.CANDIDATE and self.q["services"][g.SERVICE]["id"]==i
        self.calls.append("stop-exact-candidate");self.q["services"][g.SERVICE]["running"]=False;self.q["growth_api_loopback"]=[]
class Cutover(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name)
        self.contract=json.loads((HERE/"planeta-servgo-release-contract.json").read_text())
        self.candidate=json.loads((HERE/"planeta-growth-held-candidate.json").read_text())
        self.q=fixture_snapshot(self.contract);self.now=dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.e=fixture_evidence(self.contract,self.candidate,self.q,self.now)
        self.key=self.root/"key";subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(self.key)],check=True,capture_output=True)
        self.pub=subprocess.check_output(["openssl","pkey","-in",str(self.key),"-pubout"])
    def envelope(self,e=None,candidate=None,q=None,**edits):
        e=e or self.e;candidate=candidate or self.candidate;q=q or self.q
        p={"schema_version":1,"mode":"growth-api-apply","production_apply":True,"target":self.contract["target"],"service":g.SERVICE,"candidate_contract_sha256":g.digest(g.canon(candidate)),"release_contract_sha256":g.digest(g.canon(self.contract)),"evidence_sha256":g.digest(g.canon(e)),"signer_spki_sha256":signed.spki(self.pub),"max_ticket_seconds":300}
        t={"schema_version":1,"operation":"growth-api-apply","production_apply":True,"nonce":"f"*32,"issued_at":fmt(self.now-dt.timedelta(seconds=1)),"expires_at":fmt(self.now+dt.timedelta(seconds=60)),"target":self.contract["target"],"service":g.SERVICE,"candidate_manifest":g.CANDIDATE,"rollback_image":g.ROLLBACK,"policy_sha256":g.digest(g.canon(p)),"evidence_sha256":p["evidence_sha256"],**edits}
        f=self.root/"payload";f.write_bytes(g.canon(t));sig=subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",str(self.key),"-rawin","-in",str(f)])
        return g.canon(p),g.canon({"ticket":t,"signature_b64":base64.b64encode(sig).decode()})
    def rehearse(self,adapter,e=None,candidate=None,q=None,**edits):
        e=e or self.e;candidate=candidate or self.candidate;q=q or self.q
        p,t=self.envelope(e,candidate,q,**edits)
        return g.transaction_rehearsal(candidate,self.contract,e,q,p,self.pub,t,adapter,self.now)
    def test_exact_candidate_and_rollback_commands(self):
        self.assertIn("growth-api",g.command("candidate"));self.assertEqual(g.command("candidate")[-1],"growth-api")
        self.assertEqual(g.command("candidate")[-7:],["up","-d","--no-deps","--no-build","--pull","never","--force-recreate","growth-api"][-7:])
        self.assertIn(g.CANDIDATE.encode(),g.overlay("candidate"));self.assertIn(g.ROLLBACK.encode(),g.overlay("rollback"))
        for bad in ("promo","booking-bot","shell"):
            with self.assertRaises(guard.Refused):g.command(bad)
    def test_candidate_success_and_writer_fence_remains(self):
        a=Fake(self.q,self.now);r=self.rehearse(a)
        self.assertEqual(r["result"],"CANDIDATE_HEALTHY_WRITERS_HELD_FIXTURE");self.assertEqual(a.calls,["candidate"]);self.assertFalse(r["production_apply"]);self.assertFalse(r["other_writers_resumed"])
        self.assertFalse(a.q["services"]["growth-video-worker"]["running"]);self.assertEqual(a.q["services"]["promo"],self.q["services"]["promo"])
    def test_health_failure_exact_rollback(self):
        a=Fake(self.q,self.now,health=(False,True));r=self.rehearse(a)
        self.assertEqual(r["result"],"EXACT_ROLLBACK_HEALTHY_WRITERS_HELD_FIXTURE");self.assertEqual(a.calls,["candidate","rollback"]);self.assertTrue(r["rollback_overlay_label_review_required"]);self.assertFalse(r["database_restore"]);self.assertEqual(a.q["services"][g.SERVICE]["image_id"],g.ROLLBACK)
    def test_apply_command_failure_rolls_back(self):
        a=Fake(self.q,self.now,fail="candidate");r=self.rehearse(a)
        self.assertEqual(r["result"],"EXACT_ROLLBACK_HEALTHY_WRITERS_HELD_FIXTURE");self.assertEqual(a.calls,["candidate","rollback"])
    def test_schema_or_promo_drift_never_blind_rollback(self):
        for drift in ("schema","promo"):
            a=Fake(self.q,self.now,drift=drift);r=self.rehearse(a)
            self.assertEqual(r["result"],"RECONCILE_REQUIRED");self.assertEqual(a.calls,["candidate","stop-exact-candidate"])
    def test_rollback_failure_stops_only_candidate(self):
        a=Fake(self.q,self.now,health=(False,),fail="rollback");r=self.rehearse(a)
        self.assertEqual(r["result"],"RECONCILE_REQUIRED");self.assertEqual(a.calls,["candidate","rollback","stop-exact-candidate"])
    def test_stale_or_incomplete_checkpoint_refused(self):
        for edit in ({"captured_at":fmt(self.now-dt.timedelta(hours=2))},{"private_offsite_verified":False},{"owner_recovery_verified":False},{"scopes":["growth-db"]}):
            e=copy.deepcopy(self.e);e["backup"].update(edit);a=Fake(self.q,self.now)
            with self.assertRaises(guard.Refused):self.rehearse(a,e=e)
            self.assertEqual(a.calls,[])
    def test_fence_schema_and_candidate_drift_refused(self):
        for group,key,value in (("fence","cross_scope_consistency_verified",False),("fence","services",["growth-api"]),("fence","cross_scope_receipt_sha256","bad"),("schema","observed_at",fmt(self.now-dt.timedelta(minutes=20))),("schema","candidate_clone",{"growth-db":"f"*64,"booking-db":g.SCHEMAS["booking-db"]}),("artifact","held_candidate_explicitly_approved",False)):
            e=copy.deepcopy(self.e);e[group][key]=value;a=Fake(self.q,self.now)
            with self.assertRaises(guard.Refused):self.rehearse(a,e=e)
            self.assertEqual(a.calls,[])
        c=copy.deepcopy(self.candidate);c["image"]["target_manifest_digest"]=g.CONFIG
        with self.assertRaises(guard.Refused):self.rehearse(Fake(self.q,self.now),candidate=c)
    def test_ticket_expiry_wrong_command_and_signature(self):
        for edit in ({"operation":"shell"},{"service":"promo"},{"candidate_manifest":g.CONFIG},{"command":"docker compose up"},{"expires_at":fmt(self.now-dt.timedelta(seconds=1))}):
            a=Fake(self.q,self.now)
            with self.assertRaises(guard.Refused):self.rehearse(a,**edit)
            self.assertEqual(a.calls,[])
        p,t=self.envelope();env=json.loads(t);env["signature_b64"]=base64.b64encode(b"x"*64).decode()
        with self.assertRaises(guard.Refused):g.prepare(self.candidate,self.contract,self.e,self.q,p,self.pub,g.canon(env),self.now)
    def test_replay_lock_and_current_drift(self):
        a=Fake(self.q,self.now);a.nonces.add("f"*32)
        with self.assertRaises(guard.Refused):self.rehearse(a)
        a=Fake(self.q,self.now);a.busy=True
        with self.assertRaises(guard.Refused):self.rehearse(a)
        a=Fake(self.q,self.now);a.q["services"]["promo"]["id"]="f"*64
        with self.assertRaises(guard.Refused):self.rehearse(a)
        self.assertEqual(a.calls,[])
    def test_actual_metadata_projection_fence_and_secret_redaction(self):
        from test_planeta_servgo_local_preflight import LocalFixture
        c,cfg,cs,listen,_=LocalFixture().make()
        entries=[]
        for i,(n,x) in enumerate(sorted(cs.items()),1):
            x["Id"]=format(i,"064x")
            if n not in guard.RELEASE_APPS:
                x["Image"]=g.PG if n in tx.DBS else "sha256:"+"e"*64
                x["HostConfig"]={"NetworkMode":"planeta-servgo-prod_default","RestartPolicy":{"Name":"unless-stopped"}}
            else:x["HostConfig"].setdefault("RestartPolicy",{"Name":"unless-stopped"})
            if n in g.FENCED:x["State"]["Running"]=False
            entries.append(x)
        listen.pop(8091,None)
        q=local.redact(c,entries,listen,[])
        self.assertEqual(g.verify_fence_snapshot(q,c),q)
        self.assertNotIn("never-output",json.dumps(q))
        with self.assertRaises(guard.Refused):local.redact(c,entries,listen,["forbidden-growth-team-worker"])
        drift=copy.deepcopy(q);drift["services"]["growth-video-worker"]["running"]=True
        with self.assertRaises(guard.Refused):g.verify_fence_snapshot(drift,c)
    def test_live_executor_and_nonfixture_disabled(self):
        with patch.object(local.subprocess,"run") as run:
            with self.assertRaises(guard.Refused):local.FixedGrowthExecutorDraft(self.contract)
            run.assert_not_called()
        a=Fake(self.q,self.now);a.fixture_only=False
        with self.assertRaises(guard.Refused):self.rehearse(a)
        self.assertEqual(a.calls,[])
if __name__=="__main__":unittest.main()
