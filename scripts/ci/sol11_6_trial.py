"""Gateway readiness and safe diagnostics for the pinned SOL-11.6 workflow."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path


MODEL_ROLES = {
    "source_analyzer", "source_plan_auditor", "screenwriter", "dramaturge", "dialogue_writer",
    "director", "qa_story", "topic_checker", "boundary_checker", "cta_checker", "researcher",
    "fact_checker",
    "character_designer", "prop_designer", "environment_designer", "lighting_designer",
    "semantic_translator", "semantic_auditor", "action_animator", "facial_director", "camera_operator",
}
STATUSES = {
    "complete", "partial", "planned", "assembled", "cancelled", "unsupported", "review_required",
    "needs_review", "clarification_required", "unsupported_capability", "unresolved", "fulfilled",
}
STAGES = {"source_analysis", "scenario", "staging", "source_audit", "compiler", "assembled"}
STOP_CODES = {
    "provider_error", "reconciliation_required", "trial_call_limit", "owner_stop",
    "unbalanced_source_quote", "negative_staging_unverified", "speaker_or_direction",
    "actor_binding_changed", "typed_preview_rejected", "unresolved",
}
ERROR_CODES = {
    "context_too_large", "invalid_output", "invalid_json", "invalid_schema", "model_identity_mismatch",
    "unknown_object", "forbidden_output", "scope_mismatch", "timeout", "technical_limit",
    "dependency_incomplete", "adapter_failed", "live_role_model_not_allowlisted", "trial_call_limit",
    "live_payload_exceeds_limit", "live_provider_rejected", "live_provider_outcome_unknown",
    "strict_model_identity_unconfirmed", "strict_completion_not_final", "storyboard_empty",
    "live_reply_exceeds_limit", "reconciliation_required", "protected_checkpoint_capacity",
}
ISSUE_CODES = {
    "topic_drift", "contradiction", "unsupported_fact", "early_reveal", "duplicate_answer",
    "missing_action", "speech_action", "unknown_object", "state_transition", "character_change",
    "duration", "approved_line", "dialogue_length", "weak_hook", "style", "missing_payoff",
    "duplicate_cta", "empty_fragment", "cta_timing",
}
SOURCE_ERRORS = {
    "duplicate_event_id", "missing_typed_timing", "typed_dependency_violation",
    "requirement_coverage_order", "duplicate_requirement", "unapproved_events", "raw_source_coverage",
    "unapproved_requirement", "invalid_event_link", "unresolved_actor", "implicit_actor_changed",
    "unresolved_object_or_receiver", "multiple_source_clauses", "ambiguous_object",
    "principal_action_mismatch", "missing_speech", "repeat_count", "state_mismatch",
    "unjustified_auxiliary", "unaccounted_plan_event", "incompatible_event_reuse",
    "unaccounted_physical_action", "unaccounted_speech", "incompatible_line_reuse",
    "required_overlap_missing", "chronology_violation", "lost_negation",
    "negative_staging_unverified", "invented_negation", "source_quote", "staged_quote",
    "source_emotion", "staged_emotion", "clock_value", "unmapped_number", "explicit_subject",
    "explicit_speaker", "explicit_participant", "typed_or_source_evidence_rejected",
}
PROVIDER_ERROR_TYPES = {
    "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "ConnectError",
    "ReadError", "WriteError", "ProxyError", "ProtocolError", "DecodingError",
    "TimeoutException", "HTTPError", "invalid_json", "invalid_response",
}
DEFAULT_MODEL_RESERVES = {
    "kimi-2.7": "kimi-k3",
    "grok-4.7": "claude-sonnet-5-5",
}
JSON_ERROR_CODES = {
    "output_type", "output_size", "duplicate_key", "non_finite_number",
    "markdown_fence", "trailing_data", "syntax_error", "invalid_encoding",
    "nesting_limit", "invalid_value",
}
OUTPUT_ERROR_CODES = {
    "invalid_source_schema", "invalid_source_coverage", "invalid_source_quote", "lost_negation",
    "lost_explicit_emotion", "lost_clock_value", "lost_repeat_count", "lost_explicit_subject",
    "missing_or_reordered_requirement", "unverified_negative_action", "invalid_event_link",
    "unaccounted_plan_event", "invalid_source_event_evidence",
}


def code(value, allowed):
    return value if isinstance(value, str) and value in allowed else "other"


def provider_diagnostic(value):
    if not isinstance(value, dict):
        return {}
    status = value.get("http_status")
    if type(status) is int and 100 <= status <= 599:
        return {"http_status": status}
    error_type = value.get("error_type")
    if isinstance(error_type, str) and error_type in PROVIDER_ERROR_TYPES:
        return {"error_type": error_type}
    return {}


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def catalogue_status(connection, key, models):
    """Same read-only ClaudeHub catalogue and availability fields as ServGo readiness."""
    import httpx

    if not key.strip():
        return {"code": "credential_missing"}
    try:
        response = connection.get("models", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError:
        return {"code": "catalogue_unavailable"}
    if response.status_code != 200:
        return {"code": "catalogue_http_error", "http_status": response.status_code}
    try:
        entries = response.json()["data"]
        if not isinstance(entries, list):
            raise TypeError("expected catalogue list")
        available = {
            entry["id"] for entry in entries if isinstance(entry, dict)
            and isinstance(entry.get("id"), str)
            and entry.get("available") is not False and entry.get("enabled") is not False
        }
    except (ValueError, KeyError, TypeError):
        return {"code": "catalogue_invalid"}
    missing = [model for model in models if model not in available]
    return {"code": "models_unavailable" if missing else "ready", "missing": missing}


def check_catalogue(root, models):
    import httpx

    from app.content.sol06.providers import GATEWAY

    with httpx.Client(base_url=GATEWAY, timeout=15, follow_redirects=False, trust_env=False) as client:
        status = catalogue_status(client, os.environ.get("SOL07_TEST_KEY", ""), models)
    save(root / "catalogue.json", status)
    return status["code"] == "ready"


def role_statuses(state, models):
    steps = defaultdict(Counter)
    errors = defaultdict(Counter)
    json_errors = defaultdict(set)
    output_errors = defaultdict(set)
    critic_issues = defaultdict(Counter)
    critic_verdicts = defaultdict(Counter)
    for path in state.rglob("sol06-manifest.json"):
        manifest = load(path)
        for row in manifest.get("journal", []):
            role = row["role"]
            if role in MODEL_ROLES and row["model"] in models:
                status = code(row["status"], {"complete", "cached", "failed", "blocked",
                                               "cancelled", "interrupted", "retry"})
                steps[role][status] += 1
                if row.get("error"):
                    errors[role][code(row["error"], ERROR_CODES)] += 1
                reason = code(row.get("json_error"), JSON_ERROR_CODES)
                if row.get("error") == "invalid_json" and reason != "other":
                    json_errors[role].add(reason)
                reason = code(row.get("output_error"), OUTPUT_ERROR_CODES)
                if row.get("error") == "invalid_output" and reason != "other":
                    output_errors[role].add(reason)
        for row in manifest.get("cache", {}).values():
            if row.get("model") not in models:
                continue
            value = row.get("value", {})
            for field in ("review", "topic_review", "boundary_review", "cta_review"):
                review = value.get(field, {})
                for issue in review.get("issues", []):
                    critic_issues[field][code(issue["code"], ISSUE_CODES)] += 1
                if "verdict" in review:
                    verdict = code(review["verdict"], {"matching", "mismatch", "consistent", "conflict",
                                                        "insufficient", "clear", "violation"})
                    critic_verdicts[field][verdict] += 1
            semantic = value.get("semantic_audit")
            if semantic:
                status = "complete" if semantic["complete"] else "coverage_rejected"
                critic_verdicts["semantic_audit"][status] += 1
    result = {
        "steps_by_role": steps, "errors_by_role": errors, "critic_issue_codes": critic_issues,
        "critic_verdicts": critic_verdicts,
    }
    if json_errors:
        result["json_errors_by_role"] = {role: sorted(reasons) for role, reasons in json_errors.items()}
    if output_errors:
        result["output_errors_by_role"] = {role: sorted(reasons) for role, reasons in output_errors.items()}
    return result


def report(root, models):
    state = root / "private"
    ledger = load(state / "requests.json").get("requests", [])
    reserves = {model: DEFAULT_MODEL_RESERVES[model] for model in models if model in DEFAULT_MODEL_RESERVES}
    models = (*models, *reserves.values())
    requests = defaultdict(Counter)
    verified_models = set()
    fallbacks = []
    for slot in ledger:
        model = code(slot["model"], models)
        role = code(slot["role"], MODEL_ROLES)
        status = code(slot["state"], {"reserved", "returned", "confirmed_error", "uncertain"})
        requests[role][status] += 1
        if status == "returned" and model in models:
            verified_models.add(model)
        reserve = reserves.get(model)
        if reserve and role in MODEL_ROLES and slot.get("fallback_to") == reserve:
            reason = provider_diagnostic(slot.get("provider_diagnostic"))
            fallbacks.append({"role": role, "from_model": model, "to_model": reserve, **reason})

    internal = load(root / "internal" / "live-status.json")
    outline = load(state / "scenario.json").get("outline")
    result = {
        "catalogue": load(root / "catalogue.json") or {"code": "catalogue_step_failed"},
        "trial_step_outcome": code(os.environ.get("SOL11_TRIAL_OUTCOME"), {"success", "failure", "skipped"}),
        "max_calls": 80,
        "budget_slots_used": len(ledger),
        "models_confirmed_by_response": sorted(verified_models),
        "requests_by_role": requests,
        "source_requirements": len(load(state / "source-analysis.json").get("requirements", [])),
        **role_statuses(state, models),
    }
    diagnostic = provider_diagnostic(internal.get("provider_diagnostic"))
    if not diagnostic and ledger:
        diagnostic = provider_diagnostic(ledger[-1].get("provider_diagnostic"))
    if diagnostic:
        result["provider_diagnostic"] = diagnostic
    if fallbacks:
        result["fallbacks"] = fallbacks
    normalization_calls = sum(
        slot.get("purpose") == "source_output_normalization"
        and slot.get("role") == "source_analyzer" and slot.get("model") in models
        for slot in ledger
    )
    if normalization_calls:
        result["source_output_normalization_calls"] = normalization_calls
    if outline:
        result["scenario_fragments"] = len(outline["fragments"])
        result["scenario_actors"] = sum(row["kind"] == "actor" for row in outline["entities"])
        result["scenario_locations"] = len({row["location"] for row in outline["fragments"]})
    if internal:
        result["stage"] = code(internal["stage"], STAGES)
        timeout = internal.get("source_analysis_timeout_seconds")
        if type(timeout) is int and 1 <= timeout <= 120:
            result["source_analysis_timeout_seconds"] = timeout
        for field in ("status", "source_analysis_status", "scenario_status", "staging_status",
                      "independent_source_audit", "compiler_status"):
            if field in internal:
                result[field] = code(internal[field], STATUSES)
        for field in ("stop_reason", "reason"):
            if internal.get(field):
                result[field] = code(internal[field], STOP_CODES)
        for field in ("unapproved_events", "duration_frames", "speech_lines"):
            if type(internal.get(field)) is int:
                result[field] = internal[field]
        if type(internal.get("source_contract_covered")) is bool:
            result["source_contract_covered"] = internal["source_contract_covered"]
    elif (state / "handoff" / "sol11-live-plan.json").is_file():
        result.update(stage="compiler", compiler_status="interrupted")
    else:
        result["stage"] = "catalogue" if not ledger else "interrupted"
    result["source_review_statuses"] = Counter(
        code(row["status"], STATUSES | {"approved_equivalent"})
        for row in load(state / "source-critic.json").get("requirements", [])
    )
    result["raw_gate_error_codes"] = Counter(
        code(row["kind"], SOURCE_ERRORS) for row in load(state / "raw-check.json").get("errors", [])
    )
    save(root / "live-status.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("catalogue", "report"))
    args = parser.parse_args()
    trial_root = Path(os.environ["RUNNER_TEMP"]) / "sol11-owner-trial"
    assigned_models = (os.environ["SOL07_AUTHOR_MODEL"], os.environ["SOL07_REVIEW_MODEL"])
    if args.step == "catalogue":
        if not check_catalogue(trial_root, assigned_models):
            raise SystemExit("Required gateway models are unavailable for this credential")
    else:
        report(trial_root, assigned_models)
