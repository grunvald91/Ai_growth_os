/** Plan half-open speech intervals after physical staging has been fixed. */
const toFrames=(seconds,fps)=>Math.ceil(seconds*fps);
const validEstimate=value=>typeof value==='number'&&Number.isFinite(value)&&value>=0;

function conflict({fragment_id=null,line_id=null,role='director',reason,code,required_frames,available_frames,fps}){
  return {status:'timing_conflict',ready_for_voiceover:false,timing_conflict:{
    fragment_id,line_id,role,reason,code,required_frames,available_frames,
    additional_frames:required_frames===null?null:Math.max(0,required_frames-available_frames),fps
  }};
}

function revealFragments(p){
  const reveal=new Set(p.dramaturgy.beats.filter(b=>b.reveals_answer).map(b=>b.fragment_id));
  const answerIds=new Set(p.research?.answer_fact_ids??[]);
  for(const [id,fragment] of Object.entries(p.fragments)){
    if(fragment.dialogue.lines.some(l=>l.reveals_answer||l.facts.some(f=>answerIds.has(f))))reveal.add(id);
  }
  return reveal;
}

export function scheduleSpeech({passport:p,estimates,fragments,actions,protectedIntervals,visualFrames,fps,measured=false,anchors={},allowExtension=true}){
  const fail=fields=>conflict({fps,...fields});
  const mode=p.duration_mode;
  const limit=toFrames(mode==='auto'?60:mode,fps);
  if(!['auto',30,60].includes(mode)||!Number.isFinite(limit)){
    return fail({code:'invalid_duration_mode',reason:'Approved duration mode is required.',
      required_frames:visualFrames,available_frames:0});
  }
  if(visualFrames>limit){
    return fail({code:'project_duration_limit',reason:'The calibrated visual timeline exceeds the duration limit.',
      fragment_id:fragments.at(-1).fragment_id,required_frames:visualFrames,available_frames:limit});
  }
  if(estimates?.version!==1||estimates.estimate_source!==(measured?'decoded_wav':'sol07.speech_seconds')){
    return fail({code:'missing_preliminary_timing',reason:'Re-export the approved SOL-07 speech estimates.',
      role:'dialogue_writer',required_frames:null,available_frames:null});
  }
  const byId=new Map(fragments.map(f=>[f.fragment_id,f]));
  const last=fragments.at(-1);
  const reveals=p.genre==='information'?revealFragments(p):new Set();
  const speakers=new Map(),speech=[],cues=[],links={};
  let voiceEnd=0,ctaIndex=0,previous=null;
  const add=({id,speaker,text,start,end,minimum,kind,fragment_id,after_fragment_id=null,visual_start,visual_end,latest_end})=>{
    if(!speakers.has(speaker)){
      speakers.set(speaker,{id:'voice-'+speaker,kind:speaker==='narrator'?'narrator':'actor',
        ...(speaker==='narrator'?{}:{actor:speaker}),voice:'unvoiced'});
    }
    speech.push({id,speaker:'voice-'+speaker,text,start,end});
    cues.push({line_id:id,kind,fragment_id,after_fragment_id,start,end,minimum_frames:minimum,
      earliest_start:visual_start,preferred_end:visual_end,latest_end});
    links[id]=kind==='cta'?{fragment_id,after_fragment_id}:{fragment_id};
    voiceEnd=end;
  };
  const lastAction=actions.at(-1);
  // Only a supported, visibly settled ending can continue behind delayed
  // speech. Keep all physical intervals intact, including the final action.
  const settled=allowExtension&&(lastAction.type==='parcel-transfer'||lastAction.type==='set-gate'||
    lastAction.type==='pose'&&['stand','seated-gesture'].includes(lastAction.to));
  for(const row of p.timeline){
    if(row.kind==='cta'){
      const id=ctaIndex===0?'line-cta':'line-cta-'+(ctaIndex+1);
      const estimate=estimates.ctas?.[ctaIndex++];
      if(!previous||!validEstimate(estimate)){
        return fail({code:'missing_cta_timing',reason:'The approved CTA needs a speech estimate and preceding scene.',
          fragment_id:'cta',line_id:id,role:'dialogue_writer',required_frames:null,available_frames:null});
      }
      const minimum=Math.max(1,toFrames(measured?estimate:Math.max(estimate,row.seconds,row.speech_seconds??0),fps));
      const start=Math.max(previous.end,voiceEnd),end=start+minimum;
      const nextReveal=previous===last?null:fragments.find(f=>reveals.has(f.fragment_id));
      if(nextReveal&&end>nextReveal.start){
        return fail({code:'reveal_overlaps_cta',reason:'The compiled visual reveal starts before the CTA ends.',
          fragment_id:nextReveal.fragment_id,line_id:id,required_frames:minimum,
          available_frames:Math.max(0,nextReveal.start-start)});
      }
      const latest=previous===last&&!(settled&&mode==='auto')?visualFrames:limit;
      if(end>latest){
        return fail({code:'cta_duration_limit',reason:'The approved CTA exceeds the available project interval.',
          fragment_id:'cta',line_id:id,role:'owner',required_frames:end,available_frames:latest});
      }
      add({id,speaker:'narrator',text:row.text,start,end,minimum,kind:'cta',fragment_id:'cta',
        after_fragment_id:previous.fragment_id,visual_start:previous.end,visual_end:end,latest_end:nextReveal?.start??latest});
      continue;
    }
    const scene=byId.get(row.fragment_id);
    const lines=p.fragments[row.fragment_id].dialogue.lines;
    const minima=lines.map(l=>estimates.lines?.[l.id]);
    const missing=minima.findIndex(x=>!validEstimate(x));
    if(missing!==-1){
      return fail({code:'missing_line_timing',reason:'The approved line needs a SOL-07 speech estimate.',
        fragment_id:scene.fragment_id,line_id:lines[missing].id,role:'dialogue_writer',
        required_frames:null,available_frames:null});
    }
    const durations=minima.map(seconds=>Math.max(1,toFrames(seconds,fps)));
    const durationTotal=durations.reduce((sum,n)=>sum+n,0);
    // Retain a longer approved aggregate estimate if one is supplied.
    if(!measured&&durations.length)durations[durations.length-1]+=Math.max(0,toFrames(row.speech_seconds??0,fps)-durationTotal);
    let remaining=durations.reduce((sum,n)=>sum+n,0);
    let start=Math.max(scene.start,voiceEnd);
    // A gesture or explicit listening reaction is timed against the original
    // action. A reveal also cannot be pushed out of its visual scene.
    const actionBound=lines.findLastIndex(l=>l.gesture||l.listener_reaction||reveals.has(scene.fragment_id));
    const finalTail=scene===last&&settled;
    const latest=finalTail?(mode==='auto'?limit:visualFrames):scene.end;
    let boundTotal=0;
    for(let i=0;i<=actionBound;i++)boundTotal+=durations[i];
    for(const [i,l] of lines.entries()){
      if(measured)start=Math.max(start,anchors[l.id]??scene.start);
      const naturalEnd=scene.start+Math.floor((scene.end-scene.start)*(i+1)/lines.length);
      const min=durations[i];
      if(start+remaining>latest||i<=actionBound&&start+boundTotal>scene.end){
        const bound=i<=actionBound&&start+boundTotal>scene.end;
        return fail({code:'line_does_not_fit_scene',reason:bound?
          'The cue no longer fits its gesture, listener reaction or visual reveal.':
          'The approved cues do not fit their scene and available terminal reserve.',
          fragment_id:scene.fragment_id,line_id:l.id,required_frames:bound?boundTotal:remaining,
          available_frames:Math.max(0,(bound?scene.end:latest)-start)});
      }
      remaining-=min;
      if(i<=actionBound)boundTotal-=min;
      const cap=Math.min(latest-remaining,i<=actionBound?scene.end-boundTotal:latest);
      const end=measured?start+min:Math.min(cap,Math.max(start+min,naturalEnd));
      add({id:l.id,speaker:l.speaker,text:l.text,start,end,minimum:min,kind:'line',
        fragment_id:scene.fragment_id,visual_start:scene.start,visual_end:scene.end,
        latest_end:i<=actionBound?scene.end:latest});
      start=end;
    }
    previous=scene;
  }
  const projectFrames=Math.max(visualFrames,voiceEnd);
  if(projectFrames>visualFrames&&!(mode==='auto'&&settled)){
    const cue=cues.at(-1);
    return fail({code:'terminal_duration_conflict',reason:'The last cue exceeds the available visual ending.',
      fragment_id:cue.fragment_id,line_id:cue.line_id,required_frames:projectFrames,available_frames:visualFrames});
  }
  return {status:'ready',frames:projectFrames,dialogue:{speakers:[...speakers.values()],speech},links,
    timing:{version:1,source:estimates.estimate_source,status:measured?'measured':'preliminary',fps,duration_mode:mode,
      base_visual_frames:visualFrames,project_frames:projectFrames,limit_frames:limit,
      protected_intervals:protectedIntervals,reveals:fragments.filter(f=>reveals.has(f.fragment_id))
        .map(f=>({fragment_id:f.fragment_id,visual_start:f.start})),cues}};
}
