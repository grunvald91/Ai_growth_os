"""Public synthetic SOL-11.2 source and speech contract acceptance."""
from pathlib import Path
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch
import argparse
import asyncio

from app.content.sol11.pipeline import generate,read,write
from scripts.sol11.reaccept import DIALOGUE,PARCEL

# Each variant uses the same generator, not a bespoke scenario function.
DIRECTIONS=[
    ('calm-sad','спокойно говорит','Мне грустно','спокойствие','neutral'),
    ('sad-happy','грустно говорит','Я очень рад','грусть','sad'),
    ('joyful-ending','радостно говорит','Наконец-то всё закончилось','радость','joyful'),
    ('calm-negative','спокойно отвечает','Не подходи','спокойствие','neutral'),
    ('embarrassed-calm','смущённо говорит','Я совершенно спокоен','смущение','embarrassed'),
    ('anxious-reassurance','взволнованно говорит','Ничего страшного','тревога','anxious'),
]
CASES={}
for name,verb,quote,direction,emotion in DIRECTIONS:
    CASES[name]=dict(description=DIALOGUE.replace('спокойно отвечает: «Понятно»',verb+': «'+quote+'»'),
                     status='planned',quote=quote,direction=direction,emotion=emotion)
CASES.update({
    'reported-negation':dict(description='Илья выходит из дома с коробкой. Не подходит к нему, принимает коробку и радостно благодарит.',
                            status='clarification_required',negative=True),
    'negative-opening':dict(description='Не стучит в дверь. '+DIALOGUE,status='clarification_required',negative=True),
    'negative-named':dict(description=DIALOGUE.replace('Курьер стучит','Курьер не стучит'),status='unsupported_capability',negative=True),
    'negative-after-dot':dict(description=DIALOGUE.replace('Человек открывает','Курьер не открывает'),status='unsupported_capability',negative=True),
    'negative-after-comma':dict(description=DIALOGUE.replace('стучит в дверь.','стучит в дверь, не смотрит на коробку.'),
                               status='unsupported_capability',negative=True),
    'negative-in-sequence':dict(description=DIALOGUE.replace('и спокойно отвечает','и не спокойно отвечает'),
                                status='unsupported_capability',negative=True),
    'negative-with-explicit-recipient':dict(description=PARCEL.replace('Павел подходит','Павел не подходит'),
                                            status='unsupported_capability',negative=True),
    'service-word':dict(description=PARCEL.replace('Павел подходит','Однако подходит'),status='clarification_required'),
    'unknown-capitalized':dict(description=PARCEL.replace('Павел подходит','Здание подходит'),status='clarification_required'),
    'unseen-dictionary-name':dict(description=PARCEL.replace('Илья','Арина').replace('к Илье','к Арине').replace('Павел','Леонид'),
                                 status='planned'),
    'literal-quote-ascii':dict(description=DIALOGUE.replace('«Понятно».','"Понятно".',1).replace('«Понятно»','"Нет! 06:47, и Виктор."'),
                              status='planned',quote='Нет! 06:47, и Виктор.',direction='спокойствие',emotion='neutral'),
    'negative-only-in-quote':dict(description=DIALOGUE.replace('«Понятно»','«Не надо. Ни слова!»',1),status='planned'),
})


