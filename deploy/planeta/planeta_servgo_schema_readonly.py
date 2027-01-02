#!/usr/bin/env python3
"""Pinned-target read-only schema fingerprint collector. No data rows or definitions emitted."""
import datetime as dt,hashlib,json,pathlib,re,subprocess,sys
import planeta_servgo_release_guard as guard
import planeta_servgo_local_preflight as local
NAMES={"growth-db":"planeta-servgo-prod-growth-db-1","booking-db":"planeta-servgo-prod-booking-db-1"}
def need(ok,label):guard.need(ok,label)
def run(*a,timeout=60):
 try:return subprocess.check_output(a,stderr=subprocess.DEVNULL,timeout=timeout)
 except Exception:raise guard.Refused("schema-only metadata command failed") from None
def normalized_schema(raw):
 need(isinstance(raw,bytes) and 0<len(raw)<=16*1024*1024,"schema dump size bound")
 # PostgreSQL pg_dump adds a fresh random \restrict token in some versions.
 # Remove only these complete command lines; retain all actual SQL and other bytes.
 return b"\n".join(x for x in raw.splitlines() if not re.fullmatch(rb"\\(?:un)?restrict\s+[A-Za-z0-9]+",x))+b"\n"
def fingerprint(raw):return hashlib.sha256(normalized_schema(raw)).hexdigest()
def collect():
 need(pathlib.Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[1]==local.PIN_KEY,"not pinned Planeta host")
 out={};counts={}
 for service,n in NAMES.items():
  meta=json.loads(run("docker","inspect",n));need(len(meta)==1,"database exact identity")
  d=meta[0];labels=d.get("Config",{}).get("Labels",{})
  need(d.get("State",{}).get("Running") is True and labels.get("com.docker.compose.project")==guard.PIN_PROJECT and labels.get("com.docker.compose.service")==service and guard.pinned_digest(d.get("Image"),guard.IMAGE),"database project/image drift")
  # POSTGRES_USER/DB are expanded inside the existing container; never exported.
  args=("docker","exec",n,"sh","-c",'pg_dump --schema-only --no-owner --no-privileges -U "$POSTGRES_USER" "$POSTGRES_DB"')
  first=fingerprint(run(*args));second=fingerprint(run(*args));need(first==second,"schema changed during repeated observation")
  q=run("docker","exec",n,"sh","-c",'''psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB" -c "select count(*) from information_schema.tables where table_schema = 'public';"''',timeout=15).strip()
  need(q.isdigit(),"unexpected schema table count")
  out[service]={"image_id":d["Image"],"schema_sha256":first};counts[service]=int(q)
 return {"schema_version":1,"target":guard.PIN_HOST,"observed_at":dt.datetime.now(dt.timezone.utc).isoformat(),"method":"normalized-pg-dump-schema-only-v1","current":{k:v["schema_sha256"] for k,v in out.items()},"current_db_image_ids":{k:v["image_id"] for k,v in out.items()},"public_table_counts":counts,"read_only":True,"not_backup_or_candidate_compatibility_proof":True}
if __name__=="__main__":
 try:print(json.dumps(collect(),sort_keys=True))
 except guard.Refused as e:print("PLANETA_SCHEMA_REFUSED: "+str(e),file=sys.stderr);sys.exit(2)
 except Exception:print("PLANETA_SCHEMA_REFUSED: invalid metadata",file=sys.stderr);sys.exit(2)
