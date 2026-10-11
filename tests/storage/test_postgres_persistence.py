"""Opt-in PostgreSQL coverage for the SQLAlchemy persistence backend."""

import os
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.domain import RunIdentity
from app.storage.persistence import NormalizedFixRequest, RunStore


class PostgreSQLPersistenceTest(unittest.TestCase):
    def test_migration_scope_and_durable_claims(self):
        database_url = os.environ.get("STORAGE_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("Set STORAGE_TEST_DATABASE_URL to enable PostgreSQL coverage")
        schema = f"storage_test_{uuid4().hex}"
        admin_engine = create_engine(database_url)
        scoped_url = make_url(database_url).update_query_dict(
            {"options": f"-csearch_path={schema}"}
        )
        try:
            with admin_engine.begin() as connection:
                connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            scoped_engine = create_engine(scoped_url)
            with scoped_engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE pr_fixes (external_id VARCHAR NOT NULL, comment_id INTEGER NOT NULL, "
                    "comment JSON NOT NULL, status VARCHAR NOT NULL, claimed_status VARCHAR, "
                    "delivery JSON NOT NULL, result VARCHAR, PRIMARY KEY (external_id, comment_id))"
                )
                connection.exec_driver_sql(
                    "INSERT INTO pr_fixes VALUES ('pull-1', 7, '{\"text\":\"legacy\"}', "
                    "'PENDING', NULL, '{}', NULL)"
                )
                connection.exec_driver_sql(
                    "CREATE TABLE poll_cursors (source VARCHAR NOT NULL, "
                    "external_id VARCHAR NOT NULL, initialized INTEGER NOT NULL, "
                    "activity_id VARCHAR NOT NULL, updated_at VARCHAR NOT NULL, "
                    "PRIMARY KEY (source, external_id))"
                )
                connection.exec_driver_sql(
                    "INSERT INTO poll_cursors VALUES "
                    "('bitbucket_pr', 'repo#4', 1, '100:12', '2026-01-01T00:00:00+00:00')"
                )
            store = RunStore(scoped_url)
            fix_identity = RunIdentity("bitbucket_pr", "connection-1", "pull-1")
            with scoped_engine.connect() as connection:
                legacy = (
                    connection.execute(
                        text(
                            "SELECT comment_id, payload FROM pr_fixes "
                            "WHERE connection_id = '' AND external_id = 'pull-1'"
                        )
                    )
                    .mappings()
                    .one()
                )
            self.assertEqual(legacy["comment_id"], "7")
            self.assertEqual(legacy["payload"], {"text": "legacy"})
            self.assertEqual(
                store.adopt_legacy_fix_connection("bitbucket_pr", "connection-1"), 1
            )
            legacy = store.pending_fixes(fix_identity)[0]
            self.assertEqual(legacy["comment_id"], "7")
            self.assertEqual(legacy["payload"], {"text": "legacy"})
            cursor = store.get_poll_cursor("bitbucket_pr", "repo#4")
            self.assertEqual(cursor["connection_id"], "default")
            self.assertEqual(cursor["cursor"], "100:12")

            request = NormalizedFixRequest(
                fix_identity, "7", "occurrence-1", {"text": "opaque"}
            )
            store.request_fix(request)
            claimed = store.claim_fix(fix_identity, "7")
            self.assertEqual(claimed["status"], "PENDING")
            store.update_fix(fix_identity, "7", "COMMITTED", delivery={"sha": "abc"})
            store = RunStore(scoped_url)
            pending = store.pending_fixes(fix_identity)
            self.assertEqual(pending[0]["status"], "COMMITTED")
            self.assertEqual(pending[0]["delivery"], {"sha": "abc"})
        finally:
            with admin_engine.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            admin_engine.dispose()
