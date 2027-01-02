#!/usr/bin/env python3
"""Pure stdlib fixture; no servers, Docker, network, credentials or file writes."""
import copy,json,pathlib,unittest
import planeta_servgo_release_guard as g
try:C
except NameError:C=json.loads(pathlib.Path(__file__).with_name("planeta-servgo-release-contract.json").read_text())
def image(ch):return "sha256:"+ch*64
def fixture():
 c=copy.deepcopy(C);proof={"schema_version":1,"target":copy.deepcopy(c["target"]),"shared_growth_gateway_enabled":True,"general_growth_worker_present":False,"services":{}}
 for i,(n,s) in enumerate(c["services"].items()):
  proof["services"][n]={"profile":s["profile"],"network_mode":s["network_mode"] or "host","loopback_port":s["loopback_port"],"current_image_id":s.get("current_image_id",image(str(i+1)))}
  if n=="booking-bot":proof["services"][n]["effective_growth_gateway_enabled"]=False
  if n in ("growth-video-worker","promo"):proof["services"][n]["runtime"]=copy.deepcopy(s["runtime"])
 for n,profile in c["protected_services"].items():proof["services"][n]={"profile":profile,"state":"stopped" if n=="legacy-web" else "running"}
 p={"schema_version":1,"intent":"offline-dry-run","target":copy.deepcopy(c["target"]),"source_base":c["source"]["base_commit"],"production_enabled":False,"apply":False,"no_deps":True,"db_recreate":False,"db_migrate":False,"selected_services":[n for n in c["services"] if n in g.RELEASE_ELIGIBLE],"releases":{}}
 for n,s in c["services"].items():
  if n not in p["selected_services"]:continue
  blobs={}
  for name in s["overlays"]:blobs.update(c["source"]["overlays"][name]["files"])
  p["releases"][n]={"image_id":image("a"),"rollback_image_id":proof["services"][n]["current_image_id"],"source_artifact_sha256":"b"*64,"overlays":s["overlays"],"overlay_blobs":blobs}
 return c,p,proof
