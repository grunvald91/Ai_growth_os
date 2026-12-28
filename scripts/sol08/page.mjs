import * as T from 'three';
import {createStaging} from './renderer.mjs';
const staging=createStaging(await (await fetch('/bundle.json')).json());
const renderer=new T.WebGLRenderer({antialias:true,preserveDrawingBuffer:true,powerPreference:'low-power'});
renderer.setSize(720,1280);renderer.setPixelRatio(1);
renderer.shadowMap.enabled=true;renderer.shadowMap.type=T.PCFSoftShadowMap;
renderer.outputColorSpace=T.SRGBColorSpace;renderer.toneMapping=T.ACESFilmicToneMapping;
document.body.appendChild(renderer.domElement);
const gl=renderer.getContext(),ext=gl.getExtension('WEBGL_debug_renderer_info');
window.glInfo=gl.getParameter(ext?.UNMASKED_RENDERER_WEBGL??gl.RENDERER);
window.visibilityReview=staging.visibilityReview;
window.carryReview=staging.carryReview;
window.physicalBundle=staging.physicalBundle;
window.traceFrame=f=>staging.setFrame(f);
window.renderFrame=f=>{const trace=staging.setFrame(f);renderer.render(staging.scene,staging.camera);
  return {trace,png:renderer.domElement.toDataURL('image/png').split(',')[1]};};

// Renderer-owned scene state, not the requested action label, determines PNG reuse.
// Canonicalize ephemeral Three.js object UUIDs while preserving references.
window.fingerprintFrame=async f=>{
  const trace=staging.setFrame(f);
  staging.scene.updateMatrixWorld(true);staging.camera.updateMatrixWorld(true);
  const ids=new Map();
  const canonical=JSON.stringify([staging.scene.toJSON(),staging.camera.toJSON()])
    .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi,id=>{
      if(!ids.has(id))ids.set(id,ids.size);
      return 'stable-'+ids.get(id);
    });
  const bytes=new TextEncoder().encode(canonical);
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  return {trace,key:Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('')};
};
