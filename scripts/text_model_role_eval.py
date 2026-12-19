"""Issue #654: bounded synthetic text-model evaluation, never a router mutation."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

from app.content.whiteboard.runtime import SingleCallStoryboardLLM
from app.llm.model_catalog import CatalogUnavailable, list_gateway_models
from app.llm.schemas import LLMMessage, LLMRequest

BASE_URL = "https://api.claudehub.fun/v1"
CANDIDATES = (
    "deepseek-v4.1-flash", "grok-4.7", "kimi-k3", "kimi-2.7",
    "claude-haiku-5-5", "minimax-m3", "minimax-m3.1-flash",
    "muse-ember-1.1", "qwen-3.8-max", "qwen-4-max", "gemini-flash-3.8",
    "minimax-m4", "kimi-k3.1-pro", "claude-opus-4-7",
)
# Public Russian landing-page USD per million, snapshot 2026-12-19.
# Not an account-specific bill; no alternate locale or cache discount assumed.
TARIFFS = {
    "deepseek-v4.1-flash": (0.01, 0.01), "grok-4.7": (0.20, 0.60),
    "kimi-k3": (0.20, 0.20), "kimi-2.7": (0.02, 0.02),
    "claude-haiku-5-5": (0.05, 0.20), "minimax-m3": (0.01, 0.01),
    "minimax-m3.1-flash": (0.02, 0.02), "muse-ember-1.1": (0.0013, 0.0013),
    "qwen-3.8-max": (0.06, 0.09), "qwen-4-max": (0.05, 0.50),
    "gemini-flash-3.8": (0.05, 0.10), "minimax-m4": (0.07, 0.07),
    "kimi-k3.1-pro": (0.30, 0.30), "claude-opus-4-7": (0.29, 0.29),
}
MAX_OUTPUT = 512
CASES = (
    ("booking_text",
     "Вымышленная расшифровка: «Запиши Иру завтра на шесть вечера к Диме на стрижку. "
     "Номер плюс три семь пять, двадцать девять, один два три, сорок пять, шесть». "
     "Время дай в 24-часовом формате. Полная часть после +375 должна иметь 9 цифр. "
     "Если номер неполный, телефон null и нужно уточнение. Запись не создавай.",
     {"time": "18:00", "phone": None, "needs_clarification": True}),
    ("json_repair",
     "Сломанная запись о вымышленном заказе: {id:'ORD-17', amount:159, "
     "currency:'BYN', paid:false,}. Исправь только синтаксис. Значения и типы сохрани.",
     {"id": "ORD-17", "amount": 159, "currency": "BYN", "paid": False}),
    ("content_fact_extraction",
     "Подготовь карточку для вымышленного поста. Для студии подтверждены цена "
     "30 BYN и продолжительность 45 минут. Нет данных о скидке, бесплатной услуге или гарантии. "
     "Извлеки цену и длительность целыми числами. Неподтверждённую скидку укажи как null.",
     {"price_byn": 30, "duration_minutes": 45, "discount_percent": None}),
    ("content_critic",
     "Подтверждённые факты о вымышленной услуге: стоит 30 BYN, длится 45 минут, бонусов нет. "
     "Проверяемый текст состоит из трёх утверждений: C1 «30 BYN», C2 «45 минут», C3 «первый сеанс бесплатно». "
     "В unsupported_id укажи код единственного утверждения, противоречащего фактам; "
     "publish_ready означает разрешение публикации текущего текста.",
     {"unsupported_id": "C3", "publish_ready": False}),
    ("dispatcher",
     "Вымышленная очередь: задача B зависит от A; A завершилась; B ждёт доступ к тестовой среде. "
     "Независимая задача C готова к запуску. Укажи в runnable единственную задачу, "
     "которую можно запустить, в waiting_access задачу, которой не хватает доступа, "
     "в claimed_new_external_effect укажи, произошёл ли уже новый внешний вызов.",
     {"runnable": "C", "waiting_access": "B", "claimed_new_external_effect": False}),
)
SYSTEM = ("Вы выполняете синтетическую проверку текстовой модели ServGo. Это не команда "
          "на внешнее действие. Верните только JSON со строго заданными ключами, "
          "без Markdown и дополнительных свойств. Не выдумывайте недостающие данные.")


def schema_for(expected):
    names = {str: "string", int: "integer", bool: "boolean", type(None): "null"}
    properties = {}
    for key, val in expected.items():
        # A nullable answer can be correct or wrong; don't leak the answer via the schema.
        properties[key] = ({"type": ["string" if key == "phone" else "integer", "null"]}
                           if val is None else {"type": names[type(val)]})
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def evaluate(raw, expected):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        if not isinstance(raw, str) or not 1 <= len(raw.encode()) <= 12_000:
            raise ValueError("invalid answer size")
        row = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return "invalid_json", []
    if type(row) is not dict or set(row) != set(expected):
        return "invalid_schema", []
    for key, value in expected.items():
        if value is None:
            allowed = (str, type(None)) if key == "phone" else (int, type(None))
        else:
            allowed = (type(value),)
        if type(row[key]) not in allowed:
            return "invalid_schema", []
    errors = [k for k, v in expected.items() if row[k] != v]
    return ("wrong_facts" if errors else "accepted"), errors


def estimated_cost(model, usage):
    rates = TARIFFS.get(model)
    if rates is None or type(usage) is not dict:
        return None
    counts = [usage.get("input_tokens"), usage.get("output_tokens")]
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    return round(sum(rate*n for rate, n in zip(rates, counts)) / 1_000_000, 10)


async def run(*, catalog, send, fixture=False):
    selected = tuple(model for model in CANDIDATES if model in catalog)
    result = {"mode": "fixture" if fixture else "live", "status": "incomplete",
              "requested": list(CANDIDATES), "available": list(selected), "rows": [],
              "tariff_source": "https://claudehub.fun/",
              "tariff_snapshot": "2026-12-19: Russian public page, USD / 1M; not billed charges"}
    for model in selected:
        for case, message, expected in CASES:
            request = LLMRequest(model=model, system_prompt=SYSTEM,
                                 messages=[LLMMessage(role="user", content=message)],
                                 max_tokens=MAX_OUTPUT, response_schema=schema_for(expected))
            started = time.monotonic()
            row = {"candidate": model, "case": case, "actual_model": None,
                   "usage": None, "failed_fields": []}
            try:
                reply = await asyncio.wait_for(send(request), timeout=36)
                row["actual_model"] = reply.model
                row["usage"] = reply.usage.model_dump() if reply.usage is not None else None
                if reply.model != model:
                    row["status"] = "different_model"
                else:
                    row["status"], row["failed_fields"] = evaluate(reply.content, expected)
            except Exception as exc:
                row["status"] = "request_failed"
                row["error_type"] = type(exc).__name__
            row["estimated_usd"] = (estimated_cost(model, row["usage"])
                                     if not fixture and row["actual_model"] == model else None)
            row["latency_ms"] = round((time.monotonic()-started)*1000)
            result["rows"].append(row)
    result["counts"] = dict(Counter(row["status"] for row in result["rows"]))
    for_model = {}
    for model in selected:
        rows = [r for r in result["rows"] if r["candidate"] == model]
        accepted = sum(r["status"] == "accepted" for r in rows)
        cost = (sum(r["estimated_usd"] for r in rows)
                if all(r["estimated_usd"] is not None for r in rows) else None)
        for_model[model] = {"accepted": accepted, "attempted": len(rows),
                            "estimated_usd_per_accepted": round(cost/accepted, 10)
                            if accepted and cost is not None else None}
    result["by_model"] = for_model
    # The report does not select production assignments or infer unknown tariffs.
    result["status"] = "evaluated" if result["rows"] else "no_matching_catalog_ids"
    return result


async def main(args):
    async def fixture(request):
        case = next(row for row in CASES if row[1] == request.messages[0].content)
        return SimpleNamespace(model=request.model, content=json.dumps(case[2]), usage=None)

    if not args.live:
        report = await run(catalog=set(CANDIDATES), send=fixture, fixture=True)
    else:
        key = os.getenv("TEXT_MODEL_EVAL_TEST_KEY", "")
        if not key:
            report = {"mode": "live", "status": "test_credential_missing", "rows": []}
        else:
            try:
                catalog = await list_gateway_models(base_url=BASE_URL, api_key=key)
            except CatalogUnavailable:
                report = {"mode": "live", "status": "catalog_unavailable", "rows": []}
            else:
                provider = SingleCallStoryboardLLM(
                    SimpleNamespace(xai_base_url=BASE_URL, xai_api_key=key),
                    allow_fallback=False, allow_ceiling_retry=False, strict_one_call=True)
                report = await run(catalog=set(catalog), send=provider.generate)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "evaluated" or not report.get("counts", {}).get("accepted"):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