class Fixture(unittest.TestCase):
 def assert_bad(self,edit):
  c,p,q=fixture();edit(c,p,q)
  with self.assertRaises(g.Refused):g.validate(c,p,q)
 def test_valid_only_dry_run(self):
  c,p,q=fixture();out=g.validate(c,p,q)
  self.assertEqual(out["result"],"DRY_RUN_VALIDATED");self.assertFalse(out["applied"]);self.assertEqual(out["network_actions"],0);self.assertEqual(len(out["selected"]),5)
 def test_old_hosts_rejected_in_both_plan_and_contract(self):
  for host in ("155.212.162.47","188.120.254.223","localhost",""):
   self.assert_bad(lambda c,p,q:p["target"].update(host=host))
   self.assert_bad(lambda c,p,q:c["target"].update(host=host))
 def test_target_project_path_drift(self):
  for k,v in (("project","booking"),("compose_file","/opt/booking_bot/compose.yml")):self.assert_bad(lambda c,p,q:p["target"].update({k:v}))
 def test_no_mutation(self):
  for k,v in (("production_enabled",True),("apply",True),("no_deps",False),("db_recreate",True),("db_migrate",True)):self.assert_bad(lambda c,p,q:p.update({k:v}))
 def test_excluded_and_protected(self):
  for n in ("booking-db","growth-db","booking-redis","legacy-web","GID","Tech","Dating","Mishkin","EUNOIA"):
   self.assert_bad(lambda c,p,q:p["selected_services"].append(n))
  self.assert_bad(lambda c,p,q:p["selected_services"].append("booking-api"))
  self.assert_bad(lambda c,p,q:q["services"].update(extra={"profile":"web"}))
  self.assert_bad(lambda c,p,q:q["services"]["legacy-web"].update(state="running"))
 def test_gateway_override(self):
  self.assert_bad(lambda c,p,q:q["services"]["booking-bot"].update(effective_growth_gateway_enabled=True))
  self.assert_bad(lambda c,p,q:q.update(shared_growth_gateway_enabled=False))
  self.assert_bad(lambda c,p,q:q["services"]["booking-bot"].pop("effective_growth_gateway_enabled"))
 def test_network_ports_profiles(self):
  for key,value in (("network_mode","bridge"),("loopback_port",8000),("profile","legacy-only")):self.assert_bad(lambda c,p,q:q["services"]["booking-bot"].update({key:value}))
 def test_immutable_source_and_rollback(self):
  self.assert_bad(lambda c,p,q:p.update(source_base="main"))
  self.assert_bad(lambda c,p,q:p["releases"]["booking-bot"].update(image_id="planeta-booking:latest"))
  self.assert_bad(lambda c,p,q:p["releases"]["booking-bot"].update(rollback_image_id=image("f")))
  self.assert_bad(lambda c,p,q:p["releases"]["booking-bot"].update(source_artifact_sha256="0"*64))
  self.assert_bad(lambda c,p,q:q["services"]["booking-bot"].update(current_image_id=image("f")))
 def test_draft_pilot_scope_and_provenance(self):
  self.assert_bad(lambda c,p,q:p["releases"]["booking-api"].update(overlays=["media","pilot"]))
  self.assert_bad(lambda c,p,q:p["releases"]["booking-bot"].update(overlays=["media"]))
  self.assert_bad(lambda c,p,q:p["releases"]["booking-bot"]["overlay_blobs"].update({"services/booking_bot/webapp/server.py":"f"*40}))
 def test_no_raw_env_or_commands(self):
  self.assert_bad(lambda c,p,q:p.update(command="do not execute"))
  self.assert_bad(lambda c,p,q:q["services"]["booking-bot"].update(environment={"TOKEN":"synthetic"}))
  with self.assertRaises(g.Refused):g.unique_object([("key",1),("key",2)])
 def test_video_worker_preserved(self):
  self.assert_bad(lambda c,p,q:q.update(general_growth_worker_present=True))
  self.assert_bad(lambda c,p,q:p["selected_services"].append("growth-team-worker"))
  self.assert_bad(lambda c,p,q:q["services"]["growth-video-worker"]["runtime"].update(restart_policy="no"))
  self.assert_bad(lambda c,p,q:q["services"]["growth-video-worker"]["runtime"].update(command_sha256="f"*64))
  self.assert_bad(lambda c,p,q:q["services"]["growth-video-worker"]["runtime"].update(mounts=[]))
  c,p,q=fixture();out=g.validate(c,p,q);self.assertIn("growth-video-worker",out["selected"][0]["preserve_other_services"]);self.assertFalse(out["selected"][0]["general_growth_worker"])
 def test_promo_story_pinned_and_held(self):
  self.assert_bad(lambda c,p,q:q["services"]["promo"].update(current_image_id=image("f")))
  self.assert_bad(lambda c,p,q:q["services"]["promo"]["runtime"].update(pull_policy="always"))
  self.assert_bad(lambda c,p,q:q["services"]["promo"]["runtime"].update(compose_files=[g.PIN_COMPOSE]))
  self.assert_bad(lambda c,p,q:c["services"]["promo"].update(release_held=False))
  c,p,q=fixture();p["selected_services"]=["promo"];p["releases"]={"promo":{"image_id":image("a")}}
  with self.assertRaises(g.Refused):g.validate(c,p,q)
  c,p,q=fixture();out=g.validate(c,p,q);self.assertIn("promo",out["selected"][0]["preserve_other_services"])
  raw=pathlib.Path(__file__).with_name("compose.promo-story.reviewed.yaml").read_bytes()
  import hashlib
  self.assertEqual(hashlib.sha256(raw).hexdigest(),c["runtime_overlays"]["promo_story"]["sha256"])
  self.assertEqual(g.blob_sha(raw),c["runtime_overlays"]["promo_story"]["git_blob"])
 def test_blob_git_hash(self):
  self.assertEqual(g.blob_sha(b"hello\n"),"ce013625030ba8dba906f756967f9e9ca394464a")
if __name__=="__main__":unittest.main()
