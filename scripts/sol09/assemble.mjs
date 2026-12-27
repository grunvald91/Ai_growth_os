import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {assemble} from '../sol08/compile.mjs';

const directory=process.argv[2];
const path=join(directory,'doorstep-plan.json');
const planned=JSON.parse(await readFile(path));
const output=assemble(planned);
await writeFile(join(directory,'doorstep-base-bundle.json'),JSON.stringify(output,null,2)+'\n');
assert.equal(output.status,'assembled',JSON.stringify(output));
assert.ok(output.project.staging.actions.some(a=>a.type==='knock'));
assert.ok(output.project.staging.actions.some(a=>a.type==='parcel-transfer'));
assert.equal(output.project.dialogue.speakers.length,2);
