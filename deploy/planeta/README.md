# PlanetaHost ServGo + Booking release contract (draft, OFF)

## Current live inventory (2027-01-02 manual cutover)

**Authoritative observed production inventory:** `planeta-servgo-live-contract.json`. Growth API alone now runs manifest `sha256:9981fc110a398825dd6976e82ad75e17cffb68bb2e91c8523f5ad12e6e52dc6b`, with the exact reviewed corrected Growth source and four Compose files (base, video, promo, Growth API override). Its previous image `sha256:16d1f7064ecaa3036e26406f3b25401cc3539604dda870bcfa84e53f74529d60` remains available as historical rollback; Growth Telegram and the whiteboard-only video worker still use that image and retain original container IDs. Booking API/bot, Promo and data/legacy services remain unchanged. The separate exact manual release completed, owner-key encrypted backup was authenticated, schema/data checks matched, health 200. See private receipt `grunvald91/mnebyvpn-backups@b54f8a7c9326673b54ded434cfd2b2a19b7fab43:receipts/PLANETA-GROWTH-API-CUTOVER-20270102.json`.

The old `planeta-servgo-release-contract.json`, sample plan/proof, signed gate fixtures and held candidate cutover draft are retained **historical pre-manual-release offline fixtures**, not a live inventory or a valid new deployment authorization. Their old Growth image/rollback assumptions intentionally fail against the new live API. The new live contract is read-only evidence, not wired to an apply command; the automatic CD controls remain OFF. The label `production-eligible=false` belonged to the held build, and the owner separately authorized this exact manual one-shot release only. Do not reuse that consumed approval, receiver key, or historical checkpoint for any new release. Do not redeploy the old image to “match” historical fixtures.

Next minimal CD step: explicitly review the current inventory and exact source provenance (including the two PR729 runtime migration blobs); rebase the existing offline proof/contract and fixed single-app executor to this observed state; keep protected services and overlays intact; validate new checkpoint/schema/rollback evidence on current data, use one bounded transport/operation approval if needed, then enable only the reviewed exact workflow. No generic worker, broad remote credential, automatic unreviewed build/deploy or schema migration. No deployment is enabled by this documentation update.

This is a **migration snapshot, source-verified candidate build plan, and inert deployment rehearsal**, not CD activation.
PR CI runs offline fixtures and verifies complete pinned Git source trees using disposable checkouts. No production access, deployment, image publication or paid provider calls. The optional manual disposable build is not a production candidate until separate dependency review. The separate local preflight on the pinned new host uses read-only Docker metadata queries.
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
  Booking API remains the prior #725 media image; Growth remains exact base. Promo was independently restored using reviewed PR730 story overlay and is protected at exact current image and runtime overlay; generic CD must refuse promo selection until its separate reproducible source patch recipe is proven.
- Current Booking-bot image ID:
  `sha256:0435e9536c42467eb42f63aedb9f5908f1f9db8ac0879157183ab65a767099d0`
  (tag `planeta-booking:pr725-media-pilot-78bc588`, tag is documentation, not identity).
  Growth tag likewise `servgo-source:042b1e76e0c43e5f9e66850fb8c2d11413daaacc`;
  all six exact current image IDs are now independently observed on Planeta and pinned
  in the contract (never inferred from tags), including Growth Telegram host networking.
- Exact application scope: booking-api (loopback 8000), booking-bot (host-network
  loopback 8080, blog/media and one poller), growth-api (8091), growth-telegram
  (separate poller), promo (18080), growth-video-worker (whiteboard-only). The video worker is a reviewed runtime overlay, not the generic growth-team-worker. Preserve its exact host networking, restart unless-stopped, command digest and products volume. Never enable the general worker. Shared env Growth gateway is true, but the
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
It verifies the local ED25519 host public key, exact Compose project/file and active container identities, current immutable image IDs, observed loopback binds, protected data/legacy states and gateway flags. It then checks the candidate image is locally present by immutable ID and verifies archive and overlay hashes. It never runs SSH, writes Docker state or executes any proposed apply command. Complete source artifact verification is now available below. Full registry/dependency reproducibility, backup/schema compatibility and external acceptance still require separate review.

