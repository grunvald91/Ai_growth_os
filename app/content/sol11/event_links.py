"""Fail-closed source evidence over SOL-08 atoms and compiled half-open intervals.

This is not a planner or a grammar: finite lexical evidence only; unrecognised
language is unresolved even if the independent model certifies it.
"""
from collections import defaultdict
import re
from .catalog import ACTIONS
from .lexical import morphology, name_matches
from .source_guard import scan, evidence_errors

# Existing action vocabulary and bounded evidence aliases (not generation rules).
VERBS={
    'knock_gate':('стучать','постучать','стучаться','knock'),
    'open_gate':('открывать','открыть','open'), 'close_gate':('закрывать','закрыть','close'),
    'observe_prop':('смотреть','взглянуть','глядеть','взглядывать','look_prop'),
    'observe_time':('смотреть','взглянуть','проверять','проверить','сверяться','watch'),
    'cross_out':('выходить','выйти','выбегать','exit'), 'cross_in':('входить','войти','enter'),
    'approach_gate':('подходить','подойти','приближаться','approach'),
    'approach_person':('подходить','подойти','приближаться','approach'),
    'approach_holder':('подходить','подойти','приближаться','approach'),
    'approach_vehicle':('подходить','подойти','продолжать','спешить','торопиться','бежать','run','continue'),
    'run_toward_vehicle':('спешить','торопиться','бежать','поспешить','run'),
    'run_carrying':('бежать','run'), 'trip_on':('спотыкаться','споткнуться','trip'),
    'regain_balance':('восстанавливать','восстановить','возвращать','recover'),
    'handover_prop':('передавать','передать','отдавать','отдать','принимать','принять','брать','взять','получать','получить','accept','give'),
    'stand':('стоять','stand'), 'board_vehicle':('садиться','сесть','board'),
    'withdraw_gate':('отходить','отойти','withdraw_gate'),
    'catch_prop':('ловить','поймать','catch'), 'release_prop':('выпускать','выпустить','release'),
}
SPEAK={'говорить','сказать','отвечать','ответить','произносить','произнести','say'}
RECEIVE={'принимать','принять','брать','взять','получать','получить','accept'}
GIVE={'передавать','передать','отдавать','отдать','give'}
OBJECT_WORDS={'door':{'дверь'},'parcel':{'коробка','посылка'},'watch':{'часы'},'car':{'автомобиль','машина'},'curb':{'бордюр'}}
MOTION={'cross_out','cross_in','approach_gate','approach_person','approach_holder','approach_vehicle','run_toward_vehicle','run_carrying','withdraw_gate','clear_threshold'}
OVERLAP_CUE = re.compile(r'\b(?:одновременно|параллельно|на ходу|в то же время)\b', re.I)
WHILE_CUE = re.compile(r'^пока\b(?!\s+что\b)', re.I)
ORDER=re.compile(r'\b(?:затем|потом|после|прежде|сначала|поэтому|в ответ|вследствие|из-за|перед тем)\b',re.I)


def lemmas(text):
    result=set()
    for word in re.findall(r'[\w-]+',text.casefold()):
        result.add(word)
        result.update(p.normal_form for p in morphology().parse(word) if p.is_known)
    return result


def named_destination(author, names, actor):
    # The calibrated approach-to-person primitives require a literal recipient.
    # Check the words following the directional preposition against existing IDs.
    words = re.findall(r'[^\W\d_]+', author.casefold())
    matches = []
    for index, word in enumerate(words):
        if word != 'к' and word != 'ко':
            continue
        for oid, name in names.items():
            tokens = name.casefold().split()
            actual = words[index+1:index+1+len(tokens)]
            if oid != actor and len(tokens) == len(actual) and all(
                lemmas(expected) & lemmas(found) or name_matches(expected.capitalize(), found)
                for expected, found in zip(tokens, actual)
            ):
                matches.append((len(tokens), oid))
    if not matches:
        return set()
    length = max(size for size, _ in matches)
    return {oid for size, oid in matches if size == length}


def interval(event):
    return event['start'],event['end']


def overlap(a,b):
    return max(a[0], b[0]) < min(a[1], b[1])


def sentence_break(left, separator, right):
    """The source slice boundary may leave punctuation outside both clauses."""
    return bool(re.search(r'[.!?;]\s*$', left) or re.search(r'[.!?;]', separator)
                or re.match(r'^\s*[.!?;]', right))


def joined_by_and(left, right):
    # The analyzer may attach the conjunction to either source slice.
    return bool(re.search(r'\bи\s*$', left, re.I) or re.match(r'^\s*,?\s*и\b', right, re.I))


