"""Public synthetic SOL-11.1 acceptance cases. No provider credentials."""
from pathlib import Path
import asyncio
import json
import subprocess
import argparse

from app.content.sol11.pipeline import generate, read, write

CLOCKS='Илья смотрит на часы 06:45. Затем спешит к автомобилю, спотыкается, восстанавливает равновесие, проверяет часы 06:47 и продолжает движение.'
PARCEL='Илья выходит из дома с коробкой. Павел подходит к Илье, принимает коробку и радостно благодарит.'
DIALOGUE='Курьер стучит в дверь. Человек открывает и говорит: «Понятно». Курьер смотрит на коробку и спокойно отвечает: «Понятно».'
CASES={
    'two-clocks':(CLOCKS,'auto','planned'),
    'three-clocks':(CLOCKS.replace('и продолжает движение',', затем проверяет часы 06:49 и продолжает движение'),'auto','planned'),
    'unknown-target':(PARCEL.replace('к Илье','к дереву'),'auto','unsupported_capability'),
    'third-actor':(PARCEL.replace('к Илье','к Виктору'),'auto','unsupported_capability'),
    'ambiguous-pronoun':(PARCEL.replace('и радостно благодарит','. Он радостно благодарит'),'auto','clarification_required'),
    'negation':(DIALOGUE.replace('стучит','не стучит'),'auto','unsupported_capability'),
    'knock-count':(DIALOGUE.replace('стучит','стучит два раза'),'auto','planned'),
    'changed-recipient':(PARCEL.replace('принимает коробку','Виктор принимает коробку'),'auto','unsupported_capability'),
    'two-identical-lines':(DIALOGUE,'auto','planned'),
    'unique-line-edit':(DIALOGUE,'auto','planned'),
    'too-short':(CLOCKS,5,'duration_unachievable'),
    'too-long':(CLOCKS,60,'duration_unachievable'),
    'auto-duration':(CLOCKS,'auto','planned'),
    'unsupported-in-story':(CLOCKS.replace('спотыкается','летит на вертолёте, спотыкается'),'auto','unsupported_capability'),
    'changed-order':(CLOCKS.replace('спотыкается, восстанавливает равновесие','восстанавливает равновесие, спотыкается'),'auto','unsupported_capability'),
}

def request(name):
    description,seconds,_=CASES[name]
    r=dict(description=description,seconds=seconds)
    if name=='unique-line-edit':
        r['line_edit']=dict(before='Понятно',after='Теперь ясно.',line_id='f7-line')
    return r

async def run(out,state,model=None,media=False):
    out.mkdir(parents=True,exist_ok=True)
    (out/'source-sha.txt').write_text(subprocess.check_output(['git','rev-parse','HEAD'],text=True))
    results=[]
    for i,name in enumerate(['two-clocks'] if media else CASES):
        folder=out/name
        r=request(name)
        result=await generate(r,state=state,out=folder,project='reaccept-'+str(i),plan_only=not media,model=model)
        results.append(dict(case=name,request=r,result=result))
        write(out/'results.json',results)
        print(name,result['status'],flush=True)
        if not media:assert result['status']==CASES[name][2],result
        else:
            assert result.get('mp4') and result['blocking']==0,result
            from app.content.sol10.dial import inspect_dials
            trace=read(folder/'media/sol11-reaccept-0-trace.json')
            readings=inspect_dials(folder/'result.mp4',trace)
            # Explicit source expectation, not the renderer's reported clock.
            intervals=[]
            for row in trace:
                if row['watch_readout']:
                    if not intervals or intervals[-1][-1]+1!=row['f']:intervals.append([])
                    intervals[-1].append(row['f'])
            assert len(intervals)==2,intervals
            evidence=[]
            for expected,frames in zip(('06:45','06:47'),intervals,strict=True):
                decoded=[x for x in readings if x['f'] in frames]
                assert len(decoded)==len(frames) and all(x['rendered'] and x['rendered']['reading']==expected and not x['rendered']['inverted'] for x in decoded),decoded
                frame=frames[len(frames)//2]
                path=folder/('clock-'+expected.replace(':','')+'.png')
                subprocess.run(['ffmpeg','-v','error','-i',str(folder/'result.mp4'),'-vf',f'select=eq(n\\,{frame})','-frames:v','1',str(path)],check=True)
                evidence.append(dict(expected=expected,frames=frames,decoded=decoded,control=path.name))
            write(folder/'clock-pixels.json',evidence)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--model',type=Path)
    p.add_argument('--media',action='store_true')
    a=p.parse_args()
    asyncio.run(run(a.out,a.state,a.model,a.media))
