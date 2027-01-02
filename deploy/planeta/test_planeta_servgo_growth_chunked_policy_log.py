import datetime as dt,json,pathlib,subprocess,sys,unittest
import planeta_growth_chunked_policy_log as log
import planeta_growth_chunked_receiver as rec
import planeta_growth_held_sender as sender
class PolicyRecords(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.p={"schema_version":2,"mode":"held-growth-chunked-image-only","nonce":"1"*32,"filename":rec.FILE,"bytes":rec.MAX_BYTES,"sha256":"a"*64,"chunk_bytes":rec.CHUNK_BYTES,"chunks":[{"index":i,"bytes":rec.CHUNK_BYTES,"sha256":format(i+1,"064x")} for i in range(128)],"issued_at":sender.fmt(self.now),"expires_at":sender.fmt(self.now+dt.timedelta(seconds=rec.MAX_SEC)),"production_apply":False}
        self.lines=list(log.records(self.p,self.now))
    def test_max_policy_complete_live_records(self):
        self.assertEqual(len(self.lines),130)
        self.assertTrue(all(len(x.encode("ascii"))<=768 for x in self.lines))
        self.assertEqual(len(set(self.lines)),len(self.lines))
        p,d=log.reconstruct(self.lines,self.now)
        self.assertEqual(p,self.p);self.assertEqual(d,rec.sha(rec.canon(self.p)))
    def test_missing_truncated_duplicate_or_order_refused(self):
        variants=[self.lines[:-1],self.lines[:1]+self.lines[2:],self.lines[:2]+self.lines[1:-1]+[self.lines[-1]],self.lines[:1]+[self.lines[2],self.lines[1]]+self.lines[3:],self.lines[:5]+[self.lines[5][:80]]+self.lines[6:]]
        for lines in variants:
            with self.subTest(count=len(lines)),self.assertRaises(ValueError):log.reconstruct(lines,self.now)
    def test_tamper_and_cross_nonce_refused(self):
        for edit in ({"sha256":"b"*64},{"bytes":1},{"index":7}):
            lines=list(self.lines);x=log.parse_line(lines[1],log.CHUNK);x["chunk"].update(edit);lines[1]=log.line(log.CHUNK,x)
            with self.assertRaises(ValueError):log.reconstruct(lines,self.now)
        lines=list(self.lines);x=log.parse_line(lines[1],log.CHUNK);x["nonce"]="2"*32;lines[1]=log.line(log.CHUNK,x)
        with self.assertRaises(ValueError):log.reconstruct(lines,self.now)
    def test_independent_digest_even_matching_header_footer_tamper(self):
        lines=list(self.lines)
        for i,prefix in ((0,log.HEAD),(-1,log.END)):
            x=log.parse_line(lines[i],prefix);x["policy_sha256"]="b"*64;lines[i]=log.line(prefix,x)
        with self.assertRaises(ValueError):log.reconstruct(lines,self.now)
    def test_raw_duplicate_field_or_oversized_line_refused(self):
        lines=list(self.lines);lines[1]=lines[1].replace('"nonce":','"nonce":"1","nonce":',1)
        with self.assertRaises(ValueError):log.reconstruct(lines,self.now)
        lines=list(self.lines);lines[1]+=" "*769
        with self.assertRaises(ValueError):log.reconstruct(lines,self.now)
    def test_expired_policy_cannot_authorize(self):
        with self.assertRaises(ValueError):log.reconstruct(self.lines,self.now+dt.timedelta(seconds=rec.MAX_SEC))
    def test_reconstruct_cli_exact(self):
        p=subprocess.run([sys.executable,"-B",str(pathlib.Path(log.__file__))],input=("\n".join(self.lines)+"\n").encode(),capture_output=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout),{"policy":self.p,"policy_sha256":rec.sha(rec.canon(self.p))})
    def test_metadata_bound(self):
        m={"candidate_image_id":"sha256:"+"a"*64,"production_apply":False,"public_artifact":False,"reexport_tar_bytes":1158853120,"reexport_tar_sha256":"b"*64,"source_artifact_sha256":"c"*64,"source_manifest_sha256":"d"*64,"transfer_bytes":545480341,"transfer_sha256":"e"*64}
        text=log.line("HELD_TRANSFER_METADATA",m)
        self.assertLessEqual(len(text),768)
        self.assertEqual(log.parse_line(text,"HELD_TRANSFER_METADATA"),m)
if __name__=="__main__":unittest.main()
