# Production deploy of AI Growth OS

`.github/workflows/deploy-growth.yml` (manual, `workflow_dispatch`) runs the tests, then streams
the tested commit (`git archive` of `app/`, `alembic/versions/`, `pyproject.toml`, `products/`)
over a restricted SSH key. The server builds an image from the configured base image and
recreates `api`, `worker` and `telegram`. A failed health check restores the previous set.

The repository is private, so the server never downloads sources and holds no GitHub token.

## One-time server setup (root)

```sh
install -d -m 700 /opt/ai_growth_os/deploy
install -m 700 deploy_growth.py ssh-deploy-entry.sh /opt/ai_growth_os/deploy/
cp deploy.example.json /opt/ai_growth_os/deploy/deploy.json   # then edit it
```

- `base_image`: an image built from this repository's `Dockerfile` that matches production's
  dependencies and Alembic migrations. A commit whose dependencies the image does not satisfy, or
  that adds/removes a migration, is refused: build a new base image, apply the migration, update
  `base_image`.
- `overlay_env`: non-secret flags only. Secrets stay in `/opt/ai_growth_os/.env`.

Generate a dedicated key pair and add the public key to `/root/.ssh/authorized_keys` as a
forced command, so it can only deploy or roll back:

```
command="/opt/ai_growth_os/deploy/ssh-deploy-entry.sh",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA... github-deploy
```

## GitHub settings

- Secret `DEPLOY_SSH_KEY`: the private key above.
- Secret `DEPLOY_KNOWN_HOSTS`: output of `ssh-keyscan <host>`, checked by hand.
- Variable `DEPLOY_HOST`: the server address.
- Environment `production` with the owner as required reviewer.

Until the key is set up, the workflow falls back to the existing `SERVER_SSH_PASSWORD` secret
(host `vars.DEPLOY_HOST`, default `155.212.162.47`). It then trusts only the pinned server host key
and refuses to deploy if the running container has files that are not in the commit's history.
The key remains the preferred setup: it can only deploy or roll back.

## By hand

```sh
git archive --format=tar.gz <sha> app alembic/versions pyproject.toml products \
  | ssh root@<host> python3 /opt/ai_growth_os/deploy/deploy_growth.py deploy <sha>
ssh root@<host> python3 /opt/ai_growth_os/deploy/deploy_growth.py rollback
```

The deploy refuses to start while agent tasks are running, so they are not cut off.

## Changing the deploy script itself

The workflow runs the script that is *installed* on the server, not the one in the commit. After a change to
`deploy_growth.py` run the workflow once with `prepare=true`: it checks the database revision, builds the base
image if migrations were added, applies them, and installs the commit's `deploy_growth.py` (old copy kept as
`.bak.<time>`). Later deploys use the new script. (Found 23.10.2026: the ServGo sign-in secrets reached `.env`
but not the containers until the script with the `${SERVGO_...}` references was installed.)


## Booking MCP staged rollout

The top-level `booking_mcp_mode` is disabled by default (including old deploy.json files).
Only the API container receives the socket directory and required secret references when
staged or enabled. The worker and Telegram services remain on REST without MCP credentials.
Modes: disabled (REST), staged (socket mounted, REST), read (MCP reads), prepare (MCP
previews and trusted approvals), native (native tool calling). Do not advance the mode until
the corresponding live checks pass. The directory must exist before Compose starts; it is
not created by Compose. Keep both keys in the existing server .env, never in overlay_env.
The host-side deploy script must be updated using the existing preparation workflow before
this configuration is effective. Do not select staged mode until the host service, directory
ownership and API container identity have been verified.


The explicit server command `python3 /opt/ai_growth_os/deploy/deploy_growth.py provision-booking-mcp`
creates the two independent signing/approval keys in the existing .env and a root-only
`/opt/ai_growth_os/deploy/booking_mcp.env` handoff. It never logs key values or silently
rotates a nonempty key. Run only on the server after installing the reviewed script;
the normal deploy command does not create these credentials or enable MCP.


The existing manual `prepare=true` path supports the reviewed Booking MCP dependency
set (mcp==2.3.0, httpx2>=2,<3, PyJWT>=2.10,<3). It constrains the install to the release
manifest, runs pip check and validates the resulting image before changing deploy.json.
A dependency-only image receives a distinct tag even when the schema revision is
unchanged. No migration or MCP activation is authorized just by adding these packages.


### Read-mode production transition

After the authorized BookingBot live MCP smoke passes, use the protected
[Booking MCP read mode](../../.github/workflows/booking-mcp-read-mode.yml)
workflow on main with target `read` and `apply=true`. With `apply=false` it
tests the proposed read transport against the current image and changes nothing.
The workflow is serialized with the normal Growth production deploy. It uses
the existing pinned root SSH channel (no new secret), configured voice-smoke
owner and existing unique company link.

The transition verifies the effective Compose configuration and all three
running containers before deriving the current mode. An absent, disabled or
stale saved mode can be reconciled only from verified staged/read runtime.
It preserves the running image, source release and all original Compose
layers, adding only a one-flag override under the active release. The resolved
configuration, including secret values, stays in memory on the host and is
never logged or saved to an override. Only the API container is recreated;
worker/Telegram are not recreated. The installed normal deploy helper must
also generate the desired mode correctly before any change. All three read adapters (services,
contacts, visit list) must work before and after the change, without
printing data or running a model. Only then is deploy.json updated, so the
next normal deployment preserves read mode. Preparation and native tools
remain disabled. On failure it restores the prior Compose set; an explicit
target `staged`, `apply=true` returns to REST reads.

An abrupt machine/runner failure during recreation cannot be treated as a
successful rollout: verify the API's actual settings and active Compose
overlay against deploy.json before attempting further deployment. An
unverified runtime/Compose mismatch or unsupported saved mode is refused rather
than silently overwritten. A legacy saved-mode mismatch can be repaired only
after the complete verified preflight/postflight sequence.


### Production diagnostic audit

The Booking MCP read-mode workflow now runs a read-only audit on reviewed main
changes to the cutover script or workflow. The manual target `audit` is also
available (always `apply=false`). It checks saved configuration, actual Compose
layout and settings, application settings for each container independently,
socket permissions, installed deploy generator, Compose hash, owner scope,
all three read adapters and API health. No temporary overrides, restarts or
configuration edits occur during audit. It reports known error categories,
reviewed function names and line numbers rather than exception messages or
private values. An audit failure does not imply a failed deployment and an
audit success does not prove exact rollback reproduction; the explicit mode
cutover still has its own write and rollback gates.


The production audit recognizes staged, read, prepare and native as distinct
configurations. For an active prepare/native deployment it verifies the saved
mode and the installed generator without proposing a downgrade, runs the
three read adapters using the actual mode, and checks the native dispatcher
tool catalogue when applicable. It resolves a running profiled service
(e.g. Telegram) using its own Compose labels and validates its service hash.
The staged/read mutation path still refuses advanced modes. The audit makes
no paid model calls, no booking changes and does not prove speech recognition,
live provider tool-call compatibility or the approval UI end-to-end.
