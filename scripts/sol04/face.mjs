/** Strict, reusable renderer boundary for independently authored actor performances. */
export const MOUTHS=Object.freeze(['closed','ajar','open','wide','round']);
export const EMOTIONS=Object.freeze(['neutral','surprised','afraid','disappointed','joyful','embarrassed']);
const neutral=Object.freeze({mouth:'closed',strength:0,emotion:'neutral',intensity:0,lineId:null,
  gaze:Object.freeze([0,0]),blink:0});
const fields=new Set(Object.keys(neutral));
const safeId=s=>typeof s==='string'&&/^[a-z0-9][a-z0-9_-]{0,63}$/i.test(s);
const unit=(x,low=0)=>Number.isFinite(x)&&x>=low&&x<=1;
const record=x=>x!==null&&typeof x==='object'&&!Array.isArray(x)&&
  (Object.getPrototypeOf(x)===null||Object.getPrototypeOf(x)===Object.prototype);

/** Accept only camera-independent, frame-indexed data, not commands or model code. */
export function validatePerformance(doc,{fps,frames,actors=null}={}){
  if(!record(doc)||Object.keys(doc).length!==3||doc.version!==1||doc.fps!==fps||!record(doc.frames)
    ||!Number.isSafeInteger(fps)||fps<1||fps>120||!Number.isSafeInteger(frames)||frames<1||frames>18000){
    throw new Error('Invalid facial performance header/frame clock');
  }
  const eligible=actors===null?null:new Set(actors);
  const output=Object.create(null);
  for(const [id,track] of Object.entries(doc.frames)){
    if(!safeId(id)||['__proto__','constructor','prototype'].includes(id)||(eligible&&!eligible.has(id))
      ||!Array.isArray(track)||track.length!==frames||Object.keys(output).length>=32){
      throw new Error('Invalid facial performance actor or frame count');
    }
    output[id]=Object.freeze(Array.from(track,(f,i)=>{
      if(!record(f)||Object.keys(f).length!==fields.size||Object.keys(f).some(k=>!fields.has(k))||
        !MOUTHS.includes(f.mouth)||!EMOTIONS.includes(f.emotion)||
        !unit(f.strength)||!unit(f.intensity)||!unit(f.blink)||
        !Array.isArray(f.gaze)||f.gaze.length!==2||!unit(f.gaze[0],-1)||!unit(f.gaze[1],-1)||
        !(f.lineId===null||safeId(f.lineId))||(f.lineId===null&&f.mouth!=='closed')){
        throw new Error('Invalid facial performance frame '+i+' for '+id);
      }
      return Object.freeze({...f,gaze:Object.freeze([...f.gaze])});
    }));
  }
  return Object.freeze({version:1,fps,frames:Object.freeze(output)});
}

/** A missing performance track is always silent. Seeking is state-independent. */
export function sampleFace(performance,actorId,frame){
  return performance?.frames&&Object.hasOwn(performance.frames,actorId)
    ? performance.frames[actorId][frame]??neutral : neutral;
}
