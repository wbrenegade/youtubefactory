"""The How to use guide (ui/frontend/public/how-to.json): its links and pictures exist, the names it tells people to press are really in
the app, its limits match the code, and the server puts the text into the HTML."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from saas import footage, publishing, scene_edit
from saas import seo as SEO
from tests.test_seo import BASE, jsonld, render

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "ui" / "frontend" / "src" / "saas"
UI = "\n".join((SRC / f).read_text(encoding="utf-8") for f in ("app.tsx", "design.tsx", "root.tsx")).replace("’", "'")
# bold words that are not on a FaceFree screen: YouTube's own names, and lead-ins or shortened messages
NOT_IN_APP = {"Create a channel", "Customization", "Create", "Upload videos", "Altered content", "Yes", "Subtitles", "Upload file", "With timing",
              "The connection link expired", "Your defaults", "Several at once", "Delete", "Folders", "Pace"}


def texts(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [t for k, v in x.items() if k not in ("id", "src") for t in texts(v)]
    return [t for v in x for t in texts(v)] if isinstance(x, list) else []


class HowToTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = SEO.guide()
        cls.sections = [s for grp in cls.g["groups"] for s in grp["sections"]]
        cls.text = texts(cls.g["groups"])

    def test_links_and_pictures_exist(self):
        ids = [s["id"] for s in self.sections]
        self.assertEqual(len(ids), len(set(ids)))
        app_routes = {"/app"} | {f"/app/{p}" for p in re.findall(r'<Route path="([a-z]+)(?:/\*)?" element', UI)} \
            | {f"/app/settings/{p}" for p in ("voice", "notifications", "account", "support")}
        for t in self.text:
            for _label, target in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", t):
                if target.startswith("#"):
                    self.assertIn(target[1:], ids)
                elif target.startswith("/app"):
                    self.assertIn(target, app_routes)
                elif target.startswith("/"):
                    self.assertIn(target[1:], SEO.STATIC)
                else:
                    self.assertRegex(target, r"^https://(www\.youtube\.com|studio\.youtube\.com|myaccount\.google\.com)")
        for s in self.sections:
            if s.get("image"):
                self.assertTrue((ROOT / "ui/frontend/public" / s["image"]["src"].lstrip("/")).is_file(), s["image"]["src"])

    def test_names_people_are_told_to_press_are_in_the_app(self):
        server = "\n".join((ROOT / "saas" / f).read_text(encoding="utf-8") for f in ("youtube.py", "web.py"))
        haystack = (UI + server).lower()
        for t in self.text:
            for name in re.findall(r"\*\*([^*]+)\*\*", t):
                clean = re.sub(r"\s*\((Creator|Pro).*\)$", "", name.strip('"'))
                if clean not in NOT_IN_APP:
                    self.assertIn(clean.lower(), haystack, name)

    def test_limits_match_the_code(self):
        all_text = " ".join(self.text)
        self.assertIn(f"rendered again {scene_edit.MAX_EDITS_PER_VIDEO} times", all_text)
        self.assertIn(f"at least {publishing.MIN_SCHEDULE_MINUTES} minutes and at most {publishing.MAX_SCHEDULE_DAYS} days", all_text)
        self.assertIn(f"up to {footage.MAX_PER_TOPIC}, as MP4", all_text)
        self.assertEqual((footage.MAX_BYTES, footage.MAX_SECONDS), (2_000_000_000, 1800))

    def test_server_html(self):
        meta, page = render("how-to-use")
        self.assertEqual((meta.status, meta.title, meta.description), (200, self.g["title"], self.g["description"]))
        self.assertIn(f'<link rel="canonical" href="{BASE}/how-to-use" />', page)
        for s in self.sections:
            self.assertIn(f'id="{s["id"]}"', page)
        self.assertNotIn("**", page)
        self.assertNotIn("](", page)
        self.assertEqual({x["@type"] for x in jsonld(page)}, {"FAQPage", "BreadcrumbList"})
        self.assertIn("/how-to-use</loc>", SEO.sitemap(BASE))


if __name__ == "__main__":
    unittest.main()
