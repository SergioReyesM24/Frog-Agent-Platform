"""Bind recovered tasks to their original tracker connection and lifecycle."""

import os
from contextlib import contextmanager

from app.domain import RunIdentity
from app.integrations.trackers.lifecycle import TrackerLifecycleService, TrackerState
from app.runtime.async_bridge import run_coroutine_sync
from app.runtime.recovery import RecoveredTaskServices


def _finalize(lifecycle, identity, status):
    state = {
        "SUCCESS": TrackerState.DONE, "CANCELLED": TrackerState.CANCELLED,
        "NEEDS_EVIDENCE": TrackerState.NEEDS_EVIDENCE, "RED_CONFIRMED": TrackerState.RED_CONFIRMED,
    }.get(status, TrackerState.FAILED)
    run_coroutine_sync(lifecycle.execution_finished(identity, state))


@contextmanager
def recovered_tracker_services(configuration, execution, store):
    from app.integrations.forges.publication import publish_configured_pull_request

    publish = lambda execution_id: publish_configured_pull_request(configuration, store, execution_id)
    if execution.continuation is not None:
        # Conversation turns update Git/PR and their own durable UI, without
        # replaying the ticket's initial claim, labels or completion comments.
        yield RecoveredTaskServices(None, lambda _status: None, publish)
        return
    item = execution.work_item
    identity = RunIdentity(item.source, item.connection_id, item.external_id)
    if item.source == "linear":
        from app.integrations.trackers.linear.client import LinearClient
        from app.integrations.trackers.linear.lifecycle import (
            LinearIssueLabels,
            LinearTrackerLifecycle,
        )
        from app.integrations.trackers.linear.task_reporting import LinearTaskReporter

        settings = configuration["linear"]
        if settings.get("connection_id") != item.connection_id:
            raise ValueError("Recovered Linear task belongs to another connection")
        with LinearClient(os.environ[settings["token_env"]], connection_id=item.connection_id,
                          endpoint=settings.get("endpoint", "https://api.linear.app/graphql"),
                          auth_scheme=settings.get("auth_scheme", "api_key")) as client:
            lifecycle = TrackerLifecycleService(LinearTrackerLifecycle(
                client, settings["team_id"], LinearIssueLabels.from_settings(settings)))

            def finalize(status):
                _finalize(lifecycle, identity, status)
                store.set_poll_cursor("linear_issue", item.external_id, True, "attempted", connection_id=item.connection_id)

            yield RecoveredTaskServices(LinearTaskReporter(client), finalize, publish)
    else:
        from app.integrations.trackers.jira.client import JiraClient
        from app.integrations.trackers.jira.lifecycle import JiraTrackerLifecycle
        from app.integrations.trackers.jira.task_reporting import JiraTaskReporter

        client = JiraClient.from_environment()
        if client.connection_id != item.connection_id:
            raise ValueError("Recovered Jira task belongs to another connection")
        lifecycle = TrackerLifecycleService(JiraTrackerLifecycle(
            client, configuration.get("jira", {}).get("ready_label", "agent-ready")))
        yield RecoveredTaskServices(JiraTaskReporter(client), lambda status: _finalize(lifecycle, identity, status), publish)
