#!/usr/bin/env python3
"""Disposable official dependency resolution, exact local locks, image build/export. No production."""
import argparse,base64,datetime as dt,email,hashlib,json,os,pathlib,re,shutil,subprocess,sys,urllib.parse,urllib.request,zipfile,tarfile
import planeta_servgo_artifact as artifact
import planeta_servgo_release_guard as guard
import planeta_servgo_schema_readonly as schema_reader
REGISTRY="https://registry-1.docker.io"
ACCEPT=", ".join(("application/vnd.oci.image.index.v1+json","application/vnd.docker.distribution.manifest.list.v2+json","application/vnd.oci.image.manifest.v1+json","application/vnd.docker.distribution.manifest.v2+json"))
PYTHON=("python","3.12-slim")
NODE=("node","22.16.0-alpine")
POSTGRES=("postgres","16-alpine")
APT_ROOT=("ffmpeg","fonts-dejavu-core","poppler-utils","tesseract-ocr","tesseract-ocr-rus","tesseract-ocr-eng")
def need(ok,msg):guard.need(ok,msg)
def sha(b):return hashlib.sha256(b).hexdigest()
def runner_guard():
 need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("GITHUB_REPOSITORY")=="grunvald91/Ai_growth_os","disposable GitHub-hosted runner required")
 p=pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub")
 need(not p.is_file() or "AAAAC3NzaC1lZDI1NTE5AAAAICKPg929ZjIGv9QtH7NF9dnoFDvFI31fWFbxRodnCWKh" not in p.read_text(),"production forbidden")
def run(argv,label,timeout=600,output=None):
 try:
  p=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=timeout,check=False)
 except Exception:raise guard.Refused(label+" subprocess failed") from None
 if p.returncode:
  # Only fixed failure code/category, no raw URLs, config or runtime output.
  raw=p.stdout.decode(errors="ignore").lower()
  cats=[k for k,pat in {"dependency_unavailable":"no matching distribution|could not find a version|unable to locate package","dependency_conflict":"resolutionimpossible|conflicting dependencies|unmet dependencies","network":"connection timed out|temporary failure|could not resolve|network is unreachable|too many requests","signature":"not signed|public key|signature verification|hash sum mismatch","build_tool":"could not build|failed to solve|error: command","permission":"permission denied"}.items() if re.search(pat,raw)]
  print(json.dumps({"stage":label,"exit":p.returncode,"categories":cats}),flush=True)
  if label.startswith("synthetic_"):
   lines=[x.strip()[:350] for x in p.stdout.decode(errors="replace").splitlines() if re.search(r"(?i)(error|exception|failed|multiple head|fatal|traceback|permission denied|not found|does not exist)",x)]
   lines=[re.sub(r"postgresql[^\\s]+","<synthetic-dsn>",x).replace("synthetic-only-fixture-20270102","<fixture-password>").replace("123456:synthetic_only_fixture","<fixture-token>") for x in lines[-12:]]
   print(json.dumps({"synthetic_failure_detail":lines}),flush=True)
  if output is not None:output.write_bytes(p.stdout)
  raise guard.Refused(label+" failed")
 if output is not None:output.write_bytes(p.stdout)
 return p.stdout
def http(url,headers):
 req=urllib.request.Request(url,headers=headers)
 with urllib.request.urlopen(req,timeout=30) as r:return r.read(),dict(r.headers.items())
