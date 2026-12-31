"""Finite, compositional RU clause grammar -- not a natural-language model.

Only recognized complete clauses are accepted. Unknown prose is not routed to
a demonstration storyboard. The user never supplies frame numbers or motion IDs.
Role results are explicit offline simulations; SOL-10 remains independent.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from .lexical import (SUBJECT_PRONOUNS, OBJECT_PRONOUNS, NEGATIVE, DIRECTIONS,
                      CONNECTIVE, is_participant_label, name_matches)

REPO = Path(__file__).resolve().parents[3]
PHASES = ('opening', 'cause', 'development', 'key', 'resolution')
NAMES = r'(?:другой человек|другой мужчина|[А-ЯЁа-яё]{1,40})'
CLOCK = r'(?P<clock>(?:[01]\d|2[0-3]):[0-5]\d)'
# Whole *clause* patterns, never whole descriptions/project identifiers.
GRAMMAR = (
    ('exit', r'(?:выходит|вышел|выбегает) из дома(?: с (?:коробкой|посылкой)(?: в руках)?)?'),
    ('knock', r'(?:стучит|постучал|стучится)(?: (?P<count>\d+|один|два|три|четыре|пять) раз(?:а)?)? в дверь'),
    ('open', r'(?:открывает|открыл)(?: (?:входную )?дверь)?'),
    ('look_prop', r'(?:смотрит|взглянул|глядит|взглядывает) на (?:коробку|посылку)'),
    ('say', r'(?:(?P<direction>смущ[её]нно|радостно|спокойно|грустно|взволнованно) )?(?:говорит|отвечает|сказал|произносит):?\s*(?P<quote>Q\d+Q)'),
    ('thank', r'(?:(?P<direction>радостно|смущ[её]нно|спокойно|грустно|взволнованно) )?(?:благодарит|говорит спасибо)(?: (?P<target>его|ему|её|ее|ей|[А-ЯЁа-яё]+))?'),
    ('run', r'(?:торопится|спешит|бежит|поспешил) к (?:автомобилю|машине)'),
    ('trip', r'(?:спотыкается|споткнулся)(?: о бордюр)?'),
    ('recover', r'(?:восстанавливает|восстановил|возвращает) равновесие'),
    ('watch', r'(?:проверяет|сверяется с|смотрит на|взглянул на) час(?:ы|ами)(?:\s*\(?' + CLOCK + r'\)?)?'),
    ('continue', r'(?:продолжает движение|бежит дальше|продолжает бежать|снова бежит к (?:машине|автомобилю))'),
    ('approach', r'(?:подходит|подош[её]л|приближается) к (?P<target>[А-ЯЁа-яё]+)'),
    ('accept', r'(?:принимает|бер[её]т|получает) (?:коробку|посылку)(?: из рук)?(?: от (?P<target>[А-ЯЁа-яё]+))?'),
)
DISPLAY = {'door':'Дверь дома', 'car':'Автомобиль', 'watch':'Наручные часы', 'parcel':'Коробка', 'curb':'Бордюр'}
MIN = {'open_gate':1.6,'cross_out':2.0,'approach_gate':2.4,'knock_gate':1.5,
       'observe_prop':2.0,'stand':2.2,'run_toward_vehicle':2.5,'trip_on':2.3,
       'regain_balance':1.5,'withdraw_gate':2.5,'clear_threshold':2.0,'observe_time':2.5,'approach_vehicle':4.2,
       'approach_holder':4.5,'handover_prop':2.2}
PHYSICAL = {'open_gate':'открывает дверь', 'cross_out':'выходит через проём',
            'withdraw_gate':'освобождает зону открывания двери','clear_threshold':'отходит от порога', 'approach_gate':'подходит к двери', 'knock_gate':'стучит в дверь',
            'observe_prop':'смотрит на коробку', 'stand':'говорит, оставаясь на месте',
            'run_toward_vehicle':'торопится к автомобилю', 'trip_on':'спотыкается о бордюр',
            'regain_balance':'восстанавливает равновесие', 'observe_time':'смотрит на часы',
            'approach_vehicle':'продолжает путь к автомобилю', 'approach_holder':'подходит к человеку с коробкой',
            'handover_prop':'передаёт коробку другому человеку'}


UNAVAILABLE = (
    (r'забыл|забыла|замечает|заметил', 'recognition_or_absence', 'No calibrated visible recognition of a missing object'),
    (r'забирает|поднимает|поднял', 'free_prop_pickup', 'No calibrated pickup/grasp of an initially unheld object'),
    (r'возвращаетс|вернулс', 'return_path', 'Offline grammar does not resolve return destination'),
    (r'навстречу|друг другу', 'reciprocal_actor_gait', 'No independently calibrated simultaneous approach paths'),
    (r'узна[юе]т', 'recognition', 'No calibrated recognition reaction'),
    (r'приветств', 'greeting', 'No calibrated reciprocal greeting action'),
    (r'вертол[её]т|летит|пол[её]т', 'flight', 'No helicopter asset or aerodynamic motion primitive'),
    (r'ныря|плыв|под водой', 'underwater', 'No water environment or swimming motion'),
    (r'руш|разруш', 'destruction', 'No destructible structures or debris dynamics'),
    (r'толп|сто человек|много человек', 'crowd', 'No independently calibrated multi-actor crowd trajectories'),
)


def restricted_detail(clause, author=None):
    author = clause if author is None else author
    if NEGATIVE.search(author):
        return dict(status='unsupported_capability',clause=clause,missing='explicit_negation',
                    reason='Negative requirement must not turn into a positive action; no verified negative-action staging',
                    equivalent=None,negated=True)
    return next((dict(status='unsupported_capability',clause=clause,missing=kind,reason=reason,equivalent=None)
                 for pattern,kind,reason in UNAVAILABLE if re.search(pattern,author,re.I)),
                dict(status='unsupported_capability',clause=clause,missing='unrecognized_clause',
                     reason='No supported complete clause in the offline grammar; no substitution',equivalent=None))


class Unsupported(ValueError):
    def __init__(self, clause, capability, reason):
        self.detail = dict(status='unsupported_capability', clause=clause,
                           missing=capability, reason=reason, equivalent=None)
        self.details = [self.detail]
        super().__init__(reason)


class Clarification(Unsupported):
    def __init__(self, clause, capability, reason):
        super().__init__(clause, capability, reason)
        self.detail.update(status='clarification_required')


@dataclass
class Clause:
    operation: str
    actor: str
    text: str
    quote: str | None = None
    clock: str | None = None
    target: str | None = None
    count: int | None = None
    target_id: str | None = None
    emotion: str | None = None
    negated: bool = False


def match_action(text):
    return next(((op,m) for op,pattern in GRAMMAR if (m := re.fullmatch(pattern,text,re.I))),None)


def clauses(description):
    quotes = []
    def protect(m):
        quotes.append((m.group(0),m.group(1) if m.group(1) is not None else m.group(2)))
        return f'Q{len(quotes)-1}Q'
    quoted=re.compile(r'«([^«»]+)»|"([^"]+)"')
    if re.search(r'Q\d+Q',quoted.sub('',description)):
        raise Unsupported(description,'quoted speech','Reserved internal quotation marker')
    body = quoted.sub(protect,description.strip())
    if any(c in body for c in '«»"'):
        raise Unsupported(description, 'quoted speech', 'Unbalanced speech quotation')
    def original(part):
        return re.sub(r'Q(\d+)Q',lambda m:quotes[int(m[1])][0],part)
    names = {}
    actor = None
    result = []
    unsupported=[]
    parts=re.split(r'([.;,!?]+|\s+и\s+)', body)
    for index in range(0,len(parts),2):
        raw=parts[index]
        raw = raw.strip()
        if not raw:
            continue
        part = CONNECTIVE.sub('',raw)
        source = original(raw)
        # Negative instructions never traverse positive actor/action resolution.
        # Inspect the actor only to distinguish unknown subject/target from
        # a known but unsupported negative staging.
        if NEGATIVE.search(part):
            prefix=part[:NEGATIVE.search(part).start()].strip()
            explicit=names.get(prefix.casefold())
            if not explicit and prefix and is_participant_label(prefix):
                explicit=(f'actor-{len(names)+1}',prefix)
            continuation=index>0 and (parts[index-1].strip()=='и' or set(parts[index-1])=={','})
            ambiguous=(not explicit and (not actor or len(names)>1 and (bool(prefix) or not continuation)
                                         or bool(prefix) and prefix.casefold() not in SUBJECT_PRONOUNS))
            if not explicit and len(names)<=1 and re.search(r'\b(?:к|от)\s+(?:нему|ней|него|неё|нее)\b',part,re.I):
                ambiguous=True
            detail=restricted_detail(source,part)
            detail.update(actor=explicit[0] if explicit else actor if not ambiguous else None,
                          participants=dict(names.values()))
            if explicit:
                detail['participants'][explicit[0]]=explicit[1]
            if ambiguous:
                detail.update(status='clarification_required',missing='subject_reference',
                              reason='Negative requirement has no uniquely identified subject or target')
            unsupported.append(detail)
            continue
        match = match_action(part)
        if not match:
            subject = re.match(NAMES + r'\s+', part, re.I)
            if subject:
                label = subject.group().strip()
                match=match_action(part[subject.end():])
                if match:
                    key=label.casefold()
                    if key in SUBJECT_PRONOUNS:
                        if not actor or len(names)!=1 or key=='они':
                            raise Clarification(source,'subject_reference','Pronoun has no unique previously introduced actor')
                    elif key in names:
                        actor=names[key][0]
                    elif is_participant_label(label):
                        names[key]=(f'actor-{len(names)+1}',label)
                        actor=names[key][0]
                    else:
                        raise Clarification(source,'subject_reference',
                                            'Subject is not a known participant label or dictionary-confirmed name: '+label)
        if match and not actor:
            raise Clarification(source,'subject_reference','No identified subject for the action')
        if not match:
            unsupported.append(restricted_detail(source,part))
            continue
        op,m = match
        q = m.groupdict().get('quote')
        number=m.groupdict().get('count')
        count=({'один':1,'два':2,'три':3,'четыре':4,'пять':5}.get(number.casefold()) if not number.isdigit() else int(number)) if number else None
        direction=m.groupdict().get('direction')
        result.append(Clause(op,actor,source,quotes[int(q[1:-1])][1] if q else None,
                             m.groupdict().get('clock'),m.groupdict().get('target'),count,
                             emotion=DIRECTIONS.get(direction.casefold()) if direction else None))
    if unsupported:
        exc=Unsupported(description,'unsupported_clauses','One or more clauses cannot be staged')
        exc.details=unsupported
        raise exc
    if not result:
        raise Unsupported(description,'actor_layout','One or two named actors required')
    actors=dict(names.values())
    if len(actors)>2:
        exc=Unsupported(description,'actor_layout','More than two explicitly identified actors')
        exc.detail['participants']=actors
        raise exc
    # Resolve explicit objects conservatively. Never choose a different target
    # merely because a motion primitive only supports it.
    def forms(name):
        key=name.casefold()
        if ' ' in key:return {key}
        if key.endswith(('а','я')):return {key,key[:-1]+'е',key[:-1]+'и',key[:-1]+'ы'}
        if key.endswith(('й','ь')):return {key,key[:-1]+'ю',key[:-1]+'я'}
        return {key,key+'у',key+'а',key+'ю',key+'я'}
    seen=set()
    for row in result:
        seen.add(row.actor)
        if not row.target:continue
        label=row.target.casefold()
        pronouns=OBJECT_PRONOUNS
        if label in pronouns:
            candidates=seen-{row.actor}
        else:
            candidates={i for i,n in actors.items() if label in forms(n) or name_matches(n,row.target)}
        if len(candidates)>1 or label in pronouns and not candidates:
            raise Clarification(row.text,'target_reference','Cannot uniquely resolve explicit target '+row.target)
        if not candidates:
            exc=Unsupported(row.text,{'approach':'approach_target','accept':'transfer_source','thank':'speech_recipient'}[row.operation],
                            'Explicit target is not a calibrated participant: '+row.target)
            exc.detail.update(target=row.target,participants=actors,
                               unresolved_actor_mention=row.target if row.target[0].isupper() else None)
            raise exc
        row.target_id=next(iter(candidates))
        if row.target_id==row.actor:
            raise Clarification(row.text,'target_reference','Self-reference cannot identify another participant')
    return result, actors


def derive_rules(actions,kinds):
    p = subprocess.run(['node',str(REPO/'scripts/sol11/rules.mjs')],input=json.dumps(dict(actions=actions,kinds=kinds)),
                       text=True, capture_output=True, check=True, timeout=15)
    return json.loads(p.stdout)


def make_plan(description, seconds=None):
    rows,names=clauses(description)
    actors=list(names)
    lead=actors[0]
    second=actors[1] if len(actors)==2 else None
    ops={r.operation for r in rows}
    props={}
    if ops & {'exit','knock','open'}: props['door']='door'
    if ops & {'run','continue'}: props['car']='car'
    if 'trip' in ops: props['curb']='curb'
    if 'watch' in ops: props['watch']='watch'
    if ops & {'look_prop','accept'} or any(r.operation=='exit' and re.search(r'коробкой|посылкой',r.text,re.I) for r in rows): props['parcel']='parcel'
    if len(actors)>1 and 'parcel' not in props:
        raise Unsupported(description,'two_actor_layout','SOL-08 secondary actor staging requires a calibrated encounter with a parcel')
    kinds={**dict.fromkeys(actors,'actor'),**props}
    state={}
    for a in actors:
        first=next(r for r in rows if r.actor==a)
        state[a]=dict(zone='inside' if first.operation in ('open','exit') else 'outside',
                      posture='standing',activity='idle',balance='stable',attention='none',reaction='none')
    if 'door' in props:
        state['door']={'openness':'open' if 'parcel' in props and rows[0].operation=='exit' else 'closed'}
    if 'car' in props: state['car']={'openness':'closed','power':'off','ignition':'idle'}
    if 'watch' in props: state['watch']={'clock':(next(r.clock for r in rows if r.operation=='watch') or '09:00'),'wearer':lead}
    if 'curb' in props: state['curb']={'fixed':'true'}
    if 'parcel' in props: state['parcel']={'holder':lead,'grip':'held'}
    plan=[]
    def add(typ, actor, target=None, receiver=None, spoken=None, source='', emotion='спокойствие', clock_value=None, repeat_count=None, speech_target=None):
        if (actor not in actors or target is not None and target not in kinds or receiver is not None and receiver not in actors):
            raise Unsupported(source,typ,'Required actor or object missing')
        plan.append(dict(actor_id=actor,action_type=typ,target_id=target,receiver_id=receiver,
                         spoken=spoken,source=source,emotion=emotion,clock_value=clock_value,repeat_count=repeat_count,speech_target=speech_target))
    gate_open=state.get('door',{}).get('openness')=='open'
    near_gate=set()
    holder=lead
    for r in rows:
        a,op,source=r.actor,r.operation,r.text
        emotion=r.emotion or 'спокойствие'
        if op=='exit':
            if not gate_open:
                add('open_gate',a,'door',source=source); gate_open=True
            add('cross_out',a,'door',source=source)
            if 'parcel' in props:
                add('clear_threshold',a,'door',source=source)
        elif op=='knock':
            if a not in near_gate:
                add('approach_gate',a,'door',source=source); near_gate.add(a)
            add('knock_gate',a,'door',source=source,repeat_count=r.count if r.count is not None else 3)
        elif op=='open':
            # Free the sweep area for an outward-opening door while another
            # actor stands there holding a parcel. This is a geometric
            # preparatory action, not an alternative to the requested opening.
            if lead!=a and lead in near_gate and 'parcel' in props:
                add('withdraw_gate',lead,'door',source=source); near_gate.discard(lead)
            add('open_gate',a,'door',source=source);gate_open=True
        elif op=='look_prop':
            add('observe_prop',a,'parcel',source=source)
        elif op in ('say','thank'):
            add('stand',a,spoken=r.quote or 'Спасибо!',source=source,emotion=emotion,speech_target=r.target_id)
        elif op=='run':add('run_toward_vehicle' if 'trip' in ops else 'approach_vehicle',a,'car',source=source)
        elif op=='trip':add('trip_on',a,'curb',source=source)
        elif op=='recover':add('regain_balance',a,source=source)
        elif op=='watch':add('observe_time',a,'watch',source=source,clock_value=r.clock)
        elif op=='continue':add('approach_vehicle',a,'car',source=source)
        elif op=='approach':
            if a==holder or r.target_id!=holder or not second or 'parcel' not in props:
                raise Unsupported(source,'approach_target','Offline grammar cannot resolve this encounter')
            add('approach_holder',a,r.target_id,r.target_id,source=source)
        elif op=='accept':
            if a!=second or a==holder or (r.target_id is not None and r.target_id!=holder):
                raise Unsupported(source,'handover_prop','Receiving actor must differ from the current holder')
            add('handover_prop',holder,'parcel',a,source=source);holder=a
    if not 5<=len(plan)<=8:
        raise Unsupported(description,'scene_count','SOL-07 requires five to eight meaningful fragments; no filler inserted')
    # One atomic event per fragment. State calculation uses the existing JS rules.
    for i,a in enumerate(plan):
        fid=f'f{i+1}'
        a.update(action_id=f'{fid}-action',source_fragment_id=fid,dependencies=[],required=True,
                 description=PHYSICAL[a['action_type']])
    if any(a['repeat_count'] is not None and not 1<=a['repeat_count']<=5 for a in plan):
        raise Unsupported(description,'knock_count','Calibrated range is one to five impacts')
    raw=[{k:v for k,v in a.items() if k not in ('spoken','source','emotion','speech_target') and v is not None or k in ('target_id','receiver_id')} for a in plan]
    typed=derive_rules(raw,kinds)
    def packed():
        return [{'object_id':oid,'value':channels['clock'] if oid=='watch' else ';'.join(k+'='+v for k,v in channels.items())} for oid,channels in state.items()]
    loc='location'
    entity=lambda i,k,n:dict(id=i,kind=k,name=n,identity=n)
    es=[entity(loc,'location','Двор' if 'door' in props or 'car' in props else 'Улица')]
    es.extend(entity(a,'actor',name) for a,name in names.items())
    es.extend(entity(p,'prop',DISPLAY[k]) for p,k in props.items())
    fragments=[]
    approved=[]
    for i,(a,t) in enumerate(zip(plan,typed,strict=True)):
        fid=a['source_fragment_id']
        before=packed()
        for x in t['preconditions']:
            if state[x['entity_id']].get(x['channel'])!=x['value']:
                raise Unsupported(a['source'],a['action_type'],'Typed state precondition not satisfied: '+str(x))
        for x in t['expected_effects']:
            state[x['entity_id']][x['channel']]=x['value']
        after=packed()
        # Stable local metadata comes from the planner, not user-supplied JSON.
        # The prose after the separator stays readable and links back to input.
        code=':'.join([a['actor_id'],a['action_type'],a['target_id'] or '-',a['receiver_id'] or '-',a['emotion']])
        if a['clock_value'] or a['repeat_count'] is not None or a['speech_target']:
            code+=':'+ (a['clock_value'].replace(':','') if a['clock_value'] else '-')+':'+str(a['repeat_count'] or '-')
            if a['speech_target']:code+=':'+a['speech_target']
        text=code+' | '+names[a['actor_id']]+' '+a['description']
        phase=PHASES[0 if i==0 else 1 if i==1 else 4 if i==len(plan)-1 else 3 if i==len(plan)-2 else 2]
        line_text=a['spoken']
        speaker=a['actor_id']
        # A silent action story has an opening narrator, not a fictional utterance.
        if i==0 and not any(x['spoken'] for x in plan):
            line_text=names[a['actor_id']]+' '+a['description']+'.'
            speaker='narrator'
        # Narration explains action; it does not assert an unobserved result.
        ids=[]
        if line_text:
            lid=f'{fid}-line'
            ids=[lid]
            approved.append(dict(id=lid,speaker=speaker,text=line_text))
        # Requested duration scales only scene estimates; compiled minima win.
        scale=min(1.7,max(.8,(seconds if isinstance(seconds,int) else 18)/18))
        action_seconds=max(MIN[a['action_type']],round(MIN[a['action_type']]*scale,2),
                           len(line_text.split())/2.0+.7 if line_text else 0.)
        fragments.append(dict(id=fid,phase=phase,location=loc,objects=list(state),event=text,
                              before=before,after=after,facts=[],approved_line_ids=ids,action_seconds=action_seconds))
    return dict(outline=dict(main_idea=description,entities=es,fragments=fragments),
                lines=approved,actions=plan,typed=typed,clock=state.get('watch',{}).get('clock'))
