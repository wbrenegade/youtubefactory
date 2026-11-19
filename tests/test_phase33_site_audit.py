"""2026-11-18 site audit fixes: crawler files are real files (not the SPA page) and uptime monitors may use HEAD."""

from __future__ import annotations

import unittest

from tests.saas_helpers import SaasEnv


class CrawlerFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.client()

    def tearDown(self) -> None:
        self.env.close()

    def test_robots_and_sitemap_are_text_and_xml(self):
        r = self.c.get("/robots.txt")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/plain"))
        self.assertIn("Disallow: /app", r.text)
        self.assertIn("Sitemap: ", r.text)
        self.assertNotIn("<html", r.text.lower())
        m = self.c.get("/sitemap.xml")
        self.assertEqual(m.status_code, 200)
        self.assertIn("application/xml", m.headers["content-type"])
        self.assertIn("/privacy</loc>", m.text)
        self.assertNotIn("/app/", m.text.replace("://app.", "://host."))

    def test_head_works_for_health_ready_and_pages(self):
        for path in ("/health", "/ready", "/", "/pricing", "/robots.txt"):
            self.assertNotEqual(self.c.head(path).status_code, 405, path)
        self.assertEqual(self.c.head("/health").status_code, 200)

    def test_unknown_api_paths_still_404(self):
        self.assertEqual(self.c.get("/api/does-not-exist").status_code, 404)


if __name__ == "__main__":
    unittest.main()
