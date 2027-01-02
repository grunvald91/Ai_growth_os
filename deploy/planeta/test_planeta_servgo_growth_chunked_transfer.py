import datetime as dt,hashlib,json,os,pathlib,tempfile,unittest
import planeta_growth_chunked_receiver as r
import planeta_growth_chunked_sender as s
import planeta_servgo_release_guard as guard
class Chunks(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name);os.chmod(self.root,0o700)
        self.now=dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.data=b"synthetic exact chunk"
        self.p=self.policy(self.data)
    def policy(self,data):
        rows=[{"index":i//r.CHUNK_BYTES,"bytes":len(data[i:i+r.CHUNK_BYTES]),"sha256":hashlib.sha256(data[i:i+r.CHUNK_BYTES]).hexdigest()} for i in range(0,len(data),r.CHUNK_BYTES)]
        return {"schema_version":2,"mode":"held-growth-chunked-image-only","nonce":"1"*32,"filename":r.FILE,"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest(),"chunk_bytes":r.CHUNK_BYTES,"chunks":rows,"issued_at":s.original.fmt(self.now),"expires_at":s.original.fmt(self.now+dt.timedelta(minutes=1)),"production_apply":False}
    def receive(self,op="PUT",i=0,data=None,p=None,raw=None):
        p=p or self.p
        if data is None:data=self.data if op=="PUT" else b""
        with tempfile.TemporaryFile() as f:
            f.write(s.packet(p,op,i,data) if raw is None else raw);f.seek(0)
            return r.receive(p,self.root,f.fileno(),os.getuid(),os.getgid(),self.now)
    def test_interrupted_chunk_resumes_and_whole_receipt(self):
        with self.assertRaises(r.Retry):self.receive(data=self.data[:4])
        self.assertTrue((self.root/"transfer.claim").exists());self.assertFalse((self.root/r.chunkname(0)).exists())
        self.assertEqual(self.receive("STATUS")["result"],"HELD_CHUNK_MISSING")
        self.assertEqual(self.receive()["result"],"HELD_CHUNK_PRESENT")
        self.assertEqual(self.receive("STATUS")["result"],"HELD_CHUNK_PRESENT")
        a=self.receive("FINALIZE");self.assertEqual(a,s.exact_final(self.p));self.assertEqual((self.root/r.FILE).read_bytes(),self.data)
        self.assertEqual(self.receive("FINALIZE"),a)
        with self.assertRaises(r.Refused):self.receive()
        with self.assertRaises(r.Refused):self.receive("STATUS")
    def test_wrong_hash_extra_and_incomplete_part(self):
        with self.assertRaises(r.Refused):self.receive(data=b"x"*len(self.data))
        self.assertFalse((self.root/r.chunkname(0)).exists())
        with self.assertRaises(r.Refused):self.receive(data=self.data+b"extra")
        part=self.root/(r.chunkname(0)+".part");part.write_bytes(b"incomplete");os.chmod(part,0o600)
        self.assertEqual(self.receive()["result"],"HELD_CHUNK_PRESENT");self.assertFalse(part.exists())
    def test_changed_policy_refused(self):
        self.receive("STATUS")
        p=dict(self.p,sha256="a"*64)
        with self.assertRaises(r.Refused):self.receive(p=p)
        self.assertFalse((self.root/r.chunkname(0)).exists())
    def test_invalid_header_nonce_index_and_expired(self):
        for raw in (b"GROWTH2 "+b"2"*32+b" PUT 0000\n"+self.data,s.packet(self.p,"PUT",1,self.data),b"../../path\n",s.packet(self.p,"FINALIZE",1)):
            with self.assertRaises(r.Refused):self.receive(raw=raw)
        with self.assertRaises(r.Refused):self.receive(p=dict(self.p,expires_at=s.original.fmt(self.now)))
        self.assertFalse(list(self.root.iterdir()))
    def test_symlink_never_follow(self):
        sentinel=self.root/"sentinel";sentinel.write_bytes(b"untouched")
        (self.root/(r.chunkname(0)+".part")).symlink_to(sentinel)
        with self.assertRaises(r.Refused):self.receive()
        self.assertEqual(sentinel.read_bytes(),b"untouched")
    def test_two_chunk_order_and_full_hash(self):
        data=b"a"*r.CHUNK_BYTES+b"tail";p=self.policy(data)
        self.receive("PUT",1,data=b"tail",p=p)
        with self.assertRaises(r.Refused):self.receive("FINALIZE",p=p)
        self.receive("PUT",0,data=data[:r.CHUNK_BYTES],p=p)
        self.assertEqual(self.receive("FINALIZE",p=p),s.exact_final(p))
        self.assertEqual(hashlib.sha256((self.root/r.FILE).read_bytes()).hexdigest(),p["sha256"])
    def test_full_hash_wrong_even_when_chunks_match(self):
        p=dict(self.p,sha256="c"*64);self.receive(p=p)
        with self.assertRaises(r.Refused):self.receive("FINALIZE",p=p)
        self.assertFalse((self.root/r.FILE).exists())
    def test_committed_chunk_corruption_refuses(self):
        self.receive();(self.root/r.chunkname(0)).write_bytes(b"x"*len(self.data))
        with self.assertRaises(r.Refused):self.receive("STATUS")
        self.assertEqual((self.root/r.chunkname(0)).read_bytes(),b"x"*len(self.data))
    def test_receiver_attempt_cap(self):
        for _ in range(8):
            with self.assertRaises(r.Retry):self.receive(data=b"")
        with self.assertRaises(r.Refused):self.receive()
        self.assertFalse((self.root/r.chunkname(0)).exists())
    def test_sender_retry_lost_receipt_checks_status(self):
        path=self.root/"source";path.write_bytes(self.data)
        calls=[]
        def call(p,op,i,data,timeout):
            calls.append(op)
            if op=="STATUS":return self.receive(op,i,data,p)
            if op=="PUT":
                self.assertEqual(data,self.data);self.assertEqual(self.receive(op,i,data,p)["result"],"HELD_CHUNK_PRESENT")
                return None # real receiver fsynced/published chunk; transport ack lost
            if op=="FINALIZE":return self.receive(op,i,data,p)
        out=s.send_archive(path,self.p,call,now=lambda:self.now,sleep=lambda _:None)
        self.assertEqual(out,s.exact_final(self.p));self.assertEqual(calls.count("PUT"),1);self.assertEqual(calls[-1],"FINALIZE")
    def test_concurrent_session_refused_before_claim(self):
        import fcntl
        lock=self.root/"transfer.lock"
        with lock.open("xb") as f:
            os.chmod(lock,0o600);fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(r.Retry):self.receive("STATUS")
        self.assertFalse((self.root/"transfer.claim").exists())
    def test_insufficient_disk_refuses_before_claim(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch.object(r.os,"fstatvfs",return_value=SimpleNamespace(f_bavail=1,f_frsize=4096)):
            with self.assertRaises(r.Refused):self.receive("STATUS")
        self.assertFalse((self.root/"transfer.claim").exists())
        self.assertFalse((self.root/r.chunkname(0)).exists())
    def test_bad_final_never_overwritten(self):
        self.receive();self.receive("FINALIZE")
        f=self.root/r.FILE;f.write_bytes(b"x"*len(self.data))
        with self.assertRaises(r.Refused):self.receive("FINALIZE")
        self.assertEqual(f.read_bytes(),b"x"*len(self.data))
    def test_sender_retries_only_current_chunk_and_stops(self):
        path=self.root/"source";path.write_bytes(self.data);calls=[]
        def call(p,op,i,data,timeout):
            calls.append((op,i));return s.exact_chunk(p,p["chunks"][0],False) if op=="STATUS" else None
        with self.assertRaises(guard.Refused):s.send_archive(path,self.p,call,now=lambda:self.now,sleep=lambda _:None)
        self.assertEqual(calls.count(("PUT",0)),5);self.assertNotIn(("FINALIZE",0),calls)
if __name__=="__main__":unittest.main()
