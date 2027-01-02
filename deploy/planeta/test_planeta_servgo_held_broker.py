import base64,copy,datetime as dt,json,os,pathlib,socket,stat,struct,subprocess,tempfile,threading,unittest
import planeta_servgo_held_broker as b
import planeta_servgo_held_gateway as g
import planeta_servgo_release_guard as guard
import planeta_servgo_signed_gate as signed

HERE=pathlib.Path(__file__).resolve().parent
class Held(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name);os.chmod(self.root,0o700)
        self.lock=self.root/"lock";self.lock.touch(mode=0o600)
        self.contract=json.loads((HERE/"planeta-servgo-release-contract.json").read_text())
        self.plan=json.loads((HERE/"planeta-release-plan.example.json").read_text())
        self.service=self.plan["selected_services"][0]
        self.plan["releases"][self.service]["image_id"]="sha256:"+"a"*64
        self.plan["releases"][self.service]["source_artifact_sha256"]="b"*64
        self.proof=json.loads((HERE/"planeta-compose-proof.example.json").read_text())
        self.validation=guard.validate(self.contract,self.plan,self.proof)
        self.key=self.root/"key";subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(self.key)],check=True,capture_output=True)
        self.pub=subprocess.check_output(["openssl","pkey","-in",str(self.key),"-pubout"])
        self.policy={"schema_version":1,"mode":b.OP,"production_apply":False,"target":self.contract["target"],"contract_sha256":b.digest(b.canonical(self.contract)),"signer_spki_sha256":signed.spki(self.pub),"peer_uid":max(1,os.getuid()),"peer_gid":max(1,os.getgid()),"service":self.service,"plan_sha256":b.digest(b.canonical(self.plan)),"max_ticket_seconds":300}
        self.p,self.pl=b.parse_policy(b.canonical(self.policy),self.contract,self.pub,b.canonical(self.plan))
    def ticket(self,**kw):
        now=signed.now_utc().replace(microsecond=0)
        return dict({"schema_version":1,"operation":b.OP,"production_apply":False,"nonce":"c"*32,"issued_at":(now-dt.timedelta(seconds=1)).isoformat().replace("+00:00","Z"),"expires_at":(now+dt.timedelta(seconds=60)).isoformat().replace("+00:00","Z"),"target":self.policy["target"],"service":self.service,"policy_sha256":b.digest(b.canonical(self.policy)),"plan_sha256":self.policy["plan_sha256"]},**kw)
    def envelope(self,t):
        f=self.root/"payload";f.write_bytes(b.canonical(t))
        sig=subprocess.check_output(["openssl","pkeyutl","-sign","-inkey",str(self.key),"-rawin","-in",str(f)])
        return b.canonical({"ticket":t,"signature_b64":base64.b64encode(sig).decode()})
    def collector(self,*_):return {"projection":self.proof,"validation":self.validation,"candidate_image_present":True}
    def invoke(self,body,collector=None):
        return b.observe_once(self.root,self.lock,self.p,self.pl,self.contract,self.pub,body,collector or self.collector,owner=os.getuid())
    def test_held_receipt_and_replay(self):
        body=self.envelope(self.ticket());r=self.invoke(body)
        self.assertEqual(r["result"],"HELD_METADATA_VERIFIED");self.assertFalse(r["production_apply"]);self.assertFalse(r["live_release_authorized"])
        receipt=self.root/("c"*32+".receipt.json");self.assertEqual(stat.S_IMODE(receipt.stat().st_mode),0o600)
        raw=receipt.read_bytes();self.assertEqual(r["receipt_sha256"],b.digest(raw))
        obj=json.loads(raw);self.assertFalse(obj["applied"]);self.assertEqual(obj["commands_forwarded"],0);self.assertEqual(obj["db_mutations"],0)
        with self.assertRaises(guard.Refused):self.invoke(body)
    def test_signed_commands_and_apply_rejected(self):
        for kw in ({"command":"docker compose up"},{"operation":"apply"},{"production_apply":True},{"service":"growth-team-worker"},{"policy_sha256":"d"*64}):
            with self.subTest(kw=kw),self.assertRaises(guard.Refused):self.invoke(self.envelope(self.ticket(**kw)))
        self.assertFalse(list(self.root.glob("*.nonce")))
    def test_expiry_and_duplicate(self):
        old=self.ticket(issued_at="2020-01-01T00:00:00Z",expires_at="2020-01-01T00:01:00Z")
        with self.assertRaises(guard.Refused):self.invoke(self.envelope(old))
        with self.assertRaises(guard.Refused):self.invoke(b'{"ticket":{},"ticket":{},"signature_b64":""}')
    def test_collector_failure_consumes_nonce(self):
        body=self.envelope(self.ticket())
        with self.assertRaises(guard.Refused):self.invoke(body,lambda *_:{"projection":{},"validation":{},"candidate_image_present":False})
        self.assertFalse(list(self.root.glob("*.receipt.json")))
        with self.assertRaises(guard.Refused):self.invoke(body)
    def test_changed_projection_refused(self):
        bad=copy.deepcopy(self.proof);bad["general_growth_worker_present"]=True
        with self.assertRaises(guard.Refused):self.invoke(self.envelope(self.ticket()),lambda *_:{"projection":bad,"validation":self.validation,"candidate_image_present":True})
    def test_socket_mode_and_peer_rejection(self):
        path=self.root/"held.sock";s,st=b.bind_socket(path,os.getgid(),os.getuid());self.addCleanup(s.close)
        self.assertTrue(stat.S_ISSOCK(st.st_mode));self.assertEqual(stat.S_IMODE(st.st_mode),0o660)
        self.assertEqual(st.st_gid,os.getgid())
        x,y=socket.socketpair()
        with x,y:
            p=copy.deepcopy(self.p);p["peer_uid"]=os.getuid()+1;p["peer_gid"]=os.getgid()
            r=b.handle(x,p,lambda _:self.fail("wrong peer invoked"))
            self.assertEqual(r["result"],"HELD_REFUSED")
    def test_actual_socket_framing(self):
        p=copy.deepcopy(self.p);p["peer_uid"]=os.getuid();p["peer_gid"]=os.getgid()
        for trailer in (b"",b"X"):
            x,y=socket.socketpair();out=[]
            with x,y:
                y.sendall(struct.pack("!I",2)+b"{}"+trailer);y.shutdown(socket.SHUT_WR)
                r=b.handle(x,p,lambda body:out.append(body) or {"result":"accepted fixture"})
                self.assertEqual(r["result"],"HELD_REFUSED" if trailer else "accepted fixture")
                self.assertEqual(out,[] if trailer else [b"{}"])
    def test_gateway_bounded_input(self):
        r,w=os.pipe()
        try:
            os.write(w,b"{}");os.close(w);w=-1
            import time
            self.assertEqual(g.read_input(r,time.monotonic()+1),b"{}")
        finally:
            os.close(r)
            if w>=0:os.close(w)
    def test_policy_root_peer_and_arbitrary_path_rejected(self):
        for change in ({"peer_uid":0},{"peer_gid":0},{"production_apply":True},{"path":"/tmp/x"}):
            p=dict(self.policy,**change)
            with self.assertRaises(guard.Refused):b.parse_policy(b.canonical(p),self.contract,self.pub,b.canonical(self.plan))
    def test_protected_read_rejects_symlink_and_hardlink(self):
        f=self.root/"secret";f.write_bytes(b"fixture");os.chmod(f,0o600)
        self.assertEqual(b.read_file(f,os.getuid(),os.getgid()),b"fixture")
        sy=self.root/"sym";sy.symlink_to(f)
        with self.assertRaises(guard.Refused):b.read_file(sy,os.getuid(),os.getgid())
        os.link(f,self.root/"hard")
        with self.assertRaises(guard.Refused):b.read_file(f,os.getuid(),os.getgid())
if __name__=="__main__":unittest.main()
