# PlanetaHost ServGo + Booking release contract (draft, OFF)

This is a **migration snapshot and read-only validation only**, not CD activation.
The manual-only workflow runs offline fixtures; it never invokes SSH, Docker or production.
The separate local preflight on the pinned new host uses read-only Docker metadata queries.
No credential, host fallback, application or production change is introduced. Existing legacy deployment workflows must remain
disabled until a separate reviewed implementation and target verification are complete.

## Source and scope

- Single target: `62.173.154.194`, Compose project `planeta-servgo-prod`, canonical
  Compose file `/root/migration-20270101/staging/servgo-prod-candidate/compose.yaml`.
- Immutable source base `042b1e76e0c43e5f9e66850fb8c2d11413daaacc` of Ai_growth_os.
  Booking is the embedded `services/booking_bot` module, not an independent old-host
  SCP deployment. Separate BookingBot repository remains independently testable, but
  must not introduce a second writer/deployment path.
- PR #725 exact media proxy server-file overlay is the reviewed migration overlay.
  PR #726 is still a **draft**; its exact three runtime pilot files were used only in
  the live Booking-bot child image. No merge or general promotion is implied.
  Booking API and Promo remain the prior #725 media image; Growth remains exact base.
- Current Booking-bot image ID:
  `sha256:0435e9536c42467eb42f63aedb9f5908f1f9db8ac0879157183ab65a767099d0`
  (tag `planeta-booking:pr725-media-pilot-78bc588`, tag is documentation, not identity).
  Growth tag likewise `servgo-source:042b1e76e0c43e5f9e66850fb8c2d11413daaacc`;
  all five exact current image IDs are now independently observed on Planeta and pinned
  in the contract (never inferred from tags), including Growth Telegram host networking.
- Exact application scope: booking-api (loopback 8000), booking-bot (host-network
  loopback 8080, blog/media and one poller), growth-api (8091), growth-telegram
  (separate poller), promo (18080). Shared env Growth gateway is true, but the
  **effective Booking-bot override must be false**. Effective container env must
  be observed rather than trusting the shared env.
- Protected data services growth-db, booking-db (separate PG16), booking-redis
  (Redis7), and legacy-web (legacy-only, stopped). No data service recreation,
  schema migration, volume replacement or legacy-web activation. GID, Tech,
  Dating, Mishkin and old EUNOIA domain remain outside scope.

## Offline verification

1. Obtain a deliberately redacted projection with only the fields in
   `planeta-compose-proof.example.json`: project/file/target, service names,
   profile, actual network mode, actual loopback port, local immutable current
   image IDs, protected-service state, and the two effective boolean values.
   Inspect actual Compose and container metadata locally on the authorized host.
   **Never export raw `docker compose config`, `docker inspect`, .env, tokens, credentials,
   or logs**; the strict checker rejects extra fields. The sample is the observed redacted baseline; replace only with independently checked
   metadata and reviewed contract update on later image changes. The release plan example
   has placeholders and deliberately fails until the candidate/source hashes are supplied. The poller network
   mode is recorded, not assumed; HTTP service host-network requirements are fixed.
2. Build the proposed source artifact from the exact immutable base plus only
   the service's pinned overlay files; record immutable image ID and SHA256 of
   source archive. Record independently observed current rollback image ID.
   No unreviewed replacement of the #726 pilot on other services.
3. Copy the two example JSON files to local working files and run (offline):
```sh
python3 -B deploy/planeta/planeta_servgo_release_guard.py \
  --plan /path/to/redacted-release-plan.json \
  --compose-proof /path/to/redacted-compose-proof.json
```
   Optional additional check, one selected service at a time: add
   `--artifact-service booking-bot --source-archive /path/to/reviewed-source.tar.gz
   --source-root /absolute/path/to/extracted-reviewed-source`.
   This compares artifact bytes and each pinned overlay Git blob but does not
   prove the complete archive↔image build provenance; that remains a separate
   release review. No extraction or commands are run. The checker accepts only
   dry-run, refuses old/fallback targets, unknown apps, data mutation, tags,
   stale rollback images, pilot drift, false shared gateway or true effective
   Booking-bot gateway. It is not a source of production authority.
4. Offline fixtures:
```sh
python3 -B deploy/planeta/test_planeta_servgo_release_guard.py -v
```

## Target-local read-only preflight

On the pinned Planeta server, under separately authorized operator access, use a single-service redacted release plan and exact source artifact:
```sh
python3 -B deploy/planeta/planeta_servgo_local_preflight.py \
  --plan /absolute/path/redacted-plan.json \
  --source-archive /absolute/path/reviewed-source.tar.gz \
  --source-root /absolute/path/verified-extracted-source
```
It verifies the local ED25519 host public key, exact Compose project/file and active container identities, current immutable image IDs, observed loopback binds, protected data/legacy states and gateway flags. It then checks the candidate image is locally present by immutable ID and verifies archive and overlay hashes. It never runs SSH, writes Docker state or executes any proposed apply command. Full archive↔image reproducibility, backup/schema compatibility and external acceptance still require a separate gate.

Manual workflow `planeta-servgo-dryrun.yml` runs offline fixtures only. It is deliberately `workflow_dispatch` only and does not contact the target. GitHub may require the workflow to exist on the default branch before dispatch; do not merge solely to run it. Run the same fixture entrypoint locally:
```sh
python3 -B -m unittest discover -s deploy/planeta -p 'test_planeta_servgo*.py' -v
```

## Future implementation gate (NOT part of this draft)

Keep old CD disabled. A separate implementation must use a newly restricted,
pinned-host deployment identity; no root password or shared old credentials.
It must enforce target allowlist with no fallback; server-side single lock across
repos; verified source-archive↔image provenance; preflight on exact current
Compose project and image IDs; authenticated backups and a reviewed DB-compatibility
check (no migration/recreate in same app release); one service at a time, exact
profile, app-only/no-deps, no duplicate Telegram pollers; HTTP loopback and
external UI checks; preserve current effective environment and mounts; explicit
rollback to observed immutable image with no new writes/replayed notifications.
Use bounded manual dry-run first and review the resulting artifacts before any
separately authorized production activation. Do not enable push/workflow_run until
the full new target contract and rollback are independently proven.

This contract is a pinned snapshot: later source or current image changes need a
reviewed contract update and offline tests. Do not accept arbitrary new refs or
silently replace the exact pilot behavior.
