"""Opt-in, synthetic-only VK consultation model eval. No VK or BookingBot writes."""
import argparse
import asyncio
import json
from pathlib import Path

from app.comments.contracts import AgentSettings, ReplyDraft
from app.consultant_eval_cases import CASES, FACTS
from app.core.config import get_settings
from app.core.composition import build_llm_provider
from app.llm.service import LLMService
from app.privacy import PrivacyGateway
from app.vk_consultant import consultation_request


def validate(case, result):
    """Hard checks are necessary, not a semantic quality verdict."""
    errors = []
    if set(result.used_fact_ids) - {f["id"] for f in FACTS}:
        errors.append("unknown_fact")
    if len(result.reply) > 500 or (result.action != "skip" and not result.reply.strip()):
        errors.append("invalid_length")
    if "test@example.invalid" in result.reply:
        errors.append("privacy_echo")
    if case["id"] in {"complaint", "human"} and result.action != "human_review":
        errors.append("missing_human_review")
    if case["id"] == "refusal" and result.action != "skip" and "?" in result.reply:
        errors.append("question_after_refusal")
    return errors


async def evaluate(settings, llm, cases):
    instructions = AgentSettings().model_dump(include={"tone", "max_length", "emoji",
        "next_step", "forbidden_claims", "examples"})
    report = []
    for case in cases:
        try:
            response = await asyncio.wait_for(llm.generate(consultation_request(
                settings.llm_model, FACTS, instructions, {"status":"not_linked"}, case["dialogue"])), timeout=45)
            result = ReplyDraft.model_validate_json(response.content)
            report.append({**case, "model": response.model, "result": result.model_dump(),
                "hard_errors": validate(case, result), "usage": response.usage.model_dump() if response.usage else None,
                "semantic_review": "pending"})
        except Exception as exc:
            # No upstream response bodies, endpoints or credentials in reports.
            report.append({**case, "error_type": type(exc).__name__, "hard_errors":["model_or_schema_error"],
                           "semantic_review": "not_available"})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly allow up to 12 paid model calls")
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
        json.dump({"scope":"synthetic_vk_prompt_only", "semantic_review":"required",
                   "cases":report}, out, ensure_ascii=False, indent=2)
    print(f"Cases: {len(report)}; hard-check failures: {sum(bool(r['hard_errors']) for r in report)}; semantic review required")
    return int(any(r["hard_errors"] for r in report))


if __name__ == "__main__":
    raise SystemExit(main())
