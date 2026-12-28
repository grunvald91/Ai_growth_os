import asyncio
import json
import sys
import os
from .rebuild import Rebuild
from .verify import verify
from pathlib import Path
from app.content.sol10.pipeline import Film,read

NAMES = ['not-today','doorstep','courier','homecoming','courier-cta']


def load(root,state,name):
    tag = name+('-base' if name in ('not-today','courier','homecoming') else '')
    approved = read(root/'compiled-staging'/(tag+'-plan.json'))['passport']
    return Film(state,'public-fixture',name).load(approved,root/name)


async def main(root,state,out):
    out.mkdir(exist_ok=True,parents=True)
    from .report import controls,summarize,codec_control
    from .endtoend import combined as combined_cases
    films,results,combined = {},[],[]
    for name in NAMES:
        film = load(root,state,name)
        result = await film.inspect(film.assets,1)
        print(name,result['missing'],[(x['category'],x['scene_id'],x['action_id']) for x in result['issues'].values()],flush=True)
        replay = await film.inspect(film.assets,1)
        result['replay'] = replay['operations']
        assert set(result['replay'].values())=={'cached'}
        result['asr'] = film.asr
        films[name] = result
        original=dict(film.assets)
        film.builder = Rebuild(film,root/name,os.getenv('SOL10_SILERO'))
        try:
            baseline = result
            if result['issues']:
                transaction,baseline = await film.repair(film.assets,{},2)
                if transaction['history']:
                    result['repair'],film.assets = verify(film,root/name,out,transaction,baseline)
                assert not baseline['issues'], baseline['issues']
            results.extend(await controls(film,baseline,out))
            result['codec_negative']=await codec_control(film,baseline,out)
            result['rebuild_operations'] = film.builder.log.copy()
            combined.extend(await combined_cases(film,original,out))
        finally:
            film.builder.close()
        calls = []
        async def simulate(cfg,data):
            # Exercise each specialized evidence path without scoring artistic quality.
            assert data and 'passport' not in data and 'project' not in data
            calls.append(dict(role=cfg.role,fields=sorted(data) if isinstance(data,dict) else ['motion_excerpt']))
            return dict(provider=cfg.provider,model=cfg.model,output='{"findings":[]}')
        film.semantic = ('stub','scope-test',simulate)
        simulation = await film.inspect(film.assets,20000)
        assert not simulation['publish_allowed'] and simulation['missing']==result['missing'] and 'real_semantic_critics' in result['missing']
        assert len(calls)==sum(bool(u.excerpt) for u in film.units.values())
        result['simulator'] = dict(calls=calls,verdict='transport_only')
        (out/(name+'.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2))

    summarize(out,films,results,combined)

if __name__=='__main__':
    asyncio.run(main(*map(Path,sys.argv[1:])))

