"""Independent raw-text evidence gate, intentionally not a second story parser.

Only lexical anchors with exact source offsets are asserted. No inferred
action, participant substitution or semantic equivalence is invented here.
The guard consumes the ORIGINAL text and the actual typed stage/line data.
"""
import re
from .lexical import (CHARACTER_LABELS, DIRECTIONS, NEGATIVE, CONNECTIVE,
                      is_participant_label, name_lemmas, name_matches)
from app.content.sol09.prosody import approved_emotion

TIME = re.compile(r'(?<!\d)\d{1,2}:\d{2}(?!\d)')
REPETITION = re.compile(r'\b(\d+|один|два|три|четыре|пять)\s+раз(?:а|ов)?\b',re.I)
COUNT_WORDS = dict(один=1,два=2,три=3,четыре=4,пять=5)


def scan(description):
    """Scan original text, pairing quote delimiters and preserving offsets.

    The scanner does not call offline.clauses, does not match verbs, and
    doesn't consume its output. Mask quoted spans before lexical checks.
    """
    quotes=[]
    masked=list(description)
    open_at=None
    closer=None
    for i,c in enumerate(description):
        if open_at is None:
            if c in ('«','"'):
                open_at=i
                closer='»' if c=='«' else '"'
            elif c=='»':
                raise ValueError('unbalanced source quotation')
        elif c==closer:
            quotes.append(dict(start=open_at,end=i+1,text=description[open_at+1:i]))
            masked[open_at:i+1]=' '*(i+1-open_at)
            open_at=None
    if open_at is not None:
        raise ValueError('unbalanced source quotation')
    author=''.join(masked)
    boundaries=[(m.start(),m.end()) for m in re.finditer(r'[.;,!?]+|\bи\b',author,re.I)]
    rows=[]
    cursor=0
    for start,end in [*boundaries,(len(description),len(description))]:
        lo,hi=cursor,start
        cursor=end
        while lo<hi and description[lo].isspace():lo+=1
        while lo<hi and description[hi-1].isspace():hi-=1
        if lo==hi:continue
        source=description[lo:hi]
        unquoted=author[lo:hi]
        # Local lexical anchors: role labels/name dictionary at clause head,
        # all named mentions, numbers and explicit direction outside quotes.
        subject_text=CONNECTIVE.sub('',unquoted.strip())
        subject_match=re.match(r'(?:другой человек|другой мужчина|[А-ЯЁа-яё]+)\b',subject_text,re.I)
        candidate=subject_match.group() if subject_match else ''
        subject=candidate if is_participant_label(candidate) else None
        mentions=[m.group() for m in re.finditer(r'\b[А-ЯЁ][а-яё]+\b',unquoted)
                  if name_lemmas(m.group())]
        times=TIME.findall(unquoted)
        numeric=re.findall(r'\d+',TIME.sub('',unquoted))
        repeat=[int(x) if x.isdigit() else COUNT_WORDS[x.casefold()]
                for x in REPETITION.findall(unquoted)]
        directions=[DIRECTIONS[m.group().casefold()] for m in re.finditer(r'\b[А-ЯЁа-яё]+\b',unquoted)
                    if m.group().casefold() in DIRECTIONS]
        rows.append(dict(start=lo,end=hi,source=source,author=unquoted.strip(),
                         negated=bool(NEGATIVE.search(unquoted)),negations=NEGATIVE.findall(unquoted),
                         quotes=[q['text'] for q in quotes if lo<=q['start'] and q['end']<=hi],
                         emotions=directions,clocks=times,numbers=numeric,repetitions=repeat,
                         subject=subject,named_mentions=mentions))
    return rows


