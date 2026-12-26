"""One-use owner-authorized repair operator. No environment secrets are printed."""
import argparse
import asyncio
import json
import sys

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.content.whiteboard.completed_repair import prepare, inspect_prepared, publish


def report(update):
    stage = update.get("stage")
    if stage not in {"storyboard", "science_review", "science_correction", "science_correction_reserve", "science_corrected_review",
                     "image", "visual_review", "visual_decision", "image_revision", "regions", "speech", "rendering"}:
        return
    result = {"stage": stage}
    for key in ("progress_done", "progress_total", "scene_index", "beat_index"):
        if type(update.get(key)) is int:
            result[key] = update[key]
    print("COMPLETED_REPAIR_PROGRESS " + json.dumps(result, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("prepare", "inspect", "publish"))
    parser.add_argument("--expected-sha256")
    args = parser.parse_args()
    try:
        settings = get_settings()
        if args.phase == "prepare":
            asyncio.run(prepare(SessionLocal, settings, progress=report))
        elif args.phase == "publish":
            if not args.expected_sha256:
                raise ValueError("missing candidate hash")
            publish(SessionLocal, settings, expected_sha256=args.expected_sha256)
        result = inspect_prepared(SessionLocal, settings)
        print("COMPLETED_REPAIR " + json.dumps(result, sort_keys=True), flush=True)
    except Exception as exc:
        # Candidate story, raw model responses, media and error bodies stay on
        # the host. Only a non-sensitive class/code enters public Actions logs.
        code = getattr(exc, "code", None)
        allowed = {"repair_source_invalid", "call_limit", "science_unsupported", "storyboard_unresolved",
                   "review_budget", "configuration_missing", "motion_lite_disabled", "content_guard_failed"}
        print("COMPLETED_REPAIR_BLOCKED " + json.dumps({
            "type": type(exc).__name__, "code": code if isinstance(code, str) and code in allowed else None,
        }), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
