"""SEO: each public path gets its own title/description/canonical, real text before JavaScript, structured data and a
real 404; private pages are noindex; sitemap and llms.txt list the landing pages."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from saas import seo as SEO
from tests.saas_helpers import SaasEnv

BASE = "https://facefree.studio"
TEMPLATE = (Path(__file__).resolve().parents[1] / "ui" / "frontend" / "saas.html").read_text(encoding="utf-8")
PLANS = [{"key": "starter", "name": "Starter", "purchasable": True, "display_price": "$19/mo", "price_usd_month": 19},
         {"key": "free_trial", "name": "Free Trial", "purchasable": False, "display_price": "Free"}]


def render(path: str) -> tuple[SEO.PageMeta, str]:
    meta = SEO.page_meta(path, base=BASE, plans=PLANS)
    return meta, SEO.render(TEMPLATE, meta, base=BASE)


def jsonld(page: str) -> list[dict]:
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    return json.loads(m.group(1))["@graph"] if m else []


class SeoUnitTests(unittest.TestCase):
    def test_landing_pages_have_sane_unique_titles_and_descriptions(self):
        pages = SEO.landing_pages()
        self.assertGreaterEqual(len(pages), 8)
        titles = [p["title"] for p in pages.values()] + [t for t, _ in SEO.STATIC.values()]
        self.assertEqual(len(titles), len(set(titles)))
        for slug, p in pages.items():
            self.assertRegex(slug, r"^[a-z0-9-]+$")
            self.assertLessEqual(len(p["title"]), 60, slug)
            self.assertTrue(70 <= len(p["description"]) <= 160, (slug, len(p["description"])))
            self.assertTrue(p["faq"] and p["points"], slug)

    def test_home_has_one_title_canonical_text_and_structured_data(self):
        meta, page = render("")
        self.assertEqual(meta.status, 200)
        self.assertEqual(page.count("<title>"), 1)
        self.assertIn(f'<link rel="canonical" href="{BASE}/" />', page)
        self.assertIn("index, follow", page)
        self.assertIn("<h1>Faceless YouTube videos", page)
        types = {g["@type"] for g in jsonld(page)}
        self.assertEqual(types, {"Organization", "WebSite", "SoftwareApplication", "FAQPage"})
        app = next(g for g in jsonld(page) if g["@type"] == "SoftwareApplication")
        self.assertEqual([o["price"] for o in app["offers"]], ["0", "19"])   # unpurchasable plans are left out

    def test_landing_page_text_is_in_the_html(self):
        page_data = SEO.landing_pages()["gameplay-commentary-video-maker"]
        meta, page = render("gameplay-commentary-video-maker/")
        self.assertIn(f"<title>{SEO.e(page_data['title'])}</title>", page)
        self.assertIn(f'href="{BASE}/gameplay-commentary-video-maker"', page)
        self.assertIn(SEO.e(page_data["h1"]), page)
        self.assertIn(SEO.e(page_data["faq"][0][0]), page)
        self.assertEqual({g["@type"] for g in jsonld(page)}, {"FAQPage", "BreadcrumbList"})
        self.assertEqual(page.count('<meta name="description"'), 1)

    def test_private_pages_are_noindex_without_canonical(self):
        for path in ("app", "app/topics", "login", "reset-password", "verify-email"):
            meta, page = render(path)
            self.assertEqual(meta.status, 200, path)
            self.assertIn("noindex", page, path)
            self.assertNotIn('rel="canonical"', page, path)

    def test_unknown_paths_are_real_404s(self):
        meta, page = render("this-page-does-not-exist")
        self.assertEqual(meta.status, 404)
        self.assertIn("noindex", page)
        self.assertIn("Page not found", page)

    def test_text_is_escaped_and_jsonld_cannot_close_its_script(self):
        meta = SEO.PageMeta("x", 'A "quoted" <b> title', "desc </script><script>alert(1)</script>",
                            jsonld=[{"@type": "Thing", "name": "</script><script>"}])
        page = SEO.render(TEMPLATE, meta, base=BASE)
        self.assertIn("A &quot;quoted&quot; &lt;b&gt; title", page)
        self.assertNotIn("<script>alert(1)", page)
        self.assertEqual(page.count("</script>"), TEMPLATE.count("</script>") + 1)


class SeoRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.client()

    def tearDown(self) -> None:
        self.env.close()

    def test_routes(self):
        r = self.c.get("/youtube-shorts-maker")
        self.assertEqual(r.status_code, 200)
        self.assertIn("YouTube Shorts Maker", r.text)
        self.assertEqual(self.c.get("/no-such-page").status_code, 404)
        self.assertEqual(self.c.get("/app/anything").status_code, 200)
        sm = self.c.get("/sitemap.xml").text
        for slug in SEO.landing_pages():
            self.assertIn(f"/{slug}</loc>", sm)
        self.assertNotIn("/login</loc>", sm)
        llms = self.c.get("/llms.txt")
        self.assertEqual(llms.status_code, 200)
        self.assertIn("/ai-story-video-generator", llms.text)


if __name__ == "__main__":
    unittest.main()
