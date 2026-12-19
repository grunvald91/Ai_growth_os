import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';
import {copyFile, mkdir,mkdtemp,readFile,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join,resolve} from 'node:path';
import {compareKnees,keyframes,validateTrace} from './checks.mjs';

const require=createRequire(new URL('../sol01/package.json',import.meta.url));
const {chromium}=require('playwright');
const {PNG}=require('pngjs');
const out=resolve(process.env.SOL03_OUTPUT??'artifacts');
const speechDir=process.env.SOL04_SPEECH_DIR?resolve(process.env.SOL04_SPEECH_DIR):null;
const voiced=Boolean(speechDir);
const speech=voiced?JSON.parse(await readFile(join(speechDir,'speech-timeline.json'),'utf8')):null;
const voiceHook=voiced?await import('../sol04/render-checks.mjs'):null;
const preflight=process.env.SOL03_PREFLIGHT==='1';
const revision=process.env.SOL05_REVISION_REVIEW==='1';
await mkdir(out,{recursive:true});
const tmp=await mkdtemp(join(tmpdir(),'servgo-sol03-'));
const ff= (tool,args)=>{
  const p=spawnSync(tool,args,{encoding:'utf8',timeout:240000,maxBuffer:16*1024*1024});
  if(p.error)throw p.error;
  if(p.status!==0)throw new Error(`${tool} failed: ${p.stderr.slice(-5000)}`);
  return p.stdout;
};
const types={mjs:'text/javascript',js:'text/javascript',html:'text/html',json:'application/json'};
const files=new Map([['/',['./index.html','html']],['/?dialogue',['./index.html','html']]]);
if(voiced){
  files.set('/sol04/face.mjs',['../sol04/face.mjs','mjs']);
  files.set('/sol04/facial-performance.json',[join(speechDir,'facial-performance.json'),'json']);
}
for(const name of ['page','story','actor','geometry','sets','motion']) files.set(`/sol03/${name}.mjs`,[`./${name}.mjs`,'mjs']);
for(const name of ['project','actions','schema']) files.set(`/sol02/${name}.mjs`,[`../sol02/${name}.mjs`,'mjs']);
for(const name of ['three.module.js','three.core.js']) files.set(`/three/${name}`,[`../sol01/node_modules/three/build/${name}`,'js']);
files.set('/sol02/fixtures/not-today.json',['../sol02/fixtures/not-today.json','json']);
const payloads=new Map(await Promise.all([...files].map(async([url,[file,kind]])=>
  [url,{mime:types[kind],body:await readFile(file.startsWith('/')?file:new URL(file,import.meta.url))}])));
