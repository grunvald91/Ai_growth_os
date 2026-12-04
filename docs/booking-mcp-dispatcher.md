# P4.1 — Booking MCP host transport

The dispatcher now has a single authenticated read transport for the three
existing booking capabilities: options, CRM contact choices, visit list.
The capability/executor registry and existing response validators remain the
source of dispatcher presentation and tenant checks. Existing semantic draft,
voice corrections and edit-card flows automatically use the same transport
because they already call these read adapters. No additional language-model
request is required for a transport call.

## Explicit cutover

Deploy only after the BookingBot MCP branch (#253) is deployed and reachable
via a private loopback connection from the Growth process. The current pilot
assumes the exact URL http://127.0.0.1:8091/mcp; if services are isolated in
different containers/hosts, provision a private tunnel or agree on a secured
network design first. Never publish this port.

- SERVGO_BOOKING_READ_TRANSPORT=rest (default, existing production behavior)
- SERVGO_BOOKING_READ_TRANSPORT=mcp (explicit read cutover)
- SERVGO_BOOKING_MCP_URL=http://127.0.0.1:8091/mcp
- SERVGO_BOOKING_MCP_SIGNING_KEY: same independently generated secret as
  BOOKING_MCP_SIGNING_KEY on BookingBot, not the Studio internal/SSO/session key.

The client uses MCP SDK 2.3.0 with Streamable HTTP, no system proxy and a
short-lived HS256 token bound to the existing trusted actor/company scope.
It verifies the business identity in structured results and reuses strict
domain validators. It refuses unknown tools, actor fields, full phone
queries, non-loopback URLs and private commit inputs. MCP mode fails closed:
there is no automatic call to REST if the MCP request fails. Do not enable
the switch until the deployment smoke test passes.

## Verification

tests/test_booking_mcp_client.py tests the token, scope, result validation,
failure/redaction, the three existing read adapters and their no-fallback
policy. The real SDK transport test launches a local SDK server fixture and
calls it using the actual client. It is not a two-repository production smoke.

## Remaining P4

P4.2: store original MCP structured previews with existing dispatcher
confirmation IDs/revisions, bind trusted user approval to exact preview and
use separate approval/receipt credential. No model-visible confirm action.
Then render structured cards through Booking UI SDK, switch preparation and
confirmation end to end, validate native model tool-call support before
changing the decision layer, and remove legacy transport and draft logic only
after equivalent tested behavior. P4.1 does not change confirmation or the
current model decision schema. No deployment or secret provisioning is done
by this PR.
