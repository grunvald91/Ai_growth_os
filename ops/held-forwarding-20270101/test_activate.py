import datetime as dt,importlib.util,json,pathlib,tempfile,unittest
p=pathlib.Path(__file__).with_name("activate.py");spec=importlib.util.spec_from_file_location("bridge",p);b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)
class Test(unittest.TestCase):
 def good(self):
  return {"schema_version":1,"source":b.SOURCE,"target":b.TARGET,"approved_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"operator_approved":True,"final_restore_verified":True,"no_dual_writers":True,"final_archive_sha256":"a"*64,"target_restore_receipt_sha256":"b"*64,"hosts":[{"hostname":"sto.servgo.ru","old_cert_path":"/etc/letsencrypt/live/sto.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/sto.servgo.ru/privkey.pem","probe_path":"/","expected_http_statuses":[200,401],"client_max_body_size":"10m","proxy_read_timeout_seconds":60}],"retired_hosts":[],"source_config_sha256":{b.HOST_CONFIG["sto.servgo.ru"]:"c"*64},"smtp":{"enabled":False,"new_proxy_listener_verified":False,"firewall_only_old_ip":False,"relay_rejection_verified":False}}
 def read(self,g):
  with tempfile.TemporaryDirectory() as d:
   p=pathlib.Path(d)/"gate.json";p.write_text(json.dumps(g));return b.load_gate(p)
 def test_exact_render(self):
  g=self.read(self.good());s=b.render(g);self.assertIn("proxy_pass https://62.173.154.194;",s);self.assertIn("proxy_ssl_name sto.servgo.ru;",s);self.assertIn("proxy_ssl_verify on;",s);self.assertIn("proxy_set_header Host sto.servgo.ru;",s);self.assertNotIn("proxy_ssl_verify off",s)
 def test_reject_unapproved(self):
  g=self.good();g["hosts"][0]["hostname"]="cityservice.fvds.ru"
  with self.assertRaises(RuntimeError):self.read(g)
  g=self.good();g["no_dual_writers"]=False
  with self.assertRaises(RuntimeError):self.read(g)
 def test_retired_dating(self):
  g=self.good();g["retired_hosts"]=[{"hostname":"yaprotestant.servgo.ru","old_cert_path":"/etc/letsencrypt/live/yaprotestant.servgo.ru/fullchain.pem","old_key_path":"/etc/letsencrypt/live/yaprotestant.servgo.ru/privkey.pem"}];g["source_config_sha256"][b.RETIRED_CONFIG["yaprotestant.servgo.ru"]]="d"*64
  s=b.render(self.read(g));self.assertIn("server_name yaprotestant.servgo.ru;",s);self.assertIn("return 410;",s)
 def test_smtp_gate(self):
  g=self.good();g["smtp"]["enabled"]=True
  with self.assertRaises(RuntimeError):self.read(g)
 def test_retired_scope_independent(self):
  import inspect
  self.assertNotIn("elitlesbot_app",b.REQUIRED_DOCKER)
  self.assertIn("sochi-concierge.service",b.REQUIRED_SYSTEMD)
  self.assertIn("verify_isolation()",inspect.getsource(b.check_writers))
 def test_wait_exact_probe_retries_only_bounded(self):
  from unittest.mock import patch
  with patch.object(b.time,"sleep"),patch.object(b,"http_probe",side_effect=[b.GuardError("wrong exact status"),None]) as probe:
   b.wait_exact_probe(lambda:probe(None,None))
   self.assertEqual(probe.call_count,2)
  with patch.object(b.time,"sleep"),patch.object(b,"http_probe",side_effect=b.GuardError("wrong exact status")) as probe:
   with self.assertRaises(b.GuardError):b.wait_exact_probe(lambda:probe(None,None))
   self.assertEqual(probe.call_count,5)
if __name__=="__main__":unittest.main()
