"""Synchronization regressions over the accepted SOL-11.3 fixture."""
import argparse
from copy import deepcopy
from pathlib import Path

from app.content.sol06.contracts import ContractViolation
from app.content.sol11.event_links import check_links
from app.content.sol11.pipeline import write
from app.content.sol11.source_roles import Domain, ROLES, project_events, verify_live_handoff
from scripts.sol11.reaccept113 import claim, documents, requirement

# Negative cases specify the only pair that may report missing overlap.
CASES = {
    'open-and-speak-touching': ('r2', 'r3', [194, 240], [240, 313]),
    'look-and-answer-touching': ('r4', 'r5', [313, 381], [381, 454]),
    'motion-and-speech-gap': ('move', 'r5', [0, 68], [73, 105]),
    'motion-and-speech-touching': ('move', 'r5', [0, 68], [68, 100]),
    'motion-and-speech-overlap': None,
    'motion-and-speech-optional': None,
    'ordinary-sequence': None,
    'overlap-inside-long-sequence': None,
    'leading-while-inside-long-sequence': None,
    'quoted-marker': None,
    'missing-predecessor-evidence': ('r2', 'r3', None, [240, 313]),
}


def move_speech(plan, source_id, destination_id):
    passport = plan['passport']
    source = passport['fragments'][source_id]
    destination = passport['fragments'][destination_id]
    line = source['dialogue']['lines'].pop()
    destination['dialogue']['lines'].append(line)
    source['scene']['speech_ids'] = []
    destination['scene']['speech_ids'] = [line['id']]
    timeline = {row['fragment_id']: row for row in passport['timeline']}
    origin = timeline[source_id]
    timeline[destination_id]['speech_seconds'] = origin['speech_seconds']
    origin['speech_seconds'] = 0


def motion_without_overlap(projection, rows, claims, gap):
    # Move the exact scheduled line onto the existing stand atom. The frame
    # fixture leaves all preceding and following actions in order.
    events = {event['id']: event for event in projection['events']}
    moving = events['f1-action']
    line = moving['lines'].pop()
    standing = events['f7-action']
    start = moving['end'] + gap
    end = start + 32
    standing.update(start=start, end=end, lines=[dict(line, start=start, end=end)])
    shift = end - moving['end']
    for event in projection['events'][1:-1]:
        event['start'] += shift
        event['end'] += shift
        for line in event['lines']:
            line['start'] += shift
            line['end'] += shift
    claims[1]['event_ids'] = ['f7-action']
    assert rows[-1]['id'] == 'stand'
    rows.pop()
    claims.pop()


def scenario(case):
    fixture = 'parallel-motion-and-speech' if case.startswith('motion-') else 'baseline'
    _, analysis, coverage, plan = documents(fixture)
    rows, claims = analysis['requirements'], coverage['requirements']
    if case in ('open-and-speak-touching', 'missing-predecessor-evidence',
                'overlap-inside-long-sequence', 'leading-while-inside-long-sequence'):
        rows[2]['source'] = ' и одновременно говорит: «Понятно»'
    elif case == 'look-and-answer-touching':
        rows[4]['source'] = ' и одновременно спокойно отвечает: «Мне грустно».'
    elif case == 'motion-and-speech-optional':
        rows[1]['source'] = ' и спокойно отвечает: «Мне грустно».'
    elif case == 'quoted-marker':
        text = 'Понятно, одновременно.'
        rows[2].update(source=f' и говорит: «{text}»', quote=text)
        plan['passport']['fragments']['f5']['dialogue']['lines'][0]['text'] = text
        plan['passport']['voiceover_text'] = f'{text}\nМне грустно'

    if case in ('overlap-inside-long-sequence', 'leading-while-inside-long-sequence'):
        move_speech(plan, 'f5', 'f4')
        if case.startswith('leading-while-'):
            # The subordinate clause starts a new sentence and introduces the
            # following speech, even though a knock precedes it in the scene.
            rows[1]['source'] = '. Пока человек открывает'
            rows[2]['source'] = ', человек говорит: «Понятно»'
        claims[2]['event_ids'] = ['f4-action']
        rows.insert(3, requirement('after-door', '. Человек стоит', 'Человек', 'stand'))
        claims.insert(3, claim('after-door', 'f5-action'))
    elif case == 'missing-predecessor-evidence':
        claims[1].update(status='unresolved', event_ids=[])
        coverage['unapproved_events'] = ['f3-action', 'f4-action']

    return analysis, coverage, plan


def run_case(case):
    analysis, coverage, plan = scenario(case)
    projection = project_events(plan, timed=True)
    if case in ('motion-and-speech-gap', 'motion-and-speech-touching'):
        motion_without_overlap(projection, analysis['requirements'], coverage['requirements'],
                               gap=5 if case.endswith('gap') else 0)
        projected_fixture = True
    else:
        projected_fixture = False

    description = ''.join(row['source'] for row in analysis['requirements'])
    context = dict(description=description, analysis=analysis, **projection)
    evidence = check_links(**context, coverage=coverage)
    if not projected_fixture:
        handoff = verify_live_handoff(description, analysis, coverage, plan)
        assert handoff['status'] == evidence['status'] and handoff['errors'] == evidence['errors']

    try:
        Domain().accept(ROLES['source_plan_auditor'], dict(audit=deepcopy(coverage)), None, context, {})
        accepted = True
    except ContractViolation:
        accepted = False

    expected = CASES[case]
    assert accepted == (expected is None), (case, accepted, evidence)
    assert evidence['status'] == ('fulfilled' if expected is None else 'unresolved'), (case, evidence)
    errors = [item for item in evidence['errors'] if item['kind'] == 'required_overlap_missing']
    actual = [(item['predecessor'], item['requirement'], item['first'], item['second']) for item in errors]
    assert actual == ([] if expected is None else [expected]), (case, actual)
    required = [(link['first'], link['second']) for link in evidence['parallel'] if link['required']]
    if case == 'motion-and-speech-overlap':
        assert required == [('move', 'r5')]
    elif case in ('overlap-inside-long-sequence', 'leading-while-inside-long-sequence'):
        assert required == [('r2', 'r3')]
    else:
        assert required == []
    if case == 'motion-and-speech-optional':
        assert evidence['parallel'] == [dict(first='move', second='r5', kind='parallel_speech_motion', required=False)]
    return dict(case=case, description=description, actual_projection=not projected_fixture, **evidence)


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    results = [run_case(case) for case in CASES]
    write(out / 'required-overlap-results.json', dict(cases=results))
    for result in results:
        print(result['case'], result['status'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out)
