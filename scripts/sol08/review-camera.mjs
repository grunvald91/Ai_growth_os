/** Shot acceptance operates on rendered geometry, including the actual moving camera. */
export function windows(rows,key){
  const result=[];
  for(const row of rows){
    const value=key(row),last=result.at(-1);
    if(last?.key===value)last.rows.push(row);
    else result.push({key:value,rows:[row]});
  }
  return result;
}

function stats(rows,test){
  let longest=0,run=0,visible=0;
  for(const row of rows){
    if(test(row)){visible++;run=0;}
    else longest=Math.max(longest,++run);
  }
  return {frames:rows.length,visible,longest_hidden_frames:longest};
}

const passes=(s,coverage,maxHidden)=>s.visible>=Math.ceil(s.frames*coverage)&&s.longest_hidden_frames<=maxHidden;
const actionPass=s=>passes(s,.80,8);
const speechPass=s=>passes(s,.90,3);
const speechKey=r=>r.speaker.line;
const shotKey=r=>r.action+'|'+r.shot;
const actionVisible=r=>r.visible&&!r.collision;
const faceVisible=r=>r.speaker.visible&&!r.collision;

function defects(rows){
  const issues=[];
  for(const {rows:segment} of windows(rows,shotKey)){
    const state=stats(segment,actionVisible),first=segment[0];
    const collisions=segment.filter(x=>x.collision).map(x=>x.f);
    if(collisions.length||!actionPass(state))issues.push({
      code:collisions.length?'camera_collision':'action_occluded',
      start:first.f,end:segment.at(-1).f+1,action:first.action,shot:first.shot,collisions,...state,
    });
  }
  for(const {key,rows:segment} of windows(rows,speechKey)){
    if(key===null)continue;
    const state=stats(segment,faceVisible),first=segment[0];
    if(!speechPass(state))issues.push({code:'speaker_occluded',actor:first.speaker.actor,line:key,
      start:first.f,end:segment.at(-1).f+1,...state});
  }
  return issues;
}

function score(rows,baseline){
  let value=0;
  for(const [i,row] of rows.entries()){
    if(row.collision)return -1e6;
    const formerlyVisible=baseline[i].contacts;
    if(formerlyVisible.some(contact=>!row.contacts.includes(contact)))value-=150;
    value+=row.visible?14:-32;
    if(row.speaker.line!==null)value+=row.speaker.visible?36:-90;
    value+=Math.min(1,row.speaker.height/150)*2+Math.min(1,row.subjectHeight/400)*2+row.partnerVisible*4;
  }
  return value/rows.length;
}

/**
 * Measure the complete baseline and complete chosen track. A whole replacement
 * window uses one camera rule. Boundaries are straight editorial cuts; motion
 * within a take is tested at every output frame.
 */
