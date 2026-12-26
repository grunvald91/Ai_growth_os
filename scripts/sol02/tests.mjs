import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {assembleProject, compileProject, jsonSchema, parseProject} from './project.mjs';
import {ContractError} from './schema.mjs';

const fixture = (name = 'not-today') =>
  readFileSync(new URL(`./fixtures/${name}.json`, import.meta.url), 'utf8');
const read = name => JSON.parse(fixture(name));
const nth = (list, id) => list.find(item => item.id === id);
const action = (p, id) => nth(p.staging.actions, id);
const error = (code, path) => e => e instanceof ContractError && e.code === code &&
  typeof e.path === 'string' && (path === undefined || e.path === path);
const reject = (change, code, path) => {
  const p = read();
  change(p);
  assert.throws(() => compileProject(p), error(code, path));
};
const fragmentsOf = p => {
  const {world, staging, camera, dialogue, sound, ...rest} = p;
  const header = {...rest, revision: 'draft-1'};
  const fragments = Object.entries({world, staging, camera, dialogue, sound})
    .map(([role, payload]) => ({role, payload, version: 1, project: p.id, revision: header.revision}));
  return {header, fragments};
};

test('accepts 360 frames and all three Russian lines of the control story', () => {
  const p = parseProject(fixture());
  assert.equal(p.fps, 24);
  assert.equal(p.frames, 360);
  assert.equal(p.frameAt(359).seconds, 359 / 24);
  assert.deepEqual(p.tracks().speech.map(x => x.id),
    ['opening-line', 'clock-line', 'closing-line']);
  assert.equal(p.frameAt(20).speech[0].speaker.kind, 'narrator');
  assert.equal(p.frameAt(319).speech[0].speaker.actor, 'hero');
  assert.throws(() => p.frameAt(360), error('FRAME_OUT_OF_RANGE'));
});

test('same world persists on camera cuts; no motion after failed ignition', () => {
  const p = parseProject(fixture());
  for (const [left, right] of [[95, 96], [287, 288]]) {
    assert.notEqual(p.frameAt(left).shot.id, p.frameAt(right).shot.id);
    assert.deepEqual(p.frameAt(left).objects, p.frameAt(right).objects);
  }
  assert.equal(p.frameAt(72).objects['front-door'].openness, 'open');
  assert.equal(p.frameAt(91).objects['front-door'].openness, 'closed');
  assert.equal(p.frameAt(207).objects['car-door'].openness, 'open');
  assert.equal(p.frameAt(225).objects.hero.pose, 'boarding');
  assert.equal(p.frameAt(225).objects['driver-seat'].occupant, null);
  assert.equal(p.frameAt(229).objects['driver-seat'].occupant, 'hero');
  const end = p.frameAt(359).objects;
  assert.equal(end['car-door'].openness, 'closed');
  assert.equal(end.hero.seat, 'driver-seat');
  assert.equal(end.hero.pose, 'seated-gesture');
  assert.equal(end['driver-seat'].occupant, 'hero');
  assert.equal(p.frameAt(250).objects.car.power, 'starting');
  assert.equal(end.car.power, 'off');
  assert.deepEqual(end.car.position, p.frameAt(0).objects.car.position);
});

test('random access, same positions/poses for all frames in reverse', () => {
  const p = parseProject(fixture());
  const forward = Array.from({length: p.frames}, (_, i) => p.frameAt(i));
  for (let i = p.frames - 1; i >= 0; i--) assert.deepEqual(p.frameAt(i), forward[i]);
  assert.deepEqual(p.frameAt(155), forward[155]);
  assert.notDeepEqual(forward[120].objects.hero.position, forward[191].objects.hero.position);
});

