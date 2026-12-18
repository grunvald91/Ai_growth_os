import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {join as pathJoin} from 'node:path';

export function checkFaces(traces, original, speech){
  const actorLines=speech.lines.filter(l=>l.actor==='hero');
  const narrator=speech.lines.find(l=>l.actor===null);
  const own=s=>actorLines.find(l=>s.frame>=l.startFrame&&s.frame<l.endFrameExclusive);
  for(const [f,t] of traces.entries()){
    const b=original[f];
    for(const k of ['hero','car','doors','feet','seat','wheelAngles','power','actions'])
      assert.deepEqual(t[k],b[k],`SOL-03 biomechanics or world changed in ${k} at frame ${f}`);
    const face=t.facial;
    assert.ok(face,`No face trace at ${f}`);
    assert.equal(face.lineId??null,own(t)?.lineId??null,`Wrong speaker at frame ${f}`);
    if(!own(t)) assert.equal(face.mouth,'closed',`Hero lip movement outside own dialogue at ${f}`);
  }
  for(const l of actorLines){
    const rows=traces.slice(l.startFrame,l.endFrameExclusive);
    assert.ok(rows.some(t=>t.facial.emotion===l.emotion),`Missing player emotion for ${l.lineId}`);
    assert.ok(rows.filter(t=>t.facial.mouth!=='closed').length>=8,`Too few actor mouth samples for ${l.lineId}`);
  }
  const mouthShapes=Array.from(new Set(traces.map(t=>t.facial.mouth))).sort();
  assert.ok(mouthShapes.length>=4,`No usable acoustic mouth variety: ${mouthShapes}`);
  const emotions=Array.from(new Set(traces.map(t=>t.facial.emotion))).sort();
  for(const e of ['neutral','surprised','afraid','disappointed']) assert.ok(emotions.includes(e),e);
  assert.ok(traces.some(t=>t.facial.blink>.75));
  assert.ok(new Set(traces.map(t=>t.facial.gaze.join(','))).size>=12,'Lack of directional gaze');
  return {biomechanical_frames_unchanged:360,animated_mouth_shapes:mouthShapes,emotions,
    narrator_closed_hero_frames:narrator.endFrameExclusive-narrator.startFrame,
    actor_open_mouth_frames:traces.filter(t=>t.facial.mouth!=='closed').length};
}

const speechVisible=t=>t.faceClear&&t.mouthClear===true&&
  [t.face,t.mouthNDC].every(p=>Math.abs(p[0])<.9&&Math.abs(p[1])<.9);
export async function preflightCloseups(page,speech){
  for(const line of speech.lines.filter(l=>l.actor!==null)){
    const failures=await page.evaluate(l=>Array.from({length:l.endFrameExclusive-l.startFrame},(_,i)=>
      window.renderCloseup(l.startFrame+i,false).trace),line)
      .then(rows=>rows.filter(t=>!speechVisible(t)).map(t=>t.frame));
    assert.deepEqual(failures,[],`Closeup mouth occlusion in ${line.lineId}`);
  }
}

