"""Deterministic gates complement, never replace, independent semantic criticism."""
from __future__ import annotations

import re
from collections import Counter

from .domain import state_map, transitions
from .contracts import Brief, DEFAULT_CALL_TO_ACTION

UNCERTAIN_TEXT='Надёжного подтверждения ответа пока нет.'
# Exact, pre-reviewed neutral requests only. No prefix, regex or fuzzy exemption.
NEUTRAL_CTA=frozenset((DEFAULT_CALL_TO_ACTION,'Подпишись, чтобы узнать больше.','Подпишись на канал.','Подпишитесь на канал.'))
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
            for data,agent,label in ((f,'screenwriter','outline'),(e,'screenwriter','event'),(s,'director','scene')):
                vals=state_map(data[side])
                if set(vals)!=ids or len(data[side])!=len(ids) or any(not v.strip() for v in vals.values()):
                    add(agent,'state_transition',f'{label}.{side}: не задано однозначное состояние каждого объекта.')
            planned_states,actual_states=state_map(f[side]),state_map(e[side])
            for oid in sorted(planned_states.keys()|actual_states.keys()):
                if planned_states.get(oid)!=actual_states.get(oid):
                    add('screenwriter','state_transition',
                        f'{oid}: outline.{side} «{planned_states.get(oid)}» ≠ event.{side} «{actual_states.get(oid)}». Локально согласуй событие с планом и соседними фрагментами.'[:400])
        # Equality of all three representations + continuity of this canonical
        # event chain implies continuity of the outline and scene chain as well.
        # Avoid blaming a neighboring scene for a conflicting original plan.
        for oid,val in state_map(e['before']).items():
            if oid in previous and previous[oid]!=val:
                add('screenwriter','state_transition',f'{oid}: предыдущий итог «{previous[oid]}», начало «{val}».'[:400])
        previous.update(state_map(e['after']))
        if transitions(f['before'],f['after'])!=transitions(e['before'],e['after']):
            add('screenwriter','state_transition','Изменения состояния outline и event не совпадают.')
        if (b['role'],b['reveals_answer'])!=(planned['role'],planned['reveals_answer']):
            add('dramaturge','early_reveal','Изменена согласованная роль бита или граница ответа.')
        if b['role'] in ('HOOK','QUESTION') and not b['first_second'].strip():
            add('dramaturge','weak_hook','Не задано наблюдаемое действие первой секунды.')
        lines=d['lines']
        assessments={x['line_id']:x for x in review['speech_checks']}
        if brief.genre=='information' and (set(assessments)!=set(x['id'] for x in lines) or len(assessments)!=len(review['speech_checks'])):
            add('dialogue_writer','unsupported_fact','Нет независимой проверки всех фактических реплик.')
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
            line_facts=set(line['facts'])
            if not line_facts<=set(f['facts']) or len(line_facts)!=len(line['facts']):
                add('dialogue_writer','unsupported_fact','Ссылка на недоступный факт: '+lid)
            if brief.genre=='information':
                assessed=assessments.get(lid,{})
                question=line['text'].rstrip().endswith('?')
                kind=assessed.get('kind')
                verdict=assessed.get('verdict')
                assessment_ids=set(assessed.get('fact_ids',[]))
                if line['text']==UNCERTAIN_TEXT and (research or {}).get('status')!='supported':
                    shown_uncertainty=True
                elif question:
                    if kind=='open_question' and verdict=='not_factual' and not line_facts and not assessment_ids:
                        pass
                    elif (kind=='question_with_claim' and verdict=='supported' and assessment_ids
                          and assessment_ids==line_facts and assessment_ids<=set(f['facts'])):
                        pass
                    else:
                        add('dialogue_writer','unsupported_fact','Неподтверждённое утверждение или предпосылка в вопросе: '+lid)
                elif (not line_facts or len(line_facts)!=1 or any(line['text']!=facts.get(x) for x in line_facts)
                      or verdict!='supported' or kind!='statement' or assessment_ids!=line_facts):
                    add('dialogue_writer','unsupported_fact','Утверждение не имеет независимо подтверждённого факта: '+lid)
                if not question:
                    used_answers.update(answers&line_facts)
                contains_answer=(any(a and a in spoken for a in answer_texts) or bool(answers&line_facts))
                if (line['reveals_answer'] or contains_answer) and planned['role']!='REVEAL':
                    add('dialogue_writer','early_reveal','Ответ вне кульминации: '+lid)
        if set(s['objects'])!=ids or set(s['participants'])!=actors or s['location']!=f['location']:
            add('director','unknown_object','Сцена меняет предметы, место или участников.')
        if s['scene_id']!=fid or s['speech_ids']!=[x['id'] for x in lines]:
            add('director','speech_action','ID сцены или порядок связанных реплик неверен.')
        if (state_map(s['before'])!=state_map(e['before']) or state_map(s['after'])!=state_map(e['after'])
                or transitions(s['before'],s['after'])!=transitions(e['before'],e['after'])):
            add('director','state_transition','Границы или изменения состояния сцены не совпадают с событием сценариста.')
        if e['result'] not in s['result']:
            add('director','contradiction','Результат сцены не сохраняет результат сценариста.')
        if not s['action'].strip() or not s['result'].strip() or e['action'] not in s['action']:
            add('director','missing_action','Не показано запланированное наблюдаемое действие.')
        if brief.genre=='information' and planned['role']!='REVEAL':
            # Literal check only; paraphrases and image spoilers need the critic.
            if any(a and a in norm(s['action']+' '+s['result']) for a in answer_texts):
                add('director','early_reveal','Сцена раскрывает ответ вне кульминации.')
        spoken_seconds=sum(speech_seconds(x) for x in lines)
        pause_seconds=sum(p['ms'] for x in lines for p in x['pauses'])/1000
        action_seconds=e['action_seconds']
        seconds=round(max(action_seconds,s['seconds'],spoken_seconds),2)
        timeline.append({'fragment_id':fid,'scene_id':s['scene_id'],'seconds':seconds,
                         'plan_action_seconds':f['action_seconds'],'action_seconds':action_seconds,
                         'director_seconds':s['seconds'],'speech_seconds':round(spoken_seconds,2),
                         'pause_seconds':round(pause_seconds,2),'kind':'scene'})
    key=next(f['id'] for f in outline['fragments'] if f['phase']=='key')
    for answer in sorted(answers):
        if used_answers[answer]!=1:
            findings.append(issue(key,'dialogue_writer','missing_payoff','Основной факт '+answer+' должен прозвучать ровно один раз.'))
    if brief.genre=='information' and (research or {}).get('status')=='unverified' and not shown_uncertainty:
        findings.append(issue(key,'dialogue_writer','unsupported_fact','Нужно явно сообщить, что ответ не подтверждён.'))
    if brief.cta_position!='off':
        cut={'start':1,'middle':len(timeline)//2,'end':len(timeline)}[brief.cta_position]
        seconds=round(speech_seconds({'text':brief.cta,'pace':'normal','pauses':[]}),2)
        timeline.insert(cut,{'fragment_id':'cta','scene_id':timeline[cut-1]['scene_id'],
                             'seconds':seconds,'speech_seconds':seconds,'kind':'cta','text':brief.cta})
    total=round(sum(x['seconds'] for x in timeline),2)
    if brief.duration!='auto' and total>brief.duration:
        cta_seconds=sum(x['seconds'] for x in timeline if x['kind']=='cta')
        scene_total=round(total-cta_seconds,2)
        if cta_seconds and (scene_total<=brief.duration or cta_seconds>=brief.duration):
            findings.append(issue('cta','owner','duration',
                f'CTA занимает {cta_seconds} с и выводит итог за предел {brief.duration} с; текст владельца не меняется автоматически.'))
        if scene_total>brief.duration and cta_seconds<brief.duration:
            excess=round(scene_total-brief.duration,2)
            worst=max((x for x in timeline if x['kind']=='scene'),key=lambda x:x['seconds'])
            fid=worst['fragment_id']
            # All tied maxima constrain the duration; asking only one agent is ineffective.
            limit=worst['seconds']
            if worst['action_seconds']>=limit-.011:
                findings.append(issue(fid,'screenwriter','duration',
                    f'Оценка действия {worst["action_seconds"]} с удерживает итог; локально сократи action_seconds на доступную часть превышения {excess} с, не нарушая действие.'))
            if worst['director_seconds']>=limit-.011:
                findings.append(issue(fid,'director','duration',
                    f'Длительность сцены {worst["director_seconds"]} с удерживает итог; сократи постановку на доступную часть превышения {excess} с.'))
            if worst['speech_seconds']>=limit-.011:
                detail=(f'Паузы занимают {worst["pause_seconds"]} с; ' if worst['pause_seconds'] else '')
                findings.append(issue(fid,'dialogue_writer','duration',
                    f'Речь занимает {worst["speech_seconds"]} с. {detail}Сократи речь или паузы на доступную часть превышения {excess} с, не меняя утверждённых слов.'))
    elapsed=0
    for row in timeline:
        row['start']=round(elapsed,2)
        elapsed+=row['seconds']
        row['end']=round(elapsed,2)
    # Duplicate warnings remain diagnostics, not more repair calls.
    dedup={(x['fragment_id'],x['agent'],x['code'],x['message']):x for x in findings}
    return list(dedup.values()),timeline,total


def verify_audits(brief,outline,research,topic,boundaries):
    ids=[f['id'] for f in outline['fragments']]
    findings=list(topic['issues'])
    if topic['verdict']!='matching':
        findings.append(issue(ids[0],'screenwriter','topic_drift',
                              'Независимая проверка не подтвердила соответствие исходной теме: '+topic['explanation'][:250]))
    for f in topic['functions']:
        if not f['advances'] or not f['gain'].strip():
            findings.append(issue(f['fragment_id'],'dramaturge','empty_fragment',
                                  'Фрагмент не добавляет смыслового развития: '+f['gain'][:250]))
    if brief.cta_position=='middle':
        cut=len(ids)//2
        if not any(f['advances'] and f['function'] in ('observation','clue','development','conflict','mechanism')
                   for f in topic['functions'][1:cut]):
            findings.append(issue(ids[cut-1],'dramaturge','cta_timing',
                                  'До среднего CTA нет нового наблюдения, подсказки или развития.'))
    if brief.genre=='information' and (research or {}).get('answer_fact_ids') and not topic['causal_demonstration']:
        key=next(f['id'] for f in outline['fragments'] if f['phase']=='key')
        findings.append(issue(key,'director','missing_payoff','Независимый критик не увидел наглядной демонстрации причин и следствий.'))
    for b in boundaries:
        findings.extend(b['issues'])
        if b['verdict']!='consistent' and not any(i['severity']=='blocking' for i in b['issues']):
            findings.append(issue(b['right_id'],'director','state_transition',
                                  'Неподтверждённая непрерывность с предыдущим фрагментом: '+b['explanation'][:250]))
    return findings


def cta_context(brief, outline, timeline):
    if brief.cta_position=='off':
        return None
    cut=next(i for i,t in enumerate(timeline) if t['kind']=='cta')
    key=next(i for i,t in enumerate(timeline)
             if t['fragment_id']==next(f['id'] for f in outline['fragments'] if f['phase']=='key'))
    return {'text':timeline[cut]['text'],'position':brief.cta_position,
            'after_fragment':timeline[cut-1]['fragment_id'],
            'before_fragment':timeline[cut+1]['fragment_id'] if cut+1<len(timeline) else None,
            'before_reveal':cut<key}


def verify_cta(context,research,rows,review):
    if context is None:
        return []
    findings=[]
    def add(code,message):
        findings.append(issue('cta','owner',code,message[:400]))
    text=norm(context['text'])
    answer_ids=set((research or {}).get('answer_fact_ids',[]))
    for f in (research or {}).get('facts',[]):
        if f['id'] in answer_ids and norm(f['claim']) and norm(f['claim']) in text:
            add('early_reveal' if context['before_reveal'] else 'duplicate_answer',
                'CTA дословно содержит основной ответ: '+f['id'])
    if any(norm(l['text'])==text for r in rows.values() for l in r['dialogue']['lines']):
        add('duplicate_cta','CTA дублирует фактическую реплику сценария.')
    if context['text'] not in NEUTRAL_CTA:
        if review is None:
            add('unsupported_fact','Независимая проверка пользовательского CTA не завершена.')
        else:
            codes={'facts':'unsupported_fact','premises':'unsupported_fact','early_reveal':'early_reveal',
                   'repeats_answer':'duplicate_answer','consistency':'contradiction'}
            for k,code in codes.items():
                check=review[k]
                if check['verdict']!='clear':
                    add(code,f'CTA {k} ({check["verdict"]}): {check["explanation"]}')
    return findings
