"""Updates box: Clear hides every update for the workspace, and the same alert is not sent again afterwards."""

from __future__ import annotations

import unittest

from tests.saas_helpers import SaasEnv
from saas.platform import notify


class ClearUpdatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.c = self.env.signup("owner@example.com", workspace="W")
        self.ws = self.env.workspace_id(self.c)
        self.other = self.env.signup("other@example.com", workspace="X")
        self.other_ws = self.env.workspace_id(self.other)

    def tearDown(self) -> None:
        self.env.close()

    def add(self, ws: str, key: str) -> bool:
        with self.env.platform.db.session() as s:
            made = notify(s, ws, "video_ready", f"Update {key}", "Body", link="/app", dedupe_key=key)
            s.commit()
            return made

    def test_clear_empties_box_only_for_this_workspace(self) -> None:
        self.add(self.ws, "a"); self.add(self.ws, "b"); self.add(self.other_ws, "c")
        self.assertEqual(len(self.c.get("/api/notifications").json()), 2)
        r = self.c.post("/api/notifications/clear", json={})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["cleared"], 2)
        self.assertEqual(self.c.get("/api/notifications").json(), [])
        self.assertEqual(len(self.other.get("/api/notifications").json()), 1)

    def test_cleared_alert_is_not_sent_again_but_new_ones_show(self) -> None:
        self.add(self.ws, "a")
        self.c.post("/api/notifications/clear", json={})
        self.assertFalse(self.add(self.ws, "a"))
        self.assertTrue(self.add(self.ws, "new"))
        self.assertEqual([n["title"] for n in self.c.get("/api/notifications").json()], ["Update new"])

    def test_clear_with_nothing_is_fine(self) -> None:
        r = self.c.post("/api/notifications/clear", json={})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["cleared"], 0)


if __name__ == "__main__":
    unittest.main()
