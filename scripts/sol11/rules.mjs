// Expose the existing SOL-08 deterministic semantics to the offline adapter.
// No new motion implementation, coordinates or fixture-specific rules.
import {actionRule,macroFor} from '../sol08/semantic.mjs';
let body='';
for await (const chunk of process.stdin) body+=chunk;
const {actions,kinds}=JSON.parse(body);
const rows=actions.map(a=>({...a,...actionRule(a,kinds),motion:macroFor[a.action_type]}));
process.stdout.write(JSON.stringify(rows));