def official_manifest(name,tag,expected=None):
 # Official Docker Hub namespace only; anonymous read token, never printed.
 query=urllib.parse.urlencode({"service":"registry.docker.io","scope":"repository:library/"+name+":pull"})
 raw,_=http("https://auth.docker.io/token?"+query,{})
 token=json.loads(raw)["token"]
 headers={"Authorization":"Bearer "+token,"Accept":ACCEPT}
 def manifest(ref):
  raw,h=http(REGISTRY+"/v2/library/"+name+"/manifests/"+ref,headers)
  digest="sha256:"+sha(raw);need(h.get("Docker-Content-Digest",h.get("docker-content-digest"))==digest,"registry manifest digest mismatch")
  return json.loads(raw),digest
 if expected:
  need(expected["image"]==name and expected["tag_observed"]==tag and expected["platform"]=="linux/amd64","registry pin scope")
  index,index_digest=manifest(expected["index_digest"]);need(index_digest==expected["index_digest"],"reviewed registry index pin drift")
  if "manifests" in index:
   rows=[x for x in index["manifests"] if x.get("platform",{}).get("os")=="linux" and x.get("platform",{}).get("architecture")=="amd64"]
   need(len(rows)==1 and rows[0]["digest"]==expected["manifest_digest"],"reviewed registry index relation drift")
  else:need(index_digest==expected["manifest_digest"],"reviewed single manifest relation drift")
  m,d=manifest(expected["manifest_digest"])
 else:
  index,index_digest=manifest(tag)
 if not expected and "manifests" in index:
  rows=[x for x in index["manifests"] if x.get("platform",{}).get("os")=="linux" and x.get("platform",{}).get("architecture")=="amd64"]
  need(len(rows)==1,"ambiguous linux/amd64 registry manifest")
  m,d=manifest(rows[0]["digest"]);need(d==rows[0]["digest"],"manifest index digest drift")
 elif not expected:m,d=index,index_digest
 config=m["config"]["digest"];need(guard.pinned_digest(config,guard.IMAGE),"registry config digest")
 raw,_=http(REGISTRY+"/v2/library/"+name+"/blobs/"+config,{"Authorization":"Bearer "+token})
 need("sha256:"+sha(raw)==config,"registry config digest mismatch")
 cfg=json.loads(raw);need(cfg.get("os")=="linux" and cfg.get("architecture")=="amd64","registry platform mismatch")
 ref="docker.io/library/"+name+"@"+d
 run(["docker","pull","--platform","linux/amd64",ref],"official_base_pull",300)
 actual=json.loads(run(["docker","image","inspect",ref],"official_base_inspect"))[0]
 need(actual["Id"]==config and actual["Os"]=="linux" and actual["Architecture"]=="amd64","pulled base config digest mismatch")
 receipt={"image":name,"tag_observed":tag,"index_digest":index_digest,"manifest_digest":d,"config_digest":config,"exact_ref":ref,"platform":"linux/amd64"}
 need(expected is None or receipt==expected,"reviewed registry manifest/config pin drift")
 return receipt
def req_lines(source,kind):
 if kind=="growth":
  import tomllib
  p=tomllib.loads((source/"pyproject.toml").read_text())
  lines=p["project"]["dependencies"]+p["project"]["optional-dependencies"]["test"]+["setuptools>=75","wheel"]
 else:
  b=source/"services/booking_bot";lines=[]
  for d in (b/"requirements.txt",b/"web/api/requirements.txt"):
   lines.extend(x.split("#",1)[0].strip() for x in d.read_text().splitlines())
  lines += ["jinja2>=3.1,<4","PyYAML>=6,<7","aiosqlite","email-validator"]
 lines=[x for x in lines if x]
 need(lines and all(not x.startswith("-") and "://" not in x and " @ " not in x and "\n" not in x for x in lines),"nonstandard dependency input")
 return lines
def wheel_metadata(f):
 with zipfile.ZipFile(f) as z:
  rows=[n for n in z.namelist() if n.count("/")==1 and n.endswith(".dist-info/METADATA")]
  if len(rows)!=1:print(json.dumps({"wheel_metadata_blocker":f.name,"top_level_count":len(rows)}),flush=True)
  need(len(rows)==1,"wheel top-level metadata inventory")
  m=email.message_from_bytes(z.read(rows[0]));name=re.sub(r"[-_.]+","-",m["Name"].lower());version=m["Version"]
 need(re.fullmatch(r"[a-z0-9][a-z0-9-]*",name) and re.fullmatch(r"[A-Za-z0-9.+!_-]+",version),"wheel identity")
 return name,version
