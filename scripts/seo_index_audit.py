"""Read-only, daily audit of the public ServGo blog (not customer workspaces).

Public output contains hashed URL identifiers, bounded status codes and counts.
No provider responses, search queries, auth values or page HTML are retained.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree as ET

ORIGIN = "https://servgo.ru"
ARTICLE = re.compile(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)*\Z")
ROOT_PAGE = re.compile(r"/(?:business/[1-9][0-9]*)?\Z")
COMPANY_MAP = re.compile(r"/business/[1-9][0-9]*/blog/sitemap\.xml\Z")
MAPS = ("/sitemap.xml", "/blog/sitemap.xml", "/business-blog-sitemap.xml")
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
MAX_ARTICLES = 1500  # Below Google's 2,000 site inspections/day quota.
MAX_YANDEX_REQUESTS = 50  # Only a sample; never infer exclusion from absence.
MAX_BODY = 8_000_000


class ProbeError(Exception):
    """Only predefined status codes are allowed to leave the probe."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, *, token=None, scheme="Bearer", payload=None):
    headers = {"User-Agent": "ServGoSearchAudit/1.0", "Accept": "*/*"}
    if token:
        headers["Authorization"] = f"{scheme} {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, headers=headers,
                  data=json.dumps(payload).encode() if payload is not None else None)
    try:
        with build_opener(NoRedirect()).open(req, timeout=12) as res:
            body = res.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ProbeError("response_too_large")
            return res.headers, body.decode("utf-8")
    except HTTPError as exc:
        raise ProbeError(f"http_{exc.code}") from None
    except (URLError, OSError, UnicodeError, ValueError):
        raise ProbeError("transport_unavailable") from None


def api_json(url, **kwargs):
    _, body = request(url, **kwargs)
    try:
        data = json.loads(body)
    except ValueError:
        raise ProbeError("invalid_json") from None
    if not isinstance(data, dict):
        raise ProbeError("invalid_payload")
    return data


def page_id(url):
    return sha256(url.encode()).hexdigest()[:16]


def local_path(url):
    if not isinstance(url, str):
        return None
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    return p.path if (p.scheme, p.netloc, p.query, p.fragment) == (
        "https", "servgo.ru", "", "") else None


def parse_map(body, kind, permitted):
    if "<!DOCTYPE" in body.upper() or "<!ENTITY" in body.upper():
        raise ProbeError("unsafe_xml")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise ProbeError("invalid_xml") from None
    if root.tag != NS + kind:
        raise ProbeError("invalid_root")
    tag = NS + ("url" if kind == "urlset" else "sitemap")
    urls = []
    seen = set()
    for child in root:
        locs = child.findall(NS + "loc")
        if child.tag != tag or len(locs) != 1:
            raise ProbeError("invalid_entry")
        url = locs[0].text
        path = local_path(url)
        if path is None or not permitted(path) or url != ORIGIN + path:
            raise ProbeError("invalid_or_foreign_url")
        if url in seen:
            raise ProbeError("duplicate_url")
        urls.append(url)
        seen.add(url)
    if kind == "urlset" and not urls:
        raise ProbeError("empty_urlset")
    return urls


class HtmlMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonicals = []
        self.robots = []
        self.links = set()
        self.headings = 0

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "link" and "canonical" in (values.get("rel") or "").lower().split():
            self.canonicals.append(values.get("href"))
        if tag == "meta" and (values.get("name") or "").lower() in (
                "robots", "googlebot", "yandex", "yandexbot"):
            self.robots.append(values.get("content") or "")
        if tag == "a":
            href = values.get("href") or ""
            path = local_path(href) if href.startswith("https://") else href
            if path and ARTICLE.fullmatch(path):
                self.links.add(ORIGIN + path)
        if tag == "h1":
            self.headings += 1


def noindex(value):
    return bool(re.search(r"(?:^|[\s,:;])(?:noindex|none)(?:$|[\s,;])",
                          value.lower()))


