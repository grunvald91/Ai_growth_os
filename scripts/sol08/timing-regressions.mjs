import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {assemble} from './compile.mjs';
import {assemble as before} from './.sol082-baseline.mjs';
import {compileProject} from '../sol02/project.mjs';

const out=process.argv[2];
const read=async n=>JSON.parse(await readFile(join(out,n),'utf8'));
const write=(n,v)=>writeFile(join(out,n),JSON.stringify(v,null,2)+'\n');
const interval=l=>l&&[l.start,l.end];
const cta=b=>b.project.dialogue.speech.find(l=>l.id==='line-cta');
const subsequent=b=>b.project.dialogue.speech.filter(l=>l.id!=='line-cta'&&l.start>=cta(b).end)
  .map(l=>({id:l.id,text:l.text,start:l.start,end:l.end,frames:l.end-l.start}));
const inputs=await read('timing-regression-inputs.json');
inputs['cta-4']=await read('courier-cta-plan.json');

const invariant=[];
for(const key of ['not-today-base','courier-base','homecoming-base','door-inside-close','courier-cta']){
  const plan=await read(key+'-plan.json');
  const old=before(plan),current=assemble(plan);
  assert.equal(old.status,'assembled',JSON.stringify(old));
  assert.equal(current.status,'assembled',JSON.stringify(current));
  for(const field of ['world','staging','camera','frames','viewport','fps'])assert.deepEqual(current.project[field],old.project[field],key+' '+field);
  assert.deepEqual(current.visual,old.visual,key+' visual');
  const a=compileProject(old.project),b=compileProject(current.project);
  for(let f=0;f<a.frames;f++){
    assert.deepEqual(b.frameAt(f).objects,a.frameAt(f).objects,key+' frame '+f);
    assert.deepEqual(b.frameAt(f).shot,a.frameAt(f).shot,key+' shot '+f);
  }
  invariant.push({case:key,frames:a.frames,world_staging_camera_and_visual_equal:true,all_object_and_camera_frames_equal:true});
}
await write('sol082-visual-invariance.json',{baseline:'6aa9b9296132dbe6fa5b711dda739362cc94dcc2',cases:invariant});

const cases=[];
for(const [key,seconds] of [['cta-4',1.6],['cta-10',4],['cta-20',8],['cta-23',9.2],['cta-24',9.6],['cta-26',10.4],
  ['fixed-fit',9.2],['fixed-conflict',10.4],['sequence-pauses',10.4]]){
  const plan=inputs[key],old=before(plan),current=assemble(plan);
  assert.equal(old.status,'assembled',JSON.stringify(old));
  assert.equal(plan.preliminary_timing.ctas[0],seconds);
  const previous={cta:interval(cta(old)),lines:subsequent(old),total_frames:old.project.frames};
  if(key==='cta-26'){
    assert.deepEqual(previous.cta,[108,358]);
    assert.deepEqual(previous.lines.map(x=>[x.start,x.end]),[[358,359]]);
  }
  if(key==='fixed-conflict'){
    assert.equal(current.status,'timing_conflict');
    assert.equal(current.ready_for_voiceover,false);
    assert.equal(current.timing_conflict.fragment_id,'s5');
    assert.equal(current.timing_conflict.line_id,'s5-line-1');
    assert.equal(current.timing_conflict.code,'line_does_not_fit_scene');
    cases.push({key,seconds,before:previous,after:current});
    continue;
  }
  assert.equal(current.status,'assembled',JSON.stringify(current));
  assert.equal(cta(current).text,cta(old).text);
  assert.deepEqual(interval(cta(current)),previous.cta);
  assert.deepEqual(current.project.staging,old.project.staging);
  assert.deepEqual(current.visual,old.visual);
  const lines=subsequent(current);
  for(const l of lines){
    const cue=current.timing.cues.find(c=>c.line_id===l.id);
    assert.ok(l.frames>=cue.minimum_frames);
    assert.equal(cue.fragment_id,'s5');
    assert.ok(l.start>=cta(current).end);
  }
  assert.deepEqual(current.project.dialogue.speech.map(l=>l.text),plan.passport.voiceover_text.split('\n'));
  assert.ok(current.project.frames<=1440);
  assert.equal(current.project.frames,Math.max(current.timing.base_visual_frames,lines.at(-1).end));
  if(key==='cta-26'){
    assert.deepEqual(lines.map(x=>[x.start,x.end]),[[358,378]]);
    assert.equal(current.project.frames,378);
  }
  if(key==='sequence-pauses'){
    assert.equal(lines.length,2);
    assert.ok(lines[0].frames>=Math.ceil((2/1.8+.75)*24));
    assert.ok(lines[0].end<=lines[1].start);
  }
  cases.push({key,seconds,before:previous,after:{cta:interval(cta(current)),lines,total_frames:current.project.frames}});
}
const markdown=['| Case | CTA seconds | Prior CTA | Prior line frames | Prior total | New CTA | New line frames | New total |',
  '| --- | ---: | --- | --- | ---: | --- | --- | ---: |'];
