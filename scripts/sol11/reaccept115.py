"""Equivalent overlap cues on the same SOL-08 events and dialogue."""
import argparse
from copy import deepcopy
from pathlib import Path

from app.content.sol06.contracts import ContractViolation
from app.content.sol11.event_links import check_links
from app.content.sol11.pipeline import write
from app.content.sol11.source_roles import Domain, ROLES, project_events, verify_live_handoff
from scripts.sol11.reaccept113 import claim, documents, requirement
from scripts.sol11.reaccept114 import move_speech, scenario

CASES = (
    'door-overlap', 'door-touching', 'motion-overlap', 'motion-gap',
    'door-parallel', 'motion-on-the-move',
)


def stage_motion(intersects):
    _, analysis, coverage, plan = documents('baseline')
    rows, claims = analysis['requirements'], coverage['requirements']
    rows[1]['source'] = '. Затем человек открывает дверь'
    rows[3]['source'] = '. Курьер смотрит на коробку.'
    claims[1]['event_ids'] = ['f4-action']
    speech = rows.pop()
    speech_claim = claims.pop()
    rows[1:1] = [requirement('move', '. Курьер отходит от двери', 'Курьер', 'withdraw_gate'), speech]
    claims[1:1] = [claim('move', 'f3-action'), speech_claim]
    if intersects:
        move_speech(plan, 'f7', 'f3')
        plan['passport']['voiceover_text'] = 'Мне грустно\nПонятно'
        claims[2]['event_ids'] = ['f3-action']
        rows.append(requirement('stand', '. Курьер стоит.', 'Курьер', 'stand'))
        claims.append(claim('stand', 'f7-action'))
    return analysis, coverage, plan


def stage_gap(projection):
    # Place the existing stand and its speech immediately after withdrawal,
    # leaving a five-frame gap. Move later events by the same number of frames.
    events = {event['id']: event for event in projection['events']}
    moving = events['f3-action']
    speech = events['f7-action']
    offset = moving['end'] + 5 - speech['start']
    for key in ('start', 'end'):
        speech[key] += offset
        for line in speech['lines']:
            line[key] += offset
    shift = speech['end'] - moving['end']
    for event_id in ('f4-action', 'f5-action', 'f6-action'):
        event = events[event_id]
        for key in ('start', 'end'):
            event[key] += shift
            for line in event['lines']:
                line[key] += shift


def run_case(case):
    door = case.startswith('door-')
    intersects = case not in ('door-touching', 'motion-gap')
    cue = {'door-parallel': 'параллельно', 'motion-on-the-move': 'на ходу'}.get(case, 'одновременно')
    if door:
        fixture = 'overlap-inside-long-sequence' if intersects else 'open-and-speak-touching'
        analysis, coverage, plan = scenario(fixture)
        pair = ('r2', 'r3')
        actor, action, speech = 'Человек', 'открывает дверь', 'говорит: «Понятно»'
    else:
        analysis, coverage, plan = stage_motion(intersects)
        pair = ('move', 'r5')
        actor, action, speech = 'Курьер', 'отходит от двери', 'спокойно отвечает: «Мне грустно»'

    projection = project_events(plan, timed=True)
    if case == 'motion-gap':
        stage_gap(projection)
    results = {}
    for position in ('before-first-action', 'before-second-action'):
        alternative = deepcopy(analysis)
        rows = {row['id']: row for row in alternative['requirements']}
        first_cue, second_cue = (f'{cue} ', '') if position == 'before-first-action' else ('', f'{cue} ')
        rows[pair[0]]['source'] = f'. {actor} {first_cue}{action}'
        rows[pair[1]]['source'] = f' и {second_cue}{speech}'
        description = ''.join(row['source'] for row in alternative['requirements'])
        context = dict(description=description, analysis=alternative, **projection)
        evidence = check_links(**context, coverage=coverage)
        if case != 'motion-gap':
            handoff = verify_live_handoff(description, alternative, coverage, plan)
            assert handoff['status'] == evidence['status'] and handoff['errors'] == evidence['errors']

        try:
            Domain().accept(ROLES['source_plan_auditor'], dict(audit=deepcopy(coverage)), None, context, {})
            accepted = True
        except ContractViolation:
            accepted = False

        assert accepted == intersects, (case, position, evidence)
        assert evidence['status'] == ('fulfilled' if intersects else 'unresolved'), (case, position, evidence)
        links = {item['requirement']: item for item in evidence['links']}
        intervals = [[links[rid]['start'], links[rid]['end']] for rid in pair]
        if door:
            assert intervals == [[194, 240], [194, 240] if intersects else [240, 313]]
            assert [links['r1']['start'], links['r1']['end']] == [68, 123]
        if intersects:
            assert evidence['errors'] == []
            assert [(item['first'], item['second']) for item in evidence['parallel'] if item['required']] == [pair]
        else:
            assert evidence['errors'] == [
                dict(kind='required_overlap_missing', requirement=pair[1], predecessor=pair[0],
                     first=intervals[0], second=intervals[1])
            ]
        results[position] = dict(description=description, status=evidence['status'],
                                 errors=evidence['errors'], parallel=evidence['parallel'],
                                 intervals=intervals, accepted_by_domain=accepted)

    omit_description = lambda result: {key: value for key, value in result.items() if key != 'description'}
    assert omit_description(results['before-first-action']) == omit_description(results['before-second-action'])
    return dict(case=case, pair=list(pair), compiled_intervals=case != 'motion-gap', variants=results)


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    results = [run_case(case) for case in CASES]
    write(out / 'overlap-scope-results.json', dict(cases=results))
    for result in results:
        print(result['case'], result['variants']['before-first-action']['status'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out)
