import asyncio

import pytest

from scripts.sol11.budget_trial import run
from scripts.sol11.reaccept113 import CASES, run_case


@pytest.mark.parametrize('case', CASES)
def test_independent_links_and_chronology(case):
    run_case(case)


def test_first_live_trial_and_global_cap(tmp_path):
    result = asyncio.run(run(tmp_path/'evidence', tmp_path/'state'))
    assert result['proposal']['calls'] == 65
    assert result['exhausted']['calls'] == 80
    assert result['replay_requests'] == result['real_model_calls'] == 0
