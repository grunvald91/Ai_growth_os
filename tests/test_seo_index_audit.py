"""Offline regression tests; never call a live provider."""
import json
import unittest
from scripts import seo_index_audit as audit

A, B = [audit.ORIGIN + "/blog/" + slug for slug in ("first", "second")]
ROOT = audit.ORIGIN + "/"
URLSET = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{}</urlset>'
INDEX = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{}</sitemapindex>'


def urlset(*urls):
    return URLSET.format("".join("<url><loc>" + url + "</loc></url>" for url in urls))


def page(url, links=(), meta=""):
    return ('<html><head><link rel="canonical" href="' + url + '">' + meta
            + '</head><body><main><h1>Article</h1>'
            + "".join('<a href="' + link + '">Read</a>' for link in links)
            + '</main></body></html>')


class IndexAuditTest(unittest.TestCase):
    def setUp(self):
        self.payloads = {
            ROOT: ({"Content-Type": "text/html"}, page(ROOT)),
            audit.ORIGIN + "/sitemap.xml": ({"Content-Type": "text/xml"}, urlset(ROOT)),
            audit.ORIGIN + "/blog/sitemap.xml": ({"Content-Type": "application/xml"},
                                             urlset(audit.ORIGIN + "/blog", A, B)),
            audit.ORIGIN + "/business-blog-sitemap.xml": ({"Content-Type": "application/xml"}, INDEX.format("")),
            audit.ORIGIN + "/robots.txt": ({"Content-Type": "text/plain"},
                "User-agent: *\nAllow: /\n" + "\n".join("Sitemap: " + audit.ORIGIN + path for path in audit.MAPS)),
            audit.ORIGIN + "/blog": ({"Content-Type": "text/html"},
                                     page(audit.ORIGIN + "/blog", [A, B])),
            A: ({"Content-Type": "text/html"}, page(A)),
            B: ({"Content-Type": "text/html"}, page(B)),
        }
        self.env = {"SERVGO_GSC_READONLY_TOKEN": "secret", "SERVGO_YANDEX_WEBMASTER_TOKEN": "secret",
                    "SERVGO_YANDEX_WEBMASTER_USER_ID": "123", "SERVGO_YANDEX_WEBMASTER_HOST_ID": "https:servgo.ru:443"}

    def fetch(self, url):
        if url not in self.payloads:
            raise AssertionError("Unexpected URL")
        return self.payloads[url]

    def query(self, url, **kwargs):
        if url.endswith("/sitemaps"):
            return {"sitemap": [{"path": audit.ORIGIN + p, "errors": "0", "warnings": "0"} for p in audit.MAPS]}
        if url.endswith("index:inspect"):
            target = kwargs["payload"]["inspectionUrl"]
            data = ({"verdict": "PASS", "googleCanonical": A} if target == A else
                    {"verdict": "NEUTRAL", "coverageState": "Crawled - currently not indexed"})
            return {"inspectionResult": {"indexStatusResult": data}}
        if "in-search/samples" in url:
            return {"samples": [{"url": B, "title": "not for report"}, {"url": "https://other.invalid/private"}],
                    "count": 2}
        raise AssertionError("Unexpected API")

    def test_complete_status_and_sample_absence_is_not_exclusion(self):
        report = audit.audit(self.env, self.fetch, self.query)
        s = report["summary"]
        self.assertEqual(s["technical_errors"], 0)
        self.assertEqual(s["gsc_map_errors"], 0)
        self.assertEqual(s["catalog"], 2)
        self.assertEqual(s["google_counts"], {"indexed": 1, "crawled_not_indexed": 1})
        self.assertEqual(s["yandex_counts"], {"in_search": 1, "not_confirmed": 1})
        body = json.dumps(report)
        for value in (A, B, "secret", "other.invalid", "not for report"):
            self.assertNotIn(value, body)

    def test_missing_auth_is_unknown(self):
        def forbidden(*args, **kwargs):
            self.fail("provider called without auth")
        r = audit.audit({}, self.fetch, forbidden)
        self.assertEqual(r["summary"]["google"], "not_configured")
        self.assertIsNone(r["summary"]["gsc_map_errors"])
        self.assertIsNone(r["summary"]["gsc_map_known_errors"])
        self.assertEqual(r["summary"]["google_counts"], {"not_measured": 2})
        self.assertEqual(r["summary"]["yandex_counts"], {"not_measured": 2})

    def test_maps_catalog_and_robots_find_omissions(self):
        self.payloads[audit.ORIGIN + "/blog/sitemap.xml"] = ({"Content-Type": "text/xml"}, urlset(A))
        self.payloads[audit.ORIGIN + "/robots.txt"] = ({"Content-Type": "text/plain"},
            self.payloads[audit.ORIGIN + "/robots.txt"][1] + "\nDisallow: /blog/second")
        r = audit.audit({}, self.fetch)
        self.assertEqual(r["summary"]["catalog"], 2)
        self.assertEqual(r["public"]["listing_only"], 1)
        self.assertIn("blog_catalog_sitemap_mismatch", r["public"]["issues"])
        b = next(x for x in r["public"]["articles"] if x["id"] == audit.page_id(B))
        self.assertIn("googlebot_blocked", b["issues"])

    def test_host_map_scope_and_duplicates(self):
        for body in (urlset("https://evil.invalid/blog/first"), urlset(A, A),
                     urlset(audit.ORIGIN + "/blog/first?x=1"), "<urlset/>", "<!DOCTYPE x>" + urlset(A)):
            self.payloads[audit.ORIGIN + "/blog/sitemap.xml"] = ({"Content-Type": "text/xml"}, body)
            _, r = audit.public_audit(self.fetch)
            self.assertNotEqual(r["maps"]["/blog/sitemap.xml"]["status"], "ok")

    def test_article_meta_and_header_noindex(self):
        self.payloads[A] = ({"Content-Type": "text/html", "X-Robots-Tag": "googlebot: noindex"},
                            page(B, meta='<meta name="yandex" content="none">'))
        _, r = audit.public_audit(self.fetch)
        first = next(x for x in r["articles"] if x["id"] == audit.page_id(A))
        self.assertIn("canonical_mismatch", first["issues"])
        self.assertIn("noindex", first["issues"])

    def test_google_auth_failure_stops_and_does_not_invent_status(self):
        calls = []
        def query(url, **kwargs):
            if url.endswith("/sitemaps"):
                raise audit.ProbeError("http_403")
            if "index:inspect" in url:
                calls.append(url)
            raise audit.ProbeError("http_403")
        r = audit.audit(self.env, self.fetch, query)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r["summary"]["google_counts"], {"http_403": 1, "not_measured": 1})
        self.assertEqual(r["summary"]["google"], "partial")

    def test_google_canonical_other_is_not_indexed_self(self):
        def query(url, **kwargs):
            if url.endswith("/sitemaps"):
                return {"sitemap": [{"path": audit.ORIGIN + "/sitemap.xml", "errors": "1"}]}
            return {"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "googleCanonical": ROOT}}}
        r = audit.audit(self.env, self.fetch, query)
        self.assertEqual(r["summary"]["google_counts"], {"canonical_other": 2})
        self.assertIsNone(r["summary"]["gsc_map_errors"])
        self.assertEqual(r["summary"]["gsc_map_known_errors"], 1)

    def test_yandex_paginates_and_scope_is_exact(self):
        calls = []
        def query(url, **kwargs):
            calls.append(url)
            return {"count": 103, "samples": [{"url": A if len(calls) == 1 else B}]}
        r = audit.yandex_audit([A, B], self.env, query)
        self.assertEqual(r["status"], "sample_received")
        self.assertEqual(len(calls), 2)
        self.assertIn("offset=100", calls[1])
        self.assertEqual(set(r["pages"]), {audit.page_id(A), audit.page_id(B)})

    def test_robots_longest_rule_and_specific_groups(self):
        rules = audit.RobotsRules("User-agent: *\nAllow: /\nDisallow: /blog/*\n"
                                 "Allow: /blog/first$\nUser-agent: Googlebot\nDisallow: /blog/second")
        self.assertTrue(rules.can_fetch("YandexBot", A))
        self.assertFalse(rules.can_fetch("YandexBot", B))
        self.assertTrue(rules.can_fetch("Googlebot", A))
        self.assertFalse(rules.can_fetch("Googlebot", B))

    def test_root_map_errors_count(self):
        self.payloads[ROOT] = ({"Content-Type": "text/html", "X-Robots-Tag": "noindex"}, page(ROOT))
        r = audit.audit({}, self.fetch)
        self.assertEqual(r["summary"]["technical_errors"], 1)


if __name__ == "__main__":
    unittest.main()
