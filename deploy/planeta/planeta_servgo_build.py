#!/usr/bin/env python3
"""Source-verified candidate build plan; optional disposable GitHub runner only, never deploy."""
import argparse,hashlib,json,os,pathlib,re,subprocess,sys
import planeta_servgo_release_guard as guard
import planeta_servgo_artifact as artifact
BOOKING_RECIPE_SHA="d2d247629935307574684552263811c002b40d331bba0386714e39730dc3bd96"
GROWTH_RECIPE_BLOB="9c7073205f00f09a2e77b1cb186beecbe7d0913f"
LABELS_PREFIX="org.servgo.planeta."
def need(ok,label):guard.need(ok,label)
def recipe(service,source):
 need(service in guard.RELEASE_ELIGIBLE,"held service recipe forbidden")
 if service in ("booking-api","booking-bot"):
  f=pathlib.Path(__file__).resolve().with_name("BookingStage.Dockerfile")
  need(f.is_file() and artifact.hashfile(f)==BOOKING_RECIPE_SHA,"reviewed Booking staging recipe drift")
  return f,source/"services/booking_bot","booking-stage-reviewed"
 f=source/"Dockerfile";need(f.is_file() and guard.blob_sha(f.read_bytes())==GROWTH_RECIPE_BLOB,"reviewed Growth Dockerfile drift")
 return f,source,"growth-reviewed"
def plan(c,service,verified,source):
 need(verified.get("full_git_tree_verified") is True,"complete Git artifact verification required")
 f,context,kind=recipe(service,source)
 need(context.is_dir() and context.resolve()==context and f.is_file() and not f.is_symlink(),"unsafe build context")
 sha=artifact.hashfile(f)
 labels={LABELS_PREFIX+"source-base":c["source"]["base_commit"],LABELS_PREFIX+"source-artifact-sha256":verified["artifact_sha256"],LABELS_PREFIX+"source-manifest-sha256":verified["manifest_sha256"],LABELS_PREFIX+"recipe-sha256":sha,LABELS_PREFIX+"service":service,LABELS_PREFIX+"dependency-lock-state":"unlocked-app-source-only"}
 return {"schema_version":1,"result":"SOURCE_VERIFIED_BUILD_PLAN_ONLY","service":service,"source_base":c["source"]["base_commit"],"overlays":c["services"][service]["overlays"],"source_artifact_sha256":verified["artifact_sha256"],"source_manifest_sha256":verified["manifest_sha256"],"recipe_kind":kind,"recipe_sha256":sha,"context":str(context),"recipe":str(f),"labels":labels,"dependency_lock_state":"unlocked-app-source-only","production_eligible":False,"publication":False,"build_executed":False,"blockers":["Canonical registry manifest digests not verified","Python/APT dependencies are not locked to reviewed artifacts","Current production images lack prospective build provenance labels"]}
def build_disposable(p,out):
 # This path is intentionally impossible on the migration VPS or arbitrary workstation.
 need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("GITHUB_REPOSITORY")=="grunvald91/Ai_growth_os","disposable GitHub-hosted runner required")
 pub=pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub")
 need(not pub.is_file() or "AAAAC3NzaC1lZDI1NTE5AAAAICKPg929ZjIGv9QtH7NF9dnoFDvFI31fWFbxRodnCWKh" not in pub.read_text(),"production host forbidden")
 need(not out.exists() and out.parent.is_dir() and out.parent.resolve()==out.parent,"fresh build receipt directory required")
 out.mkdir(mode=0o700);iid=out/"candidate.iid"
 argv=["docker","build","--pull=false","--no-cache","--iidfile",str(iid),"--file",p["recipe"]]
 for k,v in sorted(p["labels"].items()):argv+=["--label",k+"="+v]
 argv+=[p["context"]]
 # No push, secret, credential, build arg, production access or live service process.
 # Captured output is deliberately not printed; build errors may include dependency URLs.
 try:subprocess.run(argv,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1800)
 except Exception:raise guard.Refused("disposable local image build failed") from None
 image=iid.read_text().strip();need(guard.pinned_digest(image,guard.IMAGE),"immutable local image ID absent")
 try:info=json.loads(subprocess.check_output(["docker","image","inspect",image],stderr=subprocess.DEVNULL,timeout=30))
 except Exception:raise guard.Refused("local image inspection failed") from None
 need(len(info)==1 and info[0].get("Id")==image,"image ID drift")
 labels=info[0].get("Config",{}).get("Labels",{});need(all(labels.get(k)==v for k,v in p["labels"].items()),"built image source labels drift")
 p={**p,"result":"DISPOSABLE_APP_SOURCE_VERIFIED_IMAGE","build_executed":True,"image_id":image,"image_architecture":info[0].get("Architecture"),"image_os":info[0].get("Os")}
 need(p["image_architecture"]=="amd64" and p["image_os"]=="linux","unexpected candidate platform")
 (out/"image-receipt.json").write_bytes(artifact.canonical_json(p))
 return p
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument("--service",required=True);p.add_argument("--base-repo",required=True,type=pathlib.Path);p.add_argument("--overlay-repo",action="append",default=[]);p.add_argument("--artifact-dir",required=True,type=pathlib.Path);p.add_argument("--extract",required=True,type=pathlib.Path);p.add_argument("--build-disposable-out",type=pathlib.Path)
 a=p.parse_args();c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"));overlays={}
 for v in a.overlay_repo:
  k,s,x=v.partition("=");need(s and k not in overlays,"overlay repo format");overlays[k]=pathlib.Path(x)
 proof=artifact.verify(c,a.service,a.base_repo,overlays,a.artifact_dir/"source.tar.gz",a.artifact_dir/"source-manifest.json",a.extract)
 r=plan(c,a.service,proof,a.extract)
 if a.build_disposable_out:r=build_disposable(r,a.build_disposable_out)
 print(json.dumps(r,sort_keys=True))
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("PLANETA_BUILD_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception:print("PLANETA_BUILD_REFUSED: invalid build input",file=sys.stderr);sys.exit(2)
