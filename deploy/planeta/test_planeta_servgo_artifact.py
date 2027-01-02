import copy,hashlib,json,pathlib,subprocess,tarfile,tempfile,unittest
import planeta_servgo_artifact as a
from test_planeta_servgo_release_guard import fixture
class ArtifactTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name).resolve();self.repo=self.root/"repo";self.repo.mkdir()
  self.git("init","-q");self.git("config","user.name","Fixture");self.git("config","user.email","fixture@example.invalid")
  (self.repo/"Dockerfile").write_text("FROM fixture\n");(self.repo/"app").mkdir();(self.repo/"app"/"module.py").write_text("VALUE=1\n")
  self.git("add",".");self.git("commit","-qm","base")
  self.c=fixture()[0];self.c["source"]["base_commit"]=self.git("rev-parse","HEAD")
 def tearDown(self):self.tmp.cleanup()
 def git(self,*args):
  return subprocess.check_output(["git","-C",str(self.repo),*args],stderr=subprocess.DEVNULL,text=True).strip()
 def make(self,name="out"):return a.make(self.c,"growth-video-worker",self.repo,{},self.root/name)
 def verify(self,name="out",extract=None):
  p=self.root/name;return a.verify(self.c,"growth-video-worker",self.repo,{},p/"source.tar.gz",p/"source-manifest.json",extract)
 def test_deterministic_and_full_tree(self):
  x=self.make("one");(self.repo/"app"/"module.py").write_text("UNTRACKED WORKTREE CHANGE\n");(self.repo/"untracked.txt").write_text("not tracked")
  y=self.make("two");self.assertEqual(x,y)
  r=self.verify("one",self.root/"extract");self.assertTrue(r["full_git_tree_verified"])
  self.assertEqual((self.root/"extract/app/module.py").read_text(),"VALUE=1\n")
  self.assertFalse((self.root/"extract/untracked.txt").exists())
 def test_archive_tamper(self):
  self.make();p=self.root/"out/source.tar.gz";p.write_bytes(p.read_bytes()+b"x")
  with self.assertRaises(a.guard.Refused):self.verify()
 def test_trailing_bytes_even_with_rehashed_manifest(self):
  self.make();p=self.root/"out/source.tar.gz";p.write_bytes(p.read_bytes()+b"not-a-canonical-archive")
  m=self.root/"out/source-manifest.json";j=json.loads(m.read_bytes());j["archive_sha256"]=a.hashfile(p);m.write_bytes(a.canonical_json(j))
  with self.assertRaises((a.guard.Refused,tarfile.TarError)):self.verify()
 def test_manifest_tamper(self):
  self.make();p=self.root/"out/source-manifest.json";m=json.loads(p.read_bytes());m["entries"][0]["git_blob"]="f"*40;p.write_bytes(a.canonical_json(m))
  with self.assertRaises(a.guard.Refused):self.verify()
 def test_no_symlink(self):
  (self.repo/"link").symlink_to("Dockerfile");self.git("add",".");self.git("commit","-qm","bad")
  self.c["source"]["base_commit"]=self.git("rev-parse","HEAD")
  with self.assertRaises(a.guard.Refused):self.make()
 def test_exact_overlay(self):
  p=self.repo/"services/booking_bot/webapp/server.py";p.parent.mkdir(parents=True);p.write_text("reviewed\n");self.git("add",".");self.git("commit","-qm","overlay")
  h=self.git("rev-parse","HEAD");blob=self.git("rev-parse",h+":services/booking_bot/webapp/server.py")
  self.c["source"]["overlays"]["media"].update(head=h,files={"services/booking_bot/webapp/server.py":blob})
  a.make(self.c,"booking-api",self.repo,{"media":self.repo},self.root/"out")
  r=a.verify(self.c,"booking-api",self.repo,{"media":self.repo},self.root/"out/source.tar.gz",self.root/"out/source-manifest.json",self.root/"extract")
  self.assertEqual((self.root/"extract/services/booking_bot/webapp/server.py").read_text(),"reviewed\n")
  self.c["source"]["overlays"]["media"]["files"]["services/booking_bot/webapp/server.py"]="f"*40
  with self.assertRaises(a.guard.Refused):a.inventory(self.c,"booking-api",self.repo,{"media":self.repo})
 def test_unsafe_paths(self):
  for p in ("../x","/x","a/../b",".git/config","a\\b","a\n"):
   with self.assertRaises(a.guard.Refused):a.safe_path(p)
if __name__=="__main__":unittest.main()