class RobotsRules:
    """Longest applicable rule wins; Allow wins ties (Google/Yandex syntax)."""
    def __init__(self, body):
        self.groups = []
        agents, rules = [], []
        for line in body.splitlines():
            field, sep, value = line.split("#", 1)[0].partition(":")
            if not sep:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if rules:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                if value:
                    agents.append(value.lower())
            elif field in ("allow", "disallow") and agents:
                # An empty Disallow grants permission, and is not a pattern.
                if value.startswith("/"):
                    rules.append((field == "allow", value))
        if agents:
            self.groups.append((agents, rules))

    def can_fetch(self, agent, url):
        agent = agent.lower()
        groups = []
        for agents, rules in self.groups:
            specificity = max((len(a) if a != "*" else 0 for a in agents
                               if a == "*" or a == agent), default=-1)
            if specificity >= 0:
                groups.append((specificity, rules))
        max_specificity = max((n for n, _ in groups), default=-1)
        path = urlsplit(url).path
        matches = []
        for specificity, rules in groups:
            if specificity != max_specificity:
                continue
            for allow, pattern in rules:
                anchor = pattern.endswith("$")
                if anchor:
                    pattern = pattern[:-1]
                regex = re.escape(pattern).replace(r"\*", ".*") + ("$" if anchor else "")
                if re.match(regex, path):
                    matches.append((len(pattern.replace("*", "")), allow))
        return max(matches, default=(0, True))[1]


def public_audit(fetch=request):
    result = {"maps": {}, "articles": [], "issues": [], "root_pages": []}
    urls = {}
    for path in MAPS:
        try:
            headers, body = fetch(ORIGIN + path)
            if "xml" not in headers.get("Content-Type", "").lower():
                raise ProbeError("not_xml")
            if path == MAPS[0]:
                allowed = lambda p: bool(ROOT_PAGE.fullmatch(p)) or p == "/blog"
            elif path == MAPS[1]:
                allowed = lambda p: p == "/blog" or bool(ARTICLE.fullmatch(p))
            else:
                allowed = lambda p: bool(COMPANY_MAP.fullmatch(p))
            urls[path] = parse_map(body, "sitemapindex" if path == MAPS[2] else "urlset", allowed)
            result["maps"][path] = {"status": "ok", "entries": len(urls[path])}
        except ProbeError as exc:
            result["maps"][path] = {"status": str(exc)}
    try:
        headers, body = fetch(ORIGIN + "/robots.txt")
        if "text/plain" not in headers.get("Content-Type", "").lower():
            raise ProbeError("not_plain_text")
        rules = RobotsRules(body)
        advertised = {line.partition(":")[2].strip() for line in body.splitlines()
                      if line.lower().startswith("sitemap:")}
        for path in MAPS:
            if ORIGIN + path not in advertised:
                result["issues"].append("map_not_advertised_" + path)
    except ProbeError as exc:
        result["issues"].append("robots_" + str(exc))
        rules = None

    sitemap_articles = {url for url in urls.get(MAPS[1], []) if ARTICLE.fullmatch(local_path(url))}
    listed = set()
    try:
        headers, body = fetch(ORIGIN + "/blog")
        if "text/html" not in headers.get("Content-Type", "").lower():
            raise ProbeError("not_html")
        meta = HtmlMetadata()
        meta.feed(body)
        listed = meta.links
        if meta.canonicals != [ORIGIN + "/blog"]:
            result["issues"].append("blog_canonical_mismatch")
        if noindex(headers.get("X-Robots-Tag", "")) or any(map(noindex, meta.robots)):
            result["issues"].append("blog_noindex")
        if not listed:
            result["issues"].append("blog_no_article_links")
        if rules and any(not rules.can_fetch(agent, ORIGIN + "/blog")
                         for agent in ("Googlebot", "YandexBot")):
            result["issues"].append("blog_robots_blocked")
    except ProbeError as exc:
        result["issues"].append("blog_" + str(exc))
    # Union catches omissions from either feed. Only exact ServGo editorial URLs.
    articles = sorted(sitemap_articles | listed)
    result["catalog_count"] = len(articles)
    result["sitemap_only"] = len(sitemap_articles - listed)
    result["listing_only"] = len(listed - sitemap_articles)
    if result["sitemap_only"] or result["listing_only"]:
        result["issues"].append("blog_catalog_sitemap_mismatch")
    if len(articles) > MAX_ARTICLES:
        result["issues"].append("inspection_limit_exceeded")
        articles = articles[:MAX_ARTICLES]

    def inspect(url):
        row = {"id": page_id(url), "issues": []}
        if rules is None:
            row["issues"].append("robots_unknown")
        else:
            for agent in ("Googlebot", "YandexBot"):
                if not rules.can_fetch(agent, url):
                    row["issues"].append(agent.lower() + "_blocked")
        try:
            headers, body = fetch(url)
            if "text/html" not in headers.get("Content-Type", "").lower():
                raise ProbeError("not_html")
            meta = HtmlMetadata()
            meta.feed(body)
            if meta.canonicals != [url]:
                row["issues"].append("canonical_mismatch")
            if noindex(headers.get("X-Robots-Tag", "")) or any(map(noindex, meta.robots)):
                row["issues"].append("noindex")
            if meta.headings != 1:
                row["issues"].append("h1_count")
        except ProbeError as exc:
            row["issues"].append(str(exc))
        return row

    with ThreadPoolExecutor(max_workers=6) as pool:
        result["articles"] = list(pool.map(inspect, articles))

    def root_probe(url):
        row = {"id": page_id(url), "status": "ok"}
        try:
            headers, body = fetch(url)
            if "text/html" not in headers.get("Content-Type", "").lower():
                raise ProbeError("not_html")
            if noindex(headers.get("X-Robots-Tag", "")):
                raise ProbeError("noindex")
            # Business pages use a client-rendered SPA. Do not equate missing
            # server-side canonical with Google's rendered canonical.
            meta = HtmlMetadata()
            meta.feed(body)
            if any(map(noindex, meta.robots)):
                raise ProbeError("noindex")
            if rules and any(not rules.can_fetch(agent, url) for agent in ("Googlebot", "YandexBot")):
                raise ProbeError("robots_blocked")
        except ProbeError as exc:
            row["status"] = str(exc)
        return row

    root_urls = urls.get(MAPS[0], [])
    if len(root_urls) > MAX_ARTICLES:
        result["issues"].append("root_probe_limit_exceeded")
    with ThreadPoolExecutor(max_workers=6) as pool:
        result["root_pages"] = list(pool.map(root_probe, root_urls[:MAX_ARTICLES]))
    return articles, result


