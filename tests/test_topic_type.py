"""A topic type that doesn't fit never stops a video: the right one is found (classify.resolve_domain, enqueue, schedules)."""

from __future__ import annotations

import unittest

from saas.models import AutomationProfile, Channel, Topic, Workspace
from saas.scheduler import _next_topic
from scripts.youtube_factory.core.classify import customer_type, resolve_domain
from tests.saas_helpers import SaasEnv

CASES = [  # picked, title, expected
    ("technology", "Top 5 road rage moments caught on camera", "real_events"),
    ("science", "Top 10 Minecraft seeds", "gaming"),
    ("gaming", "What is a Roth IRA?", "personal_finance"),
    ("personal_finance", "What is the fastest car?", "cars"),
    ("home_repair", "How did World War 2 start?", "history"),
    ("automotive", "What is a black hole?", "science"),
    ("history", "Why does Wi-Fi get slower at night?", "technology"),
    # a pick that fits, or a title that says nothing clear, is kept
    ("technology", "Is the PS5 faster than a gaming PC?", "technology"),
    ("history", "Top 5 prison escapes", "history"),
    ("history", "Who was Gerald Ford?", "history"),
    ("history", "How do San Francisco cable cars work?", "history"),
    ("science", "How do airplanes stay in the air?", "science"),
    ("automotive", "Why won't my car start in the cold?", "automotive"),
    ("automotive", "What is a torque converter?", "cars"),
    ("general_education", "How were the pyramids built?", "general_education"),
    (None, "Why do cats purr?", "general_education"),
]


class ResolveTests(unittest.TestCase):
    def test_cases_and_applying_it_twice(self):
        for picked, title, want in CASES:
            got = resolve_domain(picked, title)
            self.assertEqual(got, want, (picked, title))
            self.assertEqual(resolve_domain(customer_type(got), title), got, title)

    def test_channel_type_helps_only_when_the_title_agrees(self):
        self.assertEqual(resolve_domain("general_education", "How were the pyramids built?", "history"), "history")
        self.assertEqual(resolve_domain("general_education", "Why do cats purr?", "technology"), "general_education")
        self.assertEqual(resolve_domain("general_education", "How does a search engine work?", "automotive"), "general_education")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.env = SaasEnv()
        self.addCleanup(self.env.close)
        self.c = self.env.client()
        r = self.c.post("/api/auth/signup", json={"email": "type@example.test", "password": "long-pass-123456", "workspaceName": "T"})
        self.assertEqual(r.status_code, 201, r.text)
        self.c.headers["X-CSRF-Token"] = self.c.cookies.get("ytf_csrf") or ""
        with self.env.platform.db.session() as s:
            self.ws = s.query(Workspace).one().id
            ch = Channel(workspace_id=self.ws, youtube_channel_id="UCt", title="T", domain_profile="history")
            s.add(ch)
            s.flush()
            self.ch = ch.id
            s.commit()

    def make(self, title, domain):
        t = self.c.post("/api/topics", json={"title": title, "domain": domain}).json()
        return t["id"], self.c.post("/api/generate", json={"topicId": t["id"], "channelId": self.ch, "requestId": "req-" + t["id"][:12]})

    def test_mismatch_with_title_and_channel_is_corrected_not_refused(self):
        tid, r = self.make("Top 5 road rage moments caught on camera", "technology")
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual((r.json()["topicType"], r.json()["topicTypeChanged"]), ("real_events", True))
        self.assertEqual(next(t for t in self.c.get("/api/topics").json() if t["id"] == tid)["domain"], "real_events")

    def test_a_different_type_than_the_channel_is_fine(self):
        _, r = self.make("What is a black hole?", "science")
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual((r.json()["topicType"], r.json()["topicTypeChanged"]), ("science", False))

    def test_schedule_finds_topics_whose_title_fits_the_channel(self):
        with self.env.platform.db.session() as s:
            s.add_all([Topic(workspace_id=self.ws, title="What is a black hole?", domain="science", status="ready")])
            s.flush()
            p = AutomationProfile(workspace_id=self.ws, channel_id=self.ch, name="S", topic_strategy="MANUAL_QUEUE", schedule={})
            ch = s.get(Channel, self.ch)
            self.assertIsNone(_next_topic(s, p, ch))   # never posts a science topic to the history channel
            s.add(Topic(workspace_id=self.ws, title="How were the pyramids built?", domain="general_education", status="ready"))
            s.flush()
            self.assertEqual(_next_topic(s, p, ch).title, "How were the pyramids built?")


if __name__ == "__main__":
    unittest.main()
