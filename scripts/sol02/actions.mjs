import {choice, id, point, requireThat} from './schema.mjs';

export const groundPoses = ['stand', 'look-at-wrist', 'look-at-parcel', 'gesture', 'stumble', 'reach'];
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
const parcelPoint=(a,b,p)=>a.map((v,i)=>v+(b[i]-v)*p);
const gravity=[0,-9.81,0];
const ballistic=(origin,velocity,t)=>origin.map((v,i)=>v+velocity[i]*t+.5*gravity[i]*t*t);
const velocityAt=(velocity,t)=>velocity.map((v,i)=>v+gravity[i]*t);
const launch=(a,state,entities,fps)=>{
  const origin=a.launch_position??carriedPosition(a.actor,state,entities);
  const duration=(a.end-a.start)/fps;
  const velocity=a.launch_velocity??a.to.map((v,i)=>(v-origin[i]-.5*gravity[i]*duration*duration)/duration);
  return {origin,velocity,duration};
};
const settle=(from,to,velocity,p,duration)=>{
  // Cubic Hermite: position and velocity are continuous at impact, end at rest.
  const h00=2*p**3-3*p*p+1,h10=p**3-2*p*p+p,h01=-2*p**3+3*p*p;
  return from.map((v,i)=>h00*v+h10*duration*velocity[i]+h01*to[i]);
};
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
  knock: {
    fields: {actor:id,gate:id},
    refs: {actor:'actor',gate:'gate'},
    claims: a=>[write(a.actor,'pose'),read(a.actor,'position'),read(a.gate,'openness')],
    check: (a,ctx)=>{
      ground(ctx.state,a.actor,ctx.path);
      requireThat(ctx.state.get(a.gate).openness==='closed','KNOCK_REQUIRES_CLOSED_GATE',ctx.path);
    },
    sample: (a,_state,p)=>[[a.actor,{pose:p===1?'stand':'gesture'}]],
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
    fields:{...parcelFields,to:point},optionalFields:{launch_position:point,launch_velocity:point},
    refs:parcelRefs,claims:parcelClaims,
    check:(a,ctx)=>{
      heldBy(a,ctx);
      const {origin,velocity,duration}=launch(a,ctx.state,ctx.entities,ctx.fps);
      requireThat(Math.hypot(...origin.map((v,i)=>v-carriedPosition(a.actor,ctx.state,ctx.entities)[i]))<=.35,
        'RELEASE_OUT_OF_REACH',ctx.path);
      requireThat(Math.hypot(...ballistic(origin,velocity,duration).map((v,i)=>v-a.to[i]))<.001&&
        origin[1]>.2&&a.to[1]>.2,'INVALID_BALLISTIC_PATH',ctx.path);
    },
    sample:(a,state,p,entities,fps)=>{
      const {origin,velocity,duration}=launch(a,state,entities,fps),t=p*duration;
      return [[a.prop,{holder:null,grip:'in_flight',grippers:[],settling:false,
        position:ballistic(origin,velocity,t),velocity:velocityAt(velocity,t)}]];
    },
  },
  'parcel-catch': {
    fields:parcelFields,optionalFields:{settle_to:point},refs:parcelRefs,claims:parcelClaims,
    check:(a,{state,entities,path})=>{
      const prop=state.get(a.prop);
      requireThat(prop.holder===null&&prop.grip==='in_flight','PROP_NOT_IN_FLIGHT',path);
      requireThat(Math.hypot(...carriedPosition(a.actor,state,entities).map((v,i)=>v-prop.position[i]))<=.65,
        'CATCH_OUT_OF_REACH',path);
    },
    sample:(a,state,p,entities,fps)=>{
      const prop=state.get(a.prop),to=a.settle_to??carriedPosition(a.actor,state,entities);
      return [[a.prop,{holder:a.actor,grip:'held',grippers:[a.actor],settling:p<1,
        position:settle(prop.position,to,prop.velocity??[0,0,0],p,(a.end-a.start)/fps),velocity:p===1?null:prop.velocity}]];
    },
  },
  'parcel-transfer': {
    fields:{...parcelFields,receiver:id},refs:{...parcelRefs,receiver:'actor'},
    claims:a=>[...parcelClaims(a),read(a.receiver,'position')],
    check:(a,ctx)=>{
      heldBy(a,ctx);
      const x=carriedPosition(a.actor,ctx.state,ctx.entities),y=carriedPosition(a.receiver,ctx.state,ctx.entities);
      requireThat(a.actor!==a.receiver&&Math.hypot(...x.map((v,i)=>v-y[i]))<=.35,'TRANSFER_OUT_OF_REACH',ctx.path);
    },
    sample:(a,state,p,entities)=>{
      const shared=p>=.30&&p<.69,done=p>=.69;
      const u=Math.max(0,Math.min(1,(p-.30)/.39)),q=u*u*(3-2*u);
      return [[a.prop,{holder:done?a.receiver:a.actor,grip:done?'transferred':shared?'shared_grip':'held',
        grippers:done?[a.receiver]:shared?[a.actor,a.receiver]:[a.actor],settling:false,velocity:null,
        position:parcelPoint(carriedPosition(a.actor,state,entities),carriedPosition(a.receiver,state,entities),q)}]];
    },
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