def google_token(env):
    token = env.get("SERVGO_GSC_READONLY_TOKEN")
    if token:
        return token
    raw = env.get("SERVGO_GSC_SERVICE_ACCOUNT_JSON")
    if not raw:
        raise ProbeError("not_configured")
    try:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import Request as AuthRequest
        info = json.loads(raw)
        if info.get("token_uri") != "https://oauth2.googleapis.com/token":
            raise ValueError()
        credentials = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/webmasters.readonly"])
        credentials.refresh(AuthRequest())
        if not credentials.token:
            raise ValueError()
        return credentials.token
    except Exception:
        raise ProbeError("auth_unavailable") from None


def google_audit(urls, env, query=api_json, token_provider=google_token):
    site = env.get("SERVGO_GSC_SITE_URL") or "sc-domain:servgo.ru"
    result = {"status": "unknown", "pages": {}, "maps": {}}
    try:
        if site not in ("sc-domain:servgo.ru", ORIGIN + "/"):
            raise ProbeError("property_mismatch")
        token = token_provider(env)
    except ProbeError as exc:
        result["status"] = str(exc)
        return result
    try:
        data = query("https://www.googleapis.com/webmasters/v3/sites/"
                     + quote(site, safe="") + "/sitemaps", token=token)
        maps = data.get("sitemap", [])
        if not isinstance(maps, list):
            raise ProbeError("invalid_payload")
        for path in MAPS:
            row = next((r for r in maps if isinstance(r, dict)
                        and r.get("path") == ORIGIN + path), None)
            if row:
                try:
                    errors, warnings = int(row.get("errors", 0)), int(row.get("warnings", 0))
                    if min(errors, warnings) < 0:
                        raise ValueError()
                except (TypeError, ValueError):
                    result["maps"][path] = {"status": "invalid_payload"}
                    continue
                result["maps"][path] = {"status": "reported", "errors": errors,
                                        "warnings": warnings, "pending": row.get("isPending") is True}
            else:
                result["maps"][path] = {"status": "not_reported"}
    except ProbeError as exc:
        result["maps"] = {"status": str(exc)}
    result["status"] = "connected"
    for url in urls:
        try:
            r = query("https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
                      token=token, payload={"inspectionUrl": url, "siteUrl": site, "languageCode": "en-US"})
            index = r["inspectionResult"]["indexStatusResult"]
            verdict = index.get("verdict")
            if verdict == "PASS":
                canonical = index.get("googleCanonical")
                status = "indexed" if canonical == url else "canonical_other" if canonical else "unknown"
            elif verdict in ("FAIL", "NEUTRAL") and isinstance(index.get("coverageState"), str) and index["coverageState"]:
                coverage = index["coverageState"]
                status = {
                    "Crawled - currently not indexed": "crawled_not_indexed",
                    "Discovered - currently not indexed": "discovered_not_indexed",
                    "URL is unknown to Google": "unknown_to_google",
                }.get(coverage, "not_indexed")
            else:
                status = "unknown"
            result["pages"][page_id(url)] = status
            if status == "unknown":
                result["status"] = "partial"
        except ProbeError as exc:
            result["pages"][page_id(url)] = str(exc)
            result["status"] = "partial"
            if str(exc) in ("http_401", "http_403", "http_429"):
                break
        except (KeyError, AttributeError, TypeError):
            result["pages"][page_id(url)] = "invalid_payload"
            result["status"] = "partial"
    return result