def wheel_lock(source,kind,base,out):
 out.mkdir();w=out/"wheels";w.mkdir();(out/"requirements.in").write_text("\n".join(req_lines(source,kind))+"\n")
 pin=pathlib.Path(__file__).resolve().with_name("dependency-locks")/(kind+"-wheels.json")
 expected=json.loads(pin.read_text()) if pin.is_file() else None
 args=[]
 if expected:
  need(expected["kind"]==kind and expected["input_sha256"]==artifact.hashfile(out/"requirements.in"),"reviewed Python input pin drift")
  locked="".join(x["name"]+"=="+x["version"]+" --hash=sha256:"+x["sha256"]+"\n" for x in sorted(expected["wheels"],key=lambda y:y["name"]))
  (out/"requirements.lock").write_text(locked);need(artifact.hashfile(out/"requirements.lock")==expected["lock_sha256"],"reviewed wheel lock digest drift")
  args=["--require-hashes","--no-deps","-r","/out/requirements.lock"]
 else:args=["-r","/out/requirements.in"]
 run(["docker","run","--rm","--platform","linux/amd64","-v",str(out)+":/out","--workdir","/out",base["exact_ref"],"python","-m","pip","--isolated","download","--disable-pip-version-check","--no-cache-dir","--index-url","https://pypi.org/simple","--only-binary=:all:","--dest","/out/wheels",*args],"wheel_resolution_"+kind,900)
 pool=[];names=set()
 for f in sorted(w.iterdir()):
  need(f.is_file() and f.suffix==".whl","non-wheel dependency artifact")
  name,version=wheel_metadata(f)
  need(name not in names,"wheel duplicate drift")
  names.add(name);pool.append({"name":name,"version":version,"filename":f.name,"sha256":artifact.hashfile(f),"bytes":f.stat().st_size})
 need(pool,"empty wheel lock")
 lock="".join(x["name"]+"=="+x["version"]+" --hash=sha256:"+x["sha256"]+"\n" for x in sorted(pool,key=lambda y:y["name"]))
 (out/"requirements.lock").write_text(lock)
 receipt={"kind":kind,"index":"https://pypi.org/simple","input_sha256":artifact.hashfile(out/"requirements.in"),"lock_sha256":artifact.hashfile(out/"requirements.lock"),"wheels":pool}
 need(expected is None or receipt==expected,"exact reviewed wheel bytes/identity changed")
 (out/"wheel-receipt.json").write_bytes(artifact.canonical_json(receipt))
 print("WHEEL_LOCK_"+kind.upper()+"="+base64.b64encode(artifact.canonical_json(receipt)).decode(),flush=True)
 return receipt
def snapshot_probe(base,out,entries,codename,pinned_stamp=None):
 stamp=pinned_stamp or (dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=1)).strftime("%Y%m%dT000000Z")
 need(re.fullmatch(r"[0-9]{8}T[0-9]{6}Z",stamp),"snapshot timestamp pin")
 (out/"snapshot-pins.tsv").write_text("\n".join(x["name"]+"\t"+x["version"]+"\t"+x["sha256"] for x in entries)+"\n")
 cmd='''set -eu
stamp="$1";suite="$2"
cat >/tmp/snapshot.list <<EOF
deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/$stamp/ $suite main
deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/$stamp/ $suite-updates main
deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian-security/$stamp/ $suite-security main
EOF
apt-get -o Dir::Etc::sourcelist=/tmp/snapshot.list -o Dir::Etc::sourceparts=- -o Acquire::Retries=0 -o Acquire::https::Timeout=12 update >/out/snapshot-update.log 2>&1
matched=0;total=0
while IFS="$(printf '\\t')" read -r pkg ver digest; do
 total=$((total+1))
 if apt-cache -o Dir::Etc::sourcelist=/tmp/snapshot.list -o Dir::Etc::sourceparts=- show "$pkg=$ver" 2>/dev/null | grep -Fxq "SHA256: $digest"; then matched=$((matched+1)); fi
done </out/snapshot-pins.tsv
printf '%s %s\\n' "$matched" "$total" > /out/snapshot-result
'''
 try:
  run(["docker","run","--rm","--platform","linux/amd64","-v",str(out)+":/out",base["exact_ref"],"sh","-c",cmd,"sh",stamp,codename],"apt_signed_snapshot_probe",150)
  matched,total=map(int,(out/"snapshot-result").read_text().split());need(total==len(entries),"snapshot package count drift")
  return {"timestamp":stamp,"matching_archive_hashes":matched,"total":total,"verified":matched==total}
 except guard.Refused:
  return {"timestamp":stamp,"matching_archive_hashes":0,"total":len(entries),"verified":False,"blocker":"signed snapshot update or exact version lookup unavailable"}
