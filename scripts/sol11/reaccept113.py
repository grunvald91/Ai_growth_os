"""Public adversarial checks using the accepted SOL-11.2 Actions evidence."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import argparse

from app.content.sol06.contracts import ContractViolation
from app.content.sol11.pipeline import read, write
from app.content.sol11.source_roles import Domain, ROLES, project_events, verify_live_handoff

FIXTURES = Path(__file__).with_name('fixtures') / 'sol112-live-contract'
CASES = {
    'physical-order': 'chronology_violation',
    'look-before-knock': 'chronology_violation',
    'speech-order': 'chronology_violation',
    'cause-effect': 'chronology_violation',
    'wrong-event': 'principal_action_mismatch',
    'unknown-event': 'invalid_event_link',
    'reuse-event': 'incompatible_event_reuse',
    'only-preparation': 'principal_action_mismatch',
    'changed-actor': 'principal_action_mismatch',
    'changed-object': 'principal_action_mismatch',
    'changed-state': 'state_mismatch',
    'fabricated-destination': 'principal_action_mismatch',
    'implicit-speaker-changed': 'implicit_actor_changed',
    'unrecognised-action': 'principal_action_mismatch',
    'parallel-motion-and-speech': None,
    'shared-transfer': None,
    'transfer-ordered': 'chronology_violation',
    'baseline': None,
    'opaque-event-ids': None,
}


def requirement(rid, source, actor, action, **kw):
    return dict(id=rid, source=source, actor=actor, action=action, object=None, receiver=None,
                quote=None, emotion=None, repetitions=None, before=None, after=None,
                negated=False, status='unresolved') | kw


def claim(rid, *events):
    return dict(requirement_id=rid, event_ids=list(events), status='fulfilled',
                reason='The linked action or dialogue is present in the plan.')


def transfer_case(ordered):
    plan = read(FIXTURES / 'transfer-plan.json')
    reqs = [
        requirement('r1', 'Человек выходит из дома.', 'Человек', 'exit'),
        requirement('r2', ' Другой человек подходит к человеку.', 'Другой человек', 'approach', object='Человек'),
        requirement('r3', ' Человек передаёт коробку другому человеку.', 'Человек', 'give', receiver='Другой человек'),
        requirement('r4', (' Затем' if ordered else ' Одновременно') + ' другой человек принимает коробку от человека.',
                    'Другой человек', 'accept', receiver='Другой человек'),
        requirement('r5', ' Другой человек говорит: «Спасибо!».', 'Другой человек', 'say', quote='Спасибо!'),
    ]
    return plan, reqs, [claim('r1', 'f1-action', 'f2-action'), claim('r2', 'f3-action'),
                        claim('r3', 'f4-action'), claim('r4', 'f4-action'), claim('r5', 'f5-action')]


def documents(case):
    plan = read(FIXTURES / 'typed-plan.json')
    reqs = read(FIXTURES / 'source-analysis.json')['requirements']
    claims = read(FIXTURES / 'source-critic.json')['requirements']
    if case in ('shared-transfer', 'transfer-ordered', 'fabricated-destination'):
        plan, reqs, claims = transfer_case(case == 'transfer-ordered')
        if case == 'fabricated-destination':
            reqs[1]['source'] = ' Другой человек подходит к дереву.'
    elif case == 'implicit-speaker-changed':
        reqs[2]['actor'] = 'Курьер'
        line = plan['passport']['fragments']['f5']['dialogue']['lines'][0]
        line['speaker'] = 'actor-1'
    elif case in ('physical-order', 'look-before-knock', 'speech-order', 'cause-effect'):
        requested = {
            'physical-order': [(1, 'Человек открывает дверь.'), (0, ' Курьер стучит в дверь.'),
                               (2, ' Человек говорит: «Понятно».'), (3, ' Курьер смотрит на коробку.'),
                               (4, ' Курьер спокойно отвечает: «Мне грустно».')],
            'look-before-knock': [(3, 'Курьер смотрит на коробку.'), (0, ' Курьер стучит в дверь.'),
                                  (1, ' Человек открывает'), (2, ' и говорит: «Понятно».'),
                                  (4, ' Курьер спокойно отвечает: «Мне грустно».')],
            'speech-order': [(0, 'Курьер стучит в дверь.'), (1, ' Человек открывает дверь.'),
                             (4, ' Курьер спокойно отвечает: «Мне грустно».'), (3, ' Курьер смотрит на коробку.'),
                             (2, ' Человек говорит: «Понятно».')],
            'cause-effect': [(1, 'Человек открывает дверь.'), (0, ' Поэтому Курьер стучит в дверь.'),
                             (2, ' Человек говорит: «Понятно».'), (3, ' Курьер смотрит на коробку.'),
                             (4, ' Курьер спокойно отвечает: «Мне грустно».')],
        }[case]
        reqs, claims = [dict(reqs[i], source=source) for i, source in requested], [claims[i] for i, _ in requested]
    elif case == 'wrong-event':
        claims[0]['event_ids'], claims[3]['event_ids'] = claims[3]['event_ids'], claims[0]['event_ids']
    elif case == 'unknown-event':
        claims[0]['event_ids'][-1] = 'uncompiled-id'
    elif case == 'reuse-event':
        reqs.insert(1, dict(reqs[0], id='repeat', source=' Затем курьер стучит в дверь'))
        claims.insert(1, claim('repeat', 'f2-action'))
    elif case == 'only-preparation':
        claims[0]['event_ids'].remove('f2-action')
    elif case == 'changed-actor':
        reqs[0].update(source='Человек стучит в дверь', actor='Человек')
    elif case == 'changed-object':
        reqs[3].update(source='. Курьер смотрит на дверь', object='дверь')
    elif case == 'changed-state':
        reqs[1]['after'] = 'закрыта'
    elif case == 'unrecognised-action':
        reqs[3].update(source='. Курьер подмигивает', action='look_prop')
    elif case == 'parallel-motion-and-speech':
        p = plan['passport']
        line = p['fragments']['f7']['dialogue']['lines'].pop()
        p['fragments']['f1']['dialogue']['lines'].append(line)
        p['fragments']['f1']['scene']['speech_ids'] = [line['id']]
        p['fragments']['f7']['scene']['speech_ids'] = []
        p['timeline'][0]['speech_seconds'], p['timeline'][-1]['speech_seconds'] = p['timeline'][-1]['speech_seconds'], 0
        p['voiceover_text'] = 'Мне грустно\nПонятно'
        movement = requirement('move', 'Курьер подходит к двери', 'Курьер', 'approach_gate')
        spoken = dict(reqs[-1], source=' и одновременно спокойно отвечает: «Мне грустно».')
        standing = requirement('stand', '. Курьер стоит.', 'Курьер', 'stand')
        reqs = [movement, spoken, dict(reqs[0], source=' Курьер стучит в дверь'), *reqs[1:4], standing]
        claims = [claim('move', 'f1-action'), claim(spoken['id'], 'f1-action'),
                  claim('r1', 'f2-action'), *claims[1:4], claim('stand', 'f7-action')]
    elif case == 'opaque-event-ids':
        remap = {f'f{i}-action': f'event-{8-i}' for i in range(1, 8)}
        for key, value in plan['roles'].items():
            if key.startswith('semantic.'):
                for action in value['actions']:
                    action['action_id'] = remap[action['action_id']]
            elif key.startswith('semantic-audit.'):
                value['covered_action_ids'] = [remap[e] for e in value['covered_action_ids']]
            elif key.startswith('action.'):
                for step in value['steps']:
                    step['action_id'] = remap[step['action_id']]
        for row in claims:
            row['event_ids'] = [remap[e] for e in row['event_ids']]
    desc = ''.join(r['source'] for r in reqs)
    return desc, dict(requirements=reqs), dict(requirements=claims, unapproved_events=[]), plan


def run_case(case):
    description, analysis, coverage, plan = documents(case)
    projection = project_events(plan, timed=True)
    context = dict(description=description, analysis=analysis, **projection)
    try:
        Domain().accept(ROLES['source_plan_auditor'], dict(audit=deepcopy(coverage)), None, context, {})
        accepted = True
    except ContractViolation:
        accepted = False
    result = verify_live_handoff(description, analysis, coverage, plan)
    expected_error = CASES[case]
    assert accepted == (expected_error is None), (case, accepted, result)
    assert result['status'] == ('fulfilled' if expected_error is None else 'unresolved'), (case, result)
    if expected_error:
        assert expected_error in {error['kind'] for error in result['errors']}, (case, result)
    if case in ('parallel-motion-and-speech', 'shared-transfer'):
        expected = 'parallel_speech_motion' if case.startswith('parallel') else 'shared_transfer'
        assert any(p['kind'] == expected for p in result['parallel']), result
    return dict(case=case, description=description, submitted=coverage, analysis=analysis,
                accepted_by_domain=accepted, **result)


def run(out):
    manifest = read(FIXTURES / 'manifest.json')
    for name, digest in manifest['sha256'].items():
        assert sha256((FIXTURES / name).read_bytes()).hexdigest() == digest
    cases = []
    for case in CASES:
        report = run_case(case)
        cases.append(report)
        print(case, report['status'], flush=True)
    out.mkdir(parents=True, exist_ok=True)
    write(out / 'event-link-results.json', dict(provenance=manifest, cases=cases))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out)
