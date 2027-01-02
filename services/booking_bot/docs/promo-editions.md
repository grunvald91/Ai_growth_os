# ServGo promo editions

The existing Ai_growth_os detailed home stays at https://promo.servgo.ru/. The minimalist animated presentation, «У роста есть адрес», is restored at /presentation from BookingBot PR #293 (merge a081e2d9bde9d8d174f7783b14d7d8f216e5c125) and latest trusted BookingBot main 0cc3345e5e0c16c24e86729910a00d7d3e8a7b9c. Its original responsive video scenes, posters, fonts, and chapter animation files are retained. The font OFL notice has identical wording (trailing whitespace normalized); all other imported static Git blob hashes match the source.

Both editions have native links, preserving allowlisted experiment/campaign query parameters. The story only routes to the existing detailed lead form rather than importing standalone ALTCHA endpoints absent in this monorepo; CTA opens the existing form, never auto-submits. Shared existing voice-booking video stays unchanged. New route and root switch only appear on promo.servgo.ru, and detailed canonical URL stays unchanged.

Acceptance uses isolated server and browser, blocks real writes and external connections. No DNS change, merge, deploy or production lead submission is part of the PR.
