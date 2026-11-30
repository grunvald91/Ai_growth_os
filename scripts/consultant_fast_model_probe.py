"""Read-only synthetic consultation provider probe, run inside existing Growth container.

Reads a bounded JSON request bundle on stdin. No database access, filesystem writes,
environment dumps, booking calls or VK calls. Provider credentials stay in the container.
Output is JSON only; errors expose exception class, never provider body or keys.
"""
import asyncio
import hashlib
import json
import sys
import time


async def run():
    from app.core.config import get_settings
    from app.core.composition import build_llm_provider
    from app.llm.schemas import LLMRequest
    from app.llm.service import LLMService
    from app.privacy import PrivacyGateway

    raw = sys.stdin.read(250001)
    if len(raw) > 250000:
        raise ValueError("Request bundle too large")
    bundle = json.loads(raw)
    expected = ["price", "need", "objection", "human"]
    if not isinstance(bundle, list) or [row["id"] for row in bundle] != expected:
        raise ValueError("Unexpected synthetic scenario set")
    requests = []
    for row in bundle:
        request = LLMRequest.model_validate(row["request"])
        if (request.model is not None or request.max_tokens > 1800 or request.metadata
                or len(request.messages) != 1 or request.messages[0].role != "user"
                or not request.system_prompt or not request.response_schema
                or len(request.model_dump_json()) > 20000):
            raise ValueError("Invalid synthetic request")
        requests.append((row["id"], request))
    settings = get_settings().model_copy(update={"llm_fallback_models": "", "model_router_enabled": False})
    if settings.llm_provider != "xai":
        raise ValueError("Configured gateway is not OpenAI-compatible")
    models = ("deepseek-v4.1-flash", "kimi-2.7", "claude-haiku-5-5")
    # Same case order, same production prompt and schema; no router or fallback.
    # Sequential requests avoid self-inflicted concurrent gateway throttling.
    for case_id, template in requests:
        for model in models:
            selected = settings.model_copy(update={"llm_model": model})
            llm = LLMService(privacy_gateway=PrivacyGateway(),
                             provider=build_llm_provider(selected, use_router=False))
            request = template.model_copy(update={"model": model})
            started = time.monotonic()
            row = {"id": case_id, "candidate": model,
                   "request_sha256": hashlib.sha256(request.model_dump_json().encode()).hexdigest()}
            try:
                response = await asyncio.wait_for(llm.generate(request), timeout=45)
                row.update(model=response.model, usage=response.usage.model_dump() if response.usage else None,
                           stop_reason=response.stop_reason, content=response.content[:20000])
            except Exception as exc:
                row["error_type"] = type(exc).__name__
            row["latency_ms"] = round((time.monotonic() - started) * 1000)
            print("CONSULTANT_RESULT " + json.dumps(row, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except Exception as exc:
        print("CONSULTANT_BLOCKED " + type(exc).__name__, flush=True)
        sys.exit(1)