for(const c of cases){
  const a=c.after;
  markdown.push('| '+[c.key,c.seconds,c.before.cta.join('–'),c.before.lines.map(x=>x.frames).join(', '),
    c.before.total_frames,a.cta?.join('–')??a.status,a.lines?.map(x=>x.frames).join(', ')??'—',a.total_frames??'—'].join(' | ')+' |');
}
await write('speech-timing-comparison.json',cases);
await writeFile(join(out,'speech-timing-comparison.md'),markdown.join('\n')+'\n');

// Force calibrated motion just over a fixed limit, and force a speech-led
// overflow in auto while calibrated motion alone still fits the 60 s ceiling.
const fixed=structuredClone(inputs['fixed-fit']);
fixed.passport.timeline[0].seconds=30;
const fixedOverflow=assemble(fixed);
assert.equal(fixedOverflow.timing_conflict?.code,'project_duration_limit');
assert.equal(fixedOverflow.timing_conflict.available_frames,720);
const max=structuredClone(inputs['cta-26']);
max.passport.timeline[0].seconds=47;
const autoOverflow=assemble(max);
assert.equal(autoOverflow.status,'timing_conflict');
assert.equal(autoOverflow.ready_for_voiceover,false);
assert.ok(autoOverflow.timing_conflict.required_frames>autoOverflow.timing_conflict.available_frames);
assert.equal(autoOverflow.timing_conflict.code,'line_does_not_fit_scene');

const fixedSilent=structuredClone(inputs['fixed-conflict']);
fixedSilent.passport.fragments.s5.dialogue.lines=[];
const silentFixedOverflow=assemble(fixedSilent);
assert.equal(silentFixedOverflow.timing_conflict?.code,'terminal_duration_conflict');
assert.equal(silentFixedOverflow.timing_conflict.line_id,'line-cta');
assert.equal(silentFixedOverflow.ready_for_voiceover,false);

const revealCase=fragment_id=>{
  const plan=structuredClone(inputs['cta-4']);
  // A synthetic reveal marker on an existing calibrated scene avoids
  // broadening the physical catalog for an information-only regression.
  plan.passport.genre='information';
  for(const b of plan.passport.dramaturgy.beats)b.reveals_answer=b.fragment_id===fragment_id;
  return assemble(plan);
};
const early=revealCase('s4'),beforeCta=revealCase('s2'),safe=revealCase('s5');
assert.equal(early.timing_conflict?.code,'reveal_overlaps_cta');
assert.equal(early.timing_conflict.fragment_id,'s4');
assert.equal(early.timing_conflict.available_frames,7);
assert.equal(early.ready_for_voiceover,false);
assert.equal(beforeCta.timing_conflict?.code,'reveal_overlaps_cta');
assert.equal(beforeCta.timing_conflict.fragment_id,'s2');
assert.equal(beforeCta.timing_conflict.available_frames,0);
assert.equal(safe.status,'assembled',JSON.stringify(safe));
const {visual_start}=safe.timing.reveals[0];
assert.ok(visual_start>=cta(safe).end);
const revealLine=safe.timing.cues.find(c=>c.fragment_id==='s5');
assert.ok(revealLine.start>=cta(safe).end);
await write('timing-conflicts-and-reveal.json',{fixed:fixedOverflow,fixed_silent_finale:silentFixedOverflow,auto:autoOverflow,
  early,before_cta:beforeCta,accepted:{cta_end:cta(safe).end,visual_start,speech_start:revealLine.start}});