test('parallel actors and camera cut in mid-action on a story with no vehicle', () => {
  const p = parseProject(fixture('backstage'));
  const early = p.frameAt(29), late = p.frameAt(30);
  assert.equal(early.shot.id, 'wide-stage');
  assert.equal(late.shot.id, 'presenter-plan');
  assert.deepEqual(late.actions, ['enter-stage', 'piano-greeting']);
  assert.equal(late.objects.pianist.pose, 'gesture');
  assert.equal(late.objects.presenter.pose, 'walk');
  assert.ok(late.objects.presenter.position[2] > early.objects.presenter.position[2]);
  assert.equal(p.frameAt(90).objects.curtain.openness, 'open');
});

test('movement, speech, anchored cues and camera sample on the same integer clock', () => {
  const p = parseProject(fixture());
  assert.equal(p.frameAt(126).shot.id, 'side-follow');
  assert.deepEqual(p.frameAt(126).shot.cameraPosition,
    p.frameAt(126).objects.hero.position.map((v, i) => v + [0, 1.4, -4][i]));
  assert.equal(p.frameAt(119).speech[0].id, 'clock-line');
  assert.equal(p.frameAt(120).speech.length, 0);
  assert.equal(p.frameAt(120).objects.hero.pose, 'run');
  for (const move of [0, 7]) {
    const d = read();
    // Shift the car-door close and ignition together. The sound follows by construction.
    for (const id of ['close-car', 'start-car']) {
      const t = action(d, id);
      t.start += move;
      t.end += move;
    }
    const next = compileProject(d);
    assert.equal(nth(next.tracks().sound, 'car-slam').start, 240 + move);
    assert.ok(next.frameAt(240 + move).sound.some(s => s.id === 'starter-winds-down'));
    assert.equal(next.frameAt(240 + move).objects['car-door'].openness, 'closed');
  }
});

test('independent typed role fragments assemble in either order; camera edit leaves state intact', () => {
  const {header, fragments} = fragmentsOf(read());
  const a = assembleProject(header, fragments);
  assert.deepEqual(assembleProject(header, [...fragments].reverse()).frameAt(155), a.frameAt(155));
  fragments.find(f => f.role === 'camera').payload.shots[0].fov = 70;
  const b = assembleProject(header, fragments);
  assert.equal(b.frameAt(0).shot.fov, 70);
  for (let i = 0; i < a.frames; i++) {
    assert.deepEqual(b.frameAt(i).objects, a.frameAt(i).objects);
    assert.deepEqual(b.frameAt(i).speech, a.frameAt(i).speech);
    assert.deepEqual(b.frameAt(i).sound, a.frameAt(i).sound);
  }
  assert.equal(jsonSchema('camera').additionalProperties, false);
  assert.equal(jsonSchema('camera').properties.payload.properties.world, undefined);
});

test('fragments cannot overwrite other roles, combine revisions, or add duplicate roles', () => {
  const {header, fragments} = fragmentsOf(read());
  const other = structuredClone(fragments);
  other[2].payload.world = fragments[0].payload;
  assert.throws(() => assembleProject(header, other), error('UNEXPECTED_FIELD'));
  other[2] = {...fragments[2], revision: 'draft-2'};
  assert.throws(() => assembleProject(header, other), error('STALE_FRAGMENT'));
  other[2] = fragments[0];
  assert.throws(() => assembleProject(header, other), error('DUPLICATE_ROLE'));
});

