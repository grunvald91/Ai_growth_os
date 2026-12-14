# ServGo Promo Premium × Scroll Craft

## Brief — self-authored under approved creative direction

The user approved using Scroll Craft for a premium ServGo promo presentation, with the original 10-second voice-booking advertisement embedded and playable with sound. The following specific composition decisions are authored for this iteration, not user quotations.

- Audience: owners and administrators of service businesses.
- Vibe: calm, dimensional, confident, technological; retain the ServGo Soft palette and Onest typography.
- Journey: introduction → voice booking → AI marketing → client and team management → client-base calculator → offer and connection.
- Energy: a restrained opening, one pronounced voice-to-booking peak, quieter practical sections, direct connection CTA.
- Remembered moment: a spoken appointment command becomes a structured booking and occupies a calendar slot.
- Signature move: the booking trace travels from the command through the draft to the appointment as the visitor scrolls; static text makes the process understandable without motion.
- Style range: premium-minimal, not a continuous world or a generic card grid.
- Assets: the existing optimized MP4 and poster, real ServGo brand assets, labelled sample data and explanatory diagrams. No paid generation service, invented statistics or claims of autonomous confirmation.

## Page grammar

Guided product demonstration: a normal navigable marketing page with separately composed scenes. The product is explained through semantic HTML, a genuine video and a working calculator, not a fabricated live product. Unlike the upstream live-surface grammar, marketing navigation and a real connection form stay. No forced scroll hijacking, full-page video scrubbing, or hidden actionable content. The only pin is a short, noninteractive voice scene on roomy desktop viewports.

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

Brand CSS and lifecycle adapter are separate. Mount only for the main promo page and roomy, motion-enabled viewports. The native video is never a scrub clip; no muted autoplay. Use normal document flow for mobile, reduced motion and disabled JS. The source of prices, application form, calculator and attribution code remains unchanged.

## Acceptance and limitations

Run the existing PR checks and the dedicated promo browser workflow; use the uploaded scroll-frame screenshots for manual visual review. Test actual page markup from the isolated aiohttp server, Chrome, light/dark, 390/320 px, reduced motion, disabled JS, playback, calculator and form opening without submitting a lead. Browser checks block external network requests and thus use fallback fonts if Onest is not locally available. Confirm production fonts and video separately. The complete upstream doctor/shoot toolchain and upstream contrast/dead-scroll report have not been run; this project uses a dedicated regression harness, not a claim of full upstream certification. Do not merge before visual review and green CI.
