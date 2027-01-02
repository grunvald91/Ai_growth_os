import os,pathlib,tempfile,unittest
from unittest.mock import patch
import planeta_servgo_build as b
from test_planeta_servgo_release_guard import fixture
class BuildTests(unittest.TestCase):
 def test_booking_recipe_and_nonproduction(self):
  c,_,_=fixture()
  with tempfile.TemporaryDirectory() as d:
   root=pathlib.Path(d).resolve();(root/"services/booking_bot").mkdir(parents=True)
   proof={"full_git_tree_verified":True,"artifact_sha256":"a"*64,"manifest_sha256":"b"*64}
   p=b.plan(c,"booking-bot",proof,root);self.assertFalse(p["production_eligible"]);self.assertFalse(p["publication"]);self.assertFalse(p["build_executed"]);self.assertEqual(p["recipe_sha256"],b.BOOKING_RECIPE_SHA)
   self.assertEqual(p["labels"][b.LABELS_PREFIX+"source-artifact-sha256"],"a"*64)
   with self.assertRaises(b.guard.Refused):b.plan(c,"booking-bot",{"full_git_tree_verified":False},root)
 def test_growth_recipe_drift(self):
  c,_,_=fixture()
  with tempfile.TemporaryDirectory() as d:
   root=pathlib.Path(d).resolve();(root/"Dockerfile").write_text("FROM tampered\n")
   with self.assertRaises(b.guard.Refused):b.plan(c,"growth-api",{"full_git_tree_verified":True},root)
 def test_promo_generic_recipe_held(self):
  with self.assertRaises(b.guard.Refused):b.recipe("promo",pathlib.Path("/tmp"))
 def test_no_actual_build_on_ordinary_host(self):
  with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{"GITHUB_ACTIONS":"false"}):
   with self.assertRaises(b.guard.Refused):b.build_disposable({},pathlib.Path(d)/"new")
if __name__=="__main__":unittest.main()
