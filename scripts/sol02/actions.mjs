import {choice, id, point, requireThat} from './schema.mjs';

export const groundPoses = ['stand', 'look-at-wrist', 'gesture', 'stumble', 'reach'];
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
  return [[action.actor, {position: pos.map((v, i) => v + (action.to[i] - v) * p),
    pose: p === 1 ? 'stand' : action.gait}]];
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

// Generic parcel state: one object, explicit owner, bounded transfer and flight.
export const carriedPosition=(actor,state,entities)=>{
  const p=state.get(actor).position, facing=entities.get(actor).facing??1;
  return [p[0]+facing*.43,p[1]+1.22,p[2]];
};
const parcelClaims=a=>[write(a.prop,'holder'),write(a.prop,'position'),read(a.actor,'position')];
const parcelRefs={actor:'actor',prop:'prop'};
const parcelFields={actor:id,prop:id};
const parcelPoint=(a,b,p,arc=0)=>a.map((v,i)=>v+(b[i]-v)*p+(i===1?arc*Math.sin(Math.PI*p):0));
const heldBy=(a,{state,path})=>requireThat(state.get(a.prop).holder===a.actor,'PROP_NOT_HELD',path);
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
    sample: (a, _state, p) => p === 1 ? [[a.gate, {openness: a.to}]] : [],
  },
  pose: {
    fields: {actor: id, to: choice(...groundPoses, ...seatedPoses)},
    refs: {actor: 'actor'},
    claims: a => [write(a.actor, 'pose')],
    check: (a, {state, path}) => {
      const poses = state.get(a.actor).seat === null ? groundPoses : seatedPoses;
      requireThat(poses.includes(a.to), 'INCOMPATIBLE_POSE', path);
    },
    sample: a => [[a.actor, {pose: a.to}]],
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
    ] : [[a.actor, {pose: 'boarding'}]],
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
    ] : [[a.actor, {pose: 'unboarding'}]],
  },
  'parcel-release': {
    fields:{...parcelFields,to:point},refs:parcelRefs,claims:parcelClaims,
    check:(a,ctx)=>{heldBy(a,ctx);requireThat(a.to[1]>.2,'FLIGHT_BELOW_FLOOR',ctx.path);},
    sample:(a,state,p,entities)=>[[a.prop,{holder:p===0?a.actor:null,
      position:parcelPoint(carriedPosition(a.actor,state,entities),a.to,p,.20)}]],
  },
  'parcel-catch': {
    fields:parcelFields,refs:parcelRefs,claims:parcelClaims,
    check:(a,{state,entities,path})=>{
      requireThat(state.get(a.prop).holder===null,'PROP_ALREADY_HELD',path);
      requireThat(Math.hypot(...carriedPosition(a.actor,state,entities).map((v,i)=>v-state.get(a.prop).position[i]))<=.65,
        'CATCH_OUT_OF_REACH',path);
    },
    sample:(a,state,p,entities)=>[[a.prop,{holder:p===1?a.actor:null,
      position:parcelPoint(state.get(a.prop).position,carriedPosition(a.actor,state,entities),p,.04)}]],
  },
  'parcel-transfer': {
    fields:{...parcelFields,receiver:id},refs:{...parcelRefs,receiver:'actor'},
    claims:a=>[...parcelClaims(a),read(a.receiver,'position')],
    check:(a,ctx)=>{
      heldBy(a,ctx);
      const x=carriedPosition(a.actor,ctx.state,ctx.entities),y=carriedPosition(a.receiver,ctx.state,ctx.entities);
      requireThat(a.actor!==a.receiver&&Math.hypot(...x.map((v,i)=>v-y[i]))<=.35,'TRANSFER_OUT_OF_REACH',ctx.path);
    },
    sample:(a,state,p,entities)=>[[a.prop,{holder:p===0?a.actor:p===1?a.receiver:null,
      position:parcelPoint(carriedPosition(a.actor,state,entities),carriedPosition(a.receiver,state,entities),p)}]],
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
    sample: (a, _state, p) => [[a.assembly, {power: p === 1 ? a.outcome : 'starting'}]],
  },
});
