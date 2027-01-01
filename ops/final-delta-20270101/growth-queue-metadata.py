import json,re,subprocess
base=["/usr/bin/docker","exec","-i","ai-growth-os-postgres-1","sh","-c",'exec psql -XAt -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -v ON_ERROR_STOP=1']
def query(sql):
 r=subprocess.run(base,input="BEGIN READ ONLY; SET LOCAL statement_timeout='5s'; "+sql+"; COMMIT;\n",capture_output=True,text=True,check=True,timeout=15)
 return [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{") or l.startswith("[")]
cols=query("SELECT json_build_object('name',column_name,'type',data_type) FROM information_schema.columns WHERE table_schema='public' AND table_name='tasks' ORDER BY ordinal_position")
names={x["name"] for x in cols}
state=next((x for x in ("status","state") if x in names),None);assert state
typ=next((x for x in ("task_type","type","kind","job_type","agent_type","intent","task_kind","action","operation","assigned_agent") if x in names),None)
stamp=next((x for x in ("created_at","queued_at","updated_at") if x in names),None)
assert stamp
states=query(f"SELECT json_build_object('status',{state}::text,'count',count(*)) FROM public.tasks GROUP BY {state} ORDER BY {state}")
where=f"lower({state}::text) IN ('queued','running','processing','in_progress','retry','retrying','scheduled','pending','waiting_approval')"
type_field=f"{typ}::text" if typ else "'unknown'"
print(json.dumps({"queue_schema_metadata_only":True,"columns":cols,"chosen_status":state,"chosen_type":typ,"chosen_timestamp":stamp},sort_keys=True))
rows=query(f"WITH q AS (SELECT {state}::text AS s,{type_field} AS t,{stamp}::timestamptz AS ts FROM public.tasks WHERE {where}) SELECT json_build_object('status',s,'job_type',t,'count',count(*),'oldest_age_hours',floor(extract(epoch FROM (now()-min(ts)))/3600),'newest_age_hours',floor(extract(epoch FROM (now()-max(ts)))/3600)) FROM q GROUP BY s,t ORDER BY s")
for row in rows:
 if not isinstance(row.get("job_type"),str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}",row["job_type"]):row["job_type"]="redacted_non_enum"
for row in states:
 if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,50}",row["status"]):row["status"]="redacted_non_enum"
schedule=next((x for x in ("next_retry_at","retry_at","scheduled_at","run_after","next_run_at","due_at") if x in names),None)
scheduled=None
if schedule:
 scheduled=query(f"SELECT json_build_object('scheduled_future_nonterminal',count(*)) FROM public.tasks WHERE {where} AND {schedule}>now()")
print(json.dumps({"source":"servgo155","growth_queue_metadata_only":True,"state_counts":states,"nonterminal_aggregate":rows,"schedule_column":schedule,"scheduled_counts":scheduled,"no_content_or_recipient_data":True,"read_only_transaction":True},sort_keys=True))
