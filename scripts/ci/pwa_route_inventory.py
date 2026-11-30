#!/usr/bin/env python3
"""Read-only source inventory. No application imports, credentials or network."""
import argparse
import ast
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

SCHEMA = 1
META = {"manifest", "icon", "apple-touch-icon", "viewport", "theme-color",
        "apple-mobile-web-app-capable"}
METHODS = {"get", "head", "post", "put", "patch", "delete", "options", "api_route",
           "websocket", "route", "add_api_route", "add_route"}
REACT = re.compile(r'<Route\b(?:(?!<Route\b)[\s\S])*?\bpath\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|\{([^}]+)\})')
SOURCES = ("app/api/", "app/main.py", "web/api/", "webapp/", "web/frontend/",
           "services/booking_bot/web/api/", "services/booking_bot/webapp/",
           "services/booking_bot/web/frontend/", "deploy/nginx/")

class Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = set()
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "link":
            self.fields.update(set((values.get("rel") or "").lower().split()) & META)
        elif tag == "meta" and values.get("name") in META:
            self.fields.add(values["name"])

def head_fields(source):
    parser = Head()
    parser.feed(source)
    return sorted(parser.fields)

def literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

def static_path(node, constants):
    value = literal(node)
    if value is not None:
        return value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = static_path(node.left, constants)
        right = static_path(node.right, constants)
        if left is not None and right is not None:
            return left + right
    return None

def return_values(fn):
    # Do not mistake returns in nested stream functions or callbacks for
    # responses of the HTTP handler itself.
    pending = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Return):
            if node.value is not None:
                yield node.value
            continue
        pending.extend(ast.iter_child_nodes(node))

def response_evidence(fn, declared):
    values = list(return_values(fn))
    kinds = set()
    for value in values:
        if isinstance(value, (ast.Dict, ast.List, ast.DictComp, ast.ListComp)):
            kinds.add("json")
        elif isinstance(value, ast.Call):
            called = value.func.id if isinstance(value.func, ast.Name) else name(value.func)
            if called == "JSONResponse":
                kinds.add("json")
            elif called == "RedirectResponse":
                kinds.add("redirect")
            elif called in {"HTMLResponse", "TemplateResponse"}:
                kinds.add("html")
            elif called in {"FileResponse", "StreamingResponse", "Response", "PlainTextResponse"}:
                media = next((literal(k.value) for k in value.keywords if k.arg == "media_type"), None)
                if media == "text/event-stream":
                    kinds.add("events")
                elif media and (media.startswith(("image/", "audio/", "video/", "font/"))
                                or media in {"text/css", "application/javascript", "application/pdf",
                                             "application/zip", "application/octet-stream", "application/xml", "text/xml"}):
                    kinds.add("resource")
                else:
                    kinds.add("unknown")
            else:
                kinds.add("unknown")
        else:
            kinds.add("unknown")
    if declared.get("response_class", "").endswith("HTMLResponse"):
        kinds.add("html")
    if declared.get("response_class", "").endswith("JSONResponse"):
        kinds.add("json")
    if declared.get("response_model") not in {None, "None"}:
        kinds.add("json-model")
    return sorted(kinds)

def name(node):
    return node.attr if isinstance(node, ast.Attribute) else ""

def render(node):
    return ast.unparse(node) if node is not None else None

def policy(path, kind, source):
    # Desired policy, not a claim about actual access or deployed behavior.
    if kind == "asset":
        return {"surface": "resource", "auth": "review", "cache": "public-static-only-if-verified"}
    if kind == "redirect":
        return {"surface": "transition", "auth": "review", "cache": "network-only"}
    if kind in {"api_or_unknown", "non_navigation", "dynamic"}:
        return {"surface": "review", "auth": "review", "cache": "network-only"}
    if source.startswith(("app/", "services/booking_bot/")) and path.startswith("/studio"):
        return {"surface": "studio", "auth": "review-role-and-tenant", "cache": "network-only"}
    if path == "/mail" or "owner-mail" in path or path.startswith("/workspace/mail"):
        return {"surface": "mail", "auth": "review-owner-only", "cache": "network-only"}
    if path.startswith(("/admin", "/master", "/my", "/account", "/workspace")):
        return {"surface": "workspace", "auth": "review-role-and-tenant", "cache": "network-only"}
    if path.startswith(("/login", "/logout", "/auth")):
        return {"surface": "auth", "auth": "review", "cache": "network-only"}
    return {"surface": "review", "auth": "review", "cache": "network-only"}

