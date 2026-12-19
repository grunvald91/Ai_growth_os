import asyncio
import json
from types import SimpleNamespace

import pytest

from scripts import text_model_role_eval as subject


@pytest.mark.parametrize("item", subject.CASES)
def test_reference_answers_respect_strict_contract(item):
    _, _, answer = item
    assert subject.evaluate(json.dumps(answer), answer) == ("accepted", [])
    assert subject.evaluate(json.dumps({**answer, "extra": 7}), answer)[0] == "invalid_schema"


def test_rejects_duplicate_wrong_type_and_wrong_facts_separately():
    expected = {"n": 30, "trial": None}
    assert subject.evaluate('{"n":30,"n":30,"trial":null}', expected)[0] == "invalid_json"
    assert subject.evaluate('{"n":true,"trial":null}', expected)[0] == "invalid_schema"
    assert subject.evaluate('{"n":30,"trial":7}', expected) == ("wrong_facts", ["trial"])
    assert subject.evaluate('{"n":30,"trial":"7"}', expected)[0] == "invalid_schema"
    assert subject.evaluate('{"n":50,"trial":null}', expected) == ("wrong_facts", ["n"])


def test_runs_only_catalog_models_and_does_not_accept_substitutions():
    calls = []

    async def send(request):
        calls.append(request)
        model = request.model if len(calls) != 2 else "substitute-fixture"
        answer = subject.CASES[len(calls)-1][2]
        return SimpleNamespace(model=model, content=json.dumps(answer), usage=None)

    model = subject.CANDIDATES[0]
    result = asyncio.run(subject.run(catalog={model, "unknown-fixture"}, send=send, fixture=True))
    assert len(calls) == len(subject.CASES) == 5
    assert all(call.model == model and call.max_tokens == subject.MAX_OUTPUT for call in calls)
    assert result["mode"] == "fixture"
    assert result["counts"] == {"accepted": 4, "different_model": 1}
    assert all(row["usage"] is None for row in result["rows"])


def test_fixed_probe_ceiling():
    assert len(subject.CANDIDATES) == len(set(subject.CANDIDATES)) == 14
    assert len(subject.CANDIDATES) * len(subject.CASES) == 70
    assert subject.MAX_OUTPUT == 512


def test_cost_never_guesses_token_counts_or_uses_other_locale_tariffs():
    assert subject.estimated_cost("grok-4.7", {"input_tokens": 1_000_000, "output_tokens": 1_000_000}) == 0.8
    for model, usage in [
        ("other-model", {"input_tokens": 10, "output_tokens": 10}),
        ("grok-4.7", {"input_tokens": 10}),
        ("grok-4.7", {"input_tokens": False, "output_tokens": 10}),
    ]:
        assert subject.estimated_cost(model, usage) is None
