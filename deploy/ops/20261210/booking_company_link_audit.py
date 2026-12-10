"""Read-only inventory of BookingBot owner scope versus Growth company links.
No credentials, names, IDs, booking data, or model prompts in logs.
No data migration, workspace creation, model inference, or configuration changes.
"""
import json
from pathlib import Path
import subprocess
import sys

AUDIT = r"""
import json
import sys
from collections import Counter
from sqlalchemy import select, func, text
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Product
from app.sso.models import StudioBusinessLink
from app.sso.access import servgo_business_roles

def main():
    actor = int(sys.argv[1])
    s = get_settings()
    roles = servgo_business_roles(s, actor)
    if roles is None:
        raise RuntimeError("owner_scope_unavailable")
    owner_ids = sorted(b for b, role in roles.items() if role in ("owner","co_owner"))
    print("schedule_runtime="+json.dumps({
        "read_transport":s.servgo_booking_read_transport,
        "native_tools":s.servgo_booking_native_tools_enabled,
        "prepare":s.servgo_booking_mcp_prepare_enabled,
        "kimi27":s.dispatcher_llm_model=="kimi-2.7",
    }),flush=True)
    with SessionLocal() as db:
        if db.bind.dialect.name!="postgresql":
            raise RuntimeError("unexpected_db_dialect")
        db.execute(text("SET TRANSACTION READ ONLY"))
        rows = db.execute(select(StudioBusinessLink.servgo_business_id,
                                 StudioBusinessLink.product_id)).all()
        group = Counter(row.product_id for row in rows)
        links = {row.servgo_business_id: row.product_id for row in rows}
        product_ids = set(db.scalars(select(Product.id)))
        def kind(business):
            product = links.get(business)
            if product is None: return "missing_link"
            if product not in product_ids: return "missing_product"
            if group[product] != 1: return "ambiguous_product"
            return "unique_link"
        counts=Counter(kind(b) for b in owner_ids)
        print("company_link_inventory="+json.dumps({
            "authorized_owner_companies":len(owner_ids),
            "owner_missing_link":counts["missing_link"],
            "owner_missing_product":counts["missing_product"],
            "owner_ambiguous_product":counts["ambiguous_product"],
            "owner_unique_link":counts["unique_link"],
            "first_five_owner_status":[kind(b) for b in owner_ids[:5]],
            "global_links":len(rows),
            "global_products":len(product_ids),
            "global_multi_business_products":sum(n>1 for n in group.values()),
            "global_dangling_links":sum(p not in product_ids for p in links.values()),
        }),flush=True)
        db.rollback()
    print("company_link_audit=complete;database_read_only=true;changes=0",flush=True)

try:
    main()
except Exception as exc:
    print("company_link_audit_failure="+type(exc).__name__,flush=True)
    sys.exit(1)
"""

def main():
    pid = subprocess.check_output(["systemctl","show","-p","MainPID","--value","booking-web-api.service"],text=True).strip()
    if not pid.isdecimal() or int(pid)<=1: raise RuntimeError("booking_api_not_running")
    env = dict(item.split(b"=",1) for item in Path("/proc",pid,"environ").read_bytes().split(b"\0") if b"=" in item)
    actor = env.get(b"SERVGO_VOICE_SMOKE_USER_ID") or env.get(b"SERVGO_MAIL_OWNER_USER_ID",b"")
    if not actor.isdigit() or not 0<int(actor)<2**31: raise RuntimeError("no_configured_smoke_owner")
    child = subprocess.run(["docker","exec","-i","ai-growth-os-api-1","python","-B","-",actor.decode("ascii")],
                            input=AUDIT,text=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60)
    # Only emit known, structured audit markers from the child process.
    for line in child.stdout.splitlines():
        if line.startswith(("schedule_runtime=","company_link_inventory=","company_link_audit=","company_link_audit_failure=")):
            print(line,flush=True)
    if child.returncode: raise SystemExit(child.returncode)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("company_link_audit_host_failure="+type(exc).__name__,flush=True)
        sys.exit(1)
