// Resolve the same pinned Three.js as SOL-08's browser import map.
export async function resolve(specifier,context,next) {
  if(specifier==='three')return {url:new URL('../sol01/node_modules/three/build/three.module.js',import.meta.url).href,shortCircuit:true};
  return next(specifier,context);
}