def entry(source, line, path, method, kind, **extra):
    return {"source": source, "line": line, "path": path, "method": method,
            "kind": kind, "policy": policy(path or "", kind, source), **extra}

def navigation_methods(method, declared):
    if method in {"GET", "HEAD", "NAVIGATE"}:
        return True
    if method not in {"API_ROUTE", "ROUTE"}:
        return False
    # Explicit method sets only; do not assume computed method lists are GET.
    if "methods" not in declared:
        return None
    try:
        values = ast.literal_eval(declared["methods"])
    except (ValueError, SyntaxError):
        return None
    if not isinstance(values, (list, tuple, set)) or not all(isinstance(v, str) for v in values):
        return None
    return bool({"GET", "HEAD"} & {v.upper() for v in values})


def python_inventory(source, text):
    tree = ast.parse(text, filename=source)
    routes, wiring = [], []
    # Only unique top-level string assignments; imported or reassigned values
    # remain unresolved rather than evaluating application code.
    constants = {}
    assigned = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if target.id not in assigned and literal(node.value) is not None:
                        constants[target.id] = literal(node.value)
                    else:
                        constants.pop(target.id, None)
                    assigned.add(target.id)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in fn.decorator_list:
            if not isinstance(dec, ast.Call) or name(dec.func) not in METHODS:
                continue
            method = name(dec.func)
            arg = dec.args[0] if dec.args else next(
                (k.value for k in dec.keywords if k.arg == "path"), None)
            path = static_path(arg, constants)
            declared = {k.arg: render(k.value) for k in dec.keywords
                        if k.arg in {"response_class", "response_model", "methods", "include_in_schema"}}
            body = ast.get_source_segment(text, fn) or ""
            evidence = " ".join(str(v) for v in declared.values()) + " " + body
            nav = navigation_methods(method.upper(), declared)
            if nav is False:
                kind = "non_navigation"
            elif path is None or nav is None:
                kind = "dynamic"
            elif re.search(r"\b(?:HTMLResponse|TemplateResponse|render_template)\b", evidence):
                kind = "html_candidate"
            elif "RedirectResponse" in evidence:
                kind = "redirect"
            elif "/assets/" in path or re.search(r"\.(?:css|js|svg|png|woff2?)$", path):
                kind = "asset"
            else:
                kind = "api_or_unknown"
            routes.append(entry(source, dec.lineno, path, method.upper(), kind,
                                handler=fn.name, receiver=render(dec.func.value),
                                expression=render(arg), declared=declared,
                                response_evidence=response_evidence(fn, declared),
                                navigation_method=nav))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and name(node.func) in {
            "include_router", "mount", "add_api_route", "add_route", "add_websocket_route"
        }:
            # Wiring is evidence; do not pretend literal decorator paths are public URLs.
            wiring.append({"source": source, "line": node.lineno,
                           "call": render(node)})
    return routes, wiring

def react_inventory(source, text):
    routes = []
    for m in REACT.finditer(text):
        path = m.group(1) or m.group(2)
        routes.append(entry(source, text.count("\n", 0, m.start()) + 1,
                            path, "NAVIGATE", "react" if path else "dynamic",
                            expression=m.group(3)))
    return routes

