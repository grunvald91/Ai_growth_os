import {readFile,writeFile} from 'node:fs/promises';
import {assemble} from '../sol08/compile.mjs';
const [source,destination]=process.argv.slice(2);
const plan=JSON.parse(await readFile(source,'utf8'));
const bundle=assemble(plan);
if(bundle.status==='assembled')bundle.cameraReviewPolicy='continuity-v2';
await writeFile(destination,JSON.stringify(bundle,null,2)+'\n');