def apt_lock(base,out):
 out.mkdir();(out/"debs").mkdir()
 pin=pathlib.Path(__file__).resolve().with_name("dependency-locks")/"growth-apt.json"
 expected=json.loads(pin.read_text()) if pin.is_file() else None
 if expected:
  need(expected["root_packages"]==list(APT_ROOT),"reviewed APT root package pin drift")
  (out/"package-pins.txt").write_text("\n".join(x["name"]+"="+x["version"] for x in expected["package_archives"])+"\n")
 # APT uses base's official signed Debian sources and checks each archive against signed index.
 # Snapshot probe is independent and never weakens signature checks.
 cmd='''set -eu
. /etc/os-release
printf '%s\\n' "$VERSION_CODENAME" > /out/codename
mkdir -p /out/debs/partial
chown _apt:root /out/debs/partial
chmod 700 /out/debs/partial
apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 -o Acquire::https::Timeout=25 update >/out/apt-update.log 2>&1
for f in /var/lib/apt/lists/*InRelease; do [ -f "$f" ] && sha256sum "$f"; done > /out/inrelease.sha
if [ -f /out/package-pins.txt ]; then
 cd /out/debs
 xargs -r apt-get download </out/package-pins.txt >/out/apt-download.log 2>&1
else
 apt-get -y --download-only --no-install-recommends -o Dir::Cache::archives=/out/debs install "$@" >/out/apt-download.log 2>&1
fi
for f in /out/debs/*.deb; do printf '%s\\t' "$(basename "$f")"; dpkg-deb -f "$f" Package Version Architecture | tr '\\n' '\\t'; echo; done > /out/packages.tsv
chmod -R a+rX /out
'''
 run(["docker","run","--rm","--platform","linux/amd64","-v",str(out)+":/out",base["exact_ref"],"sh","-c",cmd,"sh",*APT_ROOT],"apt_signed_download",900)
 entries=[]
 for line in (out/"packages.tsv").read_text().splitlines():
  fields=line.split("\t");need(len(fields)>=4,"APT package metadata")
  filename,pkg,version,arch=[x.split(": ",1)[-1] for x in fields[:4]]
  f=out/"debs"/filename;need(f.is_file() and re.fullmatch(r"[A-Za-z0-9.+:%_~-]+",filename),"APT package filename")
  entries.append({"name":pkg,"version":version,"architecture":arch,"filename":filename,"sha256":artifact.hashfile(f),"bytes":f.stat().st_size})
 need(entries and set(APT_ROOT)<=set(x["name"] for x in entries),"APT root package set incomplete")
 signed=[]
 for l in (out/"inrelease.sha").read_text().splitlines():
  h,p=l.split(None,1);need(guard.pinned_digest(h,guard.SHA),"APT signed metadata hash")
  signed.append({"sha256":h,"official_index":pathlib.Path(p.strip()).name})
 need(signed,"no signed APT index evidence")
 codename=(out/"codename").read_text().strip();snapshot=snapshot_probe(base,out,entries,codename,expected.get("snapshot_probe",{}).get("timestamp")) if expected else {"verified":False,"blocker":"initial current signed package capture"}
 print("APT_SNAPSHOT "+json.dumps(snapshot),flush=True)
 receipt={"codename":codename,"signed_apt_indexes":signed,"snapshot_timestamp_verified":snapshot["verified"],"snapshot_probe":snapshot,"package_archives":sorted(entries,key=lambda x:x["filename"]),"root_packages":list(APT_ROOT),"signature_verification":"apt-get default authenticated official sources; no allow-unauthenticated"}
 if expected:need(receipt["codename"]==expected["codename"] and receipt["package_archives"]==expected["package_archives"],"exact reviewed APT package archive bytes changed")
 (out/"apt-receipt.json").write_bytes(artifact.canonical_json(receipt))
 print("APT_LOCK="+base64.b64encode(artifact.canonical_json(receipt)).decode(),flush=True)
 return receipt
