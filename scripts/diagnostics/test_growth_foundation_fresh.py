#!/usr/bin/env python3
"""Fresh and historical upgrade tests in an isolated disposable postgres namespace."""
import hashlib,json,os,pathlib,re,subprocess,sys,time
PYTHON="docker.io/library/python@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd"
POSTGRES="docker.io/library/postgres@sha256:a21b89cba8b1d2fde2c32d6bf5b50d540ab370ac05e93dfc63ad36a8893341ae"
PG="growth-foundation-0001-synthetic-pg"
PW="synthetic-only-foundation-fixture"
IMAGE="growth-foundation-0001-migration-test:local"
def need(x,msg):
 if not x:raise RuntimeError(msg)
def run(args,timeout=180):
 p=subprocess.run(args,text=True,capture_output=True,timeout=timeout)
 if p.returncode:
  # Synthetic fixture only; omit its DSN/password and any raw database output.
  lines=[x.strip()[:350] for x in (p.stdout+"\n"+p.stderr).splitlines() if re.search(r"(?i)(error|exception|failed|fatal|traceback|does not exist|duplicate)",x)]
  lines=[re.sub(r"postgresql[^\s]+","<synthetic-dsn>",x).replace(PW,"<fixture>") for x in lines[-15:]]
  print("SYNTHETIC_MIGRATION_FAILURE",json.dumps(lines),flush=True)
  raise RuntimeError("synthetic command failed")
 return p.stdout
def docker(*args,timeout=180):return run(["docker",*args],timeout)
def dsn(db):return "postgresql+psycopg://fixture:"+PW+"@127.0.0.1:5432/"+db
def git(repo,*args):return run(["git","--no-replace-objects","-C",str(repo),*args]).strip()
def historical_provenance(root,historical):
 need(git(historical,"rev-parse","HEAD")=="953a5f7eacb1bc8f00d797c42c6e9591d1532229","historical commit pin")
 pins={"app/db/base.py":"8ee311e2acbae0b785d0f7849d816b70c4ca8d09","app/models/domain.py":"9bb65f5c4e6babd88466e7c0d5fc112481a4c2f5","app/models/__init__.py":"0b0cd263d33ed5ad6abbe32b6349d106a4d65a10","alembic/versions/0001_initial_foundation.py":"ee00e6d6e9b92f1adb6c390c0adae753fbe196e4"}
 for p,h in pins.items():need(git(historical,"hash-object",p)==h,"historical file blob drift")
 base=(historical/"app/db/base.py").read_text().rstrip()
 domain=(historical/"app/models/domain.py").read_text().replace("from app.db.base import Base, TimestampMixin, UUIDMixin\n","").rstrip()
 expected=base+"\n\n"+domain+"\n"
 frozen=(root/"app/db/migration_foundation_0001.py").read_text()
 need(frozen.endswith(expected) and frozen[:len(frozen)-len(expected)].startswith('"""Frozen Growth foundation'),"snapshot differs from original historical definitions")
 print("HISTORICAL_SOURCE_EXACT_PASS",flush=True)
def migration(db,revision,historical=None):
 args=["run","--rm","--network","container:"+PG,"-e","DATABASE_URL="+dsn(db)]
 if historical:
  # Original tree had alembic/__init__.py, which shadows the installed package.
  # Load installed Alembic first, then run the exact historical migration/config
  # from its readonly checkout (no source edits or schema stamps).
  args+=["-v",str(historical)+":/historical:ro"]
  cmd="import alembic.config,os,sys; sys.path.insert(0,'/historical'); os.chdir('/historical'); alembic.config.main(argv=['-c','/historical/alembic.ini','upgrade',"+repr(revision)+"])"
  docker(*args,IMAGE,"python","-c",cmd,timeout=240)
 else:docker(*args,IMAGE,"alembic","upgrade",revision,timeout=240)
def fingerprint(db):
 raw=docker("exec",PG,"pg_dump","-U","fixture","--schema-only","--no-owner","--no-privileges",db)
 data="\n".join(x for x in raw.splitlines() if not re.fullmatch(r"\\(?:un)?restrict\s+[A-Za-z0-9]+",x))+"\n"
 return hashlib.sha256(data.encode()).hexdigest()
def sql(db,query):
 return docker("exec",PG,"psql","-X","-qAt","-v","ON_ERROR_STOP=1","-U","fixture","-d",db,"-c",query).strip()
def seed(db,with_key=False):
 sql(db,"INSERT INTO products(id,name,slug) VALUES ('10000000-0000-4000-8000-000000000001','Synthetic foundation','fixture-foundation')")
 cols="id,product_id,name,hypothesis,status";vals="'10000000-0000-4000-8000-000000000002','10000000-0000-4000-8000-000000000001','Synthetic experiment','fixture hypothesis','draft'"
 if with_key:cols+=",experiment_key,secondary_signals";vals+=",'fixture-key','[]'"
 sql(db,f"INSERT INTO experiments({cols}) VALUES ({vals})")