test('unknown actor ID rejected with path', () => {
  reject(p => { action(p, 'walk-out').actor = 'missing'; }, 'UNKNOWN_ID', '$.staging.actions[1].actor');
});
test('unknown sound action anchor rejected', () => {
  reject(p => { p.sound.cues[2].start.action = 'missing'; }, 'UNKNOWN_ID', '$.sound.cues[2].start.action');
});
test('wrong-kind gate rejected', () => {
  reject(p => { action(p, 'open-car').gate = 'hero'; }, 'WRONG_OBJECT_KIND');
});
test('duplicate object ID rejected before resolving actions', () => {
  reject(p => { p.world.objects[1].id = p.world.objects[0].id; }, 'DUPLICATE_ID');
});
test('negative and fractional time rejected', () => {
  reject(p => { p.staging.actions[0].start = -1; }, 'NUMBER_RANGE');
  reject(p => { p.dialogue.speech[0].end = 10.01; }, 'NUMBER_RANGE');
});
test('zero or reversed duration and audio outside the clip rejected', () => {
  reject(p => { p.staging.actions[0].end = p.staging.actions[0].start; }, 'INVALID_INTERVAL');
  reject(p => { p.camera.shots[1].end = 60; }, 'INVALID_INTERVAL');
  reject(p => { p.sound.cues[0].duration = 361; }, 'INVALID_INTERVAL');
});
test('boarding through a closed gate rejected, even on an earlier camera plan', () => {
  reject(p => { action(p, 'open-car').to = 'closed'; }, 'GATE_CLOSED', '$.staging.actions[6]');
});
test('closing a gate while an actor depends on it is a conflict', () => {
  reject(p => { action(p, 'close-car').start = 226; }, 'ACTION_CONFLICT');
});
test('ground gesture for a seated actor and sitting pose while standing are rejected', () => {
  reject(p => { action(p, 'react').to = 'gesture'; }, 'INCOMPATIBLE_POSE');
  reject(p => { action(p, 'check-wrist').to = 'sit'; }, 'INCOMPATIBLE_POSE');
});
test('overlapping movement and pose on the same actor rejected', () => {
  reject(p => { action(p, 'run-to-car').start = 119; }, 'ACTION_CONFLICT');
});
test('try-start without a seated actor rejected', () => {
  reject(p => {
    action(p, 'start-car').start = 100;
    action(p, 'start-car').end = 105;
  }, 'DRIVER_NOT_SEATED');
});
test('occupancy cannot be overwritten by a second actor', () => {
  reject(p => {
    p.world.objects.push({id: 'extra', kind: 'actor', position: [4, 0, -0.5],
      size: [0.6, 1.8, 0.5], initialPose: 'stand'});
    action(p, 'close-car').start = 236;
    p.staging.actions.push({id: 'extra-boards', type: 'board', start: 230, end: 235,
      actor: 'extra', seat: 'driver-seat'});
  }, 'SEAT_OCCUPIED');
});
test('unboarding releases the seat and restores standing pose', () => {
  const p = read();
  p.staging.actions.push(
    {id: 'reopen-car', type: 'set-gate', gate: 'car-door', to: 'open', start: 349, end: 352},
    {id: 'leave-car', type: 'unboard', actor: 'hero', seat: 'driver-seat',
      to: [4, 0, -1.2], start: 352, end: 357},
  );
  const compiled = compileProject(p);
  assert.equal(compiled.frameAt(354).objects.hero.pose, 'unboarding');
  assert.deepEqual(compiled.frameAt(357).objects.hero,
    {pose: 'stand', seat: null, position: [4, 0, -1.2]});
  assert.equal(compiled.frameAt(357).objects['driver-seat'].occupant, null);
});
test('overlapping shots, gaps and missing terminal shot rejected', () => {
  reject(p => { p.camera.shots[1].start -= 1; }, 'SHOT_GAP_OR_OVERLAP');
  reject(p => { p.camera.shots[1].start += 1; }, 'SHOT_GAP_OR_OVERLAP');
  reject(p => { p.camera.shots.pop(); }, 'SHOT_COVERAGE');
});
test('overlapping speech by one speaker is rejected', () => {
  reject(p => { p.dialogue.speech[2].start = 118; }, 'SPEECH_OVERLAP');
});
test('oversized viewport, project duration and out-of-bounds geometry rejected', () => {
  reject(p => { p.viewport = {width: 1920, height: 1920}; }, 'VIEWPORT_LIMIT');
  reject(p => { p.fps = 5; }, 'DURATION_LIMIT');
  reject(p => { p.world.objects[0].size[0] = 0; }, 'NUMBER_RANGE');
  reject(p => { p.world.objects[0].position[0] = Infinity; }, 'NUMBER_RANGE');
  reject(p => { p.world.objects = Array(129).fill(p.world.objects[0]); }, 'ARRAY_SIZE');
});
test('rejects unknown version, fabricated operation and resource paths', () => {
  reject(p => { p.version = 2; }, 'INVALID_VALUE');
  reject(p => { p.staging.actions[1].type = 'exec'; }, 'UNSUPPORTED_VARIANT');
  reject(p => { p.sound.assets[0].path = '../outside'; }, 'UNEXPECTED_FIELD');
  reject(p => { p.dialogue.speakers[0].voice = 'https://example.com'; }, 'INVALID_STRING');
  reject(p => { p.dialogue.speakers[0].voice = 'narrator\n'; }, 'INVALID_STRING');
  assert.throws(() => parseProject('not json'), error('INVALID_JSON'));
  assert.throws(() => parseProject(' '.repeat(1_048_577)), error('INPUT_SIZE'));
});
test('output copies and input mutations cannot change the compiled world', () => {
  const input = read();
  const p = compileProject(input);
  const a = p.frameAt(20);
  input.world.objects[0].position[0] = 999;
  p.snapshot().world.objects[0].position[0] = 998;
  a.objects.street.position[0] = 997;
  p.tracks().sound[0].id = 'changed';
  assert.equal(p.frameAt(20).objects.street.position[0], 0);
  assert.notEqual(p.tracks().sound[0].id, 'changed');
});
test('the order of JSON arrays does not change processing of simultaneous events', () => {
  const p = read('backstage');
  const a = compileProject(p);
  p.staging.actions.reverse();
  p.camera.shots.reverse();
  p.sound.cues.reverse();
  const b = compileProject(p);
  for (let i = 0; i < a.frames; i++) assert.deepEqual(a.frameAt(i), b.frameAt(i));
});

