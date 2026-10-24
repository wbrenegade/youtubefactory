"""Phase 18: operator removal of beta/test accounts (keeps the 5-user beta cap usable). Same purge as customer deletion;
dry run by default; refused in production; other tenants untouched."""

from __future__ import annotations

import unittest

from sqlalchemy import select

from tests.saas_helpers import SaasEnv
from saas.account import operator_delete_account
from saas.models import Topic, User, Workspace


class OperatorDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = SaasEnv()
        self.a = self.env.signup("leaver@example.com", workspace="Leaver")
        self.b = self.env.signup("stays@example.com", workspace="Stays")
        self.ws_a, self.ws_b = self.env.workspace_id(self.a), self.env.workspace_id(self.b)
        self.a.post("/api/topics", json={"title": "A topic the leaver created"})
        self.b.post("/api/topics", json={"title": "A topic that must survive"})

    def tearDown(self) -> None:
        self.env.close()

    def test_dry_run_then_confirmed_purge(self) -> None:
        with self.env.platform.db.session() as s:
            self.assertEqual(operator_delete_account(s, self.env.platform, "Leaver@Example.com", confirm=False),
                             {"dryRun": True, "ownedWorkspaces": [self.ws_a]})
        with self.env.platform.db.session() as s:
            self.assertIsNotNone(s.scalar(select(User.id).where(User.email == "leaver@example.com")))   # nothing changed
            out = operator_delete_account(s, self.env.platform, "leaver@example.com", confirm=True)
        self.assertEqual(out, {"deleted": True, "purgedWorkspaces": [self.ws_a]})
        with self.env.platform.db.session() as s:
            self.assertIsNone(s.scalar(select(User.id).where(User.email == "leaver@example.com")))
            self.assertEqual(s.get(Workspace, self.ws_a).status, "deleted")
            self.assertEqual([t.title for t in s.scalars(select(Topic))], ["A topic that must survive"])
        self.assertEqual(self.a.get("/api/auth/me").status_code, 401)
        self.assertEqual(self.b.get("/api/auth/me").status_code, 200)

    def test_refused_in_production_and_unknown_accounts(self) -> None:
        self.env.settings.environment = "production"
        with self.env.platform.db.session() as s, self.assertRaises(PermissionError):
            operator_delete_account(s, self.env.platform, "leaver@example.com", confirm=True)
        self.env.settings.environment = "staging"
        with self.env.platform.db.session() as s:
            self.assertEqual(operator_delete_account(s, self.env.platform, "nobody@example.com", confirm=True)["deleted"], False)


class DatabaseUrlFromSecretPartsTests(unittest.TestCase):
    """Cloud: RDS manages the password in Secrets Manager; ECS injects DB_USER/DB_PASSWORD and the app assembles DATABASE_URL."""

    def test_explicit_url_wins(self) -> None:
        from saas.config import database_url_from_env

        self.assertEqual(database_url_from_env({"DATABASE_URL": "postgresql://a:b@h/d", "DB_HOST": "x"}), "postgresql://a:b@h/d")

    def test_assembled_from_parts_with_encoding_and_tls(self) -> None:
        from saas.config import database_url_from_env, load_settings

        env = {"DB_HOST": "db.internal", "DB_USER": "ytf_admin", "DB_PASSWORD": "p@ss:/w#rd?x", "DB_NAME": "youtubefactory"}
        url = database_url_from_env(env)
        self.assertEqual(url, "postgresql://ytf_admin:p%40ss%3A%2Fw%23rd%3Fx@db.internal:5432/youtubefactory?sslmode=require")
        self.assertEqual(load_settings({**env, "APP_MODE": "saas"}).database_url, url)
        self.assertEqual(database_url_from_env({"DB_HOST": "db.internal"}), "")      # incomplete parts -> nothing (startup refuses)


if __name__ == "__main__":
    unittest.main()