async def validate_case(name,state,out):
    expected=CASES[name]
    request=dict(description=expected['description'],seconds='auto')
    result=await generate(request,state=state,out=out,project='sol112-'+name,plan_only=True)
    meaning=read(out/'meaning.json')
    assert result['status']==expected['status'],result
    assert not result['publish_allowed'] and not result['real_model_calls']
    if result['status']!='planned':
        assert not (out/'inputs').exists()
        if expected.get('negative'):
            assert any(r['negated'] is True and r['status'] in ('unsupported_capability','clarification_required')
                       for r in meaning['requirements']),meaning
        assert 'Не' not in meaning.get('participants',{}).values()
    else:
        assert meaning['independent_raw_check']['status']=='fulfilled',meaning
        assert not any(r['negated'] for r in meaning['requirements'])
        staging=read(out/'staging.json')
        passport=staging['passport']
        if expected.get('quote') is not None:
            from scripts.sol09.demo import FixtureRoles,approved_lines,cue_input,decide
            lines=approved_lines(passport)
            line=next(l for l in lines.values() if l['text']==expected['quote'])
            assert line['emotion']==expected['direction']
            bundle=read(out/'inputs'/('sol11-sol112-'+name+'-base-bundle.json'))
            cue=next(l for l in bundle['project']['dialogue']['speech'] if l['id']==line['id'])
            context=cue_input(cue,line)
            assert context['text']==expected['quote']
            # Run the existing specialized speech director through SOL-06,
            # with a real closed voice contract and no synthetic PCM claim.
            casting,_=await decide(state,'sol112-'+name,'cast',[
                ('voice-'+line['speaker'],'voice_casting_director',line['speaker'],
                 {'speaker':line['speaker'],'character':'direct','available':['ru_dmitriy'],'preference':'ru_dmitriy'})])
            voice=casting['voice-'+line['speaker']]
            result_role,log=await decide(state,'sol112-'+name,'speech',[
                ('line-'+line['id'],'speech_performance_director',line['id'],
                 {'cue':context,'voice':voice,'scene':{'fragment':line['fragment']},'preference':None})])
            direction=result_role['line-'+line['id']]
            assert direction['emotion']==expected['emotion'],direction
            write(out/'speech-direction.json',dict(approved=line,compiled=cue,speech_director=direction,role_log=log))
    return dict(case=name,request=request,expected=expected,result=result)


async def run(out,state):
    out.mkdir(parents=True,exist_ok=True)
    results=[]
    for name in CASES:
        results.append(await validate_case(name,state,out/name))
        write(out/'results.json',results)
        print(name,results[-1]['result']['status'],flush=True)
    await independent_mutations(out,state)


async def independent_mutations(out,state):
    """Public adversarial evidence, including a deliberately corrupt parser."""
    from app.content.sol11 import intent
    from app.content.sol11.offline import clauses
    from scripts.sol11.reaccept import CLOCKS
    description=CASES['calm-sad']['description']
    original=read(out/'calm-sad/staging.json')
    results=[]
    def record(name,source,stage,kind):
        report=intent.audit(source,stage)
        assert report['status']=='unresolved' and any(x['kind']==kind for x in report['independent_raw_check']['errors']),report
        results.append(dict(case=name,source=source,expected_error=kind,critic=report))
    for field,value,kind in [('text','Мне весело','staged_quote'),('emotion','грусть','staged_emotion')]:
        stage=deepcopy(original)
        line=next(l for f in stage['passport']['fragments'].values() for l in f['dialogue']['lines']
                  if l['text']=='Мне грустно')
        line[field]=value
        record('mutated-'+field,description,stage,kind)
    negative=description.replace('Курьер стучит','Курьер не стучит')
    rows,names=clauses(description)
    rows[0]=replace(rows[0],text=rows[0].text.replace('стучит','не стучит'),negated=False)
    with patch.object(intent,'clauses',lambda _: (rows,names)):
        record('lost-negation-shared-parser',negative,original,'lost_negation')
    stage=deepcopy(original)
    next(e for e in stage['passport']['outline']['entities'] if e['kind']=='actor')['name']='Не'
    record('mutated-participant',description,stage,'unconfirmed_participant')
    for name,source,key,before,after,kind in [
        ('mutated-clock',CLOCKS,'clock_value','06:47','06:45','clock_value'),
        ('mutated-count',DIALOGUE.replace('стучит','стучит два раза'),'repeat_count',2,3,'repeat_count')]:
        dest=out/name
        result=await generate(dict(description=source,seconds='auto'),state=state,out=dest,project=name,plan_only=True)
        assert result['status']=='planned',result
        stage=read(dest/'staging.json')
        atom=next(a for k,v in stage['roles'].items() if k.startswith('semantic.') for a in v['actions']
                  if a.get(key)==before)
        atom[key]=after
        record(name,source,stage,kind)
    write(out/'independent-mutations.json',results)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    args=p.parse_args()
    asyncio.run(run(args.out,args.state))
