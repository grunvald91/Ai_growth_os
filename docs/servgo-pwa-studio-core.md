# Studio adoption of canonical PWA Core

Depends on BookingBot PR #209 providing /pwa-core.js at https://servgo.ru. Deploy the canonical asset before this PR; do not merge until the dependency is green and deployed. The asset is not copied into Growth or its BookingBot mirror.

The existing GrowthDesignMiddleware adds missing metadata and the canonical script to rendered Studio documents on the canonical HTTPS gateway only, after the Classic/V4 rendering step. Exact standalone chat/team documents retain their layouts. No changes to SSO ticket handlers, API routes, protected files, OAuth callback handlers, or private-data caching policy. Team CSP permits only same-origin manifest/worker in addition to its prior rules. No inline script or CSP wildcard added.

This is source integration, not proof of device behavior. Review authenticated Studio routes, browser console, CSP, legacy host compatibility and live asset delivery after coordinated rollout. Existing metadata is preserved; conflicting manifests are not silently replaced.
