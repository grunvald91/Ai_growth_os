"""Offline evidence-only checks for the completed owner-approved manual cutover."""
import copy, hashlib, json, pathlib, unittest
import planeta_servgo_release_guard as guard

ROOT=pathlib.Path(__file__).resolve().parent
def read(name):return json.loads((ROOT/name).read_text())

class LiveInventoryTests(unittest.TestCase):
    def setUp(self):
        self.old=read("planeta-servgo-release-contract.json")
        self.live=read("planeta-servgo-live-contract.json")
    def test_only_growth_api_changed(self):
        self.assertEqual(self.live["status"],"observed-live-inventory-automatic-apply-off")
        for key in ("target","source","protected_services","excluded_projects","policy"):
            self.assertEqual(self.live[key],self.old[key])
        self.assertEqual(set(self.live["services"]),set(self.old["services"]))
        for name in self.old["services"]:
            if name!="growth-api":self.assertEqual(self.live["services"][name],self.old["services"][name])
        old=copy.deepcopy(self.old["services"]["growth-api"])
        live=copy.deepcopy(self.live["services"]["growth-api"])
        self.assertEqual(live.pop("previous_reviewed_rollback_image_id"),old["current_image_id"])
        runtime=live.pop("runtime")
        self.assertEqual(runtime["compose_files"],[guard.PIN_COMPOSE,guard.PIN_VIDEO_COMPOSE,guard.PIN_PROMO_COMPOSE,guard.PIN_COMPOSE.replace("compose.yaml","compose.growth-api-corrected-held.yaml")])
        self.assertEqual(runtime["restart_policy"],"unless-stopped")
        self.assertEqual(runtime["pull_policy"],"never")
        self.assertEqual(runtime["command"],["uvicorn","app.main:app","--host","127.0.0.1","--port","8091"])
        self.assertEqual(live["current_image_id"],"sha256:9981fc110a398825dd6976e82ad75e17cffb68bb2e91c8523f5ad12e6e52dc6b")
        live["current_image_id"]=old["current_image_id"];self.assertEqual(live,old)
    def test_exact_active_overlay_and_receipt(self):
        runtime=copy.deepcopy(self.live["runtime_overlays"]);g=runtime.pop("growth_api_corrected")
        self.assertEqual(runtime,self.old["runtime_overlays"])
        raw=(ROOT/"compose.growth-api.corrected.reviewed.yaml").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),"e3c69cbd90d31eaa2f8c076f829f09e8268e7d649592fef475324f0d8bbef828")
        self.assertEqual(g["sha256"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(g["target_manifest_digest"],self.live["services"]["growth-api"]["current_image_id"])
        self.assertEqual(g["previous_image_id"],self.old["services"]["growth-api"]["current_image_id"])
        self.assertEqual(g["reviewed_source"],"78f462125b0db8e94768c4d45f57151d754dc8b5")
        self.assertEqual(g["receipt_commit"],"b54f8a7c9326673b54ded434cfd2b2a19b7fab43")
        self.assertEqual(g["receipt_repo"],"grunvald91/mnebyvpn-backups")
        self.assertEqual(g["receipt_path"],"receipts/PLANETA-GROWTH-API-CUTOVER-20270102.json")
    def test_no_release_authorization_or_old_fixture_override(self):
        self.assertFalse(self.live["policy"]["production_enabled"])
        self.assertFalse(self.live["policy"]["apply"])
        self.assertFalse(self.live["observation"]["automatic_cd_enabled"])
        self.assertFalse(self.live["observation"]["persistent_automatic_executor_installed"])
        self.assertTrue(self.live["observation"]["previous_release_ticket_consumed"])
        guard.verify_contract(self.old)
        with self.assertRaises(guard.Refused):guard.verify_contract(self.live)
if __name__=="__main__":unittest.main()
