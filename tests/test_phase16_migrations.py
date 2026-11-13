"""Phase 16: Alembic migrations. fresh -> head, previous -> head without data loss, and migrated schema == SQLAlchemy models.
Runs on temporary SQLite always, and on a real PostgreSQL when YTF_TEST_POSTGRES_URL is set (throwaway container)."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from saas.db import current_revision, make_engine, upgrade
from saas.models import Base

PG = os.environ.get("YTF_TEST_POSTGRES_URL")
HEAD = "0009_quota_buckets"   # Phase 28 (YouTube granular quota buckets), after 0008_business_logs (added on the server 2026-11-07)


class MigrationChecks:
    def make_url(self) -> str:
        raise NotImplementedError

    def test_fresh_database_to_latest(self) -> None:
        url = self.make_url()
        upgrade(url)
        self.assertEqual(current_revision(url), HEAD)
        with make_engine(url).connect() as c:
            diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata)
        self.assertEqual(diff, [], "migrated schema differs from the models")

    def test_previous_schema_to_latest_keeps_data(self) -> None:
        url = self.make_url()
        upgrade(url, "0001_identity")
        eng = make_engine(url)
        with eng.begin() as c:
            self.assertNotIn("generation_jobs", inspect(c).get_table_names())
            c.execute(text("INSERT INTO users (id, email, password_hash, status, is_platform_admin, created_at, failed_logins) "
                           "VALUES ('u1', 'keep@example.com', 'x', 'active', false, CURRENT_TIMESTAMP, 0)"))
            c.execute(text("INSERT INTO workspaces (id, name, status, created_at) VALUES ('w1', 'Keep', 'active', CURRENT_TIMESTAMP)"))
        upgrade(url)   # non-destructive upgrade
        with eng.connect() as c:
            self.assertEqual(c.execute(text("SELECT email FROM users WHERE id='u1'")).scalar(), "keep@example.com")
            self.assertEqual(c.execute(text("SELECT name FROM workspaces WHERE id='w1'")).scalar(), "Keep")
            self.assertIn("generation_jobs", inspect(c).get_table_names())
        self.assertEqual(current_revision(url), HEAD)
        upgrade(url)   # idempotent: re-running head is a no-op
        eng.dispose()

    def test_quota_bucket_migration_keeps_old_usage_rows_and_reverses(self) -> None:
        url = self.make_url()
        upgrade(url, "0007_growth")
        eng = make_engine(url)
        with eng.begin() as c:
            c.execute(text("INSERT INTO api_usage (day, api, method, calls, units, errors) VALUES ('2026-11-08', 'youtube_data', 'videos.insert', 2, 3200, 0)"))
        upgrade(url)
        with eng.connect() as c:
            self.assertIn("quota_reservations", inspect(c).get_table_names())
            self.assertEqual(c.execute(text("SELECT api, calls, units FROM api_usage")).one(), ("youtube_data", 2, 3200))   # never rewritten
        from alembic import command

        from saas.db import alembic_config

        command.downgrade(alembic_config(url), "0007_growth")
        with eng.connect() as c:
            self.assertNotIn("quota_reservations", inspect(c).get_table_names())
            self.assertNotIn("quota_windows", inspect(c).get_table_names())
            self.assertEqual(c.execute(text("SELECT units FROM api_usage")).scalar(), 3200)
        upgrade(url)
        self.assertEqual(current_revision(url), HEAD)
        eng.dispose()

    def test_phase16_schema_to_phase17_keeps_data(self) -> None:
        url = self.make_url()
        upgrade(url, "0002_product_billing_jobs")
        eng = make_engine(url)
        with eng.begin() as c:
            self.assertNotIn("publish_attempts", inspect(c).get_table_names())
            c.execute(text("INSERT INTO workspaces (id, name, status, created_at) VALUES ('w1', 'Keep', 'active', CURRENT_TIMESTAMP)"))
            c.execute(text("INSERT INTO email_outbox (to_address, template, subject, body, created_at) "
                           "VALUES ('keep@example.com', 'verify_email', 'Hi', 'Body', CURRENT_TIMESTAMP)"))
        upgrade(url)
        with eng.connect() as c:
            row = c.execute(text("SELECT name, generation_disabled, publishing_disabled FROM workspaces WHERE id='w1'")).one()
            self.assertEqual((row[0], bool(row[1]), bool(row[2])), ("Keep", False, False))     # enforcement defaults: nothing disabled
            mail = c.execute(text("SELECT status, attempts FROM email_outbox")).one()
            self.assertEqual((mail[0], mail[1]), ("stored", 0))
            for table in ("publish_attempts", "api_usage", "support_requests"):
                self.assertIn(table, inspect(c).get_table_names())
        self.assertEqual(current_revision(url), HEAD)
        eng.dispose()

    def test_every_tenant_table_has_workspace_scope(self) -> None:
        from saas.models import TENANT_TABLES

        url = self.make_url()
        upgrade(url)
        with make_engine(url).connect() as c:
            insp = inspect(c)
            for table in TENANT_TABLES:
                self.assertIn("workspace_id", {col["name"] for col in insp.get_columns(table)}, table)


class SqliteMigrationTests(MigrationChecks, unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def make_url(self) -> str:
        return f"sqlite:///{(Path(self.tmp.name) / (uuid.uuid4().hex + '.db')).as_posix()}"


@unittest.skipUnless(PG, "set YTF_TEST_POSTGRES_URL to run migrations against real PostgreSQL")
class PostgresMigrationTests(MigrationChecks, unittest.TestCase):
    def setUp(self) -> None:
        import psycopg

        self.schemas: list[str] = []
        self.psycopg = psycopg

    def tearDown(self) -> None:
        with self.psycopg.connect(PG.replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as c:
            for sch in self.schemas:
                c.execute(f"DROP SCHEMA {sch} CASCADE")

    def make_url(self) -> str:
        sch = "m_" + uuid.uuid4().hex[:12]
        with self.psycopg.connect(PG.replace("postgresql+psycopg://", "postgresql://"), autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {sch}")
        self.schemas.append(sch)
        sep = "&" if "?" in PG else "?"
        return f"{PG}{sep}options=-csearch_path%3D{sch}"


if __name__ == "__main__":
    unittest.main()
