"""Offline oracle: 36 original utterances and verbatim TinyASR results.
Microsoft Irina/Pavel/Zira synthetic speech, 16 kHz mono, the PR's WASM worker.
No secret, customer recording, remote model or real booking is required.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.dispatcher import admin_booking_draft as draft
from app.dispatcher.booking_options import Options
from app.dispatcher.registry import AdminBookingDraftParams
from app.dispatcher.voice_booking import evidence, guard

PEOPLE = ["Илья", "Алексей", "Анна", "Александр Петров", "Александр Иванов",
          "Alex Smith", "Alex Brown", "Kate", "John"]
SERVICES = ["Массаж", "Стрижка", "Диагностика", "Замена масла", "Massage", "Haircut", "Oil change"]
CASES = json.loads(Path(__file__).with_name("fixtures").joinpath("tinyasr_booking_ru_en.json").read_text("utf-8"))


def catalogue(today, times=()):
    return Options.model_validate({
        "business_id": 17, "today": today, "timezone": "Europe/Moscow", "day": None, "service_id": None,
        "services": [{"id": i, "name": name} for i, name in enumerate(SERVICES, 1)],
        "resources": [{"id": i, "name": name} for i, name in enumerate(PEOPLE, 1)],
        "slots": [{"resource_id": i, "times": list(times)} for i in range(1, len(PEOPLE)+1)] if times else [],
        "prepayment_enabled": False, "business_type": "salon"})


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_recorded_transcript_to_draft(case, monkeypatch):
    # The model's role here is limited to routing to a blank read-only draft.
    # Expected fields come from the original command, not from its transcript.
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    hints = evidence(case["heard"], SERVICES, PEOPLE, today.isoformat())
    params = guard({}, {}, hints)
    ctx = SimpleNamespace(admin_schedule={}, admin_business_id=17, db=None, settings=None,
                          product=SimpleNamespace(id=1), voice_input=True, voice_hints=hints,
                          voice_catalogue=catalogue(today.isoformat()))
    monkeypatch.setattr(draft, "_scope", lambda c: (7, 17))

    async def options(*args, **kwargs):
        return catalogue(today.isoformat(), ["09:15", "15:00", "16:00", "18:00"])
    monkeypatch.setattr(draft, "read_booking_options", options)
    result = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(params))
    block, = result.blocks
    names = [n for n in PEOPLE if case["master"] and case["master"] in n]
    expected = {
        "resource_query": names[0] if len(names) == 1 else None,
        "service_query": case["service"] or None, "time": case["clock"] or None,
        "day": (today + timedelta(days=case["offset"])).isoformat() if case["offset"] is not None else None,
    }
    for name, value in expected.items():
        # Lossy speech or ambiguous period: a blank requiring review is
        # acceptable only for documented fields. Wrong data is never accepted.
        if name in case.get("review", []):
            assert block["params"].get(name) in (None, value)
        else:
            assert block["params"].get(name) == value
    for kind, choices in (("resource", PEOPLE), ("service", SERVICES)):
        value = block["params"].get(kind + "_query")
        assert block["params"].get(kind + "_id") == (str(choices.index(value)+1) if value else None)
    assert "contact_key" in block["missing"]
    assert result.confirmation is None


def test_two_alexanders_then_single_field_correction():
    hints = evidence("Запиши Марину к Александру на массаж завтра в три", SERVICES, PEOPLE, "2027-01-31")
    wrong = dict(resource_id="4", resource_query="Александр Петров", time="15:00",
                 client_name="Марина", phone_hint="1500")
    partial = guard(wrong, {}, hints)
    assert partial == dict(day="2027-02-01", client_name="Марина", service_query="Массаж")
    prior = {**partial, "contact_key": "m:3", "service_id": "1"}
    hints = evidence("К Петрову, в 15", SERVICES, PEOPLE, "2027-01-31")
    corrected = guard(prior, prior, hints, editing=True)
    assert corrected == {**prior, "resource_query": "Александр Петров", "time": "15:00"}


def test_unknown_surname_never_falls_back_to_unique_first_name():
    for text in ("К Александру Сидорову в 15", "With Alex Johnson at 3 PM"):
        people = ["Александр Петров", "Alex Smith"]
        hints = evidence(text, SERVICES, people, "2027-01-02")
        guessed = {"resource_id": "1", "resource_query": people[0]}
        assert guard(guessed, guessed, hints, editing=True) == {"time": "15:00"}
    hints = evidence("На полировку к Александру завтра в 16", ["Полировка"], people, "2027-01-02")
    assert guard({}, {}, hints) == {
        "resource_query": people[0], "service_query": "Полировка", "day": "2027-01-03", "time": "16:00"}


def test_names_require_evidence_and_negations_survive():
    for text in ("Запиши на завтрак в кафе", "Запиши на стрижку камни", "На массаж канни"):
        hints = evidence(text, SERVICES, PEOPLE, "2027-01-02")
        result = guard({"resource_id": "3", "resource_query": "Анна"}, {}, hints)
        assert "resource_id" not in result and "resource_query" not in result and "day" not in result
    hints = evidence("Не завтра, а сегодня. Не к Илье.", SERVICES, PEOPLE, "2027-01-02")
    assert hints["has_qualification"] and "day" not in hints and "master_matches" not in hints
    hints = evidence("К Илье или к Анне", SERVICES, PEOPLE, "2027-01-02")
    assert guard({"resource_id": "3"}, {}, hints) == {}


@pytest.mark.asyncio
async def test_catalogue_never_crosses_business_boundary(monkeypatch):
    monkeypatch.setattr(draft, "_scope", lambda ctx: (7, 18))
    async def other_business(*args, **kwargs):
        return catalogue("2027-01-02")
    monkeypatch.setattr(draft, "read_booking_options", other_business)
    ctx = SimpleNamespace(admin_schedule={}, admin_business_id=18, db=None, settings=None,
                          product=SimpleNamespace(id=1))
    assert await draft.voice_catalogue(ctx) is None
