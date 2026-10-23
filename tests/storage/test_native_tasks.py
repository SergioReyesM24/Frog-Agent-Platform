import hashlib
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event, text

from app.domain import RunIdentity, WorkItem
from app.runtime.events import RunnerEvent
from app.storage import persistence
from app.storage.persistence import (
    NativeTaskAttemptConflict,
    NativeTaskIdempotencyConflict,
    RunStore,
)


class NativeTaskPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "native.db"
        self.store = RunStore(self.database)
        self.addCleanup(self.store.close)

    def request_hash(self, body: dict) -> str:
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def values(self, *, scope="client-a", task_id="nt_1", execution_id="ex_1"):
        item = WorkItem(
            source="native_api",
            connection_id=scope,
            external_id=task_id,
            type="change",
            state="ready",
            title="Add pagination",
            description="Implement the requested change.",
            repository="reports-service",
            base_branch="main",
            branch=f"agent/{task_id}",
            workspace=Path("/unused/host/workspace"),
        )
        spec = {
            "execution_id": execution_id,
            "attempt": 1,
            "base_commit_sha": "a" * 40,
            "work_item": {
                "source": "native_api",
                "connection_id": scope,
                "external_id": task_id,
            },
        }
        return item, spec

    def admit(
        self,
        *,
        scope="client-a",
        key="request-key",
        body=None,
        task_id="nt_1",
        execution_id="ex_1",
        store=None,
    ):
        item, spec = self.values(
            scope=scope, task_id=task_id, execution_id=execution_id
        )
        request_hash = self.request_hash(body or {"title": "Add pagination"})
        return (store or self.store).admit_native_task(
            scope,
            key,
            request_hash,
            task_id,
            execution_id,
            item,
            spec,
            {"worker": "docker", "repository_alias": "reports-service"},
        )

    def counts(self) -> tuple[int, int, int]:
        with self.store._engine.connect() as connection:
            return tuple(
                connection.execute(
                    text(f"SELECT count(*) FROM {table}")
                ).scalar_one()
                for table in (
                    "work_items",
                    "task_executions",
                    "native_task_requests",
                )
            )

    def retry(self, *, key="retry-key", task_id="nt_1", execution_id="ex_2", attempt=2, store=None):
        spec = {
            "execution_id": execution_id,
            "attempt": attempt,
            "base_commit_sha": "b" * 40,
            "work_item": {
                "source": "native_api",
                "connection_id": "client-a",
                "external_id": task_id,
            },
        }
        return (store or self.store).retry_native_task(
            "client-a",
            key,
            self.request_hash({"operation": "retry", "task_id": task_id}),
            task_id,
            execution_id,
            spec,
            {"worker": "docker", "repository_alias": "reports-service"},
        )

    def test_admission_is_atomic_and_same_key_returns_stored_identity(self):
        first = self.admit()
        replay = self.admit(task_id="nt_new", execution_id="ex_new")

        self.assertEqual(first, replay)
        self.assertEqual((1, 1, 1), self.counts())
        self.assertEqual(
            first,
            self.store.find_native_task_request(
                "client-a", "request-key", self.request_hash({"title": "Add pagination"})
            ),
        )
        task = self.store.get_native_task("client-a", first.task_id)
        self.assertEqual(first.execution_id, task["latest_execution"]["execution_id"])
        self.assertEqual("docker", task["latest_execution"]["runtime_backend"])
        self.assertEqual(str(Path("/unused/host/workspace")), task["work_item"]["workspace"])

    def test_retry_key_can_reuse_task_identity_and_task_query_stays_stable(self):
        first = self.admit()
        task = self.store.get_native_task("client-a", first.task_id)
        second_spec = {
            "execution_id": "ex_2",
            "attempt": 2,
            "base_commit_sha": "b" * 40,
            "work_item": {
                "source": "native_api",
                "connection_id": "client-a",
                "external_id": first.task_id,
            },
        }
        self.store.create_task_execution(
            "ex_2",
            RunIdentity("native_api", "client-a", first.task_id),
            2,
            "b" * 40,
            second_spec,
            work_item_db_id=task["work_item"]["id"],
        )
        with self.store._engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO native_task_requests "
                    "(scope, key_hash, request_hash, task_id, execution_id, runtime_policy) "
                    "VALUES (:scope, :key_hash, :request_hash, :task_id, :execution_id, :runtime_policy)"
                ),
                {
                    "scope": "client-a",
                    "key_hash": hashlib.sha256(b"retry-key").hexdigest(),
                    "request_hash": self.request_hash({"retry": True}),
                    "task_id": first.task_id,
                    "execution_id": "ex_2",
                    "runtime_policy": "{}",
                },
            )

        task = self.store.get_native_task("client-a", first.task_id)
        self.assertEqual(2, len(task["executions"]))
        self.assertEqual("ex_2", task["latest_execution"]["execution_id"])

    def test_same_scoped_key_with_different_body_conflicts(self):
        self.admit()

        with self.assertRaises(NativeTaskIdempotencyConflict):
            self.admit(body={"title": "Different request"})

        self.assertEqual((1, 1, 1), self.counts())

    def test_same_key_is_independent_between_scopes(self):
        first = self.admit()
        second = self.admit(
            scope="client-b", task_id="nt_2", execution_id="ex_2"
        )

        self.assertNotEqual(first, second)
        self.assertIsNone(self.store.get_native_task("client-b", first.task_id))
        self.assertEqual(second.execution_id, self.store.get_native_task(
            "client-b", second.task_id
        )["latest_execution"]["execution_id"])

    def test_request_association_has_enforced_execution_foreign_key(self):
        admitted = self.admit()

        with self.store._engine.connect() as connection:
            foreign_keys_enabled = connection.exec_driver_sql(
                "PRAGMA foreign_keys"
            ).scalar_one()
            violations = connection.exec_driver_sql(
                "PRAGMA foreign_key_check"
            ).all()
            association = connection.exec_driver_sql(
                "PRAGMA foreign_key_list(native_task_requests)"
            ).mappings().all()

        self.assertEqual(1, foreign_keys_enabled)
        self.assertEqual([], violations)
        self.assertTrue(
            any(
                row["table"] == "task_executions"
                and row["from"] == "execution_id"
                for row in association
            )
        )
        self.assertIsNotNone(self.store.get_task_execution(admitted.execution_id))

    def test_insert_failure_rolls_back_all_rows_and_can_be_retried(self):
        original_insert = persistence.insert

        def fail_association(table):
            if table.name == "native_task_requests":
                raise RuntimeError("injected association insert failure")
            return original_insert(table)

        with (
            patch("app.storage.persistence.insert", side_effect=fail_association),
            self.assertRaisesRegex(RuntimeError, "injected"),
        ):
            self.admit()

        self.assertEqual((0, 0, 0), self.counts())
        self.assertIsNone(
            self.store.find_native_task_request(
                "client-a", "request-key", self.request_hash({"title": "Add pagination"})
            )
        )
        self.assertEqual("nt_1", self.admit().task_id)
        self.assertEqual((1, 1, 1), self.counts())

    def test_concurrent_duplicate_admission_uses_winner_ids(self):
        other = RunStore(self.database)
        self.addCleanup(other.close)
        barrier = threading.Barrier(2)
        waited = threading.local()

        def pause_before_work_item_insert(_connection, _cursor, statement, _params, _context, _many):
            if statement.lstrip().upper().startswith("INSERT INTO WORK_ITEMS") and not getattr(
                waited, "once", False
            ):
                waited.once = True
                barrier.wait(timeout=5)

        event.listen(self.store._engine, "before_cursor_execute", pause_before_work_item_insert)
        event.listen(other._engine, "before_cursor_execute", pause_before_work_item_insert)
        self.addCleanup(event.remove, self.store._engine, "before_cursor_execute", pause_before_work_item_insert)
        self.addCleanup(event.remove, other._engine, "before_cursor_execute", pause_before_work_item_insert)

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(self.admit)
            right = pool.submit(
                self.admit,
                task_id="nt_race_loser",
                execution_id="ex_race_loser",
                store=other,
            )
            first, second = left.result(timeout=10), right.result(timeout=10)

        self.assertEqual(first, second)
        self.assertEqual((1, 1, 1), self.counts())

    def test_pending_includes_unfinished_runtime_cleanup_and_scopes_results(self):
        admitted = self.admit()
        self.store.finish_task_execution(admitted.execution_id, "FAILED")

        pending = self.store.list_native_pending("client-a")
        self.assertEqual([admitted.execution_id], [row["execution_id"] for row in pending])
        self.assertEqual("docker", pending[0]["runtime_policy"]["worker"])
        self.assertEqual([], self.store.list_native_pending("client-b"))

        self.store.mark_runtime_cleaned(admitted.execution_id)
        self.assertEqual([], self.store.list_native_pending("client-a"))

    def test_retry_admits_next_attempt_and_replay_keeps_original_execution(self):
        first = self.admit()
        self.store.finish_task_execution(first.execution_id, "SUCCESS")

        second = self.retry()
        self.store.finish_task_execution(second.execution_id, "FAILED")
        third = self.retry(
            key="retry-key-2", execution_id="ex_3", attempt=3
        )
        replay_second = self.retry()

        self.assertEqual("ex_2", second.execution_id)
        self.assertEqual("ex_3", third.execution_id)
        self.assertEqual(second, replay_second)
        task = self.store.get_native_task("client-a", first.task_id)
        self.assertEqual([3, 2, 1], [row["attempt"] for row in task["executions"]])
        self.assertEqual("ex_3", task["latest_execution"]["execution_id"])

    def test_retry_rejects_active_latest_attempt(self):
        first = self.admit()

        with self.assertRaises(NativeTaskAttemptConflict):
            self.retry()

        self.assertEqual(first.execution_id, self.store.get_native_task(
            "client-a", first.task_id
        )["latest_execution"]["execution_id"])

    def test_concurrent_retry_with_different_keys_has_one_winner(self):
        first = self.admit()
        self.store.finish_task_execution(first.execution_id, "SUCCESS")
        other = RunStore(self.database)
        self.addCleanup(other.close)
        barrier = threading.Barrier(2)

        def retry_after_barrier(key, execution_id, store):
            barrier.wait(timeout=5)
            try:
                return self.retry(
                    key=key, execution_id=execution_id, store=store
                )
            except NativeTaskAttemptConflict as error:
                return error

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(retry_after_barrier, "retry-left", "ex_left", self.store)
            right = pool.submit(retry_after_barrier, "retry-right", "ex_right", other)
            results = [left.result(timeout=10), right.result(timeout=10)]

        winners = [result for result in results if not isinstance(result, Exception)]
        conflicts = [result for result in results if isinstance(result, NativeTaskAttemptConflict)]
        self.assertEqual(1, len(winners))
        self.assertEqual(1, len(conflicts))
        self.assertEqual((1, 2, 2), self.counts())

    def test_retry_failure_rolls_back_attempt_and_idempotency_association(self):
        first = self.admit()
        self.store.finish_task_execution(first.execution_id, "SUCCESS")
        original_insert = persistence.insert

        def fail_association(table):
            if table.name == "native_task_requests":
                raise RuntimeError("injected retry association failure")
            return original_insert(table)

        with (
            patch("app.storage.persistence.insert", side_effect=fail_association),
            self.assertRaisesRegex(RuntimeError, "injected retry"),
        ):
            self.retry()

        self.assertEqual((1, 1, 1), self.counts())
        retried = self.retry()
        self.assertEqual("ex_2", retried.execution_id)
        self.assertEqual((1, 2, 2), self.counts())

    def test_queued_native_cancellation_is_scoped_compare_and_set(self):
        admitted = self.admit()

        self.assertFalse(self.store.cancel_queued_native_execution("other-scope", admitted.execution_id))
        self.assertTrue(self.store.cancel_queued_native_execution("client-a", admitted.execution_id))
        self.assertFalse(self.store.cancel_queued_native_execution("client-a", admitted.execution_id))
        row = self.store.get_task_execution(admitted.execution_id)
        self.assertEqual("CANCELLED", row["status"])
        self.assertIsNotNone(row["finished_at"])
        self.assertIsNone(row["runtime_cleaned_at"])

    def test_native_task_reports_are_validated_and_scope_checked(self):
        admitted = self.admit()
        event = RunnerEvent(
            execution_id=admitted.execution_id,
            sequence=1,
            type="task_report",
            payload={"operation": "comment", "body": "Progress is saved."},
        )
        self.store.apply_runner_event(event.model_dump(mode="json"))

        self.assertIsNone(
            self.store.get_native_task_reports("other-scope", admitted.execution_id)
        )
        self.assertEqual(
            [{"sequence": 1, "payload": {"operation": "comment", "body": "Progress is saved."}}],
            self.store.get_native_task_reports("client-a", admitted.execution_id),
        )

    def test_identity_mismatch_is_rejected_before_persistence(self):
        item, spec = self.values()
        spec["work_item"]["external_id"] = "different-task"

        with self.assertRaisesRegex(ValueError, "identities must match"):
            self.store.admit_native_task(
                "client-a",
                "request-key",
                self.request_hash({"title": "Add pagination"}),
                "nt_1",
                "ex_1",
                item,
                spec,
                {},
            )

        self.assertEqual((0, 0, 0), self.counts())

    def test_boolean_attempt_is_not_accepted_as_attempt_one(self):
        item, spec = self.values()
        spec["attempt"] = True

        with self.assertRaisesRegex(ValueError, "attempt does not match"):
            self.store.admit_native_task(
                "client-a",
                "request-key",
                self.request_hash({"title": "Add pagination"}),
                "nt_1",
                "ex_1",
                item,
                spec,
                {},
            )

        self.assertEqual((0, 0, 0), self.counts())


if __name__ == "__main__":
    unittest.main()