def required_overlap_pairs(requirements, authors, separators):
    """Resolve the scope of existing overlap cues from source order and punctuation."""
    pairs = set()
    for i, requirement in enumerate(requirements):
        rid = requirement['id']
        source = requirement['source']
        author = authors.get(rid, '')
        cue = OVERLAP_CUE.search(author)
        while_cue = WHILE_CUE.match(author)
        if not (cue or while_cue):
            continue

        previous = requirements[i - 1] if i else None
        following = requirements[i + 1] if i + 1 < len(requirements) else None
        starts_sentence = previous is None or sentence_break(
            previous['source'], separators.get(rid, ''), source
        )
        same_sentence_next = following is not None and not sentence_break(
            source, separators.get(following['id'], ''), following['source']
        )
        coordinated_before = not starts_sentence and joined_by_and(previous['source'], source)
        coordinated_after = same_sentence_next and joined_by_and(source, following['source'])

        # X одновременно ... и Y scopes forward. X и одновременно Y scopes
        # backward, even when a third action follows another conjunction.
        opens_coordination = cue and coordinated_after and not coordinated_before
        forward = previous is None or (starts_sentence and while_cue) or opens_coordination
        if forward:
            pairs.add((rid, following['id']) if same_sentence_next else (None, rid))
        elif starts_sentence and cue and cue.start() != 0:
            # An inline cue with no partner cannot borrow the previous
            # sentence. A leading «Одновременно ...» can explicitly do so.
            pairs.add((None, rid))
        else:
            pairs.add((previous['id'], rid))
    return pairs


