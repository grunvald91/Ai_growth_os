"""Deterministic gates complement, never replace, independent semantic criticism."""
from __future__ import annotations

import re
from collections import Counter

from .domain import state_map
from .contracts import Brief

UNCERTAIN_TEXT='Надёжного подтверждения ответа пока нет.'
WORDS=re.compile(r'[\w]+(?:[-’][\w]+)*',re.UNICODE)


def norm(text):
    return ' '.join(WORDS.findall(text.casefold()))


def speech_seconds(line):
    speed={'slow':1.8,'normal':2.5,'fast':3.2}[line['pace']]
    return len(WORDS.findall(line['text']))/speed+sum(p['ms'] for p in line['pauses'])/1000


def issue(fid,agent,code,message,severity='blocking'):
    return dict(fragment_id=fid,agent=agent,code=code,message=message,severity=severity)


def verify(brief: Brief, outline, dramaturgy, research, rows):
    """Return concrete issues and preliminary timing. No timing is measured audio."""
    findings=[]
    previous={}
    seen_lines={}
    seen_ids=set()
    entities={o['id']:o for o in outline['entities']}
    approved={x.id:x.model_dump() for x in brief.approved_lines}
    facts={f['id']:f['claim'] for f in (research or {}).get('facts',[]) if f['verdict']=='supported'}
    answers=set((research or {}).get('answer_fact_ids',[]))
    answer_texts=[norm(facts[x]) for x in answers]
    used_answers=Counter()
    shown_uncertainty=False
    timeline=[]
    for f,planned in zip(outline['fragments'],dramaturgy['beats'],strict=True):
        fid=f['id']
        r=rows[fid]
        e,b,d,s,review=(r[k] for k in ('event','beat','dialogue','scene','review'))
        findings.extend(review['issues'])
        def add(agent,code,msg,severity='blocking'):
            findings.append(issue(fid,agent,code,msg,severity))
        ids=set(f['objects'])
        if set(e['objects'])!=ids or len(e['objects'])!=len(ids) or set(e['facts'])!=set(f['facts']):
            add('screenwriter','unknown_object','Состав объектов или фактов изменён относительно фрагмента.')
        if not all(e[k].strip() for k in ('cause','action','result')):
            add('screenwriter','missing_action','Нет причины, наблюдаемого действия или результата.')
        for side in ('before','after'):
            vals=state_map(e[side])
            if set(vals)!=ids or len(e[side])!=len(ids) or any(not v.strip() for v in vals.values()):
                add('screenwriter','state_transition','Не задано однозначное состояние каждого объекта.')
        for oid,val in state_map(e['before']).items():
            if oid in previous and previous[oid]!=val:
                add('screenwriter','state_transition',f'{oid}: предыдущий итог «{previous[oid]}», начало «{val}».')
        previous.update(state_map(e['after']))
        if (b['role'],b['reveals_answer'])!=(planned['role'],planned['reveals_answer']):
            add('dramaturge','early_reveal','Изменена согласованная роль бита или граница ответа.')
        if b['role'] in ('HOOK','QUESTION') and not b['first_second'].strip():
            add('dramaturge','weak_hook','Не задано наблюдаемое действие первой секунды.')
        lines=d['lines']
        required={x:approved[x] for x in f['approved_line_ids']}
        for lid,row in required.items():
            matches=[x for x in lines if x['id']==lid]
            if len(matches)!=1 or matches[0]['text']!=row['text'] or matches[0]['speaker']!=row['speaker']:
                add('dialogue_writer','approved_line',f'Утверждённая реплика {lid} должна быть сохранена дословно.')
        actors={x for x in ids if entities[x]['kind']=='actor'}
        for line in lines:
            lid=line['id']
            if lid in seen_ids:
                add('dialogue_writer','approved_line','Повторяется ID реплики: '+lid)
            seen_ids.add(lid)
            if lid in approved and lid not in required:
                add('dialogue_writer','approved_line','Утверждённая реплика перенесена в другой фрагмент.')
            if ((line['kind']=='narrator' and line['speaker']!='narrator') or
                (line['kind']=='character' and line['speaker'] not in actors) or
                (line['addressee'] is not None and line['addressee'] not in actors)):
                add('dialogue_writer','unknown_object','Неизвестный говорящий или адресат: '+lid)
            words=len(WORDS.findall(line['text']))
            if not words or words>22 or any(p['after_word']>words for p in line['pauses']):
                add('dialogue_writer','dialogue_length','Слишком длинная реплика или некорректная пауза: '+lid)
            if any(norm(x) not in norm(line['text']) for x in line['stress']):
                add('dialogue_writer','dialogue_length','Ударение не относится к тексту: '+lid)
            spoken=norm(line['text'])
            if spoken in seen_lines and lid not in required:
                add('dialogue_writer','duplicate_answer','Повтор текста из '+seen_lines[spoken])
            seen_lines[spoken]=fid
            if brief.cta_position!='off' and spoken==norm(brief.cta):
                add('dialogue_writer','duplicate_cta','CTA добавляется только программно.')
            line_facts=set(line['facts'])
            if not line_facts<=set(f['facts']) or len(line_facts)!=len(line['facts']):
                add('dialogue_writer','unsupported_fact','Ссылка на недоступный факт: '+lid)
            if brief.genre=='information':
                if line_facts:
                    # Each declarative factual line is one explicit, canonical fact.
                    if len(line_facts)!=1 or any(line['text']!=facts.get(x) for x in line_facts):
                        add('dialogue_writer','unsupported_fact','Формулировка не совпадает с подтверждённым фактом: '+lid)
                elif line['text']==UNCERTAIN_TEXT and (research or {}).get('status')!='supported':
                    shown_uncertainty=True
                elif not line['text'].rstrip().endswith('?'):
                    add('dialogue_writer','unsupported_fact','Утверждение без подтверждённого факта: '+lid)
                used_answers.update(answers&line_facts)
                contains_answer=(any(a and a in spoken for a in answer_texts) or bool(answers&line_facts))
                if (line['reveals_answer'] or contains_answer) and planned['role']!='REVEAL':
                    add('dialogue_writer','early_reveal','Ответ вне кульминации: '+lid)
        if set(s['objects'])!=ids or set(s['participants'])!=actors or s['location']!=f['location']:
            add('director','unknown_object','Сцена меняет предметы, место или участников.')
        if s['scene_id']!=fid or s['speech_ids']!=[x['id'] for x in lines]:
            add('director','speech_action','ID сцены или порядок связанных реплик неверен.')
        if s['before']!=e['before'] or s['after']!=e['after']:
            add('director','state_transition','Границы состояния не совпадают с событием сценариста.')
        if not s['action'].strip() or not s['result'].strip() or e['action'] not in s['action']:
            add('director','missing_action','Не показано запланированное наблюдаемое действие.')
        if brief.genre=='information' and planned['role']!='REVEAL':
            # Literal check only; paraphrases and image spoilers need the critic.
            if any(a and a in norm(s['action']+' '+s['result']) for a in answer_texts):
                add('director','early_reveal','Сцена раскрывает ответ вне кульминации.')
        spoken_seconds=sum(speech_seconds(x) for x in lines)
        seconds=round(max(f['action_seconds'],s['seconds'],spoken_seconds),2)
        timeline.append({'fragment_id':fid,'scene_id':s['scene_id'],'seconds':seconds,
                         'speech_seconds':round(spoken_seconds,2),'kind':'scene'})
    key=next(f['id'] for f in outline['fragments'] if f['phase']=='key')
    for answer in sorted(answers):
        if used_answers[answer]!=1:
            findings.append(issue(key,'dialogue_writer','missing_payoff','Основной факт '+answer+' должен прозвучать ровно один раз.'))
    if brief.genre=='information' and (research or {}).get('status')!='supported' and not shown_uncertainty:
        findings.append(issue(key,'dialogue_writer','unsupported_fact','Нужно явно сообщить, что ответ не подтверждён.'))
    if brief.cta_position!='off':
        cut={'start':1,'middle':len(timeline)//2,'end':len(timeline)}[brief.cta_position]
        seconds=round(speech_seconds({'text':brief.cta,'pace':'normal','pauses':[]}),2)
        timeline.insert(cut,{'fragment_id':'cta','scene_id':timeline[cut-1]['scene_id'],
                             'seconds':seconds,'speech_seconds':seconds,'kind':'cta','text':brief.cta})
    total=round(sum(x['seconds'] for x in timeline),2)
    if brief.duration!='auto' and total>brief.duration:
        worst=max((x for x in timeline if x['kind']=='scene'),key=lambda x:x['seconds'])
        agent='dialogue_writer' if worst['speech_seconds']>=worst['seconds']-.01 else 'director'
        findings.append(issue(worst['fragment_id'],agent,'duration',f'Предварительный итог {total} с превышает {brief.duration} с; сократи этот фрагмент без потери смысла.'))
    elapsed=0
    for row in timeline:
        row['start']=round(elapsed,2)
        elapsed+=row['seconds']
        row['end']=round(elapsed,2)
    # Duplicate warnings remain diagnostics, not more repair calls.
    dedup={(x['fragment_id'],x['agent'],x['code'],x['message']):x for x in findings}
    return list(dedup.values()),timeline,total
