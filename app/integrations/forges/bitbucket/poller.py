"""Poll assigned and previously reviewed open Bitbucket pull requests."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    PullRequestContext,
    activity_position,
    comment_author,
    comment_text,
    fix_request_marker,
    is_generated_comment,
    rereview_request_position,
)
from app.integrations.forges.bitbucket.fix_requests import BitbucketFixRequests
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
_REQUEST_SOURCE = "bitbucket_pr_rereview"
ProcessPullRequest = Callable[
    [PullRequestContext, bool, list[dict[str, Any]]], Awaitable[None]
]


def _encode_cursor(position: tuple[int, int]) -> str:
    return f"{position[0]}:{position[1]}"


def _decode_cursor(value: str, context: PullRequestContext) -> tuple[int, int]:
    try:
        created_at, activity_id = value.split(":", 1)
        return int(created_at), int(activity_id)
    except ValueError:
        # Existing databases stored only the largest activity ID. Resolve that
        # marker to its creation time so a later event with a lower ID is kept.
        try:
            legacy_id = int(value)
        except ValueError:
            return (0, 0)
        for activity in context.activities:
            position = activity_position(activity)
            if position is not None and position[1] == legacy_id:
                return position
        return (0, 0)


class BitbucketPoller:
    def __init__(
        self,
        interval: float,
        client: BitbucketClient,
        store: RunStore,
        process: ProcessPullRequest,
        on_stop: Callable[[], None] | None = None,
        process_fix: Callable[[PullRequestContext, dict[str, Any]], Awaitable[None]]
        | None = None,
        repositories: set[str] | None = None,
    ):
        self.interval = interval
        self.client = client
        self.connection_id = client.base_url
        self.store = store
        self.fix_requests = BitbucketFixRequests(store, client.base_url)
        self.process = process
        self.on_stop = on_stop
        self.process_fix = process_fix
        self.repositories = frozenset(repositories) if repositories else None
        self.running = False
        self.last_poll: str | None = None
        self.tracked_pull_requests: list[str] = []
        self.current_pull_request: str | None = None
        self._stop = asyncio.Event()
        self._user_slug: str | None = None

    async def run(self) -> None:
        self.running = True
        try:
            self.fix_requests.recover_pr_fix_claims()
            self._user_slug = await self.client.current_user_slug_async()
            while not self._stop.is_set():
                self.last_poll = datetime.now(UTC).isoformat()
                try:
                    await self._poll_once()
                except Exception:
                    LOGGER.exception("Bitbucket pull request polling failed")
                if not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                    except TimeoutError:
                        pass
        finally:
            self.running = False

    async def _poll_once(self) -> None:
        assigned = await self.client.assigned_open_pull_requests_async()
        tracked = [
            self.client.pull_request_ref(cursor["external_id"])
            for cursor in self.store.list_poll_cursors("bitbucket_pr", connection_id=self.connection_id)
        ]
        tracked.extend(
            self.client.pull_request_ref(key)
            for key in self.fix_requests.prs_with_pending_fixes()
        )
        if self.repositories is not None:
            is_selected = lambda ref: (
                f"{ref.project_key}/{ref.repository_slug}" in self.repositories
            )
            assigned = [ref for ref in assigned if is_selected(ref)]
            tracked = [ref for ref in tracked if is_selected(ref)]
        by_id = {ref.external_id: ref for ref in (*tracked, *assigned)}
        self.tracked_pull_requests = sorted(by_id)
        for ref in by_id.values():
            if self._stop.is_set():
                return
            self.current_pull_request = ref.external_id
            try:
                context = await self.client.pull_request_activity_async(ref)
                if self._stop.is_set():
                    return
                if context.details.get("state") != "OPEN":
                    for request in self.fix_requests.pending_pr_fixes(ref.external_id):
                        self.fix_requests.update_pr_fix(
                            ref.external_id,
                            request["comment_id"],
                            "DONE",
                            result="La PR ya está cerrada.",
                        )
                    self.store.delete_poll_cursor("bitbucket_pr", ref.external_id, connection_id=self.connection_id)
                    self.store.delete_poll_cursor(_REQUEST_SOURCE, ref.external_id, connection_id=self.connection_id)
                    continue
                await self._process_context(context)
            except Exception:
                LOGGER.exception("Could not process Bitbucket PR %s", ref.external_id)
            finally:
                self.current_pull_request = None

    async def _process_context(self, context: PullRequestContext) -> None:
        ref = context.ref
        if self.process_fix is not None:
            for comment in context.thread_comments:
                if fix_request_marker(comment) and self._is_own_comment(comment):
                    self.fix_requests.request_pr_fix(ref.external_id, comment)
            pending = self.fix_requests.pending_pr_fixes(ref.external_id)
            processed = False
            for candidate in pending:
                if self._stop.is_set():
                    return
                request = self.fix_requests.claim_pr_fix(
                    ref.external_id, candidate["comment_id"]
                )
                if request is None:
                    continue
                processed = True
                try:
                    await self.process_fix(context, request)
                except Exception:
                    self.fix_requests.release_pr_fix_claim(
                        ref.external_id, request["comment_id"]
                    )
                    raise
            # Corrections may change the branch and publish comments. Reviews use
            # a fresh snapshot, never the head from before a correction.
            if processed:
                context = await self.client.pull_request_activity_async(ref)
        cursor = self.store.get_poll_cursor("bitbucket_pr", ref.external_id, connection_id=self.connection_id)
        initial = cursor is None or not bool(cursor["initialized"])
        cursor_position = (
            _decode_cursor(cursor["cursor"], context) if cursor is not None else (0, 0)
        )
        new_comments = [
            comment
            for comment in context.comments
            if comment["activity_cursor"] > cursor_position
            and self._is_other_human_comment(comment)
        ]

        request_cursor = self.store.get_poll_cursor(_REQUEST_SOURCE, ref.external_id, connection_id=self.connection_id)
        request_position = (
            _decode_cursor(request_cursor["cursor"], context)
            if request_cursor is not None
            else (0, 0)
        )
        latest_request = max(
            (
                position
                for comment in context.comments
                if self._is_own_comment(comment)
                and (position := rereview_request_position(comment)) is not None
            ),
            default=(0, 0),
        )
        latest_position = max(context.latest_activity_cursor, cursor_position)
        if initial or latest_request > request_position:
            # Leave the trigger pending when publication fails. Reviews use
            # idempotent publication, so the next poll can safely retry it.
            await self.process(context, initial, new_comments)

        self.store.set_poll_cursor(
            _REQUEST_SOURCE,
            ref.external_id,
            True,
            _encode_cursor(max(latest_request, request_position)),
            connection_id=self.connection_id,
        )
        self.store.set_poll_cursor(
            "bitbucket_pr",
            ref.external_id,
            True,
            _encode_cursor(latest_position),
            connection_id=self.connection_id,
        )

    def _is_other_human_comment(self, comment: dict[str, Any]) -> bool:
        text = comment_text(comment).strip()
        return (
            bool(text)
            and not is_generated_comment(comment)
            and not self._is_own_comment(comment)
        )

    def _is_own_comment(self, comment: dict[str, Any]) -> bool:
        author = comment_author(comment)
        slug = author.get("slug") or author.get("name")
        if (
            isinstance(slug, str)
            and self._user_slug
            and slug.casefold() == self._user_slug
        ):
            return True
        username = self.client.credentials.username.casefold()
        return any(
            isinstance(value, str) and value.casefold() == username
            for value in (slug, author.get("emailAddress"))
        )

    def drain(self) -> None:
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self.on_stop is not None:
            self.on_stop()
