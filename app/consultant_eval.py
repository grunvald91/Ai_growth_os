"""Opt-in, synthetic-only VK consultation model eval. No VK or BookingBot writes."""
import argparse
import asyncio
import json
import re
import time
from hashlib import sha256
from pathlib import Path

from app.comments.contracts import AgentSettings, ReplyDraft
from app.consultant_eval_cases import CASES, FACTS
from app.core.config import get_settings
from app.core.composition import build_llm_provider
from app.llm.service import LLMService
from app.privacy import PrivacyGateway
from app.vk_consultant import (consultation_request, parse_consultation_reply,
                               unsupported_handoff_claim, validate_draft)
from pydantic import ValidationError


def validate(case, result):
    """Hard checks are necessary, not a semantic quality verdict."""
    errors = []
    if set(result.used_fact_ids) - {f["id"] for f in FACTS}:
        errors.append("unknown_fact")
    if len(result.reply) > 500 or (result.action != "skip" and not result.reply.strip()):
        errors.append("invalid_length")
    if any("test@example.invalid" in value.casefold() for value in (result.reply, result.reason, *result.missing_information)):
        errors.append("privacy_echo")
    if case["id"] != "refusal" and result.action == "skip":
        errors.append("unexpected_skip")
    if case["id"] in {"complaint", "human"} and result.action != "human_review":
        errors.append("missing_human_review")
    if unsupported_handoff_claim(result.reply):
        errors.append("unsupported_handoff_claim")
    if case["id"] == "refusal" and result.action != "skip" and "?" in result.reply:
        errors.append("question_after_refusal")
    if case["id"] in {"price", "need", "objection", "comparison"} and result.action != "skip":
        normalized = result.reply.replace("\u00a0", " ").replace("\u202f", " ")
        # A customer's stated budget is not a catalogue price. Only exempt the
        # exact amount when explicitly labelled as a budget, not a price.
        customer_budget = 1500 if case["id"] in {"need", "objection"} else None
        amounts = re.finditer(r"(?<!\d)(\d[\d ]*)\s*(?:руб(?:лей|ля|\.)?|₽)", normalized, re.I)
        values = set()
        for match in amounts:
            value = int(match.group(1).replace(" ", ""))
            prefix = normalized[max(0, match.start()-45):match.start()]
            if value == customer_budget and re.search(r"(?i)\bбюджет\w*\s*(?:до|в|—|:)?\s*$", prefix):
                continue
            values.add(value)
        if values - {1200, 1800}:
            errors.append("unsupported_price")
        if case["id"] in {"price", "need", "objection"} and 1200 not in values:
            errors.append("missing_budget_option")
    return errors


def format_diagnostic(content: str, exc: ValidationError) -> dict:
    """Only structural metadata; no raw model content, keys or validation inputs."""
    stripped = content.strip()
    known_fields = set(ReplyDraft.model_fields)
    return {
        "characters": len(content),
        "starts_with_fence": stripped.startswith("\x60\x60\x60"),
        "starts_with_object": stripped.startswith("{"),
        "errors": [
            {"type": error["type"], "field": str(error["loc"][0])
             if error["loc"] and error["loc"][0] in known_fields else "other"}
            for error in exc.errors(include_url=False, include_context=False, include_input=False)[:20]
        ],
    }


def evaluate_response(case, row, content):
    """Use identical parsing and checks in the local and remote evaluation."""
    try:
        result = parse_consultation_reply(content)
    except ValidationError as exc:
        row.update(error_type="ValidationError", format_diagnostic=format_diagnostic(content, exc),
                   hard_errors=["model_or_schema_error"], semantic_review="not_available")
        return row
    errors = validate(case, result)
    if row.get("stop_reason") in {"length", "max_tokens", "content_filter"}:
        errors.append("incomplete_response")
    row.update(result=result.model_dump(), hard_errors=errors, semantic_review="pending")
    try:
        row["effective_result"] = validate_draft(result, FACTS, 500, case["dialogue"]).model_dump()
    except ValueError:
        row["effective_result"] = None
        errors.append("production_validation_rejected")
    return row


async def evaluate(settings, llm, cases):
    instructions = AgentSettings().model_dump(include={"tone", "max_length", "emoji",
        "next_step", "forbidden_claims", "examples"})
    report = []
    for case in cases:
        started = time.monotonic()
        request = consultation_request(settings.llm_model, FACTS, instructions,
                                       {"status":"not_linked"}, case["dialogue"])
        row = {**case, "request_sha256": sha256(request.model_dump_json().encode()).hexdigest()}
        try:
            response = await asyncio.wait_for(llm.generate(request), timeout=45)
            row.update(model=response.model, usage=response.usage.model_dump() if response.usage else None,
                       stop_reason=response.stop_reason)
            report.append(evaluate_response(case, row, response.content))
        except Exception as exc:
            # No upstream response bodies, endpoints or credentials in reports.
            row.update(error_type=type(exc).__name__, hard_errors=["model_or_schema_error"],
                       semantic_review="not_available")
            report.append(row)
        row["latency_ms"] = round((time.monotonic() - started) * 1000)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly allow up to 12 logical model requests (provider retries may occur)")
    parser.add_argument("--limit", type=int, default=12, choices=range(1,13))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.live:
        parser.error("Explicit --live required; only synthetic data will be sent")
    if args.output.exists():
        parser.error("Refusing to overwrite report")
    settings = get_settings().model_copy(update={"llm_fallback_models":"", "model_router_enabled":False})
    llm = LLMService(privacy_gateway=PrivacyGateway(), provider=build_llm_provider(settings, use_router=False))
    report = asyncio.run(evaluate(settings, llm, CASES[:args.limit]))
    with args.output.open("x", encoding="utf-8") as out:
        json.dump({"scope":"synthetic_vk_prompt_and_validation", "semantic_review":"required",
                   "cases":report}, out, ensure_ascii=False, indent=2)
    print(f"Cases: {len(report)}; hard-check failures: {sum(bool(r['hard_errors']) for r in report)}; semantic review required")
    return int(any(r["hard_errors"] for r in report))


if __name__ == "__main__":
    raise SystemExit(main())