Workflow `planeta-servgo-dryrun.yml` runs offline fixtures and source-provenance on PR changes, and has optional explicitly selected manual disposable build. It never contacts the target. GitHub may require manual workflow to exist on the default branch before dispatch; do not merge solely to run it. Run the same fixtures locally:
```sh
python3 -B -m unittest discover -s deploy/planeta -p 'test_planeta_servgo*.py' -v
```

## Full source artifact and app-source-only build

`planeta_servgo_artifact.py` builds a deterministic archive from exact immutable Git blobs, not a working tree, and verifies every regular path, Git blob, mode and SHA-256 against the trusted base+allowed overlay inventory. Unsafe paths, symlinks, unreviewed entries, tampering and extra members fail closed. It extracts only into a new local disposable directory. `planeta_servgo_build.py` then checks the exact reviewed recipe and binds the archive/manifest/recipe/source base to image labels. The Booking staging Dockerfile is now source-controlled at its observed SHA256 d2d247629935307574684552263811c002b40d331bba0386714e39730dc3bd96, with context services/booking_bot; Growth uses the reviewed base Dockerfile. The optional local image build is restricted to a GitHub-hosted disposable runner, never pushes or runs a service, and returns a local immutable image-ID receipt. It remains **nonproduction**, because canonical registry manifest digests and APT/Python dependency artifacts are not reviewed/locked. Local base-image identity or layer prefix is not a registry digest proof. See image-build-provenance.json.

Verified actual pinned-tree run 53289520942: Growth/video 1556 files; Booking media 1556; Booking pilot 1557. No image publication or actual build was performed by PR CI. The current live migration images lack build provenance labels; no claim of byte-identical rebuild.

## Actual isolated locked candidate builds (production still OFF)

The explicitly authorized disposable workflow `planeta-disposable-candidate-build.yml` ran 53293267498 and 53293760844. Both built Growth base/whiteboard, Booking media and Booking pilot images with network-none Docker build and verified local `docker save` configuration digests. All exports stayed on the ephemeral runner and were deleted; this repository is public, so **no binary artifact upload, registry publication or production deployment**. The nonsecret receipt manifests record actual immutable image IDs/export hashes; image IDs differ between rebuilds, so no byte-identical image claim.

Official Docker Hub index→linux/amd64 manifest→config digests are pinned in registry-manifests.lock.json. The exact 71 Growth and 67 Booking wheel hashes were resolved from official PyPI then redownloaded with require-hashes/no-deps; 245 exact signed Debian package archive hashes were redownloaded and the signed 20270101T000000Z snapshot metadata matched all 245. NPM lock 244 entries and frontend dist hash repeated with network-none build. See dependency-locks and disposable-build-receipt files. The snapshot metadata verification is not a binary artifact retention claim; packages may be recovered by the exact snapshot, and future retrieval must reverify every archive hash.

Actual synthetic Booking media→pilot→media startup and schema parity passed on a network-none PostgreSQL namespace, no Telegram polling. Growth fresh Alembic chain is **blocked** by existing historical migration defect: 0001 imports mutable current ORM metadata and 0002 tries to add already present experiments.experiment_key. Do not stamp head or skip migrations on production; separate reviewed migration correction required. No production database or actual production rollback image was used. These receipts do not establish production eligibility.

## Evidence-first transaction and rollback dry-run

`planeta_servgo_transaction.py` models one selected application release only. It validates exact current/rollback and candidate IDs, full source/image evidence, a fresh authenticated consistent encrypted backup of both PG databases, Booking Redis and products, verified private offsite copy and owner-key recoverability, and a disposable clone restore. The clone must use the same exact database image IDs and reproduce the current schema-only fingerprints both before and after candidate and rollback startup. No external effects, no queued paid job invocation, no migrations, no data restore as automatic app rollback. The recorded schema observation is read-only and does **not** substitute for a fresh backup or clone rehearsal.

