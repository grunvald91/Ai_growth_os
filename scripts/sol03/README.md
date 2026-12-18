# SOL-03 · «Ну только не сегодня…»

Standalone portrait voxel short. No production changes, models, external art, speech synthesis,
music or effects. The AAC track is silence for compatibility. The accepted [SOL-02 contract](../sol02/README.md)
and its fixture supply IDs, transforms, state, actions, shot boundaries and the 24 fps clock.
The accepted [SOL-01 tools](../sol01/README.md) pin Three.js, Playwright, Chromium and Node.

- `story.mjs`: story-specific choreography, contacts and camera blocking over the contract.
- `geometry.mjs`, `motion.mjs`, `actor.mjs`, `sets.mjs`: reusable primitive meshes, analytical
  two-bone IK, fixed world-space foot placement, articulated actor, hinged doors, car interior
  and independent wheel axles. Give a new story its own binding from IDs to staging presets.
- `page.mjs`, `render.mjs`: one persistent scene, sampled by integer frame. Moves are computed
  from action endpoints; getting into the car bridges the contract's discrete seat transition
  with a two-step trajectory and hip/torso lowering. A cut only changes the camera. The car
  stays parked during failed ignition.
- `checks.mjs`: all-frame pose/stride/support checks; foot-clearance and open-door checks;
  fingertip-to-handle gap, seat contact, face framing and opaque-ray checks;
  identical repeated boarding pixel frame and decoded video format/keyframes checks. These are
  bounded checks for this handcrafted geometry, not a general collision or physics solver.
- `events.json`: frame-numbered foot plants, latch/handle/ignition, door closing and seat
  contacts. It is the measured basis for a later sound pass; existing SOL-02 audio cues
  are provisional and not rendered.

## Reproduce in Actions

Use **ServGo SOL-03 silent film** on the exact PR head. The workflow reuses pinned
dependencies from `scripts/sol01`, runs the inherited SOL-02 tests, then calls
`python3 measure.py` from `scripts/sol03`. SwiftShader via headless Chromium captures
360 PNG frames. FFmpeg encodes 15 seconds at 720×1280, 24 fps, H.264 + silent AAC.
Raw frames are temporary. Key PNGs and contact sheet from a successful full run are decoded
from the actual MP4 (failed runs may include source preview PNGs instead). The evidence ZIP
also contains the trace, event journal, ffprobe and the run reports. Wall time excludes
dependency installation. Linux `/proc` RSS is the sum of sampled process-tree resident
memory, potentially double-counting shared pages. Runner figures are not VPS benchmarks.

### Biomechanics review evidence

The pelvis starts from the rig's measured thigh/shin lengths and standing stance (6° knee flexion).
A continuous travel clock, stance/swing phases, fixed world-space foot anchors and a reach-aware
pelvis give distinct walking and running cycles. During run flight both soles leave the ground.
The shoulders counter the legs; running lean depends on actual speed and acceleration.
The main film still uses the original SOL-02 scenes, camera cuts and action timing.

The GitHub workflow reruns the exact pre-review commit to capture its trace. It reconstructs the
old knee angles from original hip/ankle geometry and the original bone lengths; new angles are
measured from the actual articulated joints. Comparison CSV/JSON cover every film frame, with
no reconstructed baseline angles for seating (old trace does not include pelvis heading there).
Profile videos are the main film's exact walking and running frames rendered with an
orthographic side camera, in normal speed and half speed. Automated checks also measure bone
lengths, run flight and push-off, foot drift, side-follow visibility, door/ignition/steering
contacts, watch placement and framing, and clearance during seating.
