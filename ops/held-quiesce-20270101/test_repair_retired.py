import unittest
from unittest.mock import patch
import repair_retired as m
class Test(unittest.TestCase):
 def test_recreated_name_rejected(self):
  with patch.object(m,"held"),patch.object(m,"names",side_effect=[{m.OLD},{m.OLD,m.NEW}]),patch.object(m.f,"docker_state",return_value={"running":False,"restart":"no"}),patch.object(m.f,"call") as call:
   with self.assertRaises(RuntimeError):m.rename_once()
   call.assert_called_once_with(["/usr/bin/docker","rename",m.OLD,m.NEW],timeout=30)
 def test_invalid_identity_no_changes(self):
  with patch.object(m,"held"),patch.object(m,"names",return_value={m.OLD,m.NEW}),patch.object(m.f,"call") as call:
   with self.assertRaises(RuntimeError):m.rename_once()
   call.assert_not_called()
if __name__=="__main__":unittest.main()
