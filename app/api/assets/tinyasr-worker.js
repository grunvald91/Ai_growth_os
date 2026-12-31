/* TinyASR single-thread WebAssembly adapter. Apache-2.0 upstream: dkaraush/tinyasr.
 * Model and WASM are pinned and verified by the same-origin asset endpoint.
 * Based on the upstream web demo's file API (revision 388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454).
 * All audio lives only in this worker; no microphone, storage or network upload.
 */
'use strict';
let x, model;
function bytes() { return new Uint8Array(x.memory.buffer); }
function str(p) {
  if (!p) return '';
  const m = bytes(); let end = p;
  while (end < m.length && m[end]) end++;
  return new TextDecoder().decode(m.subarray(p, end));
}
function put(b) {
  const p = x.tinyasr_alloc(b.byteLength);
  if (!p) throw new Error('allocation');
  bytes().set(b, p);
  return [p, b.byteLength];
}
function free(a) { x.tinyasr_dealloc(a[0], a[1]); }
async function init(wasm, weights, vad, para) {
  const result = await WebAssembly.instantiate(wasm, {env: {now: () => performance.now() / 1000}});
  x = result.instance.exports;
  const w = put(new Uint8Array(weights)), v = put(new Uint8Array(vad)), e = put(new Uint8Array(512));
  try {
    model = x.tinyasr_load(w[0], w[1], v[0], v[1], e[0], e[1]);
    if (!model) throw new Error('model load');
  } finally { free(w); free(v); free(e); }
  if (para) {
    const p = put(new Uint8Array(para)), err = put(new Uint8Array(512));
    try { x.tinyasr_set_para(model, p[0], p[1], err[0], err[1]); }
    finally { free(p); free(err); }
  }
}
function recognize(pcm, language) {
  const l = put(new TextEncoder().encode(language + '\0')), err = put(new Uint8Array(512));
  let f;
  try { f = x.tinyasr_file_new(model, l[0], 1, err[0], err[1]); }
  finally { free(l); free(err); }
  if (!f) throw new Error('file session');
  let words = [];
  function drain() {
    for (let p; (p = x.tinyasr_file_next(f));) {
      words.push(...JSON.parse(str(p)));
    }
  }
  try {
    for (let i = 0; i < pcm.length; i += 80000) {
      const c = pcm.subarray(i, i + 80000);
      const b = put(new Uint8Array(c.buffer, c.byteOffset, c.byteLength));
      try { x.tinyasr_file_push(f, b[0], c.length); } finally { free(b); }
      drain();
    }
    x.tinyasr_file_finish(f); drain();
    return words.map((w, i) => (i && !w.join && !/^\n/.test(w.text) ? ' ' : '') + w.text).join('').trim();
  } finally { x.tinyasr_file_free(f); }
}
if (typeof self !== 'undefined') self.onmessage = async ({data}) => {
  try {
    if (data.type === 'init') { await init(data.wasm, data.weights, data.vad, data.para); self.postMessage({id:data.id}); }
    else if (data.type === 'recognize') self.postMessage({id:data.id, text:recognize(data.pcm, data.language)});
  } catch (_) { self.postMessage({id:data.id, error:'TinyASR recognition failed'}); }
};
if (typeof module !== 'undefined') module.exports = {init, recognize};
