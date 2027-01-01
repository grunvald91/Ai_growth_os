import unittest
import fix_tls_session as f
class Test(unittest.TestCase):
 def test_exact_only(self):
  old="proxy_ssl_server_name on; proxy_ssl_name a.example; proxy_ssl_verify on;"
  n=f.new_text(old,1)
  self.assertIn("proxy_ssl_session_reuse off;",n);self.assertIn("proxy_ssl_verify on;",n)
  self.assertEqual(n.replace("proxy_ssl_session_reuse off;\n  ",""),old)
  with self.assertRaises(RuntimeError):f.new_text(old,2)
if __name__=="__main__":unittest.main()
