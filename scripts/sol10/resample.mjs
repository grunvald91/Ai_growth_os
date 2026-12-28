/** Re-evaluate the authoritative SOL-08 staging, never a saved render trace.
 * A session shares scene setup while requests contain only affected intervals. */
import {createInterface} from 'node:readline';
import {readFile, writeFile} from 'node:fs/promises';
import {createStaging} from '../sol08/renderer.mjs';

const bundle=JSON.parse(await readFile(process.argv[2],'utf8'));
const staging=createStaging(bundle);
for await(const line of createInterface({input:process.stdin})){
  const {start,end,output}=JSON.parse(line);
  if(!Number.isInteger(start)||!Number.isInteger(end)||start<0||end>bundle.project.frames||start>=end)throw Error('invalid frame range');
  const rows=[];
  for(let f=start;f<end;f++)rows.push(staging.setFrame(f));
  await writeFile(output,JSON.stringify(rows));
  console.log('sampled');
}

