import {actions, groundPoses, carriedPosition} from './actions.mjs';
import {
  choice, frame, id, integer, interval, list, MAX_FRAMES, number, point, record,
  requireThat, size, tagged, text, validate,
} from './schema.mjs';

const literal = value => ({const: value});
const catalog = (tag, variants, common = {}) => tagged(...Object.entries(variants)
  .map(([value, fields]) => record({[tag]: literal(value), ...common, ...fields})));
const optional = (schema, fields) => ({...schema, properties: {...schema.properties,...fields}});
const entity = catalog('kind', {
  prop: {},
  wearable: {actor: id, socket: choice('wrist', 'head', 'torso')},
  actor: {initialPose: choice(...groundPoses)},
  assembly: {initialPower: choice('off', 'running')},
  gate: {initialOpenness: choice('open', 'closed')},
  seat: {assembly: id, gate: id},
}, {id, position: point, size});
for (const variant of entity.oneOf) {
  variant.properties.material = id;
  if(variant.properties.kind.const==='prop') variant.properties.initialHolder=id;
  if(variant.properties.kind.const==='actor') variant.properties.facing=choice(-1,1);
}
const action = catalog('type', Object.fromEntries(Object.entries(actions)
  .map(([name, def]) => [name, def.fields])), {id, ...interval});
for(const variant of action.oneOf){
  const def=actions[variant.properties.type.const];
  Object.assign(variant.properties,def.optionalFields??{});
}
const start = catalog('kind', {
  absolute: {frame},
  action: {action: id, edge: choice('start', 'end')},
});
const shot = record({id, ...interval, subject: id, focus: choice('center', 'face', 'wrist'),
  mount: catalog('kind', {fixed: {position: point}, follow: {actor: id, offset: point}}),
  fov: number(10, 100)});
const sound = optional(record({id, asset: id, source: tagged(
  record({kind: literal('global')}), record({kind: literal('object'), object: id}),
), start, duration: integer(1, MAX_FRAMES), gain: number(0, 1)}), {material: id});
const speech = record({id, ...interval, speaker: id, text: text(400)});
const speaker = catalog('kind', {narrator: {}, actor: {actor: id}}, {id, voice: id});

const roles = {
  world: record({objects: list(entity, 128, 1)}),
  staging: record({actions: list(action, 512)}),
  camera: record({shots: list(shot, 128, 1)}),
  dialogue: record({speakers: list(speaker, 32), speech: list(speech, 128)}),
  sound: record({assets: list(record({id, layer: choice('effect', 'ambience', 'music')}), 96),
    cues: list(sound, 256)}),
};
const projectSchema = record({
  version: literal(1), id, fps: integer(1, 60), frames: integer(1, MAX_FRAMES),
  viewport: record({width: integer(64, 1920), height: integer(64, 1920)}),
  ...roles,
});
const initialState = e => ({
  position: e.position,
  ...(e.kind === 'prop' && e.initialHolder ? {holder:e.initialHolder,grip:'held',grippers:[e.initialHolder],settling:false,velocity:null} : {}),
  ...(e.kind === 'actor' ? {pose: e.initialPose, seat: null} : {}),
  ...(e.kind === 'assembly' ? {power: e.initialPower} : {}),
  ...(e.kind === 'gate' ? {openness: e.initialOpenness} : {}),
  ...(e.kind === 'seat' ? {occupant: null} : {}),
});
const inRange = (x, total, path) =>
  requireThat(x.end > x.start && x.end <= total, 'INVALID_INTERVAL', path);
const over = (a, b) => a.start < b.end && b.start < a.end;
const active = (item, frame) => item.start <= frame && frame < item.end;
const MAX_INPUT_BYTES = 1_048_576;
const MAX_PIXELS = 1920 * 1080;
function register(items, path, ids) {
  return new Map(items.map((item, i) => {
    requireThat(!ids.has(item.id), 'DUPLICATE_ID', `${path}[${i}].id`);
    ids.add(item.id);
    return [item.id, item];
  }));
}
function ref(index, value, path, kind) {
  const match = index.get(value);
  requireThat(match, 'UNKNOWN_ID', path);
  requireThat(!kind || match.kind === kind, 'WRONG_OBJECT_KIND', path);
  return match;
}
const indexed = (items, path) => items.map((item, i) => ({item, path: `${path}[${i}]`}));
const cmp = (a, b) => a < b ? -1 : Number(a > b);
const timeOrder = (a, b) => a.item.start - b.item.start || cmp(a.item.id, b.item.id);

const envelope = (role, payload) => record({
  version: literal(1), role: literal(role), project: id, revision: id, payload,
});

/** Export a machine-readable exact shape for a trusted role, or the whole normalized project. */
export function jsonSchema(role) {
  requireThat(role === undefined || Object.hasOwn(roles, role), 'UNKNOWN_ROLE', '$.role');
  return {$schema: 'http://json-schema.org/draft-07/schema#',
    ...structuredClone(role === undefined ? projectSchema : envelope(role, roles[role]))};
}

