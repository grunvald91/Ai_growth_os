import * as T from 'three';
import {compileProject} from '/sol02/project.mjs';
import {notToday} from './story.mjs';
import {hinge, vec} from './geometry.mjs';
import {gait, stance} from './motion.mjs';

const response=await fetch('/sol02/fixtures/not-today.json');
if(!response.ok) throw new Error('Control fixture unavailable');
const project=compileProject(await response.json());
const width=720,height=1280;
const renderer=new T.WebGLRenderer({antialias:true,preserveDrawingBuffer:true,powerPreference:'low-power'});
renderer.setSize(width,height);
renderer.setPixelRatio(1);
renderer.shadowMap.enabled=true;
renderer.shadowMap.type=T.PCFSoftShadowMap;
renderer.outputColorSpace=T.SRGBColorSpace;
renderer.toneMapping=T.ACESFilmicToneMapping;
renderer.toneMappingExposure=1.03;
renderer.domElement.setAttribute('aria-label','Немой воксельный мультфильм «Ну только не сегодня…»');
document.body.appendChild(renderer.domElement);
const voiced=new URLSearchParams(location.search).has('dialogue');
let performanceTrack=null;
if(voiced){
  const rs=await fetch('/sol04/facial-performance.json');
  if(!rs.ok)throw new Error('Facial performance track missing');
  const {validatePerformance}=await import('/sol04/face.mjs');
  performanceTrack=validatePerformance(await rs.json(),{fps:24,frames:360,
    actors:project.snapshot().world.objects.filter(o=>o.kind==='actor').map(o=>o.id)});
  renderer.domElement.setAttribute('aria-label','Озвученный воксельный мультфильм «Ну только не сегодня…»');
}
const staging=notToday(project,voiced?{performance:performanceTrack}:undefined);
const original=voiced?notToday(project):null;
const gl=renderer.getContext();
const ext=gl.getExtension('WEBGL_debug_renderer_info');
window.glInfo={renderer:gl.getParameter(ext?.UNMASKED_RENDERER_WEBGL??gl.RENDERER),vendor:gl.getParameter(ext?.UNMASKED_VENDOR_WEBGL??gl.VENDOR)};
window.renderFrame=(f,capture=true)=>{
  const trace=staging.setFrame(f);
  renderer.render(staging.scene,staging.camera);
  return {trace,png:capture?renderer.domElement.toDataURL('image/png').split(',')[1]:null,
    calls:renderer.info.render.calls,triangles:renderer.info.render.triangles};
};
window.rigDiagnostics=()=>{
  // Exercise reusable axle transform without changing the production/fixture timeline.
  const before=staging.car.wheels.map(w=>w.rotation.z);
  staging.car.setTravel(.314);
  const rotated=staging.car.wheels.map(w=>w.rotation.z);
  staging.car.setTravel(0);
  const panel=hinge(new T.Group(),[3,1,2],Math.PI/2);
  panel.set(1);
  const marker=panel.point([0,0,1]).toArray();
  const a=vec(),b=vec(0,0,-2),move={id:'turned-walk',start:0,end:48,gait:'walk'};
  const planted=gait(a,b,move,48,{startHeading:Math.PI/2,endHeading:Math.PI/2});
  const stanceDelta=Math.max(...planted.feet.map((foot,i)=>
    foot.at.distanceTo(stance(b,Math.PI/2,i===0?-1:1))));
  return {before,rotated,after:staging.car.wheels.map(w=>w.rotation.z),
    hingeMarker:marker.map(x=>+x.toFixed(7)),rotatedGaitError:stanceDelta};
};
window.traceFrame=f=>staging.setFrame(f);

window.renderProfile=f=>{
  if(renderer.domElement.width!==640) renderer.setSize(640,360);
  staging.setProfileFrame(f);
  renderer.render(staging.profileScene,staging.profileCamera);
  return renderer.domElement.toDataURL('image/png').split(',')[1];
};

if(voiced){
  window.traceOriginal=f=>original.setFrame(f);
  window.renderCloseup=(f,capture=true)=>{
    const trace=staging.setFaceCloseup(f);
    if(capture)renderer.render(staging.scene,staging.camera);
    return {trace,png:capture?renderer.domElement.toDataURL('image/png').split(',')[1]:null};
  };
}


window.boardReviewWindow=staging.reviewWindow;
window.renderReview=(f,angle)=>{
  if(renderer.domElement.width!==width) renderer.setSize(width,height);
  const trace=staging.setFrame(f,{reviewAngle:angle});
  renderer.render(staging.scene,staging.camera);
  return {trace,png:renderer.domElement.toDataURL('image/png').split(',')[1]};
};