def check_links(description,analysis,coverage,events,entities):
    errors=[];journal=[]; owners=defaultdict(list); line_owners=defaultdict(list)
    def err(kind,r=None,**detail):
        errors.append(dict(kind=kind,requirement=r,**detail))
    lookup={e['id']:e for e in events}
    if len(lookup)!=len(events):err('duplicate_event_id')
    names={e['id']:e['name'] for e in entities if e['kind']=='actor'}
    kinds={e['id']:e.get('capability') for e in entities if e['kind']=='prop'}
    # Projection is host data. Missing time/action evidence is never accepted.
    if any(not isinstance(e.get('action'),dict) or not isinstance(e.get('start'),int) or
           not isinstance(e.get('end'),int) or e['start']<0 or e['end']<=e['start'] for e in events):
        return dict(status='unresolved',errors=[dict(kind='missing_typed_timing')],links=[],parallel=[])
    for e in events:
        for dep in e['action'].get('dependencies',[]):
            if dep not in lookup or lookup[dep]['end']>e['start']:
                err('typed_dependency_violation',events=[dep,e['id']])
    def resolve(value,table):
        if not value:return set()
        return {k for k,v in table.items() if value==k or name_matches(v or '',value) or
                (v in OBJECT_WORDS and bool(lemmas(value)&OBJECT_WORDS[v]))}
    reqs=analysis['requirements']; rows=coverage['requirements'];reviews={r['requirement_id']:r for r in rows}
    if [r['requirement_id'] for r in rows]!=[r['id'] for r in reqs] or len(reviews)!=len(rows):err('requirement_coverage_order')
    if len({r['id'] for r in reqs})!=len(reqs):err('duplicate_requirement')
    extra=coverage.get('unapproved_events',[])
    if extra:err('unapproved_events',events=extra)
    cursor=0
    authors = {}
    separators = {}
    for req in reqs:
        rid=req['id']; row=reviews.get(rid,{}); ids=row.get('event_ids',[])
        start=description.find(req['source'],cursor)
        if start<0 or re.search(r'\w',description[cursor:start]):err('raw_source_coverage',rid);continue
        separators[rid] = description[cursor:start]
        cursor=start+len(req['source'])
        facts=scan(req['source']); author=' '.join(f['author'] for f in facts); words=lemmas(author)
        authors[rid] = author
        label=lemmas(req['action']); actor=resolve(req['actor'],names)
        # One typed, identifiable principal action or one exact scheduled line.
        if row.get('status') not in ('fulfilled','approved_equivalent') or req['status']!='unresolved' or req['negated']:
            err('unapproved_requirement',rid);continue
        if len(set(ids))!=len(ids) or not ids or not set(ids)<=set(lookup):err('invalid_event_link',rid,events=ids);continue
        if len(actor)!=1:err('unresolved_actor',rid);continue
        aid=next(iter(actor)); linked=[lookup[i] for i in ids]; candidates=[]
        if re.match(r'^\s*и\b', req['source'], re.I) and not any(f['subject'] for f in facts):
            if journal and journal[-1]['actor'] != aid:
                err('implicit_actor_changed', rid, expected=journal[-1]['actor'], actual=aid)
        destinations = named_destination(author, names, aid)
        speech=bool(req['quote'] is not None and words&SPEAK and label&SPEAK)
        perspective='receiver' if words&RECEIVE and not words&GIVE else 'giver'
        targets={kind for kind,ws in OBJECT_WORDS.items() if words&ws}
        allowed={kind for kind,vs in VERBS.items() if kind in ACTIONS and words&set(vs) and (kind in label or label&set(vs))}
        # No contradictory extra verbs are certified by a single atom. Generic
        # ambiguity is narrowed by the explicit target, not by the critic's ID.
        specified=resolve(req['object'],{**names,**kinds})
        recipient=resolve(req['receiver'],names)
        if req['object'] and not specified or req['receiver'] and len(recipient)!=1:err('unresolved_object_or_receiver',rid);continue
        if len(facts)!=1:err('multiple_source_clauses',rid);continue
        if len(targets)>1:err('ambiguous_object',rid);continue
        for e in linked:
            a=e['action']; typ=a['action_type']; target=a.get('target_id'); rec=a.get('receiver_id')
            if speech:
                for line in e.get('lines',[]):
                    if line['speaker']==aid and line['text']==req['quote'] and (not recipient or line.get('addressee') in recipient):
                        candidates.append((e,line,'speech'))
                continue
            owner=rec if typ=='handover_prop' and perspective=='receiver' else a['actor_id']
            if typ not in allowed or owner!=aid:continue
            if targets and kinds.get(target) not in targets:continue
            if typ in {'observe_prop','observe_time','knock_gate','approach_gate','run_toward_vehicle','handover_prop'} and not targets:continue
            if typ=='approach_vehicle' and not targets and not (
                words&{'продолжать'} and any(kinds.get(x['target'])=='car' for x in journal)
            ):continue
            if typ in {'approach_person','approach_holder'} and destinations != {target}:continue
            if typ in {'open_gate','close_gate'} and not targets and not specified and sum(v in ('door','car') for v in kinds.values())!=1:continue
            if specified and target not in specified and not (typ=='handover_prop' and specified=={a['actor_id']} and perspective=='receiver'):continue
            if recipient and rec not in recipient:continue
            # Explicit other named participants must be the target / counterpart, not an unrelated line.
            mentioned={k for k,v in names.items() if k!=aid and any(name_matches(v,w) for f in facts for w in f['named_mentions'])}
            if mentioned and not mentioned<={target,rec,a['actor_id']}:continue
            candidates.append((e,None,perspective if typ=='handover_prop' else 'physical'))
        # One speech cue can overlap several primitives; choose exactly the cited
        # cue, not another line with identical words elsewhere.
        if speech and candidates:
            unique={l['id'] for _,l,_ in candidates}
            if len(unique)==1:candidates=[candidates[0]]
        if len(candidates)!=1:
            err('principal_action_mismatch',rid,linked=ids,allowed=sorted(allowed),speech=speech);continue
        e,line,mode=candidates[0]; a=e['action']; typ=a['action_type']; base=interval(line or e)
        # The old raw anchor verifier sees only the chosen principal and exact
        # scheduled line, never all lines or end-of-fragment state.
        selected=dict(e,lines=[line] if line else [])
        for f in facts:
            for x in evidence_errors(f,req,entities,[selected],handover_perspective=perspective):
                # A line belongs to its speaker, even if another actor moves.
                if speech and x['kind']=='explicit_subject':continue
                err(x['kind'],rid,**{k:v for k,v in x.items() if k!='kind'})
        if req['quote'] is not None and not line:err('missing_speech',rid)
        if req['repetitions'] is not None and req['repetitions']!=(a.get('repeat_count') or 1):err('repeat_count',rid)
        # State claims must be grounded in the principal event, not in unrelated
        # fragment after-state. Free-form states outside the bounded vocabulary fail.
        for side in ('before','after'):
            value=req[side]
            if not value:continue
            relevant={aid,a.get('target_id'),a.get('receiver_id')}
            states=[x['value'] for x in e['state_'+side] if x['entity_id'] in relevant]
            folded=value.casefold().strip()
            aliases={'открыта':'open','открыто':'open','открыт':'open','закрыта':'closed','закрыто':'closed','закрыт':'closed',
                     'равновесие восстановлено':'stable','неустойчив':'unstable'}
            if aliases.get(folded,folded) not in states:err('state_mismatch',rid,side=side,expected=value,actual=states)
        aux=[]
        for other in linked:
            if other['id']==e['id']:continue
            oa=other['action']; ot=oa['action_type']; valid=False
            if speech:
                valid=any(l['id']==line['id'] for l in other.get('lines',[]))
            elif (typ,ot) in {('knock_gate','approach_gate'),('open_gate','withdraw_gate'),('cross_out','open_gate')}:
                valid=oa['target_id']==a['target_id'] and (oa['actor_id']==aid or ot=='withdraw_gate' and any(
                    j['action']=='knock_gate' and j['actor']==oa['actor_id'] and j['target']==oa['target_id'] for j in journal)) and other['end']==e['start']
            elif typ=='cross_out' and ot=='clear_threshold':
                valid=oa['target_id']==a['target_id'] and oa['actor_id']==aid and other['start']==e['end']
            if not valid:err('unjustified_auxiliary',rid,event=other['id'])
            aux.append(other['id'])
            owners[other['id']].append((rid, 'speech' if speech else 'aux', line['id'] if speech else None))
        owners[e['id']].append((rid,mode,line['id'] if line else None))
        if line:line_owners[line['id']].append(rid)
        journal.append(dict(requirement=rid,source=req['source'],event=e['id'],line=line['id'] if line else None,
                            mode=mode,action=typ,author=author,actor=aid,target=a.get('target_id'),receiver=a.get('receiver_id'),
                            start=base[0],end=base[1],dependencies=a['dependencies'],auxiliary=aux))
    if re.search(r'\w',description[cursor:]):err('raw_source_coverage')
    if set(lookup)-set(owners):err('unaccounted_plan_event',events=sorted(set(lookup)-set(owners)))
    for eid,claims in owners.items():
        modes=[m for _,m,_ in claims]; event=lookup[eid]; typ=event['action']['action_type']
        physical=[m for m in modes if m!='speech']; speech_ids=[l for _,m,l in claims if m=='speech']
        valid=(len(physical)<=1 or typ=='handover_prop' and sorted(physical)==['giver','receiver']) and len(speech_ids)==len(set(speech_ids))
        if not valid:err('incompatible_event_reuse',events=[eid],requirements=[r for r,_,_ in claims])
        if not physical and typ!='stand':err('unaccounted_physical_action',events=[eid])
    all_lines={l['id'] for e in events for l in e.get('lines',[])}
    if all_lines-set(line_owners):err('unaccounted_speech',lines=sorted(all_lines-set(line_owners)))
    for lid,claims in line_owners.items():
        if len(claims)!=1:err('incompatible_line_reuse',line=lid,requirements=claims)
    parallel = []
    required_pairs = required_overlap_pairs(reqs, authors, separators)
    by_requirement = {link['requirement']: link for link in journal}
    for first_id, second_id in sorted(required_pairs, key=lambda pair: (pair[0] or '', pair[1])):
        first = by_requirement.get(first_id)
        second = by_requirement.get(second_id)
        first_interval = interval(first) if first is not None else None
        second_interval = interval(second) if second is not None else None
        if first_interval is None or second_interval is None or not overlap(first_interval, second_interval):
            err('required_overlap_missing', second_id, predecessor=first_id,
                first=list(first_interval) if first_interval is not None else None,
                second=list(second_interval) if second_interval is not None else None)

    # All pairs (not just neighbours) protect transitive source chronology.
    for i, left in enumerate(journal):
        for right in journal[i+1:]:
            if left['end'] <= right['start']:
                continue
            pair = (left['requirement'], right['requirement'])
            required = pair in required_pairs
            same = left['event'] == right['event']
            modes = {left['mode'], right['mode']}
            shared = same and modes == {'giver', 'receiver'} and left['action'] == 'handover_prop'
            speech_motion = ('speech' in modes and len(modes) == 2
                             and (left['action'] in MOTION or right['action'] in MOTION))
            optional = speech_motion and same and re.match(r'^\s*и\b', right['source'], re.I)
            allowed = (shared or required or optional) and overlap(interval(left), interval(right))
            if allowed and not ORDER.search(right['author']) and left['event'] not in right['dependencies']:
                kind = 'shared_transfer' if shared else 'parallel_speech_motion' if speech_motion else 'required_overlap'
                parallel.append(dict(first=pair[0], second=pair[1], kind=kind, required=required))
                continue
            err('chronology_violation', right['requirement'], predecessor=left['requirement'],
                first=list(interval(left)), second=list(interval(right)))
    return dict(status='unresolved' if errors else 'fulfilled',errors=errors,links=journal,parallel=parallel)
