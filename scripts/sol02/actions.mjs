import {choice, id, point, requireThat} from './schema.mjs';

export const groundPoses = ['stand', 'look-at-wrist', 'gesture'];
export const seatedPoses = ['sit', 'seated-gesture'];
const read = (object, channel) => ({object, channel, write: false});
const write = (object, channel) => ({object, channel, write: true});
const mobility = ({actor}) => [write(actor, 'pose'), write(actor, 'position')];
const ground = (state, actor, path) =>
  requireThat(state.get(actor).seat === null, 'INCOMPATIBLE_POSE', path);
const open = (state, gate, path) =>
  requireThat(state.get(gate).openness === 'open', 'GATE_CLOSED', path);
const movePatch = (action, state, p) => {
  const pos = state.get(action.actor).position;
  return [action.actor, {position: pos.map((v, i) => v + (action.to[i] - v) * p),
    pose: p === 1 ? 'stand' : action.gait}];
};
const movement = {
  fields: {actor: id, to: point, gait: choice('walk', 'run')},
  refs: {actor: 'actor'},
  claims: mobility,
  check: ({actor}, {state, path}) => ground(state, actor, path),
  sample: movePatch,
};
const seatClaims = (a, {entities}) => [
  ...mobility(a), write(a.seat, 'occupant'), read(entities.get(a.seat).gate, 'openness'),
  read(entities.get(a.seat).assembly, 'position'),
];
const seatRef = {actor: 'actor', seat: 'seat'};
const seatFields = {actor: id, seat: id};
const seatWorldPosition = (a, entities, state) => {
  const seat = entities.get(a.seat);
  const position = state.get(seat.assembly).position;
  return seat.position.map((v, i) => v + position[i]);
};

/** Trusted built-ins only. Add fields, kind refs, resource claims, precondition and sampler together. */
export const actions = Object.freeze({
  move: movement,
  pass: {
    ...movement,
    fields: {...movement.fields, gate: id},
    refs: {...movement.refs, gate: 'gate'},
    claims: a => [...mobility(a), read(a.gate, 'openness')],
    check: (a, ctx) => {
      movement.check(a, ctx);
      open(ctx.state, a.gate, ctx.path);
    },
  },
  'set-gate': {
    fields: {gate: id, to: choice('open', 'closed')},
    refs: {gate: 'gate'},
    claims: a => [write(a.gate, 'openness')],
    sample: (a, _state, p) => p === 1 ? [a.gate, {openness: a.to}] : null,
  },
  pose: {
    fields: {actor: id, to: choice(...groundPoses, ...seatedPoses)},
    refs: {actor: 'actor'},
    claims: a => [write(a.actor, 'pose')],
    check: (a, {state, path}) => {
      const poses = state.get(a.actor).seat === null ? groundPoses : seatedPoses;
      requireThat(poses.includes(a.to), 'INCOMPATIBLE_POSE', path);
    },
    sample: a => [a.actor, {pose: a.to}],
  },
  board: {
    fields: seatFields, refs: seatRef, claims: seatClaims,
    check: (a, {state, entities, path}) => {
      ground(state, a.actor, path);
      open(state, entities.get(a.seat).gate, path);
      requireThat(!state.get(a.seat).occupant, 'SEAT_OCCUPIED', path);
      const position = state.get(a.actor).position;
      requireThat(Math.hypot(...seatWorldPosition(a, entities, state)
        .map((v, i) => v - position[i])) <= 2, 'SEAT_OUT_OF_REACH', path);
    },
    sample: (a, state, p, entities) => p === 1 ? [
      [a.actor, {pose: 'sit', seat: a.seat, position: seatWorldPosition(a, entities, state)}],
      [a.seat, {occupant: a.actor}],
    ] : [a.actor, {pose: 'boarding'}],
    multiple: true,
  },
  unboard: {
    fields: {...seatFields, to: point}, refs: seatRef, claims: seatClaims,
    check: (a, {state, entities, path}) => {
      requireThat(state.get(a.actor).seat === a.seat, 'ACTOR_NOT_SEATED_HERE', path);
      open(state, entities.get(a.seat).gate, path);
      const position = state.get(a.actor).position;
      requireThat(Math.hypot(...a.to.map((v, i) => v - position[i])) <= 2,
        'SEAT_OUT_OF_REACH', path);
    },
    sample: (a, _state, p) => p === 1 ? [
      [a.actor, {pose: 'stand', seat: null, position: a.to}], [a.seat, {occupant: null}],
    ] : [a.actor, {pose: 'unboarding'}],
    multiple: true,
  },
  'attempt-start': {
    fields: {assembly: id, driver: id, outcome: choice('running', 'off')},
    refs: {assembly: 'assembly', driver: 'actor'},
    claims: a => [write(a.assembly, 'power'), read(a.driver, 'position')],
    check: (a, {state, entities, path}) => {
      const seat = entities.get(state.get(a.driver).seat);
      requireThat(seat?.assembly === a.assembly, 'DRIVER_NOT_SEATED', path);
      requireThat(state.get(a.assembly).power === 'off', 'ASSEMBLY_ALREADY_RUNNING', path);
    },
    sample: (a, _state, p) => [a.assembly, {power: p === 1 ? a.outcome : 'starting'}],
  },
});
