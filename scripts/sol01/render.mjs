import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { performance } from 'node:perf_hooks';
import { chromium } from 'playwright';
import { PNG } from 'pngjs';

const out = process.env.SOL01_OUTPUT;
const frames = 72, fps = 24;
const selected = [0,36,71];
const ffmpegBuild = '4.4.2-0ubuntu0.22.04.1';
const label = i => String(i).padStart(3, '0');
const files = new Map([
  ['/', ['index.html', 'text/html']],
  ['/scene.mjs', ['scene.mjs', 'text/javascript']],
  ...['three.module.js','three.core.js'].map(name =>
    ['/node_modules/three/build/' + name, ['node_modules/three/build/' + name, 'text/javascript']]),
]);
const report = {
  source_sha: process.env.SOL01_SOURCE_SHA || null,
  runner: { os: process.env.RUNNER_OS, arch: process.env.RUNNER_ARCH,
    image_os: process.env.ImageOS, image_version: process.env.ImageVersion },
  versions: {node: process.version}, browser_errors: [], timings: {},
};
function run(tool, args) {
  const r = spawnSync(tool, args, {encoding:'utf8', timeout:120_000});
  if (r.error) throw r.error;
  if (r.status !== 0) throw new Error(tool+' failed: '+r.stderr.slice(-4000));
  return r.stdout;
}
function inspect(png) {
  const {width:w, height:h, data} = PNG.sync.read(png);
  assert.deepEqual([w,h],[720,1280]);
  let car=0, carX=0, house=0, road=0;
  for (let y=0;y<h;y++) for (let x=0;x<w;x++) {
    const p=(y*w+x)*4;
    const r=data[p],g=data[p+1],b=data[p+2];
    if (r>180 && g<105 && b<105 && r>2*g && r>2*b) { car++; carX+=x; }
    if (r>175 && g>105 && g<175 && b<100 && r>g+40) house++;
    if (Math.abs(r-56)<10 && Math.abs(g-67)<10 && Math.abs(b-85)<12) road++;
  }
  assert.ok(car>1500 && house>4500 && road>30000,
    'Scene not visible: '+JSON.stringify({car,house,road}));
  return {car_pixels:car, car_center_x:carX/car, house_pixels:house, road_pixels:road};
}
const server = createServer(async (req,res) => {
  const file=files.get(req.url);
  if (!file) { res.writeHead(404).end(); return; }
  try {
    const body=await readFile(new URL(file[0],import.meta.url));
    res.writeHead(200,{'Content-Type':file[1]}).end(body);
  } catch { res.writeHead(500).end(); }
});
const tmp=await mkdtemp(join(tmpdir(),'servgo-sol01-'));
let browser,page;
try {
  report.versions.ffmpeg=run('ffmpeg',['-version']).split('\n')[0];
  report.versions.ffprobe=run('ffprobe',['-version']).split('\n')[0];
  for (const tool of ['ffmpeg', 'ffprobe']) {
    assert.equal(report.versions[tool].split(/\s+/)[2], ffmpegBuild, tool+' build must match the pinned Ubuntu version');
  }
  await new Promise((ok,fail)=>server.once('error',fail).listen(0,'127.0.0.1',ok));
  const origin='http://127.0.0.1:'+server.address().port;
  const start=performance.now();
  report.chromium_flags=['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','--disable-dev-shm-usage'];
  browser=await chromium.launch({headless:true,args:report.chromium_flags});
  report.versions.chromium=browser.version();
  page=await browser.newPage({viewport:{width:720,height:1280},deviceScaleFactor:1});
  await page.route('**/*', route => route.request().url().startsWith(origin+'/') ? route.continue() : route.abort());
  page.on('pageerror', e => report.browser_errors.push(String(e).slice(0,600)));
  page.on('console', msg => {
    if (['error','warning'].includes(msg.type()) && report.browser_errors.length<30) report.browser_errors.push(msg.text().slice(0,600));
  });
  await page.goto(origin+'/', {timeout:20_000});
  await page.waitForFunction(()=>typeof window.renderFrame==='function',{},{timeout:12_000});
  report.webgl=await page.evaluate(()=>window.glInfo);
  assert.match(report.webgl.renderer??'',/SwiftShader/i,'The probe must use software WebGL.');
  report.timings.chromium_setup_seconds=(performance.now()-start)/1000;
  const started=performance.now();
  const render = async i => Buffer.from(await page.evaluate(index=>window.renderFrame(index),i),'base64');
  const raw = [];
  for (let i=0;i<frames;i++) {
    const png=await render(i);
    await writeFile(join(tmp,'frame-'+label(i)+'.png'),png);
    if (selected.includes(i)) raw.push(png);
  }
  assert.deepEqual(await render(36),raw[1],'Frame 36 changed when rendered out of order');
  report.timings.frame_capture_and_repeat_seconds=(performance.now()-started)/1000;
  await browser.close(); browser=undefined;
  const base=PNG.sync.read(raw[0]);
  for (const png of raw.slice(1)) {
    const sample=PNG.sync.read(png);
    // Compare the entire upper half, including the house. The moving car is below it.
    assert.equal(Buffer.compare(base.data.subarray(0,720*640*4),sample.data.subarray(0,720*640*4)),0,
      'Static upper half changed with fixed camera');
  }
  report.static_upper_half_identical=true;
  const mp4=join(out,'sol-01.mp4');
  const encode=performance.now();
  run('ffmpeg',['-nostdin','-hide_banner','-loglevel','error','-y','-framerate',String(fps),
    '-i',join(tmp,'frame-%03d.png'),'-f','lavfi','-i','anullsrc=r=48000:cl=mono',
    '-map','0:v:0','-map','1:a:0','-t','3','-c:v','libx264','-preset','fast','-crf','18',
    '-pix_fmt','yuv420p','-c:a','aac','-b:a','64k','-movflags','+faststart',mp4]);
  report.timings.ffmpeg_encode_seconds=(performance.now()-encode)/1000;
  const probe=run('ffprobe',['-v','error','-count_frames','-show_streams','-show_format','-of','json',mp4]);
  await writeFile(join(out,'ffprobe.json'),probe);
  const metadata=JSON.parse(probe), video=metadata.streams.find(s=>s.codec_type==='video'),
    audio=metadata.streams.find(s=>s.codec_type==='audio');
  assert.deepEqual([video.codec_name,video.pix_fmt,video.width,video.height,video.avg_frame_rate,
    Number(video.nb_read_frames),Number(video.duration),audio?.codec_name,Number(metadata.format.duration)],
    ['h264','yuv420p',720,1280,'24/1',72,3,'aac',3]);
  report.ffprobe_pass=true;
  report.decoded_frames=[];
  for (const i of selected) {
    const dest=join(out,'frame-'+label(i)+'.png');
    run('ffmpeg',['-nostdin','-hide_banner','-loglevel','error','-y','-i',mp4,
      '-vf','select=eq(n\\,'+i+')','-frames:v','1','-threads','1',dest]);
    report.decoded_frames.push({index:i,...inspect(await readFile(dest))});
  }
  for (let i=1;i<selected.length;i++) {
    assert.ok(report.decoded_frames[i].car_center_x-report.decoded_frames[i-1].car_center_x>130,'Car did not move right.');
  }
  report.motion_and_visibility_pass=true;
  report.passed=true;
} catch (error) {
  report.error=String(error.stack??error).slice(0,5000);
  if (browser && page) await page.screenshot({path:join(out,'webgl-failure.png'),timeout:3000}).catch(()=>{});
  for (const i of selected) await copyFile(join(tmp,'frame-'+label(i)+'.png'),join(out,'source-'+label(i)+'.png')).catch(()=>{});
  console.error(report.error);
  process.exitCode=1;
} finally {
  if (browser) await browser.close().catch(()=>{});
  server.close();
  await rm(tmp,{recursive:true,force:true});
  await writeFile(join(out,'render-report.json'),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify(report,null,2));
}
