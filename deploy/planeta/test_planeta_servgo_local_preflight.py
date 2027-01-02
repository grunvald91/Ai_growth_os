import copy,json,pathlib,unittest
import planeta_servgo_local_preflight as p
from test_planeta_servgo_release_guard import fixture
class LocalFixture(unittest.TestCase):
 def make(self):
  c,_,q=fixture();cfg={"name":p.guard.PIN_PROJECT,"services":{}}
  cs={};listen={}
  for n,a in q["services"].items():
   cfg["services"][n]={"profiles":[a["profile"]]}
   if n=="booking-api":cfg["services"][n]["environment"]={"SERVGO_GROWTH_GATEWAY_ENABLED":"true"}
   cs[n]={"State":{"Running":n!="legacy-web"},"Config":{"Labels":{"com.docker.compose.project":p.guard.PIN_PROJECT,"com.docker.compose.service":n,"com.docker.compose.project.config_files":p.guard.PIN_COMPOSE}}}
   if n in p.APP:
    cs[n]["Image"]=a["current_image_id"];cs[n]["HostConfig"]={"NetworkMode":a["network_mode"]}
    if n=="growth-video-worker":
     video=json.loads(pathlib.Path(__file__).with_name("compose.video-worker.reviewed.json").read_text())["services"][n]
     cfg["services"][n].update(command=video["command"],restart=video["restart"])
     cs[n]["Config"].update(Cmd=video["command"]);cs[n]["Config"]["Labels"]["com.docker.compose.project.config_files"]=",".join(a["runtime"]["compose_files"])
     cs[n]["HostConfig"]["RestartPolicy"]={"Name":"unless-stopped"}
     cs[n]["Mounts"]=[{"Type":"volume","Name":"planeta-servgo-prod_products","Destination":"/app/company_products","RW":True}]
    if n=="promo":
     cfg["services"][n].update(image=p.guard.PIN_PROMO_IMAGE,restart="unless-stopped",pull_policy="never")
     cs[n]["Config"]["Labels"]["com.docker.compose.project.config_files"]=",".join(a["runtime"]["compose_files"])
     cs[n]["HostConfig"]["RestartPolicy"]={"Name":"unless-stopped"}
    if n=="booking-bot":cs[n]["Config"]["Env"]=["SERVGO_GROWTH_GATEWAY_ENABLED=false","PRIVATE_TOKEN=never-output"]
    if a["loopback_port"]:listen[a["loopback_port"]]={"127.0.0.1"}
  return c,cfg,cs,listen,q
 def test_exact_projection(self):
  c,cfg,cs,l,q=self.make();self.assertEqual(p.observe(c,cfg,cs,l),q)
 def bad(self,edit):
  c,cfg,cs,l,_=self.make();edit(cfg,cs,l)
  with self.assertRaises(p.guard.Refused):p.observe(c,cfg,cs,l)
 def test_wildcard_listener(self):self.bad(lambda cfg,cs,l:l[8080].add("0.0.0.0"))
 def test_bad_project(self):self.bad(lambda cfg,cs,l:cfg.update(name="old"))
 def test_bad_compose_path(self):self.bad(lambda cfg,cs,l:cs["booking-bot"]["Config"]["Labels"].update({"com.docker.compose.project.config_files":"/old/docker-compose.yml"}))
 def test_stopped_db(self):self.bad(lambda cfg,cs,l:cs["growth-db"]["State"].update(Running=False))
 def test_legacy_alive(self):self.bad(lambda cfg,cs,l:cs["legacy-web"]["State"].update(Running=True))
 def test_flag_missing(self):self.bad(lambda cfg,cs,l:cs["booking-bot"]["Config"].update(Env=[]))
 def test_missing_shared_flag(self):self.bad(lambda cfg,cs,l:cfg["services"]["booking-api"].update(environment={}))
 def test_video_command_drift(self):self.bad(lambda cfg,cs,l:cs["growth-video-worker"]["Config"].update(Cmd=["wrong"]))
 def test_unapproved_general_worker(self):self.bad(lambda cfg,cs,l:cfg["services"].update({"growth-team-worker":{}}))
 def test_video_restart_policy(self):self.bad(lambda cfg,cs,l:cs["growth-video-worker"]["HostConfig"].update(RestartPolicy={"Name":"no"}))
 def test_promo_override_drift(self):
  self.bad(lambda cfg,cs,l:cfg["services"]["promo"].update(image="old"))
  self.bad(lambda cfg,cs,l:cfg["services"]["promo"].update(pull_policy="always"))
  self.bad(lambda cfg,cs,l:cs["promo"]["Config"]["Labels"].update({"com.docker.compose.project.config_files":p.guard.PIN_COMPOSE}))
 def test_legacy_absent(self):
  c,cfg,cs,l,q=self.make();del cs["legacy-web"];self.assertEqual(p.observe(c,cfg,cs,l),q)
if __name__=="__main__":unittest.main()