export function reviewCamera(frameCount,probe,choices,override,{policy="continuity-v2"}={}){
  if(!["accepted-v1","continuity-v2"].includes(policy))throw Error("Unknown camera review policy");
  const continuity=policy==="continuity-v2";
  const baseline=Array.from({length:frameCount},(_,f)=>probe(f));
  const repairs=[];
  function tryWindow(start,end,group=[],extend=true){
    const requestedStart=start,requestedEnd=end;
    // Retain a corrected moving take through the idle tail of that same shot.
    // Probe and validate the added frames too; leaving the old static camera
    // at the motion boundary would introduce an unmotivated jump.
    // A dialogue correction must also own the silent reaction / hold in
    // the same action and take. Avoid a discontinuous return exactly at the
    // last audible sample; the entire extended interval is scored and checked.
    const first=baseline[start],last=baseline[end-1];
    while(continuity&&extend&&start>0&&baseline[start-1].shot===first.shot&&
          baseline[start-1].action===first.action&&baseline[start-1].speaker.line===null)start--;
    while(continuity&&extend&&end<frameCount&&baseline[end].shot===last.shot&&
          [last.action,'settled'].includes(baseline[end].action)&&baseline[end].speaker.line===null)end++;
    const rows=Array.from({length:end-start},(_,i)=>probe(start+i));
    const anchors=[0,Math.floor((rows.length-1)*.25),Math.floor((rows.length-1)*.5),
      Math.floor((rows.length-1)*.75),rows.length-1];
    const samples=[...new Set([...anchors,...rows.flatMap((r,i)=>
      r.speaker.line!==null&&(i===0||rows[i-1].speaker.line!==r.speaker.line)?[i]:[])])];
    const initial=rows.map((r,i)=>baseline[start+i]);
    const options=choices(group,rows[Math.floor(rows.length/2)]);
    const ranked=options.map((candidate,index)=>{
      const s=score(samples.map(i=>probe(start+i,candidate)),samples.map(i=>initial[i]));
      return {candidate,index,s};
    }).sort((a,b)=>b.s-a.s||a.index-b.index);
    const shortlist=[...new Set([...ranked.slice(0,8),
      ...[...new Set(ranked.map(r=>r.candidate.framing))].flatMap(kind=>ranked.filter(r=>r.candidate.framing===kind).slice(0,4))])];
    let best=null,high=score(rows,initial);
    for(const {candidate} of shortlist){
      const samples=rows.map(r=>probe(r.f,candidate));
      const total=score(samples,initial);
      if(total>high){high=total;best=candidate;}
    }
    // A wide take may be impossible when the silent tail contains a
    // protected physical contact or different camera geometry. Re-evaluate
    // the original measured interval rather than hiding speech to preserve
    // a preferred editorial hold. Final full-track acceptance is unchanged.
    if(!best&&continuity&&extend&&(start!==requestedStart||end!==requestedEnd))
      return tryWindow(requestedStart,requestedEnd,group,false);
    if(!best)return false;
    for(let f=start;f<end;f++)override(f,best);
    repairs.push({start,end,framing:best.framing,actors:best.actors,angle:best.angle,distance:best.distance,transition:'cut'});
    return true;
  }

  for(const issue of defects(baseline).filter(x=>x.code!=='speaker_occluded')){
    tryWindow(issue.start,issue.end);
    const revised=Array.from({length:issue.end-issue.start},(_,i)=>probe(issue.start+i));
    if(actionPass(stats(revised,actionVisible))&&!revised.some(r=>r.collision))continue;
    // Some enclosures require separate views of the approach and the closing
    // motion. Search the obstructed interval with a nontrivial editorial hold.
    const unavailable=windows(revised,r=>actionVisible(r)).filter(x=>!x.key);
    for(const {rows} of unavailable){
      const midpoint=(rows[0].f+rows.at(-1).f)/2;
      if(rows.length<3)continue;
      tryWindow(Math.max(issue.start,Math.floor(midpoint-7)),Math.min(issue.end,Math.ceil(midpoint+8)));
    }
  }

  // Group adjacent lines into one dialogue take when the same geometry can
  // show the speaker changes. Split only if the two-person coverage failed.
  const conversations=[];
  for(const row of baseline.filter(r=>r.speaker.line!==null)){
    const last=conversations.at(-1);
    if(last&&row.f-last.end<=6){
      last.end=row.f+1;
      last.actors.add(row.speaker.actor);
    }else conversations.push({start:row.f,end:row.f+1,actors:new Set([row.speaker.actor])});
  }
  for(const conversation of conversations){
    const {start,actors}=conversation;
    let end=conversation.end;
    while(end<Math.min(frameCount,conversation.end+12)&&baseline[end].action==='settled')end++;
    const rows=Array.from({length:end-start},(_,i)=>probe(start+i));
    if(defects(rows).some(x=>x.code==='speaker_occluded'))tryWindow(start,end,[...actors]);
    const revised=Array.from({length:end-start},(_,i)=>probe(start+i));
    for(const issue of defects(revised).filter(x=>x.code==='speaker_occluded')){
      const nextLine=baseline.slice(issue.end,end).find(row=>row.speaker.line!==null);
      if(actors.size>1)tryWindow(issue.start,nextLine?.f??end,[issue.actor]);
      // Even a single speaker can need a distinct take when the wider
      // reaction/previous action constrains the camera. Do not waive
      // visibility: retry the exact line and verify the full track.
      const exact=Array.from({length:issue.end-issue.start},(_,i)=>probe(issue.start+i));
      if(continuity&&!speechPass(stats(exact,faceVisible)))tryWindow(issue.start,issue.end,[issue.actor],false);
    }
  }

  const final=Array.from({length:frameCount},(_,f)=>probe(f));
  const issues=defects(final);
  for(const [i,row] of final.entries()){
    const lost=baseline[i].contacts.filter(marker=>!row.contacts.includes(marker));
    if(lost.length)issues.push({code:'protected_contact_occluded',start:row.f,end:row.f+1,
      action:row.action,markers:lost});
  }
  return {status:issues.length?'staging_error':'accepted',checked_frames:frameCount,repairs,issues,
    actions:windows(final,shotKey).map(({rows})=>({action:rows[0].action,shot:rows[0].shot,
      start:rows[0].f,end:rows.at(-1).f+1,...stats(rows,actionVisible),
      witnesses:Object.fromEntries([...new Set(rows.map(r=>r.witness).filter(Boolean))]
        .map(w=>[w,rows.filter(r=>r.witness===w).length]))})),
    speakers:windows(final,speechKey).filter(x=>x.key!==null).map(({key,rows})=>({
      line:key,actor:rows[0].speaker.actor,start:rows[0].f,end:rows.at(-1).f+1,...stats(rows,faceVisible)})),
    baseline_issues:defects(baseline)};
}