The inert output gives exact selected service/profile, reviewed service-only image override and no-deps/no-build/no-pull Compose argv, all other service identities to preserve, bounded health and rollback steps. It never executes commands, changes images, creates a principal, or enables production. For real reviewed evidence it also requires matching immutable source archive, source manifest and image receipt; unlocked app-source-only build evidence stays blocked. A complete synthetic fixture is explicitly marked SYNTHETIC_REHEARSAL_READY and never activates production.

## Future implementation gate (NOT part of this draft)

Keep old CD disabled. A separate implementation must use a newly restricted,
pinned-host deployment identity; no root password or shared old credentials.
Use a one-time expiring SSH identity with a root-owned forced command accepting only an exact reviewed release ticket; no shell, no agent/port forwarding, no Docker socket, no persistent broad key or shared legacy password. The wrapper validates ticket expiry, candidate/rollback digests, target host pin, selected service and evidence before taking the host lock. This credential and wrapper are a design only, not installed. It must enforce target allowlist with no fallback; server-side single lock across
repos (root-owned /run/lock/planeta-cd-host.lock, agreed with Flight; held across backup, schema, app-only apply, health and rollback); verified source-archive↔image provenance; preflight on exact current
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

## Corrected Growth source-only rehearsal (PR729, still draft)

Actual run 53298012990 independently validated the exact PR729 runtime delta against the original production source contract: only the two historical migration runtime blobs entered the corrected artifact, with review-only fixture/workflow changes excluded. Corrected artifact SHA256 6e3489fdbcbb2cab36335cfc1c0abc9d880947c96cb820e8a5113081efb31694, manifest ab9c150a19e69fdf66f0ae2a666bb44b5ec407fbc55f303e03cb1e1a6ff48c73, 1557 complete Git-verified files. Both original baseline and corrected Growth candidates were built network-none from the exact previously locked dependency artifacts; signed Debian snapshot again matched all 245 package hashes. Local image export/config digests verified; no binary upload, registry publication or production access.

The corrected candidate initialized a fresh synthetic PostgreSQL database in a network-none namespace to Alembic head0021 with the independently verified PR729 schema digest ae001e52164eeb0107b0d56d3d05551d04ceeabaeb854ee9be4b4dfb38d7c5fb. Both corrected API startup/health200 and original baseline candidate startup/health200 during synthetic app rollback left the schema unchanged. No worker or poller started. This is **not** the exact actual production rollback image or live database and does not grant deployment authority. Production contract source pin and video-worker safeguards remain unchanged. See corrected-growth-receipt-53298012990.json. The one-time corrected build gate is removed.

## Signed restrictive CD dry-run prototype

The source-controlled `planeta_servgo_signed_gate.py` implements an actual Ed25519-signed, bounded-expiry single-service ticket gate, exact immutable release/evidence bindings, synthetic exclusive lock and durable one-time nonce/replay refusal, with actual cryptographic and success/rollback fixtures. It refuses the pinned production host, accepts synthetic-only evidence, and cannot execute deployment commands or create live credentials. See `signed-cd-gate-and-acceptance.md` for exact checkpoint/restore evidence and a separate no-broad-sudo, forced unprivileged gateway and root peer-credential-checked local broker installation plan. No production wrapper is installed by this draft.

## Live promo protection and held transfer v2 (2027-01-02)

Promo remains in the six-service observed inventory but is excluded from the five generic release-eligible services. The exact live image, original PR725 base, reviewed PR730 patch, private GitHub receipt and Compose overlay hash/blob are pinned. Local metadata collectors include the third Compose overlay, check promo image, restart and pull_policy never, and preserve exact existing Compose config-file labels for every service. No generic old-media promo rebuild is accepted. The separately reviewed promo recovery remains protected, not reproduced by this generic branch.

The one authorized held Growth build succeeded, but connection interruption followed by v1 nonce refusal prevented delivery (run53303271439); no archive or live change. See held-growth-transfer-v2.md for the dormant chunk protocol and explicit new approval requirements. No marker is present.
