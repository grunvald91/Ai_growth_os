"""Private bridge from independently reviewed typed staging to SOL-08.

The same files are consumed by existing SOL-09 speech/sound and SOL-10 Film.
No new renderer, model client, public endpoint or publication path.
"""
import json
from pathlib import Path
import subprocess
from app.content.checkpoint_io import atomic_write
from app.content.sol06.store import key
from app.content.sol08.pipeline import validate_handoff

REPO=Path(__file__).resolve().parents[3]


def assemble_staging(staging,review,inputs,name):
    key(name)
    if staging.get('status')!='planned' or review.get('status')!='fulfilled':
        raise ValueError('independent source review and typed staging required')
    validate_handoff(staging['passport'])
    inputs=Path(inputs)
    inputs.mkdir(parents=True,exist_ok=True)
    planfile=inputs/(name+'-plan.json')
    bundlefile=inputs/(name+'-base-bundle.json')
    atomic_write(inputs,planfile,json.dumps({k:v for k,v in staging.items() if k!='run'},
                  ensure_ascii=False,indent=2).encode()+b'\n')
    subprocess.run(['node','scripts/sol11/assemble.mjs',str(planfile),str(bundlefile)],
                   cwd=REPO,check=True,timeout=30)
    return json.loads(bundlefile.read_bytes())
