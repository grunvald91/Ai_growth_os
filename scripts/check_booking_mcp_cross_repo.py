"""Called by BookingBot's isolated two-repository smoke runner.

Run only against its disposable localhost fixture. No live LLM, real
customer data, external notifications, or production endpoints are used.
"""
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.models import Base
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.outcome import Context
from app.llm.schemas import LLMResponse, LLMToolCall
from app.models.domain import Product
from app.sso.models import StudioBusinessLink


class NativeFixture:
    async def generate(self,request,**kwargs):
        assert request.tools and request.response_schema is None
        assert any(t.name=="booking_options" for t in request.tools)
        return LLMResponse(content="",model="fixture",stop_reason="tool_calls",
                           tool_calls=[LLMToolCall(id="fixture-call",name="booking_options",arguments="{}")])


async def main(fixture):
    user,company=fixture["user_id"],fixture["business_id"]
    selection=fixture["selection"]
    cfg=Settings(_env_file=None,llm_provider="xai",servgo_booking_read_transport="mcp",
                 servgo_booking_mcp_prepare_enabled=True,servgo_booking_native_tools_enabled=True,
                 servgo_booking_mcp_url="http://127.0.0.1:8091/mcp",
                 servgo_booking_mcp_signing_key="fixture-read-"+"r"*40,
                 servgo_booking_mcp_approval_key="fixture-approval-"+"a"*40)
    engine=create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine,expire_on_commit=False) as db:
            product=Product(name="Disposable fixture",slug="booking-mcp-smoke")
            db.add(product);db.flush()
            db.add(StudioBusinessLink(product_id=product.id,servgo_business_id=company))
            db.commit()
            ctx=Context(db=db,product=product,settings=cfg,
                        account=f"admin-schedule:{user}:{company}:{uuid4().hex}",
                        studio_role="owner",servgo_user_id=user,
                        admin_schedule={"selected_date":selection["day"],"employee_id":selection["resource_id"]})
            # Synthetic native provider reply; actual dispatcher, MCP HTTP,
            # BookingBot authorization, database and approval all execute.
            read=await service.handle_message(db,ctx,NativeFixture(),text="Покажи услуги",client_key="smoke-read")
            assert read["messages"][-1]["intent"]=="execute",read
            assert "Стрижка" in json.dumps(read,ensure_ascii=False),read
            prepared=await service.handle_message(db,ctx,None,text="",client_key="smoke-prepare",
                chip={"label":"Подготовить запись","capability":"create_booking",
                      "params":{k:str(v) for k,v in selection.items()}})
            card=next(b for b in prepared["messages"][-1]["blocks"] if b["type"]=="confirm")
            assert card["booking_operation"]=="prepare_booking"
            preview=card["booking_preview"]
            assert preview["business_id"]==company and preview["time"]==selection["time"]
            assert "fingerprint" not in preview
            cid=card["confirmation_id"]
            accepted=await service.confirm(db,ctx,cid,accept=True,revision=card["revision"],booking_display=preview)
            receipt=accepted["booking_receipt"]
            assert receipt and receipt["created"] is True,accepted
            replay=await service.confirm(db,ctx,cid,accept=True,revision=card["revision"],booking_display=preview)
            assert replay["replayed"]
            result=await service.recover_mcp_booking(db,ctx,cid)
            assert result["ok"] and result["booking_receipt"]==receipt,result
            print("GROWTH_BOOKING_MCP_CROSS_REPO_OK",flush=True)
    finally:
        engine.dispose()


if __name__=="__main__":
    # The fixture descriptor contains only synthetic IDs. A dedicated opt-in
    # marker prevents accidentally invoking this script with live credentials.
    import os
    if os.environ.get("SERVGO_BOOKING_DISPOSABLE_FIXTURE")!="1":
        raise SystemExit("Run through BookingBot's disposable fixture runner")
    asyncio.run(main(json.loads(sys.argv[1])))
