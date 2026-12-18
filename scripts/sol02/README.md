# SOL-02 · Versioned 3D world contract

This isolated module builds on the accepted [SOL-01 probe](../sol01/README.md)
and its Node version, coordinate scale/orientation (X/Z ground, Y up), portrait
resolution and frame-index sampling. It does not change the SOL-01 renderer,
the production whiteboard pipeline, queues, UI, jobs or provider adapters.
The output is validated project data, not a rendered or voiced video.

## Contract v1

One JSON document defines one project; its version must be explicit. The world
contains all objects; cameras, actors, voices and effects reference stable
IDs. IDs are unique project-wide. A shot cannot create, replace or reset an
object. A seat's position is relative to its assembly and a wearable's
position is local to the identified actor socket. Positions are bounded metre
coordinates; sizes are positive metre dimensions. Renderer-grade geometry,
local-to-world skeletal transforms and collision/contact solving are out of
scope. A camera may be fixed or follow an actor by an offset; focus can target
the object's center or a symbolic actor landmark.

All tracks use an integer frame counter at the project's FPS; intervals are
half-open `[start,end)`. A shot cut never commits or resets state. When several
actions share a boundary, earlier actions finish first; new actions read the
same committed snapshot. Overlapping read/write or write/write access to the
same object channel is forbidden. Different actions on distinct channels can
overlap. Open gates are required for pass/board/unboard and cannot be changed
while those actions are using them. Seats have one occupant. Ground and seated
poses are distinct; reaching a seat and a driver's presence at ignition are
checked. Positions interpolate for move/pass; there is no physical simulation
of limbs, door swing or collisions yet. Discrete seat and gate state changes
commit at the action's end; poses set when their action starts and persist
until another action changes them. Frame queries do not mutate the project,
so sampling is deterministic even when seeking backwards.

Speech intervals are **planned** only; voice IDs are logical placeholders,
not providers or filenames. Sound uses local asset IDs, never paths or URLs.
Cues start at an absolute frame or an action's start/end; changing that
action moves its anchored cues. Audio is not generated. Footfalls and fades
in the fixture are timing intentions, not measured contacts or a sound mix.

## Independent outputs

Five roles can emit separate JSON envelopes: `world`, `staging`, `camera`,
`dialogue`, `sound`. Each envelope has `version`, `role`, `project`,
`revision` and that role's `payload`. Share the same approved project/revision
and relevant ID roster. `jsonSchema(role)` exports the exact allowed JSON
shape; `assembleProject(header, fragments)` refuses stale, duplicate or wrong
roles, then validates the whole graph. Agents cannot replace another role's
fields through their payload. These are boundaries for a later trusted caller,
not authentication or a role scheduler. No model is called in SOL-02.

`parseProject(json)` accepts at most 1 MiB; `compileProject(data)` checks the
same closed shape on already parsed JSON data, ID types/references, intervals,
channel conflicts and action prerequisites. Structural schemas are not a
substitute for the compiler's cross-track checks. Limits: 60 s / 3,600 frames,
1–60 fps, viewport ≤1,920 per side and ≤2,073,600 pixels. Track/geometry limits
are in the schema. `ContractError` exposes a stable `code` and JSON-style
`path`; it doesn't echo arbitrary field names or prompt contents.

To extend the action library, add one **trusted code** entry in
`actions.mjs`: closed fields, typed references, channel claims, precondition
and deterministic state effect/sampler. Add a positive and a negative test.
The allowed action schema uses that registry; there is no generic model
command, URL, code or arbitrary state patch operation. New semantics that
break old documents require a contract version change.

## GitHub Actions

The **ServGo SOL-02 project contract** workflow checks out the exact PR head on
Ubuntu 22.04 and runs with pinned Node 22.16.0 and zero npm dependencies:
`node --test --test-reporter=spec tests.mjs`, then `node evidence.mjs` from
`scripts/sol02`. Synthetic **not-today** follows all six story beats; synthetic
**backstage** has no vehicle and overlaps two actors across a camera cut. The
artifact contains test results, JSON Schemas, representative timeline frames,
fixture hashes, source SHA, one-run compile/sample timings and Node max RSS.
Timings are runner-side contract evaluation only, not rendering or VPS
performance. No SOL-03 video, real models, speech or external providers involved.
