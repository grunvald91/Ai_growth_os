import * as T from '/node_modules/three/build/three.module.js';

const width = 720, height = 1280, fps = 24, frames = 72;
const world = new T.Scene();
world.background = new T.Color(0xbde5ff);
const camera = new T.OrthographicCamera(-4.8, 4.8, 8.533333333, -8.533333333, 0.1, 100);
camera.position.set(0, 11, 16);
camera.lookAt(0, 0, -0.6);
camera.updateMatrixWorld(true);
const canvas = document.querySelector('canvas');
canvas.addEventListener('webglcontextlost', () => { window.renderError = 'WebGL context lost'; });
const renderer = new T.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
renderer.setSize(width, height, false);
const gl = renderer.getContext();
const info = gl.getExtension('WEBGL_debug_renderer_info');
window.glInfo = {
  renderer: info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL),
  vendor: info && gl.getParameter(info.UNMASKED_VENDOR_WEBGL),
  version: gl.getParameter(gl.VERSION),
  maskedRenderer: gl.getParameter(gl.RENDERER),
  three: T.REVISION,
};
const sun = new T.DirectionalLight(0xffefd2, 2.0);
sun.position.set(-5, 12, 6);
world.add(sun, new T.HemisphereLight(0xf0faff, 0x7b7662, 2.0));

function box(parent, size, pos, color, flat = false) {
  const geo = new T.BoxGeometry(...size);
  const Material = flat ? T.MeshBasicMaterial : T.MeshStandardMaterial;
  const mesh = new T.Mesh(geo, new Material({color}));
  mesh.position.set(...pos);
  parent.add(mesh);
  return mesh;
}
box(world, [40, 0.18, 30], [0,-0.13,-1], 0x779562);
box(world, [36, 0.06, 3.9], [0,-0.018,2.1], 0x384355, true);
box(world, [36, 0.08, 0.36], [0,-0.008,-0.05], 0xa39b91);
for (let x = -16; x <= 16; x += 2.2) {
  box(world, [0.83, 0.015, 0.065], [x,0.023,2.02], 0xc3b88a, true);
}
for (const z of [0.32,3.8]) {
  box(world, [36, 0.017, 0.045], [0,0.025,z], 0xd8d6cc, true);
}

const house = new T.Group();
house.position.set(-0.9,0,-3.3);
world.add(house);
box(house, [4.1,0.26,3.45], [0,0.13,0], 0x88847b);
box(house, [3.8,2.14,3.15], [0,1.3,0], 0xd89843, true);
for (const sign of [-1,1]) {
  box(house, [2.28,0.18,3.57], [sign*0.99,2.68,0], 0x3e4961).rotation.z = -sign*0.3;
}
box(house, [0.45,0.89,0.48], [-1.23,2.8,-0.82], 0x845d49);
box(house, [0.95,1.65,0.065], [0,1.08,1.59], 0x373039);
for (const x of [-1.18,1.18]) {
  box(house,[0.81,0.77,0.08],[x,1.61,1.59],0xf1dfbc);
  box(house,[0.66,0.62,0.09],[x,1.61,1.62],0x508096);
  box(house,[0.044,0.65,0.095],[x,1.61,1.66],0xe9dbbc);
}
box(house, [1.01,0.12,1.59], [0,0.015,2.37], 0xc0ad8e);
for (const [x,z,height] of [[-4,-3.5,2.5],[3.3,-4.7,3.0],[4.4,-5.7,2.5],[-3.9,-7,3.1],[2.5,-8,3.8]]) {
  box(world, [0.28,height*0.65,0.28], [x,height*0.325,z], 0x704d35);
  box(world, [1.28,height*0.7,1.22], [x,height*0.79,z], 0x356350);
  box(world, [0.92,0.73,0.89], [x,height*1.13,z], 0x517a54);
}

const car = new T.Group();
world.add(car);
box(car,[2.32,0.46,0.99],[0,0.46,0],0xea403e,true);
box(car,[1.22,0.44,0.87],[-0.22,0.83,0],0xea403e,true);
box(car,[0.97,0.29,0.881],[-0.23,0.83,0],0x3f687c);
box(car,[0.05,0.03,0.89],[-0.2,0.83,0],0xa8bfce);
for (const x of [-0.74,0.76]) {
  for (const z of [-0.46,0.46]) {
    const wheel = new T.Mesh(new T.CylinderGeometry(0.25,0.25,0.23,12),new T.MeshStandardMaterial({color:0x20232b}));
    wheel.rotation.x = Math.PI / 2;
    wheel.position.set(x,0.25,z);
    car.add(wheel);
  }
}
for (const z of [-0.29,0.29]) {
  box(car,[0.07,0.13,0.22],[1.18,0.53,z],0xfbe9c2);
}
window.renderFrame = (index) => {
  if (!Number.isInteger(index) || index < 0 || index >= frames) throw new RangeError('frame index');
  if (window.renderError || gl.isContextLost()) throw new Error('WebGL context lost');
  const seconds = index / fps;
  car.position.set(-2.95 + 2.02 * seconds, 0, 2.85);
  renderer.render(world, camera);
  return canvas.toDataURL('image/png').split(',')[1];
};
