import unittest
from unittest.mock import patch
import remove_retired as m
class Test(unittest.TestCase):
 def test_original_recreation_rejected_before_any_mutation(self):
  with patch.object(m.r,"held"),patch.object(m.r,"names",return_value={m.OLD,m.NEW}),patch.object(m.f,"call") as call:
   with self.assertRaises(RuntimeError):m.remove_once()
   call.assert_not_called()
if __name__=="__main__":unittest.main()