test('exclusive project end has an explicit terminal sample; a hold shows the committed state', () => {
  const p=read();
  p.staging.actions.push({id:'reopen-final',type:'set-gate',gate:'car-door',to:'open',start:349,end:360});
  const exclusive=compileProject(p);
  assert.equal(exclusive.frameAt(359).objects['car-door'].openness,'closed');
  assert.equal(exclusive.terminalState()['car-door'].openness,'open');
  p.staging.actions.at(-1).end=359;
  const held=compileProject(p);
  assert.deepEqual(held.frameAt(359).objects,held.terminalState());
});

test('parcel handover commits one receiver and displays terminal hold after shared grip',()=>{
  const p={version:1,id:'handover-test',fps:24,frames:48,viewport:{width:720,height:1280},
    world:{objects:[
      {id:'sender',kind:'actor',position:[0,0,0],size:[.6,1.8,.5],initialPose:'stand',facing:1},
      {id:'recipient',kind:'actor',position:[.98,0,0],size:[.6,1.8,.5],initialPose:'stand',facing:-1},
      {id:'item',kind:'prop',position:[.43,1.22,0],size:[.30,.28,.40],initialHolder:'sender'}]},
    staging:{actions:[{id:'give',type:'parcel-transfer',start:0,end:36,prop:'item',actor:'sender',receiver:'recipient'}]},
    camera:{shots:[{id:'view',start:0,end:48,subject:'item',focus:'center',mount:{kind:'fixed',position:[0,2,4]},fov:55}]},
    dialogue:{speakers:[],speech:[]},sound:{assets:[],cues:[]}};
  const c=compileProject(p);
  assert.equal(c.frameAt(0).objects.item.holder,'sender');
  assert.deepEqual(c.frameAt(18).objects.item.grippers,['sender','recipient']);
  assert.equal(c.frameAt(18).objects.item.grip,'shared_grip');
  for(let f=1;f<c.frames;f++)assert.ok(Math.abs(c.frameAt(f).objects.item.position[0]-c.frameAt(f-1).objects.item.position[0])<.02,'transfer jumped across state boundary');
  assert.equal(c.frameAt(47).objects.item.holder,'recipient');
  assert.equal(c.frameAt(47).objects.item.grip,'transferred');
  assert.deepEqual(c.frameAt(47).objects,c.terminalState());
});