def npm_build(source,base,out):
 src=source/"services/booking_bot/web/frontend";shutil.copytree(src,out)
 lock=json.loads((out/"package-lock.json").read_text());need(lock.get("lockfileVersion")==3,"npm lock version")
 entries=lock.get("packages",{});need(entries and "" in entries,"npm lock inventory")
 for name,row in entries.items():
  if not name:continue
  if row.get("link"):raise guard.Refused("npm local link requires review")
  url=row.get("resolved");integrity=row.get("integrity")
  need(isinstance(url,str) and url.startswith("https://registry.npmjs.org/") and isinstance(integrity,str) and integrity.startswith("sha512-"),"npm lock nonofficial or missing integrity")
 run(["docker","run","--rm","--platform","linux/amd64","-v",str(out)+":/src","-w","/src","-e","npm_config_registry=https://registry.npmjs.org",base["exact_ref"],"npm","ci","--legacy-peer-deps","--no-audit","--no-fund"],"npm_ci_locked",900)
 run(["docker","run","--rm","--network","none","--platform","linux/amd64","-v",str(out)+":/src","-w","/src",base["exact_ref"],"npm","run","build"],"npm_build_network_none",300)
 need((out/"dist").is_dir(),"frontend dist missing")
 files=[{"path":str(p.relative_to(out/"dist")),"sha256":artifact.hashfile(p),"bytes":p.stat().st_size} for p in sorted((out/"dist").rglob("*")) if p.is_file() and not p.is_symlink()]
 need(files,"frontend dist empty")
 receipt={"package_lock_sha256":artifact.hashfile(src/"package-lock.json"),"lock_entries":len(entries)-1,"dist_manifest_sha256":sha(artifact.canonical_json(files)),"dist_files":len(files),"network_none_build":True}
 print(json.dumps({"npm":receipt}),flush=True)
 return receipt
