# SOL-06 — ServGo 3D orchestration pilot

```mermaid
flowchart LR
  Q["Existing authenticated ServGo Task claim"] --> P["Read-only SOL-02 compiler + passport snapshot"]
  P --> D["Deterministic DAG / scoped inputs"]
  D --> C["Role registry and exact model binding"]
  C --> T["Stub OR existing PrivacyGateway + LLMService"]
  T --> V["Closed output ownership & ID checks"]
  V --> K["Private tenant/project checkpoint"]
  K --> D
```

## Existing infrastructure and boundaries

- `app/team_worker.py` and `app/content/whiteboard/jobs.py` use the existing
  ServGo Task/AgentRun/Artifact queue and owner scope. SOL-06 exposes
  `run_claimed_task` for a caller with an already authorized Task; it does not
  add a second queue, register a production worker, touch UI or perform a render.
  The Task's product ID is supplied by the owning authorization boundary, not the
  project or provider. The Task ID is stable across worker attempts.
- The Whiteboard checkpoint has a media-specific schema and deliberately doesn't
  replay ambiguous external calls. SOL-06 reuses its extracted atomic writer and
  process lock, keeping a separate DAG manifest format in the same persistence
  style. No new DB table, secret store or backend.
- `app/llm/service.py` and the existing PrivacyGateway and ClaudeHub transport
  are reused. The opt-in strict transport requests the role’s named model and
  reports only the returned exact identity. Default production calls retain
  their prior behavior. The regular ServGo provider router and general XAI adapter
  were not reused for this pilot because implicit fallback/retry and token floors
  conflict with bounded, explicit calls. Model IDs reported by the provider are
  not a claim about its internal routing.

## Role contracts and recovery

`app/content/sol06/contracts.py` defines 22 stable IDs. Each has a separate
instruction, version, model/provider, action allowlist, input field allowlist,
a scoped root, a hard timeout and at most two retries. The one-field result
envelope is closed, size limited, resolves declared references against SOL‑02,
and never becomes an executable command or a whole-passport write. The
screenwriter, dialogue writer, animator, sound designer, and six independent
critics participate in the stub demonstration; none pretends to generate a
production asset. Model calls contain scoped inputs, explicitly declared and
allowed dependent outputs, and structural repair codes, not a full passport,
conversation history or decisions.

A single versioned checkpoint per authorized tenant/project holds accepted
passport, derived world/time, approvals, owned results and dependencies. For
each step the cache key includes this tenant/project namespace, scope, declared
inputs and producer fingerprints, role instruction/version/schema, exact
provider and model. Editing only music invalidates its critic, not geometry.
A completed step survives process restart. A missing completion consumes the
attempt; an ambiguous live attempt is blocked instead of automatically repeated.
Stub repairs are limited to three attempts total, including prior starts.
Stale/same-version edits are rejected, and an exclusive project lease prevents
overlapping commits. Partial outputs are preserved after an independent branch
fails. Cancellation is a revision-scoped marker, checked while an adapter runs
and again before committing. A cancelled adapter cannot persist late output.

Technical logs store timestamps/durations, provider/model, dependencies, hashes,
attempts and controlled statuses/errors; tokens only when the provider reports
both counts. There is no per-call money estimate, rate table or budget. Fixtures
record no tokens by default. Limits bound calls, context, concurrency,
attempts, project size and run time.

## Trusted-live config

Standard PR jobs run deterministic fixtures and a mock HTTP transport, without
trusted provider access. The optional GitHub workflow-dispatch job is gated on
the repository's reviewed default ref, explicit enable flag and a designated
`sol06-live` environment with reviewer approval. Configure its dedicated
nonproduction `SOL06_TEST_CLAUDEHUB_KEY`, two distinct exact public IDs
`SOL06_MODEL_A`/`SOL06_MODEL_B` and opt-in `SOL06_LIVE_ENABLED`.
It makes at most two small synthetic calls. Missing configuration reports
`not_run`, never simulates success or silently changes models.

Limitations: single shared Linux volume/flock and bounded manifest, no
distributed broker/lease, no automated live replay, no rendering or
production queue enrollment. Timeouts require a cooperative I/O adapter; if
one fails to stop the worker refuses to start new calls. Stage specifications
and production assets remain for SOL-07–10. All demonstrations/tests run in
GitHub Actions.

## PR #652 review revision

- The SOL-02 compiler provides committed pre-action and required terminal state;
  its resolved timeline provides sound-event frame, time, source position and
  optional surface material. Optional `material` on a cue overrides the source
  object material. Missing material and unsupported wearable socket transforms
  are explicitly null, not inferred. Absolute cues are never silently moved as
  action-relative cues; malformed, missing or out-of-range anchors are rejected.
  The evidence is from the SOL-02 contract, not measured renderer contacts.
- The model receives only the owned scope, canonical facts relevant to the role,
  explicitly allowed supplemental evidence, and visible dependency results.
  Caller overrides cannot replace geometry, motion, scene boundaries, dialogue,
  or canonical sound information. The operation ID combines the stable role/step
  address and actual request (prompt, schema, provider, model and payload).
  Cache keys additionally include declared dependency versions for invalidation.
- Retention evicts only unpinned least-recently-used revisions under the existing
  150-result and 5 MB limits. It retains active result heads and their transitive
  dependencies, pins dependencies of unresolved calls, and reserves space for in-flight work before dispatch. A trusted
  approvals snapshot can pass `retained_result_keys` (cache keys from the
  journal) as the exhaustive approval pin list. When omitted, existing pins
  remain. To release pins, submit a new revision with an explicit updated list.
  Too much protected data fails closed; old journal rows, not durable operations,
  may roll out on byte pressure.
- A live call that was interrupted, timed out, or may have reached the provider
  blocks the same operation across revisions. An authorized host can call
  `resolve_operation` with `abandon` or `confirmed_not_completed` after
  independent reconciliation. Confirmation does not restore used attempts. A separately opted-in host can
  allow reconciled live attempts; each transport invocation still makes exactly
  one request, and the two-model CI probe continues to allow zero retries.
  No automatic resend, provider lookup, or UI is implemented. Version-1
  unresolved provider records are conservatively guarded, not reinterpreted.
- Real-model check: the dedicated workflow is absent on repository `main`
  during the stacked review, so no approved default-branch dispatch is available.
  Requires reviewed workflow on the trusted default branch (or explicit equivalent
  trusted workflow), protected `sol06-live` environment, test-only credential,
  explicit two different model IDs and opt-in. PR jobs run without provider
  secrets. Offline transport doubles are not real model evidence.

## SOL-06.2: provider recovery before dispatch

The journal records the request outcome independently of workflow status:
`not_sent`, `unknown`, `confirmed_error`, or `succeeded`.
`ProviderUnavailable` is reserved for an authoritative, transient pre-dispatch failure.
A new run (same or new project revision) can retry that exact unchanged operation
without manual reconciliation while its original attempt budget remains. Each
failed preflight still consumes an attempt, and it never causes an in-run resend.
Do not use this exception for timeouts after dispatch. For a permanent local
configuration failure use a different explicit not-sent error. Unknown live
outcomes still require operator reconciliation before any resend; a completed
failure is terminal, and success is cached. Existing stub repair behavior remains.

Two real models are a separate integration test, **not run by this PR**; use only
the reviewed default-branch workflow with the protected `sol06-live` environment,
test-only credentials and two different explicit model IDs. The Actions recovery
proof here uses separate processes and synthetic adapters only.
