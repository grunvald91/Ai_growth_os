# ServGo Promo Premium × Scroll Craft

## Brief — self-authored under approved creative direction

The user approved using Scroll Craft for a premium ServGo promo presentation, with the original 10-second voice-booking advertisement embedded and playable with sound. The following specific composition decisions are authored for this iteration, not user quotations.

- Audience: owners and administrators of service businesses.
- Vibe: calm, dimensional, confident, technological; retain the ServGo Soft palette and Onest typography.
- Journey: growth platform introduction → CRM-powered growth journey → AI marketing team → voice booking demonstration → client and team management → client-base calculator → offer and connection.
- Energy: a restrained opening, one pronounced product demonstration inside the broader growth-platform story, quieter practical sections, direct connection CTA.
- Remembered moment: a spoken appointment command becomes a structured booking and occupies a calendar slot.
- Signature move: the booking trace travels from the command through the draft to the appointment as the visitor scrolls; static text makes the process understandable without motion.
- Style range: premium-minimal, not a continuous world or a generic card grid.
- Assets: the existing optimized MP4 and poster, real ServGo brand assets, labelled sample data and explanatory diagrams. No paid generation service, invented statistics or claims of autonomous confirmation.

## Page grammar

Guided product demonstration: a normal navigable marketing page with separately composed scenes. The product is explained through semantic HTML, a genuine video and a working calculator, not a fabricated live product. Unlike the upstream live-surface grammar, marketing navigation and a real connection form stay. No forced scroll hijacking, full-page video scrubbing, or hidden actionable content. The only pin is the noninteractive voice scene, art-directed for mobile first and also adapted for desktop. A measured fit check accounts for the real fixed bottom dock. If the scene cannot fit a short or zoomed viewport, preserve scroll-driven progression in normal flow.

| Beat | Intended feeling | Device |
|---|---|---|
| Introduction | Recognition | Three depth planes, parallax |
| Voice | Surprise and understanding | Short pin and custom booking trace |
| Marketing | Possibility | Flow and decorative reveal |
| Operations | Clarity | Normal flow, asymmetric information |
| Calculator | Tangible value | Existing working input and calculation |
| Offer | Confidence and action | Normal flow, existing form |

Fingerprint: guided product demonstration / existing anchor navigation / layered hero / one optional pin and natural sections / real lead form / travelling booking trace. First recorded ServGo promo fingerprint; no previous Scroll Craft registry is available in this repository.

## Integration

Vendored upstream JS and CSS unchanged from commit 75d81f74e83692add18cd7a8a8e078b8a887a579; MIT license alongside. Source: https://github.com/nateherkai/scroll-craft/tree/75d81f74e83692add18cd7a8a8e078b8a887a579/plugins/nateherk-design/skills/scroll-craft

Brand CSS and lifecycle adapter are separate. Mount on the main promo page on mobile and desktop with motion enabled. Keep the engine unchanged; use a vertical rail and phase highlights on mobile, horizontal trace on desktop. The native video is never a scrub clip; no muted autoplay. Use normal document flow for reduced motion and disabled JS, and animated normal flow for a short viewport that cannot contain the board. The source of prices, application form, calculator and attribution code remains unchanged.

## Acceptance and limitations

Run the existing PR checks and the dedicated promo browser workflow; use the uploaded scroll-frame screenshots for manual visual review. Test actual page markup from the isolated aiohttp server, Chrome, light/dark, touch emulation at 390/320 px, sticky state and phase changes at five scroll positions, bounds above the fixed dock, dynamic viewport resizing, short-screen fallback, reduced motion, disabled JS, playback, calculator and form opening without submitting a lead. Browser checks block external network requests and thus use fallback fonts if Onest is not locally available. Confirm production fonts and video separately. The complete upstream doctor/shoot toolchain and upstream contrast/dead-scroll report have not been run; this project uses a dedicated regression harness, not a claim of full upstream certification. Do not merge before visual review and green CI.

## Mobile-first decision

The owner explicitly prioritized smartphones as the primary content-consumption surface. Pinning is now expected at 390 × 844 and 320 × 720, with a vertical scene and a smaller independent hero motion composition. The browser test requires these modes; no claim of actual iOS/Android device verification until tested on hardware. The poster has an explicit image/webp FileResponse because the first real route regression exposed an incorrect MIME type on the CI runner.

## Growth positioning — owner direction, 2026-12-14

ServGo is presented as a business growth platform, not as a CRM or voice booking product. CRM and booking history supply the foundation; analytics helps identify opportunities; specialist AI roles help with research, marketing strategy, content and editorial review. The objective is more customers and higher profitability, not a guaranteed outcome. The main page now introduces the conceptual CRM → analytics → AI team → promotion cycle, followed by a dedicated marketing team scene before voice booking. Keep the actual video and its mobile pin. Distinguish available workflows from unverified automation: the October roadmap describes booking analysis on request and ongoing work on regular analysis and customer reactivation. Do not promise fully autonomous end-to-end CRM-driven marketing or verified attribution. Sources: products/servgo/company-profile.json, ARCHITECTURE.md, services/booking_bot/webapp/roadmap.yaml, app/workflows/team_contracts.py. Pricing is unchanged in this PR; the canonical profile flags the combined Growth offer pricing as under review.

## Visual review of run 49364139053

Manually inspected the downloaded 43-frame archive (artifact 16796151025), especially mobile 390/320 px, desktop, dark/light, pinned states and video. The successful baseline confirms the actual pin and native video, but the mobile hero was text-heavy and the voice scene had excessive unoccupied space with its title outside the pin. The video repeated the section heading. Changes: shorten the hero, move secondary notes below the visual, make the mobile logo/diagram header compact, compact the dock, retain the scene title inside the board, enlarge the desktop scene typography and use a follow-up video heading. The marketing example now follows the weak-weekday growth scenario. Added checks for hero visual visibility above the dock, title visibility during pinning, and screenshots of growth, studio, management, calculator, offer and launch. The changed version requires fresh CI and visual acceptance; baseline images do not certify new changes. Physical device and live font validation remain outstanding.
