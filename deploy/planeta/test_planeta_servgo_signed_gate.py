import base64,copy,datetime as dt,fcntl,json,os,pathlib,subprocess,sys,tempfile,unittest
import planeta_servgo_signed_gate as g
from test_planeta_servgo_transaction import one,NOW
class SignedGateTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name).resolve()
  (self.root/"synthetic-nonces").mkdir(mode=0o700)
  self.key=self.root/"synthetic-private.pem"
  subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(self.key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  self.pub=subprocess.check_output(["openssl","pkey","-in",str(self.key),"-pubout"],stderr=subprocess.DEVNULL)
  self.c,self.plan,self.proof,self.e=one()
  self.raws=[g.canonical(x) for x in (self.plan,self.proof,self.e)]
  for n,b in zip(g.FILES,self.raws):self.write(n,b)
  self.write("signer.pub",self.pub)
  rel=self.plan["releases"]["growth-video-worker"]
  self.policy={"schema_version":1,"mode":"synthetic-only","target":self.c["target"],"contract_sha256":g.digest(g.canonical(self.c)),"signer_spki_sha256":g.spki(self.pub),"allowed_service":"growth-video-worker","source_base":self.plan["source_base"],"review_commit":"e"*40,"candidate_image_id":rel["image_id"],"rollback_image_id":rel["rollback_image_id"],"approved_plan_sha256":g.digest(self.raws[0]),"approved_compose_proof_sha256":g.digest(self.raws[1]),"approved_evidence_sha256":g.digest(self.raws[2]),"max_ticket_seconds":300,"host_lock":g.transaction.LOCK,"production_apply":False}
  self.rawpolicy=g.canonical(self.policy);self.write("policy.json",self.rawpolicy)
  self.ticket={"schema_version":1,"operation":"synthetic-dry-run","nonce":"a"*32,"issued_at":NOW.isoformat(),"expires_at":(NOW+dt.timedelta(seconds=120)).isoformat(),"target":self.policy["target"],"service":self.policy["allowed_service"],"source_base":self.policy["source_base"],"review_commit":self.policy["review_commit"],"candidate_image_id":self.policy["candidate_image_id"],"rollback_image_id":self.policy["rollback_image_id"],"policy_sha256":g.digest(self.rawpolicy),"plan_sha256":self.policy["approved_plan_sha256"],"compose_proof_sha256":self.policy["approved_compose_proof_sha256"],"evidence_sha256":self.policy["approved_evidence_sha256"],"production_apply":False}
 def tearDown(self):self.tmp.cleanup()
 def write(self,n,b):
  p=self.root/n;p.write_bytes(b);p.chmod(0o600)
 def envelope(self,t=None):
  t=self.ticket if t is None else t
  p=self.root/"sign-input.json";p.write_bytes(g.canonical(t))
  sig=subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",str(self.key),"-rawin","-in",str(p)],stderr=subprocess.DEVNULL)
  p.unlink()
  return g.canonical({"ticket":t,"signature_b64":base64.b64encode(sig).decode()})
 def validate(self,raw=None,now=NOW,policy=None,pub=None):
  return g.validate_bound_inputs(self.root,self.c,pub or self.pub,policy or self.rawpolicy,raw or self.envelope(),now)
 def test_actual_signature_and_one_time_success(self):
  t,m,q=self.validate();r=g.claim_and_rehearse(self.root,t,m,q,True)
  self.assertEqual(r["result"],"SIGNED_SYNTHETIC_GATE_PASS");self.assertTrue(r["signature_verified"]);self.assertFalse(r["production_apply"]);self.assertEqual(r["actual_commands_executed"],0)
  self.assertEqual(r["rehearsal"]["final_image"],t["candidate_image_id"])
  with self.assertRaises(g.guard.Refused):g.claim_and_rehearse(self.root,t,m,q,True)
 def test_actual_signature_failed_health_rolls_back_only_fixture(self):
  t,m,q=self.validate();r=g.claim_and_rehearse(self.root,t,m,q,False)
  self.assertEqual(r["rehearsal"]["final_image"],t["rollback_image_id"])
  self.assertIn("growth-db",r["rehearsal"]["preserved"]);self.assertIn("growth-api",r["rehearsal"]["preserved"])
  self.assertIn("APP_ONLY_ROLLBACK_SIMULATED",r["rehearsal"]["journal"])
 def test_tampered_signature(self):
  x=json.loads(self.envelope());sig=bytearray(base64.b64decode(x["signature_b64"]));sig[0]^=1;x["signature_b64"]=base64.b64encode(sig).decode()
  with self.assertRaises(g.guard.Refused):self.validate(g.canonical(x))
  self.assertFalse(list((self.root/"synthetic-nonces").iterdir()))
 def test_signed_wrong_service_source_rollback_or_exec_disallowed(self):
  for k,v in (("service","growth-team-worker"),("source_base","f"*40),("rollback_image_id","sha256:"+"f"*64),("operation","apply"),("production_apply",True),("review_commit","f"*40),("command","docker arbitrary")):
   t={**self.ticket,k:v}
   with self.assertRaises(g.guard.Refused):self.validate(self.envelope(t))
 def test_expired_and_future(self):
  with self.assertRaises(g.guard.Refused):self.validate(now=NOW+dt.timedelta(seconds=121))
  with self.assertRaises(g.guard.Refused):self.validate(now=NOW-dt.timedelta(seconds=1))
 def test_wrong_public_key(self):
  other=self.root/"other.pem";subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(other)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  pub=subprocess.check_output(["openssl","pkey","-in",str(other),"-pubout"])
  with self.assertRaises(g.guard.Refused):self.validate(pub=pub)
 def test_bound_evidence_tamper(self):
  e=copy.deepcopy(self.e);e["backup"]["encrypted"]=False;self.write("transaction-evidence.json",g.canonical(e))
  with self.assertRaises(g.guard.Refused):self.validate()
 def test_noncanonical_and_duplicate_envelope(self):
  raw=self.envelope()
  with self.assertRaises(g.guard.Refused):self.validate(raw+b" ")
  with self.assertRaises(g.guard.Refused):g.parse_canonical(b'{"ticket":1,"ticket":2}\n',"test")
 def test_lock_contention_no_replay_claim(self):
  t,m,q=self.validate();lock=self.root/"synthetic-host.lock";fd=os.open(lock,os.O_RDWR|os.O_CREAT,0o600)
  try:
   fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
   with self.assertRaises(g.guard.Refused):g.claim_and_rehearse(self.root,t,m,q,True)
   self.assertFalse(list((self.root/"synthetic-nonces").iterdir()))
  finally:os.close(fd)
 def test_cli_signature_replay_across_processes(self):
  live=g.now_utc();self.e["backup"]["captured_at"]=live.isoformat();self.e["schema"]["observed_at"]=live.isoformat();raw=g.canonical(self.e);self.write("transaction-evidence.json",raw)
  self.policy["approved_evidence_sha256"]=g.digest(raw);self.rawpolicy=g.canonical(self.policy);self.write("policy.json",self.rawpolicy)
  self.ticket.update(issued_at=live.isoformat(),expires_at=(live+dt.timedelta(seconds=120)).isoformat(),policy_sha256=g.digest(self.rawpolicy),evidence_sha256=g.digest(raw))
  env=self.envelope();cmd=[sys.executable,str(pathlib.Path(g.__file__).resolve()),"--synthetic-fixture-dir",str(self.root),"--simulate-health","fail"]
  p=subprocess.run(cmd,input=env,capture_output=True,timeout=20);self.assertEqual(p.returncode,0,p.stderr.decode());r=json.loads(p.stdout);self.assertEqual(r["rehearsal"]["final_image"],self.ticket["rollback_image_id"]);self.assertEqual(r["actual_commands_executed"],0)
  p=subprocess.run(cmd,input=env,capture_output=True,timeout=20);self.assertEqual(p.returncode,2);self.assertIn(b"replay",p.stderr)
 def test_hardlink_refused(self):
  os.link(self.root/"plan.json",self.root/"alias.json")
  with self.assertRaises(g.guard.Refused):self.validate()
 def test_symlink_and_insecure_fixture_file(self):
  target=self.root/"plan.json";target.chmod(0o644)
  with self.assertRaises(g.guard.Refused):self.validate()
  target.chmod(0o600);other=self.root/"other-plan";target.rename(other);target.symlink_to(other)
  with self.assertRaises(g.guard.Refused):self.validate()
if __name__=="__main__":unittest.main()
