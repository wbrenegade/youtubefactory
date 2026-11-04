"""Phase 22: beta-launch hardening: operator alert emails (stopped videos, spend caps, fal out of balance)."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.saas_helpers import SaasEnv


class OperatorAlertTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.admin = self.env.admin("ops@example.com")
        self.c = self.env.signup("customer@example.com")

    def tearDown(self) -> None:
        self.env.close()

    def _alerts(self) -> list[tuple[str, str, str]]:
        from sqlalchemy import select

        from saas.models import EmailOutbox

        with self.env.platform.db.session() as s:
            return [(m.to_address, m.subject, m.body) for m in s.scalars(select(EmailOutbox).where(EmailOutbox.template == "operator_alert"))]

    def _alert(self, kind: str, detail: str, key: str) -> int:
        from saas import email as EM

        with self.env.platform.db.session() as s:
            return EM.operator_alert(s, self.env.platform, kind, detail, key=key)

    def test_alerts_go_to_admins_only_and_repeat_after_the_quiet_hours(self) -> None:
        self.assertEqual(self._alert("fal.ai is out of balance", "top up", "fal-balance"), 1)
        self.assertEqual(self._alert("fal.ai is out of balance", "top up", "fal-balance"), 0)    # deduped
        self.assertEqual([a[0] for a in self._alerts()], ["ops@example.com"])
        self.assertEqual(self._alerts()[0][1], "FaceFree alert: fal.ai is out of balance")
        self.env.clock.advance(hours=7)
        self.assertEqual(self._alert("fal.ai is out of balance", "top up", "fal-balance"), 1)

    def test_long_keys_fit_the_settings_table(self) -> None:
        self.assertEqual(self._alert("a video stopped", "x", "job:" + "a" * 36 + ":" + "b" * 36), 1)

    def test_a_stopped_video_alerts_the_operator(self) -> None:
        from saas.jobs import NeedsAttention, Worker

        self.env.engine.fail_at, self.env.engine.error = "VISUALS", NeedsAttention("Visual asset requires technical review", "Check scene 3.",
                                                                                     ["scene_003: weak match"])
        tid = self.c.post("/api/topics", json={"title": "Why is my faucet dripping slowly?"}).json()["id"]
        self.assertEqual(self.c.post("/api/generate", json={"topicId": tid, "requestId": "alert-gen-0001"}).status_code, 202)
        Worker(self.env.platform, "w1").run_once()
        alerts = self._alerts()
        self.assertEqual(len(alerts), 1)
        self.assertIn("scene_003: weak match", alerts[0][2])

    def test_a_spend_cap_alerts_once_a_day(self) -> None:
        from saas.jobs import Worker

        self.env.platform.settings.platform_max_daily_spend_usd = 0.0
        tid = self.c.post("/api/topics", json={"title": "Why is my faucet dripping slowly?"}).json()["id"]
        self.c.post("/api/generate", json={"topicId": tid, "requestId": "alert-gen-0002"})
        Worker(self.env.platform, "w1").run_once()
        self.env.clock.advance(minutes=31)
        Worker(self.env.platform, "w1").run_once()
        alerts = self._alerts()
        self.assertEqual(len(alerts), 1)
        self.assertIn("daily platform spend cap reached", alerts[0][2])

    def test_fal_balance_refusal_alerts_through_the_clip_step(self) -> None:
        from saas import jobs as J

        seen = []
        res = {"model": "kling", "units": 4, "spent": 2.24, "clips": ["a", "b", "c", "d"], "failed": [],
               "refused": {"reason": 'HTTP 403 for x: {"detail":"User is locked. Reason: Exhausted balance."}'}}
        with patch("scripts.youtube_factory.visuals.ai_clips.animate", return_value=res), \
                patch("scripts.youtube_factory.visuals.models.load_policy", return_value={}):
            J.animate_clips(SimpleNamespace(root=Path(".")), SimpleNamespace(slug="romans"), lambda pol: {"model": "kling", "max_clips": 12, "budget": 7},
                            None, lambda m: None, None, lambda *a: seen.append(a))
        self.assertEqual(len(seen), 1)
        self.assertEqual((seen[0][0], seen[0][2]), ("fal.ai is out of balance", "fal-balance"))
        self.assertIn("4 clip(s) were made", seen[0][1])


if __name__ == "__main__":
    unittest.main()
