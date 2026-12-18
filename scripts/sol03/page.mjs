import * as T from 'three';
import {compileProject} from '/sol02/project.mjs';
import {notToday} from './story.mjs';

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
const staging=notToday(project);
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
  return {before,rotated,after:staging.car.wheels.map(w=>w.rotation.z)};
};
window.traceFrame=f=>staging.setFrame(f);
