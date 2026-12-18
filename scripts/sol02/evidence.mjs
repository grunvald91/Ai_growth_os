import {createHash} from 'node:crypto';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {availableParallelism, platform, arch} from 'node:os';
import {parseProject, jsonSchema} from './project.mjs';

const out = new URL('./artifacts/', import.meta.url);
await mkdir(out, {recursive: true});
const write = (name, value) =>
  writeFile(new URL(name, out), JSON.stringify(value, null, 2) + '\n');

const reports = [];
for (const name of ['not-today', 'backstage']) {
  const bytes = await readFile(new URL(`./fixtures/${name}.json`, import.meta.url), 'utf8');
  const mark = performance.now();
  const project = parseProject(bytes);
  const compileMs = performance.now() - mark;
  const frameStart = performance.now();
  const rendered = Array.from({length: project.frames}, (_, i) => project.frameAt(i));
  const frameSamplingMs = performance.now() - frameStart;
  const sampled = rendered.filter((x, i) => i === 0 || i === rendered.length - 1 ||
    rendered[i - 1].shot.id !== x.shot.id || rendered[i - 1].actions.join() !== x.actions.join());
  const hash = value => createHash('sha256').update(value).digest('hex');
  reports.push({name, sourceHash: hash(bytes), timelineHash: hash(JSON.stringify(rendered)),
    fps: project.fps, frames: project.frames, compileMs, frameSamplingMs});
  await write(`${name}-timeline.json`, {project: name, tracks: project.tracks(), sampled});
}
await write('project.schema.json', jsonSchema());
for (const role of ['world', 'staging', 'camera', 'dialogue', 'sound']) {
  await write(`${role}.schema.json`, jsonSchema(role));
}
const report = {sourceSha: process.env.SOL02_SOURCE_SHA ?? null, node: process.version,
  platform: platform(), arch: arch(), logicalCPUs: availableParallelism(),
  runnerImage: process.env.ImageVersion ?? null, reports,
  nodeMaxRSSKiB: process.resourceUsage().maxRSS};
await write('report.json', report);
console.log(JSON.stringify(report));
