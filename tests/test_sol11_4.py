import pytest

from scripts.sol11.reaccept114 import CASES, run_case


@pytest.mark.parametrize('case', CASES)
def test_required_overlap(case):
    run_case(case)