const server=createServer((req,res)=>{
  const f=payloads.get(req.url);
  if(!f){res.writeHead(404).end();return;}
  res.writeHead(200,{'Content-Type':f.mime}).end(f.body);
});
const write=async(name,value)=>writeFile(join(out,name),JSON.stringify(value,null,2)+'\n');
const label=i=>String(i).padStart(3,'0');
const pngFile=i=>join(tmp,`source-${label(i)}.png`);
const report={source_sha:process.env.SOL03_SOURCE_SHA??null,runner:{
  os:process.env.RUNNER_OS,arch:process.env.RUNNER_ARCH,image:process.env.ImageVersion,
},versions:{node:process.version},timings:{},preflight,voiced,errors:[]};
let browser,page;
const timer=performance.now();
try {
  report.versions.ffmpeg=ff('ffmpeg',['-version']).split('\n')[0];
  report.versions.ffprobe=ff('ffprobe',['-version']).split('\n')[0];
  await new Promise((ok,fail)=>server.once('error',fail).listen(0,'127.0.0.1',ok));
  const origin=`http://127.0.0.1:${server.address().port}`;
  browser=await chromium.launch({headless:true,args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','--disable-dev-shm-usage']});
  report.versions.chromium=browser.version();
  page=await browser.newPage({viewport:{width:720,height:1280},deviceScaleFactor:1});
  await page.route('**/*',r=>r.request().url().startsWith(origin+'/')?r.continue():r.abort());
  page.on('pageerror', e=>report.errors.push(String(e).slice(0,600)));
  await page.goto(origin+(voiced?'/?dialogue':'/'),{timeout:20_000});
  await page.waitForFunction(()=>typeof window.renderFrame==='function',{},{timeout:12_000});
  report.webgl=await page.evaluate(()=>window.glInfo);
  assert.match(report.webgl.renderer,/SwiftShader/i);
  report.timings.browser_setup=(performance.now()-timer)/1000;

  const startTrace=performance.now();
  const traces=await page.evaluate(()=>Array.from({length:360},(_,i)=>window.traceFrame(i)));
  const repeat=await page.evaluate(()=>window.traceFrame(217));
  const rig=await page.evaluate(()=>window.rigDiagnostics());
  await write('frame-trace.json',traces);
  if(process.env.SOL03_BASELINE_TRACE){
    const baseline=JSON.parse(await readFile(process.env.SOL03_BASELINE_TRACE,'utf8'));
    const a=baseline[120].hero,b=baseline[192].hero;
    const knee=compareKnees(baseline,traces,Math.atan2(a[2]-b[2],b[0]-a[0]));
    await write('knee-comparison.json',knee);
    const cols=['frame','leg','mode','before_deg','after_deg','before_ground','after_ground'];
    await writeFile(join(out,'knee-comparison.csv'),[cols.join(','),...knee.records.map(row=>
      cols.map(k=>typeof row[k]==='number'?Number(row[k].toFixed(4)):row[k]??'').join(','))].join('\n')+'\n');
    report.knee_angle_comparison=knee.summary;
  } else if(process.env.GITHUB_ACTIONS==='true'&&!voiced) throw new Error('Exact reviewed baseline trace must be supplied in CI');
  report.timings.trace=(performance.now()-startTrace)/1000;
  // Save review frames even when an automatic check fails.
  const keyStart=performance.now();
  const rawKeys=new Map();
  for(const i of keyframes){
    const sample=await page.evaluate(f=>window.renderFrame(f),i);
    const png=Buffer.from(sample.png,'base64');
    await writeFile(join(out,`frame-${label(i)}.png`),png);
    rawKeys.set(i,png);
    report.draw_calls=sample.calls; report.triangles=sample.triangles;
  }
  report.timings.keyframes=(performance.now()-keyStart)/1000;
  const sheet=(prefix)=>ff('ffmpeg',['-nostdin','-v','error','-y','-pattern_type','glob',
    '-i',join(out,`${prefix}-*.png`),'-vf','scale=162:288,tile=4x4:padding=5:margin=6:color=0x202c37',
    '-frames:v','1','-threads','1',join(out,'contact-sheet.png')]);
  sheet('frame');
  const validation=validateTrace(traces,rig,repeat);
  await write('events.json',{schema_version:1,fps:24,source_sha:report.source_sha,events:validation.events});
  report.checks=validation.metrics;
  assert.deepEqual(validation.issues,[], 'Physical staging checks failed');
  if(voiced){
    const original=await page.evaluate(()=>Array.from({length:360},(_,i)=>window.traceOriginal(i)));
    report.voice=voiceHook.checkFaces(traces,original,speech);
    await voiceHook.preflightCloseups(page,speech);
  }

  if(!preflight){
    const startRender=performance.now();
    for(let i=0;i<360;i++) {
      const png=rawKeys.get(i)??Buffer.from((await page.evaluate(f=>window.renderFrame(f),i)).png,'base64');
      await writeFile(pngFile(i),png);
      if(i%60===59)console.log(`Captured ${i+1}/360 frames`);
    }
    const last=await page.evaluate(f=>window.renderFrame(f),225);
    assert.deepEqual(Buffer.from(last.png,'base64'),rawKeys.get(225),'Repeated source frame differs after out-of-order seek');
    report.timings.capture_360=(performance.now()-startRender)/1000;
    if(voiced){
      const startClose=performance.now();
      report.closeups=await voiceHook.renderCloseups({page,out,tmp,ff,speech,speechDir,writeFile});
      report.timings.closeups=(performance.now()-startClose)/1000;
    } else {
    const startProfile=performance.now();
    const gaitFrames=traces.filter(t=>t.gait).map(t=>t.frame);
    for(const [i,f] of gaitFrames.entries()){
      const png=Buffer.from(await page.evaluate(frame=>window.renderProfile(frame),f),'base64');
      await writeFile(join(tmp,`profile-${label(i)}.png`),png);
    }
    const walkSeconds=traces.filter(t=>t.gait==='walk').length/24;
    for(const [speed,label] of [[1,'normal'],[.5,'slow']]){
      const target=join(out,`ServGo-SOL-03-profile-${label}.mp4`);
      const transition=walkSeconds/speed;
      const font='fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf';
      const text=(caption,when)=>`drawtext=${font}:text='${caption}  •  ${speed}x':fontsize=19:`+
        `fontcolor=white:x=20:y=20:box=1:boxborderw=9:boxcolor=black@0.52:enable='${when}'`;
      ff('ffmpeg',['-nostdin','-v','error','-y','-framerate',String(24*speed),'-i',join(tmp,'profile-%03d.png'),
        '-vf',`fps=24,${text('ХОДЬБА',`lt(t,${transition})`)},${text('БЕГ',`gte(t,${transition})`)}`,
        '-c:v','libx264','-preset','fast','-crf','17','-pix_fmt','yuv420p','-movflags','+faststart',target]);
      const probe=JSON.parse(ff('ffprobe',['-v','error','-count_frames','-show_streams','-of','json',target])).streams[0];
      assert.deepEqual([probe.width,probe.height,probe.avg_frame_rate,+probe.nb_read_frames],
        [640,360,'24/1',gaitFrames.length/speed]);
    }
    ff('ffmpeg',['-nostdin','-v','error','-y','-i',join(out,'ServGo-SOL-03-profile-normal.mp4'),
      '-vf',"select='eq(n,16)+eq(n,28)+eq(n,45)+eq(n,70)+eq(n,91)+eq(n,106)',scale=320:180,tile=3x2:padding=6:margin=6:color=0x202c37",
      '-frames:v','1','-threads','1',join(out,'profile-contact-sheet.png')]);
    report.timings.profile_capture_and_encode=(performance.now()-startProfile)/1000;
    }
    if(revision){
      const w=await page.evaluate(()=>window.boardReviewWindow);
      const reviewStarted=performance.now();
      for(const angle of ['side','overhead']){
        for(let f=w.start;f<w.end;f++){
          const snap=await page.evaluate(({f,angle})=>window.renderReview(f,angle),{f,angle});
          await writeFile(join(tmp,`${angle}-${label(f-w.start)}.png`),Buffer.from(snap.png,'base64'));
        }
        ff('ffmpeg',['-nostdin','-v','error','-y','-framerate','24','-i',join(tmp,`${angle}-%03d.png`),
          '-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-movflags','+faststart',
          join(out,`boarding-${angle}.mp4`)]);
      }
      report.reviewWindow=w;
      report.timings.boarding_review=(performance.now()-reviewStarted)/1000;
    }
    await browser.close();browser=undefined;
    const mp4=join(out,voiced?'ServGo-SOL-04.mp4':'ServGo-SOL-03.mp4');
    const startEncode=performance.now();
    ff('ffmpeg',['-nostdin','-v','error','-y','-framerate','24','-i',join(tmp,'source-%03d.png'),
      ...(voiced?['-i',join(speechDir,'dialogue-mix.wav')]:['-f','lavfi','-i','anullsrc=r=48000:cl=mono']),
      '-map','0:v:0','-map','1:a:0','-t','15',
      '-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-b:a','64k','-movflags','+faststart',mp4]);
    report.timings.encode=(performance.now()-startEncode)/1000;
    const probe=JSON.parse(ff('ffprobe',['-v','error','-count_frames','-show_streams','-show_format','-of','json',mp4]));
    await write('ffprobe.json',probe);
    const v=probe.streams.find(x=>x.codec_type==='video'),a=probe.streams.find(x=>x.codec_type==='audio');
    assert.deepEqual([v.width,v.height,v.avg_frame_rate,+v.nb_read_frames,+v.duration,v.codec_name,v.pix_fmt,a?.codec_name],
      [720,1280,'24/1',360,15,'h264','yuv420p','aac']);
    if(voiced) report.audio_decode=voiceHook.checkDecodedAudio({ff,mp4,tmp,speech,speechDir,join});
    if(revision){
      const watchEnd=speech.lines.find(l=>l.lineId==='clock-line').startFrame;
      const candidates=traces.filter(t=>t.frame<watchEnd&&t.watchDisplay?.text==='09:00');
      assert.ok(candidates.length>=8,'Provide at least 8 watch frames before the line');
      ff('ffmpeg',['-nostdin','-v','error','-y','-i',mp4,'-vf',
        `select=between(n\\,${candidates[0].frame}\\,${candidates.at(-1).frame})`,
        '-vsync','0','-threads','1',join(tmp,'decoded-watch-%03d.png')]);
      const scores=[];
      for(const [i,t] of candidates.entries()){
        const {width,height,data}=PNG.sync.read(await readFile(join(tmp,`decoded-watch-${label(i+1)}.png`)));
        const pixels=t.watchDisplay.segments.map(({ndc:[x,y],on})=>{
          const px=Math.round((x+1)*width/2),py=Math.round((1-y)*height/2);
          assert.ok(px>=4&&px<width-4&&py>=4&&py<height-4,'Watch display cropped');
          let bright=0;
          for(let dx=-2;dx<=2;dx++)for(let dy=-2;dy<=2;dy++){
            const offset=((py+dy)*width+px+dx)*4;
            if(data[offset+1]>152&&data[offset+1]-data[offset]>35&&data[offset+1]-data[offset+2]>55)bright++;
          }
          return {px,py,ok:(bright>=13)===on};
        });
        const w=Math.max(...pixels.map(p=>p.px))-Math.min(...pixels.map(p=>p.px));
        scores.push({frame:t.frame,readable:pixels.every(p=>p.ok)&&w>=245,widthPx:w,
          segmentsMatched:pixels.filter(p=>p.ok).length,wristDistanceM:t.watchDisplay.wristDistance});
        assert.ok(t.watchDisplay.wristDistance<.04,'Watch detached from wrist');
      }
      assert.ok(scores.filter(r=>r.readable).length>=8,'Decoded display digits are not readable for eight frames');
      const best=scores.filter(r=>r.readable)[Math.floor(scores.filter(r=>r.readable).length/2)];
      await copyFile(join(tmp,`decoded-watch-${label(candidates.findIndex(t=>t.frame===best.frame)+1)}.png`),join(out,'watch-09-00.png'));
      await write('watch-readability.json',{text:'09:00',method:'decoded H.264 segment contrast / projected width',scores});
      ff('ffmpeg',['-nostdin','-v','error','-y','-i',mp4,'-an','-vf',
        `trim=start_frame=${candidates[0].frame}:end_frame=${candidates.at(-1).frame+1},setpts=2*(PTS-STARTPTS),fps=24`,
        '-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-movflags','+faststart',join(out,'watch-closeup.mp4')]);
      const w=report.reviewWindow;
      ff('ffmpeg',['-nostdin','-v','error','-y','-i',mp4,'-an','-vf',
        `trim=start_frame=${w.start}:end_frame=${w.end},setpts=4*(PTS-STARTPTS),fps=24`,
        '-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-movflags','+faststart',
        join(out,'boarding-quarter-speed.mp4')]);
    }
    const decoded=[];
    for(const i of keyframes){
      const name=join(out,`frame-${label(i)}.png`);
      ff('ffmpeg',['-nostdin','-v','error','-y','-i',mp4,'-vf',`select=eq(n\\,${i})`,
        '-frames:v','1','-threads','1',name]);
      const buf=await readFile(name), {width,height,data}=PNG.sync.read(buf);
      assert.deepEqual([width,height],[720,1280]);
      const colors=new Set();
      for(let n=0;n<data.length;n+=76)colors.add((data[n]>>4)*256+(data[n+1]>>4)*16+(data[n+2]>>4));
      assert.ok(colors.size>18,`Decoded frame has little visible 3D detail: ${i}`);
      decoded.push({i,colors:colors.size,sha256:createHash('sha256').update(buf).digest('hex')});
    }
    assert.equal(new Set(decoded.map(d=>d.sha256)).size,decoded.length);
    sheet('frame');
    report.decoded_keyframes=decoded;
  }
  assert.deepEqual(report.errors,[]);
  report.pass=true;
} catch(e) {
  report.error=String(e.stack??e).slice(0,6000);
  if(browser&&page)await page.screenshot({path:join(out,'failure.png'),timeout:3000}).catch(()=>{});
  if(await readFile(pngFile(225)).then(()=>true).catch(()=>false))await copyFile(pngFile(225),join(out,'source-225.png'));
  console.error(report.error);
  process.exitCode=1;
} finally {
  if(browser) await browser.close().catch(()=>{});
  server.close();
  await rm(tmp,{recursive:true,force:true});
  await write('render-report.json',report);
  console.log(JSON.stringify(report));
}

