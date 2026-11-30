#!/usr/bin/env python3
"""Build a reviewed-source registry from the P0 inventory, without importing apps."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

MIRROR = "services/booking_bot/"
TRANSITIONS = {"auth-transition", "oauth-transition", "legacy-redirect", "workspace-entry", "mail-entry"}
OTHER = {"protected-resource", "network-resource"}
DATA = {"data-api", "event-stream", "webhook"}
SCREENS = {"account", "agent-settings", "ai-chat", "brand", "campaign", "client-account",
           "client-public", "client-token", "comments", "company", "crm", "intelligence",
           "mail", "public-seo", "public-token", "seo", "studio-content", "studio-entry",
           "team", "video", "vk"}
SPECIAL = {"development-preview", "not-found"}
OFFLINE_ALLOWED = {"/my", "/master", "/admin/schedule"}

def key(source, path, expression=None):
    # Computed paths are keyed by exact decorator expression, not a shared null.
    return (source, path if path is not None else "EXPR:" + str(expression))

def evidence_category(route):
    # This is a conservative source-only suggestion, not proof of MIME or
    # runtime authorization. Never infer HTML or API from a URL suffix alone.
    if route["method"] not in {"GET", "HEAD"} or route["path"] is None:
        return None
    evidence = set(route.get("response_evidence", []))
    if route["kind"] in {"html_candidate", "redirect", "dynamic"} or evidence & {"html", "redirect"}:
        return None
    if "json-model" in evidence and evidence <= {"json", "json-model", "unknown"}:
        return "data-api"
    if evidence == {"json"}:
        return "data-api"
    if evidence == {"events"}:
        return "event-stream"
    if evidence == {"resource"}:
        return "network-resource"
    return None

def classify(inventory, policy, root):
    rules = {}
    for rule in policy["rules"]:
        k = key(rule["source"], rule["path"], rule.get("expression"))
        if k in rules:
            raise ValueError(f"Duplicate review rule: {k}")
        if rule["category"] not in TRANSITIONS | OTHER | DATA | SCREENS | SPECIAL:
            raise ValueError(f"Unknown policy category: {k}")
        offline = rule.get("offline", "network-only")
        if offline not in {"network-only", "approved-booking-snapshots"}:
            raise ValueError(f"Unknown offline policy: {k}")
        if offline == "approved-booking-snapshots" and (
            rule["source"] != "web/frontend/src/App.tsx" or rule["path"] not in OFFLINE_ALLOWED
        ):
            raise ValueError(f"Offline policy outside approved booking screens: {k}")
        rules[k] = rule
    matched, mirror_matched, rows, mirror, unresolved = set(), set(), [], [], []
    for route in inventory["routes"]:
        source, path = route["source"], route["path"]
        mirrored = source.startswith(MIRROR)
        canonical_source = source.removeprefix(MIRROR)
        rule = rules.get(key(canonical_source, path, route.get("expression")))
        # Never apply a screen rule to a write endpoint at the same path.
        if not (route["method"] in {"NAVIGATE", "GET", "HEAD"}
                or route.get("navigation_method") is True):
            rule = None
        if rule is not None:
            (mirror_matched if mirrored else matched).add(key(canonical_source, path, route.get("expression")))
            category = rule["category"]
            state = "reviewed-source"
            candidate = rule.get("candidate_path") if path is None else (None if path == "*" else (
                rule.get("prefix", "") + path if rule.get("prefix") or rule.get("url") == "declared" else None))
            mode = "transition" if category in TRANSITIONS else (
                "resource" if category in OTHER else ("data" if category in DATA else
                ("special" if category in {"development-preview", "not-found"} else "screen")))
            access = rule["access"]
            offline = rule.get("offline", "network-only")
            origin = rule.get("origin", "canonical-target")
        elif route["kind"] == "non_navigation":
            category, mode, state = "non-navigation", "non-navigation", "method-classified"
            candidate, access, offline, origin = None, "review", "network-only", "unverified"
        elif evidence_category(route):
            category = evidence_category(route)
            mode = "resource" if category == "network-resource" else "data"
            state = "source-evidence"
            candidate, access, offline, origin = None, "review", "network-only", "unverified"
        else:
            # Unknown GET, static assets, HTML candidates and computed paths
            # stay visible until a human confirms their response and access.
            category, mode, state = "unresolved", "review", "unresolved"
            candidate, access, offline, origin = None, "review", "network-only", "unverified"
        item = {"source": source, "line": route["line"], "declared_path": path,
                "method": route["method"], "kind": route["kind"], "handler": route.get("handler"),
                "expression": route.get("expression"),
                "response_evidence": route.get("response_evidence", []),
                "source_category": category, "navigation_kind": mode,
                "classification": state, "candidate_url": candidate,
                "origin_policy": origin, "access_policy": access,
                "offline_policy": offline, "html_cache": "never-private",
                "runtime_verified": False}
        (mirror if mirrored else rows).append(item)
        if state == "unresolved" and not mirrored:
            unresolved.append(item)
    # Fingerprints allow exact mirror-vs-canonical comparison outside this repo;
    # neither same paths nor same route counts prove identical source bytes.
    fingerprint = {}
    for source in sorted({r["source"] for r in rows + mirror}
                         | {t["source"] for t in inventory["templates"]}
                         | set(inventory.get("core_files", []))):
        f = root / source
        fingerprint[source] = hashlib.sha256(f.read_bytes()).hexdigest()
    missing_react = [r for r in unresolved if r["method"] == "NAVIGATE"]
    if missing_react:
        raise ValueError("Unclassified React route(s): " + str([(r["source"], r["declared_path"]) for r in missing_react]))
    # A policy is shared across two repos: absent rules for the other repo
    # are expected; missing rules for a source present here are drift.
    seen_sources = {r["source"] for r in rows}
    mirror_sources = {r["source"].removeprefix(MIRROR) for r in mirror}
    stale = sorted(k for k in rules if k[0] in seen_sources and k not in matched)
    mirror_stale = sorted(k for k in rules if k[0] in mirror_sources and k not in mirror_matched)
    mirror_unresolved = [r for r in mirror if r["classification"] == "unresolved"]
    return {"schema": 1, "source_only": True, "canonical_origin_target": "https://servgo.ru",
            "counts": {"primary_declarations": len(rows), "mirror_declarations": len(mirror),
                       "reviewed_screens": sum(r["navigation_kind"] == "screen" for r in rows),
                       "reviewed_transitions": sum(r["navigation_kind"] == "transition" for r in rows),
                       "reviewed_resources": sum(r["navigation_kind"] == "resource" and r["classification"] == "reviewed-source" for r in rows),
                       "resources_total": sum(r["navigation_kind"] == "resource" for r in rows),
                       "data_routes": sum(r["navigation_kind"] == "data" for r in rows),
                       "special_routes": sum(r["navigation_kind"] == "special" for r in rows),
                       "unresolved": len(unresolved),
                       "evidence_classified": sum(r["classification"] == "source-evidence" for r in rows),
                       "non_navigation": sum(r["navigation_kind"] == "non-navigation" for r in rows),
                       "unmatched_rules_for_present_sources": len(stale),
                       "mirror_unmatched_rules": len(mirror_stale),
                       "mirror_unresolved": len(mirror_unresolved)},
            "primary": rows, "mirror": mirror, "unresolved": unresolved,
            "stale_rules": stale, "mirror_stale_rules": mirror_stale,
            "mirror_unresolved": mirror_unresolved, "source_sha256": fingerprint,
            "limitations": ["Candidate URL is not a verified public route.",
                            "Mirror excluded from primary counts; compare fingerprints across repos.",
                            "Review unresolved GET, router wiring, nginx and rendered response before release.",
                            "No runtime verification and no changes to application behavior."]}

def self_test():
    assert evidence_category({"method": "GET", "path": "/x", "kind": "api_or_unknown", "response_evidence": ["json-model", "unknown"]}) == "data-api"
    assert evidence_category({"method": "GET", "path": "/x", "kind": "html_candidate", "response_evidence": ["json-model"]}) is None
    assert evidence_category({"method": "GET", "path": "/x", "kind": "api_or_unknown", "response_evidence": ["json", "unknown"]}) is None
    assert key("a", None, "A") != key("a", None, "B")
    assert key("a", "/x", "A") == key("a", "/x", "B")
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as d:
        root = Path(d)
        source = "web/frontend/src/App.tsx"
        file = root / source
        file.parent.mkdir(parents=True)
        file.write_text("test")
        mirror = root / (MIRROR + source)
        mirror.parent.mkdir(parents=True)
        mirror.write_text("different")
        def route(s, method, kind):
            return {"source": s, "path": "/x", "line": 1, "method": method, "kind": kind}
        policy = {"rules": [{"source": source, "path": "/x", "category": "crm",
                             "access": "role", "url": "declared"}]}
        inv = {"routes": [route(source, "NAVIGATE", "react"), route(source, "POST", "non_navigation"),
                          route(MIRROR + source, "NAVIGATE", "react")], "templates": []}
        result = classify(inv, policy, root)
        assert result["counts"]["primary_declarations"] == 2
        assert result["counts"]["mirror_declarations"] == 1
        assert result["counts"]["reviewed_screens"] == 1
        assert result["primary"][1]["navigation_kind"] == "non-navigation"
        assert result["source_sha256"][source] != result["source_sha256"][MIRROR + source]
        assert not result["stale_rules"] and not result["mirror_stale_rules"]
        # A mirror match cannot hide a removed canonical declaration.
        inv["routes"] = [route(source, "POST", "non_navigation"), route(MIRROR + source, "NAVIGATE", "react")]
        result = classify(inv, policy, root)
        assert result["stale_rules"] == [(source, "/x")] and not result["mirror_stale_rules"]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--strict", action="store_true", help="Fail on primary unresolved routes or stale rules")
    args = parser.parse_args()
    self_test()
    if args.self_test:
        print("PWA registry self-test passed")
        return
    root = args.root.resolve()
    inv = json.loads((root / "artifacts/pwa-route-inventory.json").read_text())
    policy = json.loads((root / "docs/pwa-route-policy.json").read_text())
    registry = classify(inv, policy, root)
    (root / "artifacts/pwa-route-registry.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PWA registry counts:", json.dumps(registry["counts"], sort_keys=True))
    for route in registry["unresolved"]:
        print("PWA REVIEW:", json.dumps({k: route[k] for k in
              ("source", "declared_path", "method", "handler", "expression", "kind", "response_evidence")}, ensure_ascii=False))
    print("PWA registry stale rules:", json.dumps(registry["stale_rules"], ensure_ascii=False))
    print("PWA registry unresolved by source:", json.dumps(Counter(r["source"] for r in registry["unresolved"]), sort_keys=True))
    print("PWA mirror stale rules:", json.dumps(registry["mirror_stale_rules"], ensure_ascii=False))
    if args.strict and (registry["unresolved"] or registry["stale_rules"]):
        raise SystemExit("Primary route registry requires review; see artifact")

if __name__ == "__main__":
    main()
