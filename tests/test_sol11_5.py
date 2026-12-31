import pytest

from app.content.sol11.event_links import required_overlap_pairs
from scripts.sol11.reaccept115 import CASES, run_case


@pytest.mark.parametrize('case', CASES)
def test_overlap_scope_equivalence(case):
    run_case(case)


def test_period_between_slices_does_not_create_overlap_with_previous_sentence():
    requirements = [
        dict(id='knock', source='Курьер стучит в дверь'),
        dict(id='open', source='Человек одновременно открывает дверь и'),
        dict(id='speech', source='говорит: «Понятно»'),
    ]
    authors = {r['id']: r['source'] for r in requirements}
    assert required_overlap_pairs(requirements, authors, {'open': '. '}) == {('open', 'speech')}


def test_inline_cue_without_same_sentence_partner_stays_unresolved():
    requirements = [
        dict(id='knock', source='Курьер стучит в дверь.'),
        dict(id='open', source=' Человек одновременно открывает дверь.'),
        dict(id='speech', source=' Затем говорит: «Понятно»'),
    ]
    authors = {r['id']: r['source'].strip() for r in requirements}
    assert required_overlap_pairs(requirements, authors, {}) == {(None, 'open')}


def test_cue_on_middle_action_does_not_bind_next_conjunct():
    requirements = [
        dict(id='open', source='Человек открывает дверь'),
        dict(id='speech', source=' и одновременно говорит: «Понятно»'),
        dict(id='stand', source=' и стоит'),
    ]
    authors = {r['id']: r['source'].strip() for r in requirements}
    assert required_overlap_pairs(requirements, authors, {}) == {('open', 'speech')}
