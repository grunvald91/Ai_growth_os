"""One trusted dispatcher transport for BookingBot MCP.

No model-supplied identity, arbitrary URL, authentication token or write tool.
The deployment switch selects a transport; a failed MCP request never falls
back to REST. Existing read validators and capability renderers stay in place.
"""
import asyncio
import json
import logging
import time

import jwt

logger = logging.getLogger(__name__)
AUDIENCE = "servgo-booking-mcp"
ISSUER = "servgo-trusted-host"
# P4.1: only the already verified read operations are enabled in the host.
READ_TOOLS = frozenset({"booking_options", "find_contacts", "list_bookings"})
PREPARE_TOOLS = frozenset({"prepare_booking", "prepare_reschedule", "prepare_cancellation", "prepare_service_change"})
ERROR_STATUS = {
    "authentication_required": 401, "permission_denied": 403,
    "not_found": 404, "conflict": 409, "expired": 410,
    "invalid_input": 422, "invalid_input_or_result": 422,
    "unavailable": 503,
}
PRIVATE_URL = "http://127.0.0.1:8091/mcp"
PRIVATE_SOCKET = "/run/servgo-booking-mcp/mcp.sock"


def private_socket(settings):
    return PRIVATE_SOCKET if settings.servgo_booking_mcp_unix_socket_enabled else None


def _token(settings, user_id, business_id):
    secret = settings.servgo_booking_mcp_signing_key
    key = secret.get_secret_value() if secret else ""
    approval = settings.servgo_booking_mcp_approval_key
    if (len(key) < 32 or key in (settings.servgo_internal_key, settings.servgo_sso_secret,
                                 settings.studio_session_secret,
                                 approval.get_secret_value() if approval else None)
            or type(user_id) is not int or user_id <= 0
            or type(business_id) is not int or business_id <= 0):
        raise ValueError("Invalid Booking MCP credentials or scope")
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": str(user_id),
                       "biz": business_id, "iat": now, "exp": now + 60},
                      key, algorithm="HS256")


async def _call_tool(url, token, name, arguments, *, uds=None):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    # No system proxy, no model-controlled destination, no long-lived session
    # shared between tenants. The same pinned SDK is used at both ends.
    # UDS uses the same fixed logical Host and credentials without opening a TCP port.
    transport = httpx2.AsyncHTTPTransport(uds=uds, trust_env=False) if uds else None
    async with asyncio.timeout(25):
        async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + token},
                                     timeout=15.0, trust_env=False, transport=transport) as http_client:
            async with Client(streamable_http_client(url, http_client=http_client)) as client:
                return await client.call_tool(name, arguments=arguments)


async def _agent_tool(settings, user_id, business_id, name, arguments, allowed):
    try:
        if name not in allowed or not isinstance(arguments, dict):
            return 422, None
        if {"business_id", "user_id", "phone", "request_id", "fingerprint", "operation_ref"} & arguments.keys():
            return 422, None
        if name == "find_contacts":
            query = arguments.get("q", "")
            if not isinstance(query, str) or sum(ch.isdigit() for ch in query) > 4:
                return 422, None
        if settings.servgo_booking_mcp_url != PRIVATE_URL:
            raise ValueError("Booking MCP requires the private loopback endpoint")
        token = _token(settings, user_id, business_id)
        result = await _call_tool(PRIVATE_URL, token, name, arguments, uds=private_socket(settings))
        if result.is_error:
            # Error content is untrusted. Only map the documented code, never
            # expose model-visible raw exceptions, messages or private arguments.
            if len(result.content) == 1 and getattr(result.content[0], "type", None) == "text":
                error = json.loads(result.content[0].text)
                if isinstance(error, dict) and isinstance(error.get("code"), str):
                    return ERROR_STATUS.get(error["code"], 503), None
            return 503, None
        data = result.structured_content
        if (not isinstance(data, dict) or type(data.get("business_id")) is not int
                or data["business_id"] != business_id):
            return 503, None
        return 200, data
    except Exception:
        logger.warning("Booking MCP tool failed")
        return 503, None


async def read_tool(settings, user_id, business_id, name, arguments):
    return await _agent_tool(settings,user_id,business_id,name,arguments,READ_TOOLS)


async def prepare_tool(settings, user_id, business_id, name, arguments):
    return await _agent_tool(settings,user_id,business_id,name,arguments,PREPARE_TOOLS)


def read_tool_sync(settings, user_id, business_id, name, arguments):
    """Existing sync adapters already execute via asyncio.to_thread."""
    return asyncio.run(read_tool(settings, user_id, business_id, name, arguments))
