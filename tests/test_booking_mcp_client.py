"""Booking MCP host: authorization, failure policy, and real SDK transport."""
import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import jwt
import pytest

from app.core.config import Settings
from app.dispatcher import booking_mcp_client as mcp_client, booking_options, booking_contacts, booking_move
from app.sso import access

KEY = "test-booking-mcp-secret-" + "x" * 32


def settings(**overrides):
    values = {"servgo_booking_read_transport": "mcp",
              "servgo_booking_mcp_signing_key": KEY}
    return Settings(_env_file=None, **{**values, **overrides})


def result(data=None, *, error=None):
    return SimpleNamespace(is_error=error is not None, structured_content=data,
                           content=[SimpleNamespace(type="text",text=json.dumps({"code":error,"message":"private"}))] if error else [])


@pytest.mark.asyncio
async def test_mcp_scope_and_result_validation(monkeypatch):
    cfg = settings()
    call = AsyncMock(return_value=result({"business_id":17,"contacts":[]}))
    monkeypatch.setattr(mcp_client,"_call_tool",call)
    assert await mcp_client.read_tool(cfg,7,17,"find_contacts",{"q":"1234"}) == (200,{"business_id":17,"contacts":[]})
    url,token,name,args = call.await_args.args
    assert call.await_args.kwargs == {"uds": None}
    claims=jwt.decode(token,KEY,algorithms=["HS256"],audience=mcp_client.AUDIENCE,issuer=mcp_client.ISSUER)
    assert url==mcp_client.PRIVATE_URL and name=="find_contacts" and args=={"q":"1234"}
    assert claims["sub"]=="7" and claims["biz"]==17 and claims["exp"]-claims["iat"]==60
    call.reset_mock()
    for name,args in [("confirm_booking",{}),("prepare_booking",{}),("find_contacts",{"business_id":18}),("find_contacts",{"phone":"1234"}),("find_contacts",{"q":"+79990000001"})]:
        assert await mcp_client.read_tool(cfg,7,17,name,args)==(422,None)
    call.assert_not_awaited()
    for data in [{"business_id":18},{"business_id":True},{"business_id":"17"},None]:
        call.return_value=result(data)
        assert await mcp_client.read_tool(cfg,7,17,"list_bookings",{})==(503,None)
    call.return_value=result(error="permission_denied")
    assert await mcp_client.read_tool(cfg,7,17,"list_bookings",{})==(403,None)
    call.side_effect=RuntimeError("private secret")
    assert await mcp_client.read_tool(cfg,7,17,"list_bookings",{})==(503,None)


@pytest.mark.asyncio
async def test_mcp_rejects_bad_config_before_network(monkeypatch):
    call=AsyncMock()
    monkeypatch.setattr(mcp_client,"_call_tool",call)
    for cfg in [settings(servgo_booking_mcp_url="https://example.test/mcp"),
                settings(servgo_booking_mcp_signing_key=None),
                settings(servgo_internal_key=KEY),
                settings(servgo_booking_mcp_approval_key=KEY)]:
        assert await mcp_client.read_tool(cfg,7,17,"booking_options",{})==(503,None)
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_unix_socket_failure_does_not_fall_back_to_tcp(monkeypatch):
    call=AsyncMock(side_effect=OSError("socket unavailable"))
    monkeypatch.setattr(mcp_client,"_call_tool",call)
    cfg=settings(servgo_booking_mcp_unix_socket_enabled=True)
    assert await mcp_client.read_tool(cfg,7,17,"booking_options",{})==(503,None)
    assert call.await_count==1 and call.await_args.kwargs=={"uds":mcp_client.PRIVATE_SOCKET}


def test_existing_read_adapters_use_mcp_without_rest_fallback(monkeypatch):
    cfg=settings()
    rest=Mock(side_effect=AssertionError("REST fallback must not execute"))
    monkeypatch.setattr(access,"http_client",rest)
    tool=Mock(side_effect=[(200,{"business_id":17,"today":"2026-12-04","timezone":"Europe/Moscow",
        "day":None,"service_id":None,"services":[],"resources":[],"slots":[],"prepayment_enabled":False,"business_type":"salon"}),
        (200,{"business_id":17,"page":1,"has_more":False,"contacts":[]}),
        (200,{"business_id":17,"bookings":[],"has_more":False}),
        (503,None),(503,None),(503,None)])
    monkeypatch.setattr(mcp_client,"read_tool_sync",tool)
    assert booking_options._fetch(cfg,7,17,{})[1].business_id==17
    assert booking_contacts._fetch(cfg,7,17,{})[1].business_id==17
    assert booking_move._get(cfg,(7,17),{})[1]["business_id"]==17
    assert [c.args[3] for c in tool.call_args_list]==["booking_options","find_contacts","list_bookings"]
    assert booking_options._fetch(cfg,7,17,{})==(503,None)
    assert booking_contacts._fetch(cfg,7,17,{})==(503,None)
    assert booking_move._get(cfg,(7,17),{})==(503,None)
    rest.assert_not_called()


@pytest.mark.asyncio
async def test_real_sdk_streamable_http(monkeypatch):
    """Actual MCP SDK client/server over loopback, not a JSON-RPC hand-written mock."""
    import uvicorn
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    calls=[]
    async def list_tools(ctx,params):
        return ListToolsResult(tools=[Tool(name="booking_options",description="Test read",
            input_schema={"type":"object","properties":{},"additionalProperties":False},
            output_schema={"type":"object","properties":{"business_id":{"type":"integer"}},"required":["business_id"]})])
    async def call_tool(ctx,params):
        auth=ctx.request.headers["authorization"]
        claims=jwt.decode(auth.removeprefix("Bearer "),KEY,algorithms=["HS256"],
                          audience=mcp_client.AUDIENCE,issuer=mcp_client.ISSUER)
        calls.append((claims["sub"],claims["biz"],params.name,params.arguments))
        data={"business_id":claims["biz"]}
        return CallToolResult(content=[TextContent(type="text",text=json.dumps(data))],structured_content=data)
    app=Server("Booking fixture",version="1.0",on_list_tools=list_tools,on_call_tool=call_tool).streamable_http_app(stateless_http=True,json_response=True)
    sock=socket.socket()
    sock.bind(("127.0.0.1",0))
    url=f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
    monkeypatch.setattr(mcp_client,"PRIVATE_URL",url)
    cfg=settings(servgo_booking_mcp_url=url)
    server=uvicorn.Server(uvicorn.Config(app,log_level="error",lifespan="on"))
    task=asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    await task
                    raise AssertionError("MCP fixture failed to start")
                await asyncio.sleep(.01)
        assert await mcp_client.read_tool(cfg,7,17,"booking_options",{})==(200,{"business_id":17})
        assert await mcp_client.read_tool(cfg,8,18,"booking_options",{})==(200,{"business_id":18})
        assert [(a,b,c) for a,b,c,_ in calls]==[("7",17,"booking_options"),("8",18,"booking_options")]
    finally:
        server.should_exit=True
        await asyncio.wait_for(task,timeout=10)
        sock.close()
