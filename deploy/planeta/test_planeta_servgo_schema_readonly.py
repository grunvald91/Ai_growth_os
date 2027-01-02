import unittest
import planeta_servgo_schema_readonly as s
class SchemaTests(unittest.TestCase):
 def test_only_random_restrict_removed(self):
  a=b"\\restrict abc123\nCREATE TABLE x (id int);\n\\unrestrict abc123\n"
  b=b"\\restrict xyz456\nCREATE TABLE x (id int);\n\\unrestrict xyz456\n"
  self.assertEqual(s.fingerprint(a),s.fingerprint(b))
  self.assertNotEqual(s.fingerprint(a),s.fingerprint(b.replace(b"id int",b"id text")))
  self.assertIn(b"\\restrict non-standard trailing",s.normalized_schema(b"\\restrict non-standard trailing\n"))
 def test_empty_refused(self):
  with self.assertRaises(s.guard.Refused):s.fingerprint(b"")
if __name__=="__main__":unittest.main()