/** Agents exchange plain JSON of one role. Referential and state checks run after assembly. */
export function assembleProject(header, fragments) {
  validate(record({
    version: projectSchema.properties.version, id, revision: id, fps: projectSchema.properties.fps,
    frames: projectSchema.properties.frames, viewport: projectSchema.properties.viewport,
  }), header);
  requireThat(Array.isArray(fragments) && fragments.length === Object.keys(roles).length,
    'WRONG_FRAGMENT_COUNT', '$.fragments');
  const {revision, ...project} = header;
  for (const {item, path} of indexed(fragments, '$.fragments')) {
    const role = item?.role;
    requireThat(typeof role === 'string' && Object.hasOwn(roles, role), 'UNKNOWN_ROLE', path);
    validate(envelope(role, roles[role]), item, path);
    requireThat(item.project === header.id && item.revision === revision, 'STALE_FRAGMENT', path);
    requireThat(!Object.hasOwn(project, role), 'DUPLICATE_ROLE', path);
    project[role] = item.payload;
  }
  return compileProject(project);
}

export function parseProject(json) {
  requireThat(typeof json === 'string' && Buffer.byteLength(json) <= MAX_INPUT_BYTES,
    'INPUT_SIZE', '$');
  let value;
  try { value = JSON.parse(json); }
  catch { requireThat(false, 'INVALID_JSON', '$'); }
  return compileProject(value);
}

function boundaries(stages) {
  const points = new Set([0]);
  for (const {item} of stages) {
    points.add(item.start);
    points.add(item.end);
  }
  return [...points].sort((a, b) => a - b);
}

function applySample(state, stage, frameIndex, entities, fps) {
  const {item, def, before} = stage;
  const patches = def.sample(item, before, (frameIndex - item.start) / (item.end - item.start),
    entities,fps);
  for (const [id, patch] of patches) {
    state.set(id, {...state.get(id), ...patch});
  }
}