export async function renderCloseups({page,out,tmp,ff,speech,speechDir,writeFile}){
  const result=[];
  const profile=speech.lines.filter(x=>x.actor!==null);
  const evidenceImages=[];
  for(const [clipIndex,line] of profile.entries()){
    const prefix=pathJoin(tmp,`close-${line.lineId}`);
    const start=Math.max(0,line.startFrame-2), end=Math.min(360,line.endFrameExclusive+4);
    let focus=0;
    for(let f=start;f<end;f++){
      const sample=await page.evaluate(f=>window.renderCloseup(f),f);
      const png=Buffer.from(sample.png,'base64');
      await writeFile(`${prefix}-${String(f-start).padStart(3,'0')}.png`,png);
      if(f>=line.startFrame&&f<line.endFrameExclusive)
        if(speechVisible(sample.trace))focus++;
    }
    assert.equal(focus,line.endFrameExclusive-line.startFrame,`Face occlusion in ${line.lineId} closeup`);
    const mp4=pathJoin(out,`closeup-${line.lineId}.mp4`);
    ff('ffmpeg',['-nostdin','-v','error','-y','-framerate','24','-i',`${prefix}-%03d.png`,
      '-ss',String(start/24),'-i',pathJoin(speechDir,'dialogue-mix.wav'),
      '-map','0:v:0','-map','1:a:0','-t',String((end-start)/24),
      '-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-b:a','96k',
      '-movflags','+faststart',mp4]);
    const probe=JSON.parse(ff('ffprobe',['-v','error','-count_frames','-show_streams','-of','json',mp4])).streams;
    assert.deepEqual([+probe[0].nb_read_frames,probe[0].width,probe[0].height,probe[1]?.codec_name],[end-start,720,1280,'aac']);
    for(let p=0;p<3;p++){
      const f=Math.min(end-start-1,line.startFrame-start+Math.floor((line.endFrameExclusive-line.startFrame)*(p+.40)/3));
      const name=pathJoin(out,`expression-${clipIndex}-${p}.png`);
      ff('ffmpeg',['-nostdin','-v','error','-y','-i',mp4,'-vf',`select=eq(n\\,${f})`,'-frames:v','1','-threads','1',name]);
      evidenceImages.push(name);
    }
    result.push({lineId:line.lineId,fromFrame:start,toFrameExclusive:end,face_visible_during_speech_frames:focus});
  }
  ff('ffmpeg',['-nostdin','-v','error','-y','-pattern_type','glob','-i',pathJoin(out,'expression-*.png'),
    '-vf','scale=202:360,tile=3x2:padding=6:margin=6:color=0x202c37','-frames:v','1','-threads','1',pathJoin(out,'facial-contact-sheet.png')]);
  return result;
}

export function checkDecodedAudio({ff,mp4,tmp,speech,speechDir,join}){
  const decoded=join(tmp,'decoded.pcm'), expected=join(tmp,'expected.pcm');
  for(const [src,dest] of [[mp4,decoded],[join(speechDir,'dialogue-mix.wav'),expected]])
    ff('ffmpeg',['-nostdin','-v','error','-y','-i',src,'-map','0:a:0','-ar','48000','-ac','1','-f','s16le',dest]);
  const buffer=readFileSync(decoded);
  const pcm=new Int16Array(buffer.buffer,buffer.byteOffset,buffer.byteLength/2);
  const masterBuffer=readFileSync(expected);
  const mix=new Int16Array(masterBuffer.buffer,masterBuffer.byteOffset,masterBuffer.byteLength/2);
  assert.equal(mix.length,720000,'Master must represent precisely 15 seconds');
  assert.ok(Math.abs(pcm.length-mix.length)<=1024,'AAC sample count beyond mono AAC padding');
  let peak=0,gap=0;
  const rows=speech.lines.map(l=>{
    let xx=0,yy=0,xy=0,peakHere=0;
    for(let i=l.startSample;i<l.endSample;i++){
      const a=pcm[i], b=mix[i];
      xx+=a*a;yy+=b*b;xy+=a*b;
      peakHere=Math.max(peakHere,Math.abs(a));
    }
    const match=xy/Math.sqrt(xx*yy);
    assert.ok(match>.94&&peakHere>2000,`Final AAC lost voice content: ${l.lineId}, ${match}`);
    return {lineId:l.lineId,waveformCorrelation:match,peakDbFS:20*Math.log10(peakHere/32768)};
  });
  for(let i=0;i<Math.min(pcm.length,720000);i++){
    peak=Math.max(peak,Math.abs(pcm[i]));
    if(!speech.lines.some(s=>i>=s.startSample-2200&&i<s.endSample+2200)) gap=Math.max(gap,Math.abs(pcm[i]));
  }
  assert.ok(peak<32767&&gap<240,'Overload or unwanted background during dialogue-free gaps');
  return {duration_samples:pcm.length,master_samples:mix.length,peak_dbfs:20*Math.log10(peak/32768),
    peak_outside_dialogue_with_aac_guard:gap,lines:rows};
}
