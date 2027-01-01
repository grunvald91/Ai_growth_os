from unittest.mock import patch
import datetime as dt,importlib.util,json,pathlib,tempfile,unittest
p=pathlib.Path(__file__).with_name("freeze.py");spec=importlib.util.spec_from_file_location("freeze",p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Test(unittest.TestCase):
 def gate(self,g,mode):
  with tempfile.TemporaryDirectory() as d:
   p=pathlib.Path(d)/"gate.json";p.write_text(json.dumps(g));return m.gate(p,mode)
 def good(self):
  return {"schema_version":1,"source":"servgo155","approved_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"operator_approved":True,"target_ready":True,"target_writers_held":True,"private_baselines_verified":True,"github_freeze_confirmed":True,"frozen_workflows":sorted(m.MIN_FROZEN),"manual_production_dispatch_blocked":True,"no_active_deploy_runs_confirmed":True}
 def test_required_freeze(self):
  g=self.good();self.assertEqual(self.gate(g,"quiesce"),g)
  g["frozen_workflows"].pop()
  with self.assertRaises(RuntimeError):self.gate(g,"quiesce")
 def test_no_target_writer(self):
  g=self.good();g["target_writers_held"]=False
  with self.assertRaises(RuntimeError):self.gate(g,"quiesce")
 def test_exact_hold_scopes(self):
  self.assertIn("servgo-health-monitor.timer",m.TIMERS)
  self.assertIn("cron-servgo-sitemapdisabled-root-0.timer",m.TIMERS)
  self.assertNotIn(m.RETIRED_SERVICE,m.SERVICES)
  self.assertNotIn(m.RETIRED_CONTAINER,m.CONTAINERS)
  self.assertTrue(not set(m.POSTGRES)&set(m.CONTAINERS))
 def test_retired_exact_restop_preserves_form_and_db(self):
  states=iter([{"running":True,"restart":"no"},{"running":False,"restart":"no"}])
  def docker(name):
   return {"running":True,"restart":"unless-stopped"} if name=="elitlesbot_db" else next(states)
  with patch.object(m,"active",return_value="active"),patch.object(m,"stopped",return_value=True),patch.object(m,"enabled",return_value="masked"),patch.object(m,"docker_state",side_effect=docker),patch.object(m,"call") as call:
   m.repair_retired_after_monitor_hold()
   call.assert_called_once_with(["/usr/bin/docker","stop","--time","30","elitlesbot_app"],timeout=45)
 def test_retired_restart_policy_change_blocks_stop(self):
  with patch.object(m,"active",return_value="active"),patch.object(m,"stopped",return_value=True),patch.object(m,"enabled",return_value="masked"),patch.object(m,"docker_state",side_effect=lambda name: {"running":True,"restart":"always"}),patch.object(m,"call") as call:
   with self.assertRaises(RuntimeError):m.repair_retired_after_monitor_hold()
   call.assert_not_called()
 def test_rollback_never_starts_retired(self):
  self.assertNotIn(m.RETIRED_CONTAINER,m.CONTAINERS)
  self.assertNotIn(m.RETIRED_SERVICE,m.SERVICES)
  import inspect
  source=inspect.getsource(m.rollback)
  self.assertNotIn("retired_check()",source)
  self.assertIn("retired_elitles_not_started_or_enabled_by_rollback",source)
 def test_retired_scope_gate_not_active_writer(self):
  import inspect
  src=inspect.getsource(m.quiesce)
  self.assertGreaterEqual(src.count("verify_isolation()"),3)
  self.assertNotIn("repair_retired_after_monitor_hold()",src)
  self.assertNotIn("retired_identity()",src)
 def test_rollback_requires_reverse_delta(self):
  g={"schema_version":1,"source":"servgo155","approved_at":dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00","Z"),"operator_approved":True,"state_path":"/var/backups/mnebyvpn-sealed/servgo155-quiesce-20270101T000000Z/state.json","state_sha256":"a"*64,"new_writers_confirmed_stopped":True,"new_writers_never_started":False,"reverse_delta_reconciled":False,"old_ingress_restored_or_never_changed":True}
  with self.assertRaises(RuntimeError):self.gate(g,"rollback")
  g["reverse_delta_reconciled"]=True;self.assertEqual(self.gate(g,"rollback"),g)
if __name__=="__main__":unittest.main()