def build_image(kind,source,sourceproof,base,dep,npm,apt,out,service):
 out.mkdir();context=out/"context";context.mkdir()
 if kind=="growth":
  shutil.copytree(source,context/"src")
 else:shutil.copytree(source/"services/booking_bot",context/"src")
 shutil.copytree(dep/"wheels",context/"wheels");shutil.copy2(dep/"requirements.lock",context/"requirements.lock")
 py=base["exact_ref"]
 if kind=="growth":
  shutil.copytree(apt/"debs",context/"debs",ignore=shutil.ignore_patterns("partial","lock"))
  recipe=f'''FROM {py}
COPY debs /tmp/debs
RUN dpkg -i /tmp/debs/*.deb && test -z "$(dpkg --audit)" && rm -rf /tmp/debs
COPY wheels /tmp/wheels
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip --isolated install --no-index --require-hashes --find-links=/tmp/wheels -r /tmp/requirements.lock && python -m pip check && rm -rf /tmp/wheels
WORKDIR /app
COPY src/pyproject.toml ./
COPY src/app ./app
COPY src/scripts/diagnostics/motion_baseline.py ./scripts/diagnostics/motion_baseline.py
COPY src/alembic ./alembic
COPY src/alembic.ini ./
COPY src/products ./products
COPY src/README.md ./
RUN python -m pip --isolated install --no-index --no-deps --no-build-isolation . && python -m pip check
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]
'''
 else:
  shutil.copytree(npm/"dist",context/"frontend-dist")
  recipe=f'''FROM {py}
WORKDIR /srv/booking
COPY wheels /tmp/wheels
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip --isolated install --no-index --require-hashes --find-links=/tmp/wheels -r /tmp/requirements.lock && python -m pip check && rm -rf /tmp/wheels
RUN useradd --system --uid 10001 --no-create-home booking
COPY --chown=10001:10001 src/bot ./bot
COPY --chown=10001:10001 src/database ./database
COPY --chown=10001:10001 src/web/api ./web/api
COPY --chown=10001:10001 src/webapp ./webapp
COPY --chown=10001:10001 src/booking_intervals.py src/datetime_utils.py src/email_utils.py src/notification_rules.py src/servgo_auth.py ./
COPY --chown=10001:10001 frontend-dist ./web/frontend/dist
USER 10001
CMD ["uvicorn","web.api.main:app","--host","127.0.0.1","--port","8000"]
'''
 f=context/"Dockerfile";f.write_text(recipe)
 iid=out/"image.iid"
 labels={"org.servgo.planeta.source-artifact-sha256":sourceproof["artifact_sha256"],"org.servgo.planeta.source-manifest-sha256":sourceproof["manifest_sha256"],"org.servgo.planeta.recipe-sha256":artifact.hashfile(f),"org.servgo.planeta.wheel-lock-sha256":artifact.hashfile(dep/"requirements.lock"),"org.servgo.planeta.python-manifest":base["manifest_digest"],"org.servgo.planeta.service":service,"org.servgo.planeta.production-eligible":"false"}
 if kind=="growth":labels["org.servgo.planeta.apt-lock-sha256"]=artifact.hashfile(apt/"apt-receipt.json")
 else:labels["org.servgo.planeta.npm-lock-sha256"]=artifact.hashfile(source/"services/booking_bot/web/frontend/package-lock.json")
 argv=["docker","build","--platform","linux/amd64","--network=none","--pull=false","--iidfile",str(iid),"--file",str(f)]
 for k,v in sorted(labels.items()):argv+=["--label",k+"="+v]
 argv+=[str(context)]
 run(argv,"build_network_none_"+service,1200)
 image=iid.read_text().strip();need(guard.pinned_digest(image,guard.IMAGE),"candidate image ID")
 d=json.loads(run(["docker","image","inspect",image],"candidate_image_inspect"))[0]
 need(d["Id"]==image and all(d.get("Config",{}).get("Labels",{}).get(k)==v for k,v in labels.items()) and d["Architecture"]=="amd64" and d["Os"]=="linux","candidate labels/platform drift")
 tar=out/"candidate.tar";run(["docker","save","-o",str(tar),image],"candidate_local_export",600)
 with tarfile.open(tar,"r") as t:
  m=json.loads(t.extractfile("manifest.json").read());need(len(m)==1,"image export manifest inventory")
  config=t.extractfile(m[0]["Config"]).read();need("sha256:"+sha(config)==image,"image export config digest mismatch")
 receipt={"service":service,"image_id":image,"export_sha256":artifact.hashfile(tar),"export_bytes":tar.stat().st_size,"export_config_matches_image":True,"source_artifact_sha256":sourceproof["artifact_sha256"],"source_manifest_sha256":sourceproof["manifest_sha256"],"recipe_sha256":artifact.hashfile(f),"labels":labels,"network_none_build":True,"registry_publication":False,"production_eligible":False}
 tar.unlink();(out/"image-receipt.json").write_bytes(artifact.canonical_json(receipt));print("CANDIDATE_RECEIPT "+json.dumps(receipt,sort_keys=True),flush=True)
 # Context/dependencies are local temporary; no image/archive upload.
 shutil.rmtree(context)
 return receipt
def schema_hash(pg,db):
 raw=run(["docker","exec",pg,"pg_dump","-U","fixture","--schema-only","--no-owner","--no-privileges",db],"synthetic_schema_dump",60)
 return schema_reader.fingerprint(raw)
