import asyncio
import queue
from threading import Event, RLock
from unittest.mock import Mock

import pytest

from app.agents.conversations import AgentConversations, ConversationUnavailable
from app.integrations.trackers.jira.poller import JiraPoller
from app.integrations.trackers.linear.poller import LinearIssueLabels, LinearPoller
from app.native_tasks import NativeTasks, NativeTaskUnavailable
from app.repositories.actions import RepositoryActions
from app.reviews.recovery import ReviewRuntimeRecoveryWorker
from app.runtime.recovery import RuntimeRecoveryWorker
from app.storage.persistence import RunStore


def test_jira_drain_finishes_current_issue_without_starting_the_next_or_cancelling():
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        processed = []
        cancelled = Mock()

        async def search():
            return ["APP-1", "APP-2"]

        async def process(issue):
            entered.set()
            await release.wait()
            processed.append(issue)

        worker = JiraPoller(30, search, process, on_stop=cancelled)
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(entered.wait(), 2)
        worker.drain()
        release.set()
        await asyncio.wait_for(task, 2)
        assert processed == ["APP-1"]
        cancelled.assert_not_called()

    asyncio.run(exercise())


def test_linear_drain_finishes_as_done_instead_of_cancelled_and_does_not_claim_next_issue(
    tmp_path,
):
    transitions = []
    closed = Mock()

    class Client:
        connection_id = "test-workspace"

        def close(self):
            closed()

        def ready_issue_ids(self, *_):
            return ["first", "second"]

        def change_issue_label(self, issue, team, expected, replacement):
            transitions.append((issue, replacement))
            return True

    async def exercise(store):
        entered, release = asyncio.Event(), asyncio.Event()

        async def process(_issue):
            entered.set()
            await release.wait()
            return True

        cancelled = Mock()
        worker = LinearPoller(
            30,
            Client(),
            "team",
            LinearIssueLabels(),
            None,
            store,
            process,
            on_stop=cancelled,
        )
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(entered.wait(), 2)
        worker.drain()
        release.set()
        await asyncio.wait_for(task, 2)
        assert transitions == [("first", "agent-processing"), ("first", "agent-done")]
        cancelled.assert_not_called()

        closed.assert_not_called()
        worker.stop()
        closed.assert_called_once()

    store = RunStore(tmp_path / "runs.db")
    try:
        asyncio.run(exercise(store))
    finally:
        store.close()


@pytest.mark.parametrize(
    "kind", ["task_recovery", "review_recovery", "native", "repository", "conversation"]
)
def test_drain_waits_for_existing_work_without_signalling_runner_shutdown(kind):
    async def exercise():
        started, release = Event(), Event()
        calls = []
        store = Mock()
        store.recoverable_task_runtimes.return_value = [{"execution_id": "first"}]
        store.recoverable_review_runtimes.return_value = [{"execution_id": "first"}]
        store.list_native_pending.return_value = [{"id": "first"}, {"id": "second"}]
        if kind == "task_recovery":
            worker = RuntimeRecoveryWorker(store, Mock(), Mock(), Mock())
        elif kind == "review_recovery":
            worker = ReviewRuntimeRecoveryWorker(store, Mock(), shutdown_event=Event())
        elif kind == "conversation":
            worker = AgentConversations(store, Mock(), {}, Mock())
        elif kind == "native":
            worker = NativeTasks.__new__(NativeTasks)
            worker.store, worker.scope = store, "test"
            worker._stop, worker._draining = Event(), Event()
        else:
            worker = RepositoryActions.__new__(RepositoryActions)
            worker._stop, worker._active_cancel = Event(), Event()
            worker._lock = RLock()
            worker._queue = queue.Queue()
            worker._queue.put("first")
            worker._queue.put("second")

        def execute(_row):
            calls.append("first")
            started.set()
            assert release.wait(3)
            signal = worker._active_cancel if kind == "repository" else worker._stop
            assert not signal.is_set()

        if kind == "task_recovery":
            worker.reconcile = execute
        elif kind == "review_recovery":
            worker._runner.recover.side_effect = execute
        elif kind == "native":
            worker._dispatch = execute
        elif kind == "repository":
            worker.execute = execute
        else:
            worker._tasks.add(asyncio.create_task(asyncio.to_thread(execute, None)))
        task = asyncio.create_task(worker.run())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            worker.drain()
            assert not task.done()
            if kind == "native":
                with pytest.raises(NativeTaskUnavailable):
                    worker.submit(None, "new-request")
                with pytest.raises(NativeTaskUnavailable):
                    worker.retry("unused", "new-retry")
            elif kind == "repository":
                with pytest.raises(ValueError, match="pausada"):
                    worker.enqueue_analysis("demo", "code-review")
            elif kind == "conversation":
                with pytest.raises(ConversationUnavailable):
                    await worker.submit("unused", "new turn")
            release.set()
            await asyncio.wait_for(task, 2)
            assert calls == ["first"]
        finally:
            release.set()
            if not task.done():
                worker.stop()
                await task

    asyncio.run(exercise())