def yandex_audit(urls, env, query=api_json):
    token = env.get("SERVGO_YANDEX_WEBMASTER_TOKEN")
    user_id = env.get("SERVGO_YANDEX_WEBMASTER_USER_ID", "")
    host = env.get("SERVGO_YANDEX_WEBMASTER_HOST_ID", "")
    result = {"status": "not_configured", "pages": {}}
    if not token or not user_id.isdecimal() or host != "https:servgo.ru:443":
        return result
    allowed = set(urls)
    try:
        for i in range(MAX_YANDEX_REQUESTS):
            data = query("https://api.webmaster.yandex.net/v4/user/" + user_id
                         + "/hosts/" + quote(host, safe="")
                         + f"/search-urls/in-search/samples?offset={i*100}&limit=100",
                         token=token, scheme="OAuth")
            samples, count = data.get("samples"), data.get("count")
            if not isinstance(samples, list) or type(count) is not int or count < 0:
                raise ProbeError("invalid_payload")
            for sample in samples:
                if isinstance(sample, dict) and isinstance(sample.get("url"), str) and sample["url"] in allowed:
                    result["pages"][page_id(sample["url"])] = "in_search"
            if (i + 1) * 100 >= count or not samples or len(result["pages"]) == len(allowed):
                result["status"] = "sample_received"
                break
        else:
            result["status"] = "sample_limit_reached"
    except ProbeError as exc:
        result["status"] = str(exc)
    return result


def audit(env=None, fetch=request, query=api_json, token_provider=google_token):
    env = os.environ if env is None else env
    urls, public = public_audit(fetch)
    google = google_audit(urls, env, query, token_provider)
    yandex = yandex_audit(urls, env, query)
    for row in public["articles"]:
        row["google"] = google["pages"].get(row["id"], "not_measured")
        row["yandex"] = yandex["pages"].get(row["id"], "not_confirmed" if
            yandex["status"] in ("sample_received", "sample_limit_reached") else "not_measured")
    tech_errors = (len(public["issues"]) + sum(x["status"] != "ok" for x in public["maps"].values())
                   + sum(bool(x["issues"]) for x in public["articles"])
                   + sum(x["status"] != "ok" for x in public["root_pages"]))
    reported_maps = [row for row in google["maps"].values()
                     if isinstance(row, dict) and row.get("status") == "reported"]
    # Preserve the distinction between zero observed errors and an unavailable
    # or partial report. Known error counts are still useful for diagnostics.
    known_map_errors = sum(row["errors"] for row in reported_maps)
    maps_complete = all(
        isinstance(google["maps"].get(path), dict)
        and google["maps"][path].get("status") == "reported"
        for path in MAPS[:2])
    gsc_map_errors = known_map_errors if maps_complete else None
    summary = {"catalog": public["catalog_count"], "checked": len(urls), "technical_errors": tech_errors,
               "google": google["status"], "google_counts": dict(Counter(x["google"] for x in public["articles"])),
               "gsc_map_errors": gsc_map_errors,
               "gsc_map_known_errors": known_map_errors if reported_maps else None,
               "gsc_map_reports": len(reported_maps), "yandex": yandex["status"],
               "yandex_counts": dict(Counter(x["yandex"] for x in public["articles"]))}
    return {"measured_at": datetime.now(timezone.utc).isoformat(), "summary": summary,
            "public": public, "google_maps": google["maps"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--public-only", action="store_true", help="Probe without requesting provider APIs")
    args = parser.parse_args()
    report = audit(env={} if args.public_only else None)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(json.dumps(summary, sort_keys=True))
    if args.public_only:
        return 0 if not summary["technical_errors"] else 1
    # Provider absence is an explicit incomplete monitoring result; it is
    # never a successful indexing audit or a zero-traffic measurement.
    complete = (summary["google"] == "connected" and summary["yandex"] == "sample_received"
                and summary["google_counts"].get("unknown", 0) == 0
                and all(isinstance(report["google_maps"].get(path), dict)
                        and report["google_maps"][path].get("status") == "reported"
                        for path in MAPS[:2]))
    return 0 if complete and not summary["technical_errors"] and not summary["gsc_map_errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
