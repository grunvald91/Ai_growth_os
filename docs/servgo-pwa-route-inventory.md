# ServGo Unified PWA — P0 route inventory (phase 1)

Canonical app origin: https://servgo.ru, proposed one installed app; no runtime
changes in this phase. BookingBot is the canonical booking source; Growth
also contains a BookingBot mirror under services/booking_bot. Keep source
records distinct, reconcile the mirror before any runtime change.

## Run
From repository root: `python scripts/ci/pwa_route_inventory.py`.
The PR workflow publishes `servgo-pwa-route-inventory.json` with route declarations,
router inclusion/mount wiring, HTML template candidates and metadata, nginx
directives and counts. No production secrets, network or server startup.

## Current findings to verify against generated inventory
- BookingBot React shell has a shared root manifest and SW v4, offline snapshots
  for selected booking endpoints only (7 days, read-only, erased on logout).
- Studio entry uses same-origin /studio/sso; Growth v4, classic content and
  dispatcher have manifest metadata. Tune and team dashboard have separate
  HTML renderers with incomplete PWA metadata. Mail allows legacy subdomain
  entry; actual gateway flag and live redirects must be verified separately.
- Source paths and literal decorators are NOT final public URLs. Reconcile
  router prefixes, middleware (including GrowthDesignMiddleware), Nginx
  rewrites, and legacy aliases. Distinguish screens, public pages, callback
  redirects, APIs, protected downloads, and public static assets.
- Never cache private server HTML, auth/OAuth callbacks, or arbitrary API
  responses in the shared service worker. Existing approved booking snapshots
  remain unchanged. No writes offline.

## Completion gates
1. Read the generated inventories from BOTH repos and reconcile duplicates.
2. Resolve dynamic routes and unknown GET handlers; assign each actual public
   navigation URL its module, access/tenant role, canonical origin, metadata,
   online/offline policy and expected redirect behavior.
3. Validate rendered responses and deployed routing in a read-only smoke;
   separately exercise authenticated installed PWA on Android/iOS/desktop.
4. Only then enable a strict route compliance gate based on the reviewed
   registry. This inventory workflow is an extraction check, not that gate.

No deployment, feature flags, routing or PWA policy implementation in this PR.

## Production smoke (P0)
Canonical BookingBot workflow `servgo-pwa-production-smoke.yml` tests anonymous GET responses only: root shell, manifest, worker, icons, health, Studio login and protected routes, Mail gateway. It does not follow redirects, initiate OAuth, use credentials or send mutations. A red result is a production finding, separate from code CI. Authenticated device flows and actual gateway configuration remain unverified until separately exercised.
