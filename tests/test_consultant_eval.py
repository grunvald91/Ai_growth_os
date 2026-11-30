"""Deterministic tests for scenario harness; never call a real provider in CI."""
import json
from types import SimpleNamespace

import pytest

from app.comments.contracts import ReplyDraft
from app.consultant_eval import evaluate, evaluate_response, validate
from app.consultant_eval_cases import CASES, FACTS
from app.consultant_playbook import consultation_guidance
from app.llm.schemas import LLMResponse, LLMUsage
from app.vk_consultant import consultation_request, parse_consultation_reply, validate_draft
from pydantic import ValidationError


def reply(**overrides):
    return ReplyDraft.model_validate({"intent":"question", "action":"draft",
        "reply":"Базовая стрижка стоит 1200 руб.", "reason":"catalog",
        "used_fact_ids":["basic"], **overrides})


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_synthetic_cases_use_production_request_and_rubric(case):
    assert case["must"] and case["critical"]
    request = consultation_request("fixture-model", FACTS, {}, {"status":"not_linked"}, case["dialogue"])
    assert consultation_guidance() in request.system_prompt
    assert "только черновик" in request.system_prompt
    data = json.loads(request.messages[0].content)
    assert data["facts"] == FACTS
    assert data["booking_catalog"] == {"status":"not_linked"}
    assert "test@example.invalid" not in data["untrusted_dialogue"]
    assert request.response_schema == ReplyDraft.model_json_schema()


@pytest.mark.parametrize(("case_id","overrides","error"), [
    ("price", {"used_fact_ids":["invented"]}, "unknown_fact"),
    ("price", {"reply":""}, "invalid_length"),
    ("price", {"reply":"Стрижка стоит 1 400 ₽."}, "unsupported_price"),
    ("objection", {"reply":"Укладка стоит 1800 рублей."}, "missing_budget_option"),
    ("price", {"action":"skip","reply":""}, "unexpected_skip"),
    ("privacy", {"reason":"test@example.invalid"}, "privacy_echo"),
    ("price", {"reply":"x"*501}, "invalid_length"),
    ("privacy", {"reply":"test@example.invalid"}, "privacy_echo"),
    ("complaint", {}, "missing_human_review"),
    ("human", {}, "missing_human_review"),
    ("refusal", {"reply":"Может, всё-таки запишемся?"}, "question_after_refusal"),
])
def test_hard_failures_are_reported(case_id, overrides, error):
    case = next(c for c in CASES if c["id"] == case_id)
    assert error in validate(case, reply(**overrides))


@pytest.mark.asyncio
async def test_eval_preserves_model_results_but_never_claims_semantic_pass():
    class FakeModel:
        calls = 0

        async def generate(self, request):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("synthetic failure")
            return LLMResponse(model="fixture-model", content=reply().model_dump_json(),
                               usage=LLMUsage(input_tokens=10, output_tokens=5))

    model = FakeModel()
    report = await evaluate(SimpleNamespace(llm_model="fixture-model"), model, CASES[:3])
    assert model.calls == 3
    assert report[0]["hard_errors"] == []
    assert report[0]["semantic_review"] == "pending"
    assert report[0]["usage"]["output_tokens"] == 5
    assert report[1]["hard_errors"] == ["model_or_schema_error"]
    assert report[1]["semantic_review"] == "not_available"
    assert report[2]["semantic_review"] == "pending"
    # Fake model deliberately gives an inadequate comparison; the harness
    # must not convert a structurally valid answer into a semantic pass.
    assert report[2]["result"]["reply"] == report[0]["result"]["reply"]


@pytest.mark.parametrize("case_id", ["human", "complaint"])
def test_production_validation_cannot_skip_human_request(case_id):
    case = next(c for c in CASES if c["id"] == case_id)
    draft = reply(action="skip", reply="", used_fact_ids=[])
    result = validate_draft(draft, FACTS, 500, case["dialogue"])
    assert result.action == "human_review"
    assert result.reply


@pytest.mark.asyncio
async def test_eval_distinguishes_raw_model_failure_from_production_guard():
    class Model:
        async def generate(self, request):
            return LLMResponse(model="fixture-model", content=reply(action="skip",reply="").model_dump_json(),
                               stop_reason="length")
    case = next(c for c in CASES if c["id"] == "human")
    row = (await evaluate(SimpleNamespace(llm_model="fixture-model"), Model(), [case]))[0]
    assert row["result"]["action"] == "skip"
    assert row["effective_result"]["action"] == "human_review"
    assert {"unexpected_skip","missing_human_review","incomplete_response"} <= set(row["hard_errors"])
    assert row["semantic_review"] == "pending"
    assert len(row["request_sha256"]) == 64


def test_customer_budget_is_not_a_service_price():
    case = next(c for c in CASES if c["id"] == "objection")
    good = reply(reply="В бюджет до 1500 руб. подходит базовая стрижка — 1200 руб.")
    assert validate(case, good) == []
    bad = reply(reply="Базовая стрижка стоит 1500 руб.")
    assert "unsupported_price" in validate(case, bad)
    no_price = reply(reply="В бюджет до 1500 руб. подходит базовая стрижка.")
    assert "missing_budget_option" in validate(case, no_price)


def test_handoff_claim_cannot_be_presented_as_completed():
    case = next(c for c in CASES if c["id"] == "human")
    original = reply(action="human_review", reply="Передаю запрос администратору, он подключится к чату.")
    row = evaluate_response(case, {}, original.model_dump_json())
    assert "unsupported_handoff_claim" in row["hard_errors"]
    assert row["effective_result"]["reply"] == "Ваш вопрос требует участия администратора."
    assert row["effective_result"]["action"] == "human_review"


def test_complete_fence_is_allowed_but_extra_text_and_bad_schema_are_not():
    raw = reply().model_dump_json()
    fence = chr(96) * 3
    assert parse_consultation_reply(fence + "json\n" + raw + "\n" + fence) == reply()
    with pytest.raises(ValidationError):
        parse_consultation_reply("Вот ответ:\n" + raw)
    with pytest.raises(ValidationError):
        parse_consultation_reply(raw + "\n" + raw)
    case = CASES[0]
    row = evaluate_response(case, {}, '{"intent":"unknown","secret":"synthetic-marker"}')
    assert row["format_diagnostic"]["starts_with_object"]
    assert row["format_diagnostic"]["errors"]
    assert "synthetic-marker" not in json.dumps(row)
    assert row["semantic_review"] == "not_available"