def build(root):
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    routes, templates, wiring, proxy, core_files = [], [], [], [], []
    for source in sorted(p for p in paths if p and p.startswith(SOURCES)):
        p = root / source
        if not p.is_file():
            raise ValueError(f"Tracked source unavailable: {source}")
        if source.removeprefix("services/booking_bot/") in {
            "web/frontend/public/manifest.webmanifest", "web/frontend/public/sw.js",
            "web/frontend/src/main.tsx", "web/frontend/src/utils/offlineStore.ts",
            "web/frontend/index.html",
        }:
            core_files.append(source)
        if p.suffix not in {".py", ".tsx", ".jsx", ".html", ".htm", ".conf", ".example", ".inc"}:
            continue
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".py":
            found, edges = python_inventory(source, text)
            routes.extend(found)
            wiring.extend(edges)
            # Inline HTML is a candidate: shared renderers and middleware can replace it.
            if re.search(r"<(?:!doctype\s+html|html\b|head\b)", text, re.I):
                templates.append({"source": source, "kind": "inline-html-candidate",
                                  "metadata_observed_in_file": head_fields(text)})
        elif p.suffix in {".tsx", ".jsx"}:
            routes.extend(react_inventory(source, text))
        elif p.suffix in {".html", ".htm"}:
            templates.append({"source": source, "kind": "html-file",
                              "metadata_observed_in_file": head_fields(text)})
        elif source.startswith("deploy/nginx/"):
            proxy.append({"source": source, "directives": [
                {"line": i, "text": line.strip()} for i, line in enumerate(text.splitlines(), 1)
                if re.match(r"\s*(?:location|proxy_pass|rewrite|return|try_files)\b", line)]})
    if not routes or not templates or not wiring:
        raise ValueError("Incomplete source inventory: routes, templates and wiring must be nonempty")
    routes.sort(key=lambda r: (r["source"], r["line"], r["method"]))
    return {"schema": SCHEMA, "source_only": True,
            "limitations": ["Literal declarations are not resolved public URLs; inspect router wiring and nginx.",
                            "HTML candidates and metadata are source observations, not rendered-response assertions.",
                            "Dynamic routing, middleware, external OAuth, and production must be verified separately.",
                            "No authenticated payloads are cached by this audit; policy fields are proposed."],
            "counts": {"routes": len(routes), "templates": len(templates),
                       "wiring": len(wiring), "proxy_files": len(proxy),
                       "review_or_dynamic": sum(r["kind"] in {"api_or_unknown", "dynamic"} for r in routes)},
            "routes": routes, "templates": templates, "wiring": wiring, "proxy": proxy,
            "core_files": core_files}

def self_test():
    sample = '''@router.get("/studio", response_class=HTMLResponse)
async def page():
    return HTMLResponse("<html><head></head></html>")
@router.get(PATH)
def dynamic():
    pass
@router.get("/data")
def api():
    return {}
@router.post("/studio/change")
def write():
    return {}
app.include_router(router, prefix="/prefix")
app.mount("/static", files)
'''
    routes, wiring = python_inventory("app/api/demo.py", sample)
    assert [r["kind"] for r in routes] == ["html_candidate", "dynamic", "api_or_unknown", "non_navigation"]
    assert routes[2]["response_evidence"] == ["json"]
    assert navigation_methods("API_ROUTE", {"methods": "['POST']"}) is False
    assert navigation_methods("API_ROUTE", {"methods": "['GET', 'POST']"}) is True
    assert navigation_methods("API_ROUTE", {"methods": "METHODS"}) is None
    assert navigation_methods("API_ROUTE", {}) is None
    assert static_path(ast.parse('BASE + "/x"', mode="eval").body, {"BASE": "/a"}) == "/a/x"
    assert static_path(ast.parse('UNRESOLVED', mode="eval").body, {}) is None
    assert len(wiring) == 2 and 'prefix=' in wiring[0]["call"]
    assert routes[0]["policy"]["cache"] == "network-only"
    assert routes[1]["path"] is None
    r = react_inventory("web/frontend/src/App.tsx", '<Route element={<Layout />}><Route path="/a" element={<A/>}/><Route\n path="/b" element={<B/>}/><Route path={dynamic} /></Route>')
    assert [v["path"] for v in r] == ["/a", "/b", None]
    assert head_fields('<head><link rel="manifest" href="/manifest"><meta name="viewport"><link rel="apple-touch-icon"></head>') == ["apple-touch-icon", "manifest", "viewport"]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("artifacts/pwa-route-inventory.json"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    self_test()
    if args.self_test:
        print("PWA route inventory self-test passed")
        return
    inventory = build(args.root.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(inventory["counts"], sort_keys=True))

if __name__ == "__main__":
    main()
