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

## P4.2 — structured preparation and trusted approval bridge

Enable SERVGO_BOOKING_MCP_PREPARE_ENABLED only after the actual admin UI
supports the structured preview contract. Default is false; the read transport
must also be mcp. Set SERVGO_BOOKING_MCP_APPROVAL_KEY to the independent
BookingBot approval signing secret, not the read signing or preview encryption
key. The host does not need the preview encryption key.

The original MCP structuredContent is persisted in the existing confirmation
row. The confirm block carries booking_operation (canonical MCP tool name)
and booking_preview (unaltered public payload). The client must display the
original preview, submit it as booking_display with the existing explicit
confirmation ID and current revision, and use only actual returned receipts
as success. Legacy text-only approval cannot confirm these cards. The server
checks conversation, active role/company, pending card state, latest card or
its edit acknowledgement, revision and canonical equality of displayed data.
It consumes the decision before calling the private approval endpoint, with
separate action-bound signing key and display digest. The BookingBot server
checks sealed reference and performs authoritative idempotent commit.

POST /studio/admin-schedule/service/receipt with the same trusted surface and
confirmation_id recovers only an already accepted MCP card in that conversation.
It never commits a booking. A pending card returns not_accepted; explicit abandon=true atomically declines only a never-accepted card under the confirmation row lock. An accepted card is not cancelled by abandonment; it only checks the receipt. A confirmed dispatcher card is only an accepted
decision, not necessarily a successful booking. The confirm and receipt
responses carry booking_receipt (null if outcome unverified). Do not retry
an unknown write. Read the receipt; persist unresolved card identity across
reloads in the eventual UI. BookingBot PR #256 adds the authenticated relay.

## Remaining P4

P4.3: activate the structured renderer and wire actual trusted confirmation
clicks/receipt recovery, verify coordinated cross-repository deployment and
native model tool-call support before changing the decision layer. No new
mode enabled or production deployment/secret provisioning in this PR.
Current integration tests mock the booking server transport at the dispatcher
boundary; cross-repository end-to-end testing remains required.

## P4 architecture review gate

The dispatcher still uses its typed structured JSON decision layer; it is not native model function calling. The host invokes MCP tools independently of the model. The two services must be tested together on the actual private deployment topology with separate credentials, including live role, original preview, confirmation and durable receipt. No production activation is implied by isolated CI success.
