import copy,unittest
from unittest.mock import patch
import planeta_corrected_growth_candidate as g
from test_planeta_servgo_release_guard import fixture
class CorrectedGrowthTests(unittest.TestCase):
 def data(self):
  c=fixture()[0];old={"Dockerfile":{"mode":0o644,"git_blob":"a"*40,"origin":"base"},"alembic/versions/0001_initial_foundation.py":{"mode":0o644,"git_blob":"b"*40,"origin":"base"}}
  new={p:{k:v for k,v in q.items() if k!="origin"} for p,q in old.items()}
  for p,h in {**g.RUNTIME,**g.REVIEW_ONLY}.items():new[p]={"mode":0o644,"git_blob":h}
  return c,old,new
 def test_only_reviewed_runtime_overlay(self):
  c,old,new=self.data()
  with patch.object(g.a,"inventory",return_value=copy.deepcopy(old)),patch.object(g.a,"tree",return_value=new):
   out=g.reviewed_inventory(c,None,None)
  self.assertEqual(set(out),set(old)|set(g.RUNTIME))
  self.assertEqual(out["app/db/migration_foundation_0001.py"]["origin"],"correction")
  self.assertFalse(set(g.REVIEW_ONLY)&set(out))
 def test_extra_change_rejected(self):
  c,old,new=self.data();new["app/main.py"]={"mode":0o644,"git_blob":"c"*40}
  with patch.object(g.a,"inventory",return_value=old),patch.object(g.a,"tree",return_value=new):
   with self.assertRaises(g.guard.Refused):g.reviewed_inventory(c,None,None)
 def test_wrong_blob_rejected(self):
  c,old,new=self.data();new["app/db/migration_foundation_0001.py"]["git_blob"]="d"*40
  with patch.object(g.a,"inventory",return_value=old),patch.object(g.a,"tree",return_value=new):
   with self.assertRaises(g.guard.Refused):g.reviewed_inventory(c,None,None)
if __name__=="__main__":unittest.main()
