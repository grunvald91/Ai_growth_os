import {readFile,writeFile} from 'node:fs/promises';
import {scheduleSpeech} from '../sol08/timing.mjs';
import {compileProject} from '../sol02/project.mjs';

const read=async path=>JSON.parse(await readFile(path,'utf8'));
const [bundleFile,planFile,measureFile,out,editFile]=process.argv.slice(2);
const [bundle,{passport},measure]=await Promise.all([bundleFile,planFile,measureFile].map(read));
const edit=editFile?await read(editFile):{anchors:{},terminalPolicy:'settled_tail'};
const project=bundle.project;
const lines={},ctas=[];
for(const cue of bundle.timing.cues){
  const n=measure[cue.line_id]?.samples;
  if(!Number.isSafeInteger(n)||n<=0)throw Error('Missing decoded PCM measurement for '+cue.line_id);
  if(cue.kind==='cta')ctas.push(n/48000);
  else lines[cue.line_id]=n/48000;
}
const fragments=structuredClone(bundle.fragments);
const visualFrames=bundle.timing.base_visual_frames;
fragments.at(-1).end=visualFrames-12;
const result=scheduleSpeech({passport,estimates:{version:1,estimate_source:'decoded_wav',lines,ctas},
  fragments,actions:project.staging.actions,protectedIntervals:bundle.timing.protected_intervals,
  visualFrames,fps:project.fps,measured:true,anchors:edit.anchors,allowExtension:edit.terminalPolicy==='settled_tail'});
if(result.status==='ready'){
  const finalCue=result.timing.cues.at(-1);
  const lastAudible=finalCue?finalCue.start+measure[finalCue.line_id].audible_end*project.fps/48000:null;
  const pauseTarget=finalCue?.kind==='cta' ? .42 : .50;
  const requestedEnd=lastAudible===null?result.frames:Math.ceil(lastAudible+pauseTarget*project.fps);
  const safeTail=edit.terminalPolicy==='settled_tail'&&result.timing.duration_mode==='auto';
  const frames=safeTail?Math.max(result.frames,Math.min(result.timing.limit_frames,requestedEnd)):result.frames;
  const pause=lastAudible===null?null:(frames-lastAudible)/project.fps;
  if(pause!==null&&pause<.35){
    await writeFile(out,JSON.stringify({status:'timing_conflict',code:'insufficient_final_reaction',
      audible_end_frame:lastAudible, available_seconds:pause, required_seconds:.35},null,2)+'\n');
    process.exit(0);
  }
  project.frames=frames;
  project.camera.shots.at(-1).end=frames;
  result.timing.project_frames=frames;
  result.timing.final_reaction={last_audible_frame:lastAudible,duration_seconds:pause,target_seconds:pauseTarget,
    additional_frames:frames-result.frames,
    settled_seconds:lastAudible===null?null:(frames-Math.max(lastAudible,project.staging.actions.at(-1).end))/project.fps};
  project.dialogue=result.dialogue;
  bundle.fragments.at(-1).end=frames;
  bundle.timing=result.timing;
  bundle.captureAudio=true;
  compileProject(project);
}
await writeFile(out,JSON.stringify(result.status==='ready'?bundle:result,null,2)+'\n');
