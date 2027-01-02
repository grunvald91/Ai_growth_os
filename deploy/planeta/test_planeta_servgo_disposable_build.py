import json,os,pathlib,tempfile,unittest,zipfile
from unittest.mock import patch
import planeta_disposable_locked_build as b
class DisposableTests(unittest.TestCase):
 def fixture(self,duplicate=False,wrong_platform=False):
  config=json.dumps({"os":"linux","architecture":"arm64" if wrong_platform else "amd64"}).encode()
  cd="sha256:"+b.sha(config)
  manifest=json.dumps({"config":{"digest":cd}}).encode();md="sha256:"+b.sha(manifest)
  rows=[{"digest":md,"platform":{"os":"linux","architecture":"amd64"}}]
  if duplicate:rows.append(rows[0].copy())
  index=json.dumps({"manifests":rows}).encode();ix="sha256:"+b.sha(index)
  def http(url,headers):
   if "auth.docker.io" in url:return b'{"token":"synthetic"}',{}
   if url.endswith("/manifests/fixture") or url.endswith(ix):return index,{"Docker-Content-Digest":ix}
   if url.endswith(md):return manifest,{"Docker-Content-Digest":md}
   if url.endswith(cd):return config,{}
   raise AssertionError("unexpected registry URL")
  def run(argv,label,*a,**kw):
   if argv[:2]==["docker","pull"]:return b""
   return json.dumps([{"Id":cd,"Os":"linux","Architecture":"amd64"}]).encode()
  return http,run,ix,md,cd
 def test_official_manifest_exact_relationship(self):
  http,run,ix,md,cd=self.fixture()
  with patch.object(b,"http",http),patch.object(b,"run",run):
   x=b.official_manifest("python","fixture");self.assertEqual((x["index_digest"],x["manifest_digest"],x["config_digest"]),(ix,md,cd))
   self.assertEqual(b.official_manifest("python","fixture",x),x)
   with self.assertRaises(b.guard.Refused):b.official_manifest("python","fixture",{**x,"config_digest":"sha256:"+"a"*64})
 def test_duplicate_platform_refused(self):
  http,run,*_=self.fixture(duplicate=True)
  with patch.object(b,"http",http),patch.object(b,"run",run):
   with self.assertRaises(b.guard.Refused):b.official_manifest("python","fixture")
 def test_wrong_platform_refused(self):
  http,run,*_=self.fixture(wrong_platform=True)
  with patch.object(b,"http",http),patch.object(b,"run",run):
   with self.assertRaises(b.guard.Refused):b.official_manifest("python","fixture")
 def test_nested_vendored_wheel_metadata_not_confused(self):
  with tempfile.TemporaryDirectory() as d:
   f=pathlib.Path(d)/"example.whl"
   with zipfile.ZipFile(f,"w") as z:
    z.writestr("example-1.0.dist-info/METADATA","Name: Example\nVersion: 1.0\n")
    z.writestr("example/vendor/other-2.0.dist-info/METADATA","Name: Other\nVersion: 2.0\n")
   self.assertEqual(b.wheel_metadata(f),("example","1.0"))
 def test_disposable_guard(self):
  with patch.dict(os.environ,{"GITHUB_ACTIONS":"false"}):
   with self.assertRaises(b.guard.Refused):b.runner_guard()
if __name__=="__main__":unittest.main()
