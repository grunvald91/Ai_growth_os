# P4.1 — Booking MCP host transport

The dispatcher now has a single authenticated read transport for the three
existing booking capabilities: options, CRM contact choices, visit list.
The capability/executor registry and existing response validators remain the
source of dispatcher presentation and tenant checks. Existing semantic draft,
voice corrections and edit-card flows automatically use the same transport
because they already call these read adapters. No additional language-model
request is required for a transport call.

## Explicit cutover

Production release gate: BookingBot is a host systemd service and Growth is a Docker service. The host already uses port 8091 for Growth. Do not bind a new MCP TCP listener to that port or enable MCP based on isolated CI. The fixed Unix socket option (`SERVGO_BOOKING_MCP_UNIX_SOCKET_ENABLED=true`) keeps the same logical HTTP Host while both SDK and approval requests use `/run/servgo-booking-mcp/mcp.sock`; neither path falls back to TCP. Provision a private socket directory and mount it into the Growth API container before enabling this option. Host service, mount permissions, environment wiring and production smoke remain separate deployment gates. Existing loopback mode stays available for local fixtures.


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

The default dispatcher still uses its typed structured JSON decision layer. P4.4 adds opt-in native model function calling; the host invokes authorized MCP tools independently of the model. The two services must be tested together on the actual private deployment topology with separate credentials, including live role, original preview, confirmation and durable receipt. No production activation is implied by isolated CI success.


## P4.4 — native function calling

The scheduling surface can opt into native tool calls using
SERVGO_BOOKING_NATIVE_TOOLS_ENABLED=true, in addition to the two MCP mode
switches. The xAI-compatible Chat Completions adapter sends actual tools
and consumes tool_calls. It does not send response_format in native mode.
The existing provider routing, privacy gateway and cost observation remain
in use. The Anthropic adapter is explicitly unsupported for this mode.
The configured ClaudeHub/DeepSeek model needs a live compatibility smoke
before enabling this switch; the public DeepSeek API contract alone is
not proof that the configured gateway implements it.

The tool catalogue is generated from the existing typed dispatcher
capability schemas, with host-facing names for MCP-backed actions.
These are not a raw remote MCP catalogue: the host adds draft, editing
and clarification workflows and resolves dates/selection before invoking
the actual MCP server. Only one function call is accepted per turn. No
automatic JSON-decision fallback or second rendering model call. Invalid
or undeclared calls cannot write anything. Private confirm, recovery,
new-contact creation and new-booking approval stay in the trusted UI.
For a new booking the model prepares a draft; explicit contact selection
and preparation remain UI actions. Server-side booking permissions and
receipt/idempotency are unchanged.

The independent browser/HTTP and native provider fixture tests do not
prove live model compatibility. Cross-repository CI starts BookingBot's
real MCP server on a reserved loopback port using a disposable SQLite
fixture, runs Growth's actual dispatcher/MCP transport in a separate
process and asserts exactly one booking, receipt and notification.
The LLM response is synthetic; no production database, real customer
data, live notification or paid model call is used. See BookingBot
scripts/check_booking_mcp_cross_repo.py for the runner.