export function compileProject(input) {
  validate(projectSchema, input);
  const p = structuredClone(input);
  const {frames, fps} = p;
  requireThat(frames <= fps * 60, 'DURATION_LIMIT', '$.frames');
  requireThat(p.viewport.width * p.viewport.height <= MAX_PIXELS,
    'VIEWPORT_LIMIT', '$.viewport');

  const ids = new Set([p.id]);
  const entities = register(p.world.objects, '$.world.objects', ids);
  const actionIndex = register(p.staging.actions, '$.staging.actions', ids);
  register(p.camera.shots, '$.camera.shots', ids);
  const speakers = register(p.dialogue.speakers, '$.dialogue.speakers', ids);
  register(p.dialogue.speech, '$.dialogue.speech', ids);
  const assets = register(p.sound.assets, '$.sound.assets', ids);
  register(p.sound.cues, '$.sound.cues', ids);

  for (const {item, path} of indexed(p.world.objects, '$.world.objects')) {
    if (item.kind === 'prop'&&item.initialHolder) ref(entities,item.initialHolder,path+'.initialHolder','actor');
    if (item.kind === 'wearable') ref(entities, item.actor, `${path}.actor`, 'actor');
    if (item.kind === 'seat') {
      ref(entities, item.assembly, `${path}.assembly`, 'assembly');
      ref(entities, item.gate, `${path}.gate`, 'gate');
    }
  }

  const shots = indexed(p.camera.shots, '$.camera.shots').sort(timeOrder);
  let clipEnd = 0;
  for (const {item, path} of shots) {
    inRange(item, frames, path);
    requireThat(item.start === clipEnd, 'SHOT_GAP_OR_OVERLAP', path);
    ref(entities, item.subject, `${path}.subject`, item.focus === 'center' ? undefined : 'actor');
    if (item.mount.kind === 'follow') {
      ref(entities, item.mount.actor, `${path}.mount.actor`, 'actor');
    }
    clipEnd = item.end;
  }
  requireThat(clipEnd === frames, 'SHOT_COVERAGE', '$.camera.shots');

  const speaking = new Set();
  for (const {item, path} of indexed(p.dialogue.speakers, '$.dialogue.speakers')) {
    if (item.kind !== 'actor') continue;
    ref(entities, item.actor, `${path}.actor`, 'actor');
    requireThat(!speaking.has(item.actor), 'DUPLICATE_ACTOR_VOICE', path);
    speaking.add(item.actor);
  }
  const speech = indexed(p.dialogue.speech, '$.dialogue.speech').sort(timeOrder);
  const speechEnd = new Map();
  for (const {item, path} of speech) {
    inRange(item, frames, path);
    ref(speakers, item.speaker, `${path}.speaker`);
    requireThat(item.text.trim().length && !/[\x00-\x1f\x7f]/u.test(item.text),
      'INVALID_SPEECH_TEXT', `${path}.text`);
    requireThat(item.start >= (speechEnd.get(item.speaker) ?? 0), 'SPEECH_OVERLAP', path);
    speechEnd.set(item.speaker, item.end);
  }

  const cues = indexed(p.sound.cues, '$.sound.cues').map(({item, path}) => {
    const asset = ref(assets, item.asset, `${path}.asset`);
    if (item.source.kind === 'object') ref(entities, item.source.object, `${path}.source.object`);
    const start = item.start.kind === 'absolute' ? item.start.frame :
      ref(actionIndex, item.start.action, `${path}.start.action`)[item.start.edge];
    const cue = {...item, start, end: start + item.duration, layer: asset.layer,
      anchor: item.start};
    inRange(cue, frames, path);
    return {item: cue};
  }).sort(timeOrder);

  const stages = indexed(p.staging.actions, '$.staging.actions').sort(timeOrder);
  const byClaim = new Map();
  for (const stage of stages) {
    const {item, path} = stage;
    const def = actions[item.type];
    stage.def = def;
    inRange(item, frames, path);
    for (const [field, kind] of Object.entries(def.refs)) {
      ref(entities, item[field], `${path}.${field}`, kind);
    }
    for (const claim of def.claims(item, {entities})) {
      const key = `${claim.object}:${claim.channel}`;
      const previous = byClaim.get(key) ?? [];
      requireThat(!previous.some(other => (claim.write || other.write) && over(item, other.item)),
        'ACTION_CONFLICT', path);
      previous.push({item, write: claim.write});
      byClaim.set(key, previous);
    }
  }

  // At a frame boundary finish actions first; all new actions see the same committed state.
  // Snapshots are for time boundaries, not camera cuts or per-frame state mutations.
  const checkpoints = [];
  let committed = new Map(p.world.objects.map(e => [e.id, initialState(e)]));
  for (const f of boundaries(stages)) {
    committed = new Map(committed);
    for (const stage of stages.filter(a => a.item.end === f)) {
      applySample(committed, stage, f, entities,fps);
    }
    for (const stage of stages.filter(a => a.item.start === f)) {
      stage.before = committed;
      stage.def.check?.(stage.item, {state: committed, entities, path: stage.path,fps});
    }
    checkpoints.push({f, committed, running: stages.filter(s => active(s.item, f))});
  }

  function frameAt(index) {
    requireThat(Number.isSafeInteger(index) && index >= 0 && index < frames,
      'FRAME_OUT_OF_RANGE', '$.frame');
    const {committed, running} = checkpoints.findLast(checkpoint => checkpoint.f <= index);
    const state = new Map(committed);
    for (const stage of running) applySample(state, stage, index, entities,fps);
    for(const [oid,value] of state) if(value.holder&&!value.settling&&value.grip!=='shared_grip')
      state.set(oid,{...value,position:carriedPosition(value.holder,state,entities)});
    const shot = shots.find(s => active(s.item, index)).item;
    const mount = shot.mount;
    const cameraPosition = mount.kind === 'fixed' ? mount.position :
      state.get(mount.actor).position.map((v, i) => v + mount.offset[i]);
    return structuredClone({
      frame: index, seconds: index / fps,
      shot: {...shot, cameraPosition},
      objects: Object.fromEntries(state),
      actions: running.map(s => s.item.id),
      speech: speech.filter(s => active(s.item, index)).map(s => ({
        ...s.item, speaker: speakers.get(s.item.speaker),
      })),
      sound: cues.filter(s => active(s.item, index)).map(s => s.item),
    });
  }

  // Contact planning needs the committed precondition state, not the sampled start
  // pose (e.g. boarding), and the terminal sample even at the exclusive film end.
  const stageIndex = new Map(stages.map(stage => [stage.item.id, stage]));
  function actionBoundary(id) {
    const stage = stageIndex.get(id);
    requireThat(stage, 'UNKNOWN_ID', '$.action');
    const claims = stage.def.claims(stage.item, {entities});
    const affected = new Set([...Object.keys(stage.def.refs).map(ref => stage.item[ref]), ...claims.map(r => r.object)]);
    const after = new Map(stage.before);
    applySample(after, stage, stage.item.end, entities,fps);
    const select = state => Object.fromEntries([...affected].map(id => [id, state.get(id)]));
    return structuredClone({initial:select(stage.before), target:select(after), claims});
  }

  return Object.freeze({id: p.id, fps, frames, frameAt, actionBoundary,
    terminalState:()=>{
      const state=new Map(checkpoints.at(-1).committed);
      for(const [oid,value] of state)if(value.holder&&!value.settling&&value.grip!=='shared_grip')
        state.set(oid,{...value,position:carriedPosition(value.holder,state,entities)});
      return structuredClone(Object.fromEntries(state));
    },
    snapshot: () => structuredClone(p),
    tracks: () => structuredClone({shots: shots.map(s => s.item),
      speech: speech.map(s => s.item), sound: cues.map(c => c.item)}),
  });
}
