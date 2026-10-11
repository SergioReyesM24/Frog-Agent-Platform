"""Translate Bitbucket fix-thread events to durable, provider-neutral commands."""

from __future__ import annotations

from typing import Any

from app.domain import RunIdentity
from app.integrations.forges.bitbucket.client import fix_request_marker
from app.storage.persistence import NormalizedFixRequest, RunStore


class BitbucketFixRequests:
    def __init__(self, store: RunStore, connection_id: str) -> None:
        if not connection_id:
            raise ValueError("connection_id must not be empty")
        self._store = store
        self._identity_context = ("bitbucket_pr", connection_id)

    def _identity(self, external_id: str) -> RunIdentity:
        source, connection_id = self._identity_context
        return RunIdentity(source, connection_id, external_id)

    def request_pr_fix(self, external_id: str, comment: dict[str, Any]) -> None:
        marker = fix_request_marker(comment)
        comment_id = comment.get("id")
        if (
            marker is None
            or isinstance(comment_id, bool)
            or not isinstance(comment_id, (int, str))
        ):
            return
        self._store.request_fix(
            NormalizedFixRequest(
                identity=self._identity(external_id),
                comment_id=str(comment_id),
                occurrence_id=_resolution_occurrence(comment),
                payload=comment,
            )
        )

    def pending_pr_fixes(self, external_id: str) -> list[dict[str, Any]]:
        return [
            _provider_request(row)
            for row in self._store.pending_fixes(self._identity(external_id))
        ]

    def claim_pr_fix(
        self, external_id: str, comment_id: int | str
    ) -> dict[str, Any] | None:
        row = self._store.claim_fix(self._identity(external_id), str(comment_id))
        return _provider_request(row) if row is not None else None

    def release_pr_fix_claim(self, external_id: str, comment_id: int | str) -> None:
        self._store.release_fix_claim(self._identity(external_id), str(comment_id))

    def recover_pr_fix_claims(self) -> None:
        source, connection_id = self._identity_context
        self._store.recover_fix_claims(source, connection_id)

    def prs_with_pending_fixes(self) -> list[str]:
        source, connection_id = self._identity_context
        return [
            identity.external_id
            for identity in self._store.fix_identities_with_pending()
            if (identity.source, identity.connection_id) == (source, connection_id)
        ]

    def update_pr_fix(
        self,
        external_id: str,
        comment_id: int | str,
        status: str,
        *,
        delivery: dict[str, Any] | None = None,
        result: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        self._store.update_fix(
            self._identity(external_id),
            str(comment_id),
            status,
            delivery=delivery,
            result=result,
            retryable=retryable,
        )


def _resolution_occurrence(comment: dict[str, Any]) -> str:
    resolved_at = comment.get("threadResolvedDate")
    if isinstance(resolved_at, int) and not isinstance(resolved_at, bool):
        return str(resolved_at)
    return ""


def _provider_request(row: dict[str, Any]) -> dict[str, Any]:
    request = dict(row)
    request["comment"] = request.pop("payload")
    try:
        request["comment_id"] = int(request["comment_id"])
    except (TypeError, ValueError):
        pass
    return request