def rehearsal(pg_base,growth,media,pilot):
 # No production DB, no public port, no default network: DB owns a network-none namespace.
 pg="planeta-cd-synthetic-pg";app="planeta-cd-synthetic-app"
 pw="synthetic-only-fixture-20270102";dburl="postgresql+psycopg://fixture:"+pw+"@127.0.0.1:5432/growth"
 def docker(a,label,timeout=120):return run(["docker",*a],label,timeout)
 def clean(n):subprocess.run(["docker","rm","-f",n],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
 def wait_health(port):
  for _ in range(30):
   p=subprocess.run(["docker","exec",app,"python","-c",f"import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:{port}/health',timeout=2).status==200"],capture_output=True,timeout=5)
   if p.returncode==0:return
   import time;time.sleep(1)
  raise guard.Refused("synthetic app health unavailable")
 def start(image,env,cmd,port):
  clean(app)
  args=["run","-d","--name",app,"--network","container:"+pg]
  for k,v in env.items():args+=["-e",k+"="+v]
  docker(args+[image,*cmd],"synthetic_candidate_start")
  wait_health(port)
 try:
  docker(["run","-d","--name",pg,"--network","none","-e","POSTGRES_USER=fixture","-e","POSTGRES_PASSWORD="+pw,"-e","POSTGRES_DB=growth",pg_base["exact_ref"]],"synthetic_pg_start")
  import time
  for _ in range(40):
   p=subprocess.run(["docker","exec",pg,"pg_isready","-h","127.0.0.1","-U","fixture","-d","growth"],capture_output=True,timeout=5)
   if p.returncode==0:break
   time.sleep(1)
  else:raise guard.Refused("synthetic PG unavailable")
  net=json.loads(docker(["inspect",pg],"synthetic_pg_network"))[0]["HostConfig"]["NetworkMode"];need(net=="none","synthetic database network isolation")
  docker(["exec",pg,"createdb","-U","fixture","booking"],"synthetic_booking_db_create")
  # Only synthetic initialization, not live migration authority. Independent branches.
  growth_ok=False;booking_ok=False;g0=None;b0=None;blocked=[]
  try:
   h=docker(["run","--rm","--network","container:"+pg,"-e","DATABASE_URL="+dburl,growth["image_id"],"alembic","heads"],"synthetic_growth_heads").decode()
   heads=[x.strip() for x in h.splitlines() if "(head)" in x]
   print("SYNTHETIC_GROWTH_HEADS "+json.dumps({"count":len(heads),"revisions":[x.split()[0] for x in heads]}),flush=True)
   need(len(heads)>=1,"no trusted migration heads")
   docker(["run","--rm","--network","container:"+pg,"-e","DATABASE_URL="+dburl,growth["image_id"],"alembic","upgrade","heads" if len(heads)>1 else "head"],"synthetic_growth_schema_initialize")
   g0=schema_hash(pg,"growth")
   start(growth["image_id"],{"DATABASE_URL":dburl},["uvicorn","app.main:app","--host","127.0.0.1","--port","8091"],8091)
   g1=schema_hash(pg,"growth");need(g0==g1,"Growth startup schema changed");growth_ok=True
  except guard.Refused as e:blocked.append(str(e));print("SYNTHETIC_GROWTH_BLOCKER "+str(e),flush=True)
  finally:clean(app)
  try:
   env={"BOT_TOKEN":"123456:synthetic_only_fixture","DB_TYPE":"postgresql","DB_HOST":"127.0.0.1","DB_PORT":"5432","DB_NAME":"booking","DB_USER":"fixture","DB_PASSWORD":pw,"SERVGO_GROWTH_GATEWAY_ENABLED":"false"}
   args=["run","--rm","--network","container:"+pg]
   for k,v in env.items():args+=["-e",k+"="+v]
   init=["python","-c","import asyncio; from database import init_db; asyncio.run(init_db())"]
   # Exercise actual idempotent init_db on synthetic DB, never start Telegram polling.
   docker(args+[media["image_id"],*init],"synthetic_booking_schema_initialize")
   b0=schema_hash(pg,"booking")
   docker(args+[pilot["image_id"],*init],"synthetic_booking_candidate_init")
   start(pilot["image_id"],env,["uvicorn","web.api.main:app","--host","127.0.0.1","--port","8000"],8000)
   b1=schema_hash(pg,"booking");need(b0==b1,"Booking candidate startup schema changed")
   clean(app)
   docker(args+[media["image_id"],*init],"synthetic_booking_rollback_init")
   start(media["image_id"],env,["uvicorn","web.api.main:app","--host","127.0.0.1","--port","8000"],8000)
   b2=schema_hash(pg,"booking");need(b0==b2,"Booking synthetic rollback schema changed");booking_ok=True
  except guard.Refused as e:blocked.append(str(e));print("SYNTHETIC_BOOKING_BLOCKER "+str(e),flush=True)
  finally:clean(app)
  print("SYNTHETIC_SCHEMA_ROLLBACK "+json.dumps({"network_none":True,"growth_health":growth_ok,"growth_schema_unchanged":growth_ok,"booking_candidate_and_rollback_health":booking_ok,"booking_schema_unchanged":booking_ok,"growth_schema_sha256":g0,"booking_schema_sha256":b0,"actual_production_rollback_proven":False,"telegram_polling_started":False,"blocked":blocked}),flush=True)
  need(growth_ok and booking_ok,"one or more independent synthetic rehearsals blocked")
 finally:clean(app);clean(pg)
def main():
 runner_guard();p=argparse.ArgumentParser();p.add_argument("--base-repo",required=True,type=pathlib.Path);p.add_argument("--media-repo",required=True,type=pathlib.Path);p.add_argument("--pilot-repo",required=True,type=pathlib.Path);p.add_argument("--out",required=True,type=pathlib.Path);a=p.parse_args()
 need(not a.out.exists() and a.out.parent.is_dir() and a.out.parent.resolve()==a.out.parent,"fresh output required");a.out.mkdir(mode=0o700)
 c=guard.read_json(pathlib.Path(__file__).resolve().with_name("planeta-servgo-release-contract.json"))
 sources={};proofs={}
 for svc,overlays in (("growth-video-worker",{}),("booking-api",{"media":a.media_repo}),("booking-bot",{"media":a.media_repo,"pilot":a.pilot_repo})):
  art=a.out/(svc+"-artifact");source=a.out/(svc+"-source");artifact.make(c,svc,a.base_repo,overlays,art)
  proofs[svc]=artifact.verify(c,svc,a.base_repo,overlays,art/"source.tar.gz",art/"source-manifest.json",source);sources[svc]=source
 pin=pathlib.Path(__file__).resolve().with_name("registry-manifests.lock.json")
 reviewed=json.loads(pin.read_text()) if pin.is_file() else {}
 bases={n:official_manifest(n,t,reviewed.get(n)) for n,t in (PYTHON,NODE,POSTGRES)}
 print("REGISTRY_MANIFESTS "+json.dumps(bases,sort_keys=True),flush=True)
 gd=a.out/"growth-deps";bd=a.out/"booking-deps";ad=a.out/"apt-deps";nd=a.out/"frontend"
 wheel_lock(sources["growth-video-worker"],"growth",bases["python"],gd)
 wheel_lock(sources["booking-bot"],"booking",bases["python"],bd)
 apt_lock(bases["python"],ad);npm_build(sources["booking-bot"],bases["node"],nd)
 growth=build_image("growth",sources["growth-video-worker"],proofs["growth-video-worker"],bases["python"],gd,None,ad,a.out/"growth-build","growth-video-worker")
 media=build_image("booking",sources["booking-api"],proofs["booking-api"],bases["python"],bd,nd,None,a.out/"booking-media-build","booking-api")
 pilot=build_image("booking",sources["booking-bot"],proofs["booking-bot"],bases["python"],bd,nd,None,a.out/"booking-pilot-build","booking-bot")
 rehearsal(bases["postgres"],growth,media,pilot)
if __name__=="__main__":
 try:main()
 except guard.Refused as e:print("DISPOSABLE_BUILD_BLOCKED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception as e:print("DISPOSABLE_BUILD_BLOCKED: "+type(e).__name__,file=sys.stderr);sys.exit(2)