def evidence_errors(fact, entry, entities, events, line_edit=None, *, handover_perspective="receiver"):
    """Compare lexical anchors against one requirement AND its linked events."""
    errors=[]
    def check(ok,kind,expected,actual):
        if not ok:
            errors.append(dict(kind=kind,source=fact['source'],expected=expected,actual=actual))
    lines={l['id']:l for e in events for l in e.get('lines',[]) if l.get('id')}
    actions=[e['action'] for e in events if 'action' in e]
    if fact['negated']:
        check(entry.get('negated') is True,'lost_negation',True,entry.get('negated'))
        # No verified negative action primitive exists. A positive event or
        # a critic's approval cannot turn the explicit prohibition into one.
        check(False,'negative_staging_unverified',fact['negations'],[a.get('action_type') for a in actions])
    else:
        check(not entry.get('negated'),'invented_negation',False,entry.get('negated'))
    if fact['quotes']:
        check(fact['quotes']==[entry.get('quote')],'source_quote',fact['quotes'],entry.get('quote'))
        expected=list(fact['quotes'])
        if line_edit and line_edit.get('id') in lines and expected==[line_edit.get('before')]:
            expected=[line_edit['after']]
        spoken=[l['text'] for l in lines.values() if l['speaker']!='narrator']
        check(expected==spoken,'staged_quote',expected,spoken)
    if fact['emotions']:
        expected={approved_emotion(v) for v in fact['emotions']}
        check(len(expected)==1 and approved_emotion(entry.get('emotion') or '') in expected,
              'source_emotion',fact['emotions'],entry.get('emotion'))
        spoken=[approved_emotion(l['emotion']) for l in lines.values() if l['speaker']!='narrator']
        check(len(expected)==1 and bool(spoken) and set(spoken)==expected,'staged_emotion',fact['emotions'],spoken)
    if fact['clocks']:
        actual=[a['clock_value'] for a in actions if a.get('clock_value')]
        states=[x['value'] for e in events for x in e.get('state_after',[])
                if x['channel']=='clock']
        check(actual==fact['clocks'] and all(x in states for x in fact['clocks']),
              'clock_value',fact['clocks'],dict(action_values=actual,state_values=states))
    if fact['repetitions']:
        actual=[a.get('repeat_count') for a in actions if a.get('action_type')=='knock_gate']
        check(fact['repetitions']==[entry.get('repetitions')] and actual==fact['repetitions'],
              'repeat_count',fact['repetitions'],actual)
    # Generic numeric facts outside a time/count have no calibrated mapping.
    # Never silently certify them or read numbers out of spoken dialogue.
    remaining=list(fact['numbers'])
    for count in fact['repetitions']:
        if str(count) in remaining:remaining.remove(str(count))
    check(not remaining,'unmapped_number',remaining,[])
    names={e['id']:e['name'] for e in entities if e['kind']=='actor'}
    def matching(mention):
        return {k for k,v in names.items() if name_matches(v,mention)}
    if fact['subject']:
        candidates=matching(fact['subject'])
        row_actor=entry.get('actor')
        actual={a.get('receiver_id') if a.get('action_type')=='handover_prop' and handover_perspective=='receiver' else a.get('actor_id')
                for a in actions}
        check(len(candidates)==1 and (row_actor in candidates or
              any(name_matches(names[k],row_actor or '') for k in candidates)) and bool(candidates&actual),
              'explicit_subject',fact['subject'],dict(actor=row_actor,events=sorted(x for x in actual if x)))
        if fact['quotes']:
            speakers={l['speaker'] for l in lines.values() if l['speaker']!='narrator'}
            check(speakers==candidates,'explicit_speaker',fact['subject'],sorted(speakers))
    involved={a.get(k) for a in actions for k in ('actor_id','receiver_id','target_id')}
    involved.update(l.get(k) for l in lines.values() for k in ('speaker','addressee'))
    for mention in fact['named_mentions']:
        candidates=matching(mention)
        check(len(candidates)==1 and bool(candidates&involved),
              'explicit_participant',mention,sorted(x for x in involved if x in names))
    return errors


def compare(description,requirements,entities,events,line_edit=None):
    """Compare independently scanned clauses with the parsed ledger and links."""
    try:
        facts=scan(description)
    except ValueError as exc:
        return dict(status='unresolved',facts=[],errors=[dict(kind='quoted_source',reason=str(exc))])
    errors=[]
    if [f['source'] for f in facts]!=[r['source'] for r in requirements]:
        errors.append(dict(kind='raw_source_coverage',expected=[f['source'] for f in facts],
                           actual=[r['source'] for r in requirements]))
    lookup={e['id']:e for e in events}
    for fact,entry in zip(facts,requirements):
        if fact['source']!=entry['source']:continue
        linked=[lookup[x['action']] for x in entry['events'] if x['action'] in lookup
                and x['status']=='fulfilled']
        if not linked and entry.get('observed_event') in lookup:
            linked=[lookup[entry['observed_event']]]
        errors.extend(evidence_errors(fact,entry,entities,linked,line_edit))
    # No extra dictionary-unconfirmed actor can be laundered by the composer.
    labels=[f['subject'] for f in facts if f['subject']]
    for entity in entities:
        if entity['kind']=='actor' and not any(name_matches(entity['name'],x) for x in labels):
            errors.append(dict(kind='unconfirmed_participant',actual=entity['name']))
    return dict(status='unresolved' if errors else 'fulfilled',facts=facts,errors=errors)
