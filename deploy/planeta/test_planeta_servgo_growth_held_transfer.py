import datetime as dt,hashlib,io,json,os,pathlib,stat,tarfile,tempfile,unittest
import planeta_growth_held_receiver as r
import planeta_growth_held_sender as s
import planeta_servgo_release_guard as guard
class Receiver(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name);os.chmod(self.root,0o700)
        self.now=dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.data=b"synthetic image archive"
        self.p={"schema_version":1,"mode":"held-growth-image-only","nonce":"1"*32,"filename":r.FILE,"bytes":len(self.data),"sha256":hashlib.sha256(self.data).hexdigest(),"issued_at":s.fmt(self.now),"expires_at":s.fmt(self.now+dt.timedelta(minutes=1)),"production_apply":False}
    def run_receive(self,p=None,data=None):
        with tempfile.TemporaryFile() as f:
            f.write(self.data if data is None else data);f.seek(0)
            return r.receive(self.p if p is None else p,self.root,f.fileno(),os.getuid(),os.getgid(),self.now)
    def test_success_exact_bytes_and_replay(self):
        res=self.run_receive();self.assertEqual(res["result"],"HELD_IMAGE_RECEIVED");self.assertFalse(res["production_apply"])
        path=self.root/r.FILE;self.assertEqual(path.read_bytes(),self.data);self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        with self.assertRaises(ValueError):self.run_receive()
        self.assertEqual(path.read_bytes(),self.data)
        path.unlink()
        with self.assertRaises(ValueError):self.run_receive()
    def test_wrong_hash_claim_and_no_partial(self):
        p=dict(self.p,sha256="2"*64)
        with self.assertRaises(ValueError):self.run_receive(p)
        self.assertFalse((self.root/r.FILE).exists());self.assertFalse((self.root/(r.FILE+".part")).exists())
        self.assertTrue((self.root/(self.p["nonce"]+".claim")).exists())
        with self.assertRaises(ValueError):self.run_receive()
    def test_short_stream(self):
        with self.assertRaises(ValueError):self.run_receive(data=self.data[:-1])
        self.assertFalse((self.root/r.FILE).exists());self.assertFalse((self.root/(r.FILE+".part")).exists())
    def test_oversized_stream(self):
        with self.assertRaises(ValueError):self.run_receive(data=self.data+b"X")
        self.assertFalse((self.root/r.FILE).exists());self.assertFalse((self.root/(r.FILE+".part")).exists())
    def test_expiry_and_policy_size(self):
        for p in (dict(self.p,expires_at=s.fmt(self.now)),dict(self.p,bytes=r.MAX_BYTES+1),dict(self.p,expires_at=s.fmt(self.now+dt.timedelta(hours=1)))):
            with self.assertRaises(ValueError):self.run_receive(p)
        self.assertFalse(list(self.root.iterdir()))
    def test_wrong_path_and_command(self):
        for p in (dict(self.p,filename="../else"),dict(self.p,filename="/tmp/else"),dict(self.p,command="sh"),dict(self.p,production_apply=True)):
            with self.assertRaises(ValueError):self.run_receive(p)
        self.assertFalse(list(self.root.iterdir()))
    def test_existing_symlink_never_follow(self):
        sentinel=self.root/"sentinel";sentinel.write_bytes(b"untouched")
        (self.root/r.FILE).symlink_to(sentinel)
        with self.assertRaises(ValueError):self.run_receive()
        self.assertEqual(sentinel.read_bytes(),b"untouched")
    def test_part_symlink_never_follow(self):
        sentinel=self.root/"sentinel";sentinel.write_bytes(b"untouched")
        (self.root/(r.FILE+".part")).symlink_to(sentinel)
        with self.assertRaises(ValueError):self.run_receive()
        self.assertEqual(sentinel.read_bytes(),b"untouched")
    def test_private_mode(self):
        os.chmod(self.root,0o755)
        with self.assertRaises(ValueError):self.run_receive()
        self.assertFalse(list(self.root.iterdir()))
    def test_policy_read_duplicate_and_symlink(self):
        file=self.root/"policy";file.write_text('{"x":1,"x":2}');os.chmod(file,0o640)
        with self.assertRaises(ValueError):r.read_policy(file,os.getuid(),os.getgid())
        link=self.root/"link";link.symlink_to(file)
        with self.assertRaises(ValueError):r.read_policy(link,os.getuid(),os.getgid())
class ExportIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
    def archive(self,configpath=None,duplicate=False):
        cfg=b'{"architecture":"amd64","os":"linux","config":{}}';h=hashlib.sha256(cfg).hexdigest();name=configpath or "blobs/sha256/"+h;path=self.root/"test.tar"
        with tarfile.open(path,"w") as t:
            for member,data in [(name,cfg),("manifest.json",json.dumps([{"Config":name,"Layers":[]}]).encode())]+([("manifest.json",b"[]")] if duplicate else []):
                i=tarfile.TarInfo(member);i.size=len(data);t.addfile(i,io.BytesIO(data))
        return path,"sha256:"+h
    def test_tar_exact_config_and_wrong_digest(self):
        path,image=self.archive();self.assertEqual(s.export_identity(path,image)["architecture"],"amd64")
        with self.assertRaises(guard.Refused):s.export_identity(path,"sha256:"+"b"*64)
    def test_tar_traversal_and_duplicate_manifest(self):
        for a in ({"configpath":"../config.json"},{"duplicate":True}):
            path,image=self.archive(**a)
            with self.assertRaises(guard.Refused):s.export_identity(path,image)
if __name__=="__main__":unittest.main()