def main():
 need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("GITHUB_REPOSITORY")=="grunvald91/Ai_growth_os","disposable GitHub runner only")
 root=pathlib.Path.cwd().resolve();historical=(root/".historical-foundation").resolve()
 historical_provenance(root,historical)
 docker("pull","--platform","linux/amd64",PYTHON);docker("pull","--platform","linux/amd64",POSTGRES)
 # No application service, no credentials from host, only current trusted source.
 # Dependency installation occurs in disposable runner; actual migrations network-none.
 dockerfile=f"""FROM {PYTHON}
WORKDIR /app
COPY pyproject.toml ./
RUN python -m pip --isolated install --no-cache-dir .[test]
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
"""
 temp=pathlib.Path(os.environ["RUNNER_TEMP"])/"growth-foundation-test.Dockerfile";temp.write_text(dockerfile)
 docker("build","--pull=false","-t",IMAGE,"-f",str(temp),str(root),timeout=900)
 try:
  docker("run","-d","--name",PG,"--network","none","-e","POSTGRES_USER=fixture","-e","POSTGRES_PASSWORD="+PW,"-e","POSTGRES_DB=historical",POSTGRES)
  for _ in range(45):
   p=subprocess.run(["docker","exec",PG,"pg_isready","-h","127.0.0.1","-U","fixture","-d","historical"],capture_output=True,timeout=5)
   if p.returncode==0:break
   time.sleep(1)
  else:raise RuntimeError("disposable postgres not ready")
  need(json.loads(docker("inspect",PG))[0]["HostConfig"]["NetworkMode"]=="none","synthetic DB network isolation")
  for db in ("fresh","intermediate"):docker("exec",PG,"createdb","-U","fixture",db)
  # Original historical source, not the current ORM, establishes reference.
  migration("historical","0001",historical)
  migration("fresh","0001")
  old=fingerprint("historical");new=fingerprint("fresh");need(old==new,"frozen 0001 differs from actual original historical schema")
  need(sql("fresh","SELECT count(*) FROM information_schema.columns WHERE table_name='experiments' AND column_name='experiment_key'")=="0","foundation contains later column")
  print("HISTORICAL_0001_SCHEMA_PARITY_PASS",old,flush=True)
  seed("historical");migration("historical","head")
  migration("fresh","head")
  migration("intermediate","0002");seed("intermediate",True);migration("intermediate","head")
  hashes={db:fingerprint(db) for db in ("fresh","historical","intermediate")}
  need(len(set(hashes.values()))==1,"fresh/historical/intermediate upgrade schema drift")
  for db in hashes:need(sql(db,"SELECT version_num FROM alembic_version")=="0021","unexpected current migration head")
  need(sql("historical","SELECT hypothesis FROM experiments WHERE id='10000000-0000-4000-8000-000000000002'")=="fixture hypothesis","historical seeded data lost")
  need(sql("intermediate","SELECT experiment_key FROM experiments WHERE id='10000000-0000-4000-8000-000000000002'")=="fixture-key","intermediate seeded data lost")
  # Current ORM table/column coverage: no raw user rows or credentials.
  model=json.loads(docker("run","--rm","--network","none",IMAGE,"python","-c","import json; from app.db.models import Base; print(json.dumps({k:sorted(c.name for c in t.columns) for k,t in Base.metadata.tables.items()}))"))
  dbcols={}
  for line in sql("fresh","SELECT table_name||'|'||column_name FROM information_schema.columns WHERE table_schema='public' AND table_name<>'alembic_version' ORDER BY table_name,column_name").splitlines():
   t,c=line.split("|",1);dbcols.setdefault(t,[]).append(c)
  missing={t:sorted(set(cols)-set(dbcols.get(t,[]))) for t,cols in model.items() if set(cols)-set(dbcols.get(t,[]))}
  extra={t:sorted(set(cols)-set(model.get(t,[]))) for t,cols in dbcols.items() if set(cols)-set(model.get(t,[]))}
  print("ORM_SCHEMA_COVERAGE",json.dumps({"model_tables":len(model),"database_tables":len(dbcols),"missing":missing,"extra":extra}),flush=True)
  need(not missing and not extra,"fresh migration ORM columns differ")
  print("FRESH_AND_HISTORICAL_UPGRADES_PASS",json.dumps({"head":"0021","schemas":hashes,"seeded_data_preserved":True,"network_none":True,"production_access":False,"downgrade_or_drop_executed":False}),flush=True)
 finally:subprocess.run(["docker","rm","-f",PG],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
if __name__=="__main__":
 try:main()
 except Exception as e:print("FOUNDATION_MIGRATION_BLOCKED",type(e).__name__,str(e),file=sys.stderr);sys.exit(2)
