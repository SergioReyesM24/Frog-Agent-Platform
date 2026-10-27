"""Poll GitHub PRs with review requests for the authenticated user."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from app.integrations.forges.github.review import GitHubReviewProvider
from app.reviews.contracts import (
    PullRequestIdentity,
    ReviewIntent,
    ReviewSnapshot,
    generated_marker,
)
from app.storage.persistence import RunStore

LOGGER = logging.getLogger(__name__)
_CURSOR_SOURCE = "github_pr_poll"
ProcessReview = Callable[[ReviewSnapshot], Awaitable[None]]


class GitHubPoller:
    def __init__(
        self,
        interval: int,
        provider: GitHubReviewProvider,
        store: RunStore,
        process: ProcessReview,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.interval = interval
        self.provider: GitHubReviewProvider = provider
        self.store: RunStore = store
        self.process = process
        self.on_stop = on_stop
        self.connection_id = provider.connection_id
        self.running = False
        self.last_poll: str | None = None
        self.tracked_pull_requests: list[str] = []
        self.current_pull_request: str | None = None
        self._stop = asyncio.Event()
        self._draining = False

    async def run(self) -> None:
        self.running = True
        try:
            while not self._stop.is_set():
                self.last_poll = datetime.now(UTC).isoformat()
                try:
                    await self._poll_once()
                except Exception:
                    LOGGER.exception("GitHub pull request polling failed")
                if not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                    except TimeoutError:
                        pass
        finally:
            self.running = False
            if not self._draining:
                self.provider.close()

    async def _poll_once(self) -> None:
        reviewable = await asyncio.to_thread(
            self.provider.reviewable_open_pull_requests
        )
        cursors = self.store.list_poll_cursors(
            _CURSOR_SOURCE, connection_id=self.connection_id
        )
        tracked = [row["external_id"].rsplit("#", 1)[-1] for row in cursors]
        numbers = sorted(set(reviewable) | set(tracked), key=int)
        self.tracked_pull_requests = numbers
        for number in numbers:
            if self._stop.is_set():
                return
            self.current_pull_request = number
            try:
                await self._review_if_changed(number)
            except Exception:
                LOGGER.exception("Could not review GitHub pull request #%s", number)
            finally:
                self.current_pull_request = None

    async def _review_if_changed(self, number: str) -> None:
        identity = f"{self.provider.owner}/{self.provider.repository}#{number}"
        cursor = self.store.get_poll_cursor(
            _CURSOR_SOURCE, identity, connection_id=self.connection_id
        )
        try:
            await asyncio.to_thread(self.provider.pull_request_revisions, number)
        except RuntimeError as error:
            if "not open" in str(error).lower():
                self.store.delete_poll_cursor(
                    _CURSOR_SOURCE, identity, connection_id=self.connection_id
                )
                return
            raise
        previous = _read_cursor(cursor.get("cursor") if cursor else None)
        snapshot = await asyncio.to_thread(
            self.provider.fetch_snapshot,
            _identity(self.provider, number),
            intent=ReviewIntent.INITIAL,
        )
        if snapshot.state.casefold() != "open":
            self.store.delete_poll_cursor(
                _CURSOR_SOURCE, identity, connection_id=self.connection_id
            )
            return
        base_sha, head_sha = snapshot.base_sha, snapshot.head_sha
        comments = [
            comment
            for comment in snapshot.comments
            if comment.id.isdecimal()
            and generated_marker(comment.body) is None
            and int(comment.id) > int(previous["comment_id"])
        ]
        initial = cursor is None or not bool(cursor["initialized"])
        changed = (
            initial
            or previous["base_sha"] != base_sha
            or previous["head_sha"] != head_sha
            or bool(comments)
        )
        if changed:
            intent = (
                ReviewIntent.INITIAL
                if initial
                else ReviewIntent.COMMENT_RESPONSE
                if comments
                else ReviewIntent.REREVIEW
            )
            snapshot = await asyncio.to_thread(
                self.provider.fetch_snapshot,
                _identity(self.provider, number),
                intent=intent,
                new_comment_ids=tuple(comment.id for comment in comments),
            )
            try:
                if self._stop.is_set():
                    return
                await self.process(snapshot)
            except Exception:
                self._save_cursor(identity, snapshot, previous["comment_id"])
                raise
        self._save_cursor(identity, snapshot, previous["comment_id"])

    def _save_cursor(
        self, identity: str, snapshot: ReviewSnapshot, previous_comment_id: str
    ) -> None:
        # Consume this GitHub trigger even when its review fails. A later
        # commit or human comment is a new trigger and can start another run.
        latest_comment = max(
            (
                int(comment.id)
                for comment in snapshot.comments
                if comment.id.isdecimal() and generated_marker(comment.body) is None
            ),
            default=int(previous_comment_id),
        )
        self.store.set_poll_cursor(
            _CURSOR_SOURCE,
            identity,
            True,
            json.dumps(
                {
                    "base_sha": snapshot.base_sha,
                    "head_sha": snapshot.head_sha,
                    "comment_id": str(latest_comment),
                },
                separators=(",", ":"),
            ),
            connection_id=self.connection_id,
        )

    def drain(self) -> None:
        self._draining = True
        self._stop.set()

    def stop(self) -> None:
        if self._draining and not self.running:
            self.provider.close()
        self._draining = False
        self._stop.set()
        if self.on_stop is not None:
            self.on_stop()


class GitHubPollerGroup:
    """Run one review poller per selected repository under one app worker."""

    def __init__(self, pollers: list[GitHubPoller]) -> None:
        if not pollers:
            raise ValueError("At least one GitHub poller is required")
        self.pollers = tuple(pollers)
        self.connection_id = pollers[0].connection_id

    @property
    def running(self) -> bool:
        return any(poller.running for poller in self.pollers)

    @property
    def last_poll(self) -> str | None:
        values = [poller.last_poll for poller in self.pollers if poller.last_poll]
        return max(values) if values else None

    @property
    def tracked_pull_requests(self) -> list[str]:
        return sorted(
            f"{poller.provider.owner}/{poller.provider.repository}#{number}"
            for poller in self.pollers
            for number in poller.tracked_pull_requests
        )

    @property
    def current_pull_request(self) -> str | None:
        for poller in self.pollers:
            if poller.current_pull_request:
                return (
                    f"{poller.provider.owner}/{poller.provider.repository}#"
                    f"{poller.current_pull_request}"
                )
        return None

    async def run(self) -> None:
        await asyncio.gather(*(poller.run() for poller in self.pollers))

    def drain(self) -> None:
        for poller in self.pollers:
            poller.drain()

    def stop(self) -> None:
        for poller in self.pollers:
            poller.stop()


def _identity(provider: GitHubReviewProvider, number: str):
    return PullRequestIdentity(
        source="github_pr",
        connection_id=provider.connection_id,
        repository_id=f"{provider.owner}/{provider.repository}",
        pull_request_id=number,
    )


def _read_cursor(value: str | None) -> dict[str, str]:
    if value is None:
        return {"base_sha": "", "head_sha": "", "comment_id": "0"}
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {"base_sha": "", "head_sha": "", "comment_id": "0"}
    if not isinstance(decoded, dict):
        return {"base_sha": "", "head_sha": "", "comment_id": "0"}
    comment_id = decoded.get("comment_id", "0")
    return {
        "base_sha": decoded.get("base_sha", "")
        if isinstance(decoded.get("base_sha"), str)
        else "",
        "head_sha": decoded.get("head_sha", "")
        if isinstance(decoded.get("head_sha"), str)
        else "",
        "comment_id": comment_id
        if isinstance(comment_id, str) and comment_id.isdecimal()
        else "0",
    }
