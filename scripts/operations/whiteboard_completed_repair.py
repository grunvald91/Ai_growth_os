"""One-use owner-authorized repair operator. No environment secrets are printed."""
import argparse
import asyncio
import json
import sys

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.content.whiteboard.completed_repair import prepare, inspect_prepared, publish


SAFE_ISSUES = {
    "NARRATION_LANGUAGE", "NARRATION_FRAGMENT", "TITLE_LANGUAGE", "TITLE_FRAGMENT",
    "LABEL_LANGUAGE", "LABEL_FRAGMENT", "VISUAL_FRAGMENT", "EXPLANATION_TOO_SHORT",
    "CTA_DOMINATES", "PACKAGING_COVERAGE", "ANSWER_FRAGMENT", "PACKAGING_LANGUAGE",
    "PACKAGING_FRAGMENT", "REWRITE_TEXT_LOSS", "REWRITE_SCOPE_LOSS", "REWRITE_BEAT_TRUNCATED",
    "DUPLICATE_CTA", "REPEATED_ANSWER_ACROSS_CTA", "caption_timestamp", "caption_structure",
    "caption_index", "media_metadata", "media_streams", "media_format", "media_duration",
    "media_av_sync", "media_manifest", "media_scene_count", "media_timeline", "caption_count",
    "caption_alignment", "media_inactive_beat", "media_cta_alignment", "media_narration_duration",
    "media_unapproved_tail", "media_content_duration", "media_cta_dominates", "media_probe_failed",
    "media_video_decode", "media_video_frames", "media_blank_video", "media_audio_decode",
    "media_speech_clip", "media_speech_duration", "media_speech_inactive_or_truncated",
    "media_bundle", "media_digest", "media_bundle_invalid",
}


def report(update):
    guard = update.get("content_guard_result")
    if isinstance(guard, dict) and guard.get("status") == "blocked":
        issues = [issue for issue in guard.get("issues", []) if isinstance(issue, str) and issue in SAFE_ISSUES]
        print("COMPLETED_REPAIR_GUARD " + json.dumps({"status": "blocked", "issues": issues}, sort_keys=True), flush=True)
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
    parser.add_argument("phase", choices=("prepare", "inspect", "publish", "prepare-v2", "inspect-v2", "publish-v2", "prepare-v3", "inspect-v3", "publish-v3", "prepare-v4", "inspect-v4", "publish-v4"))
    parser.add_argument("--expected-sha256")
    parser.add_argument("--ciphertext")
    parser.add_argument("--cipher-sha")
    parser.add_argument("--patch-sha")
    parser.add_argument("--cert-sha")
    args = parser.parse_args()
    try:
        settings = get_settings()
        revision = 4 if args.phase.endswith("-v4") else 3 if args.phase.endswith("-v3") else 2 if args.phase.endswith("-v2") else 1
        phase = args.phase.removesuffix("-v4").removesuffix("-v3").removesuffix("-v2")
        if phase == "prepare":
            asyncio.run(prepare(SessionLocal, settings, progress=report, revision=revision,
                ciphertext=args.ciphertext, cipher_sha=args.cipher_sha, patch_sha=args.patch_sha, cert_sha=args.cert_sha))
        elif phase == "publish":
            if not args.expected_sha256:
                raise ValueError("missing candidate hash")
            publish(SessionLocal, settings, expected_sha256=args.expected_sha256, revision=revision)
        result = inspect_prepared(SessionLocal, settings, revision=revision)
        print("COMPLETED_REPAIR " + json.dumps(result, sort_keys=True), flush=True)
    except Exception as exc:
        # Candidate story, raw model responses, media and error bodies stay on
        # the host. Only a non-sensitive class/code enters public Actions logs.
        code = getattr(exc, "code", None)
        allowed = {"repair_source_invalid", "call_limit", "science_unsupported", "storyboard_unresolved",
                   "review_budget", "configuration_missing", "motion_lite_disabled", "content_guard_failed",
                   "storyboard_content_invalid", "science_content_invalid", "media_content_invalid",
                   "claudehub_storyboard_unavailable", "storyboard_truncated", "storyboard_empty"}
        print("COMPLETED_REPAIR_BLOCKED " + json.dumps({
            "type": type(exc).__name__, "code": code if isinstance(code, str) and code in allowed else None,
        }), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
