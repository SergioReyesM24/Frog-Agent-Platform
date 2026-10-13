"""Jira authorization and session tools layered over generic workspace retention."""

import base64
import hashlib
import hmac
import json
import re
from datetime import timedelta
from typing import Any

from app.agents.resume import ResumeAttachment
from app.integrations.trackers.jira.client import JiraClient, jira_connection_id
from app.integrations.trackers.jira.resume_mcp import create_resume_mcp_configuration
from app.repositories.retention import (
    WorkspaceRetention,
    WorkspaceRetentionError,
    WorkspaceRetentionPolicy,
)
from app.storage.persistence import RunStore

_ISSUE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*-[0-9]+")
_COMMENT_CAPABILITY_TTL = timedelta(hours=24)
_COMMENT_CAPABILITY_PURPOSE = b"orchestrator-resume-jira-comment-v1"


class JiraWorkspaceRetention(WorkspaceRetention):
    def __init__(
        self,
        store: RunStore,
        policy: WorkspaceRetentionPolicy,
        jira_client: JiraClient | None = None,
        orchestrator_url: str = "http://127.0.0.1:8000",
        connection_id: str | None = None,
        **retention_options,
    ) -> None:
        self._jira_client = jira_client
        self._orchestrator_url = orchestrator_url.rstrip("/")
        client_connection = None
        if jira_client is not None:
            client_connection = getattr(jira_client, "connection_id", None)
            if not isinstance(client_connection, str):
                client_connection = jira_connection_id(jira_client.base_url)
        selected_connection = (
            connection_id
            if connection_id is not None
            else client_connection
            if client_connection is not None
            else "default"
        )
        if jira_client is not None and selected_connection != client_connection:
            raise ValueError("Jira retention connection_id must match its client URL")
        self.connection_id = selected_connection
        if jira_client is not None:
            # The application has one configured Jira connection. Adopt the
            # pre-scope default rows before any reads use the new identity.
            store.adopt_legacy_connection("jira", selected_connection)
        self._comment_capability_key = (
            hmac.digest(
                jira_client.token.encode("utf-8"),
                _COMMENT_CAPABILITY_PURPOSE,
                hashlib.sha256,
            )
            if jira_client is not None
            else None
        )
        options = dict(retention_options)
        if jira_client is not None and "resume_context_factory" not in options:
            options["resume_context_factory"] = self._resume_context
        options.setdefault("connection_id", selected_connection)
        super().__init__(store, policy, source="jira", **options)

    @property
    def orchestrator_url(self) -> str:
        """Return the callback base URL used by resumable agent sessions."""
        return self._orchestrator_url

    def list_snapshots(self) -> list[dict[str, Any]]:
        """Keep the Jira API's historical field while core uses neutral identity."""
        snapshots = super().list_snapshots()
        for snapshot in snapshots:
            snapshot["issue_key"] = snapshot["external_id"]
        return snapshots

    def create_jira_comment_capability(self, issue_key: str) -> str:
        return self._create_jira_capability(issue_key, "comment")

    def create_bug_followup_capability(self, issue_key: str) -> str:
        return self._create_jira_capability(issue_key, "bug_followup")

    def _create_jira_capability(self, issue_key: str, scope: str) -> str:
        self._validate_issue_key(issue_key)
        if self._jira_client is None:
            raise WorkspaceRetentionError("Jira commenting is not configured", 503)
        expires_at = int((self._now() + _COMMENT_CAPABILITY_TTL).timestamp())
        assert self._comment_capability_key is not None
        payload = json.dumps(
            {
                "issue_key": issue_key,
                "connection_id": self.connection_id,
                "expires_at": expires_at,
                "scope": scope,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        encoded_payload = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        signature = hmac.new(
            self._comment_capability_key,
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        encoded_signature = (
            base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        )
        return f"{encoded_payload}.{encoded_signature}"

    def publish_jira_comment(self, capability: str, comment: str) -> None:
        if self._jira_client is None or self._comment_capability_key is None:
            raise WorkspaceRetentionError("Jira commenting is not configured", 503)
        issue_key = self._issue_key_from_capability(capability)
        if issue_key is None:
            raise WorkspaceRetentionError(
                "Invalid or expired Jira comment capability", 401
            )
        self._jira_client.comment_on_issue(issue_key, comment)

    def submit_bug_followup(self, capability: str, finding: dict) -> dict:
        if self._comment_capability_key is None:
            raise WorkspaceRetentionError("Follow-up submission is unavailable", 503)
        issue_key = self._issue_key_from_capability(
            capability, expected_scope="bug_followup"
        )
        if issue_key is None:
            raise WorkspaceRetentionError(
                "Invalid or expired Jira follow-up authorization", 401
            )
        try:
            from app.domain import RunIdentity

            return self._store.enqueue_bug_followup(
                RunIdentity(self.source, self.connection_id, issue_key), finding
            )
        except (LookupError, ValueError) as error:
            raise WorkspaceRetentionError(str(error), 409) from error

    def bug_followup_ready(self, job: dict[str, Any]) -> bool:
        """Wait until the resumed agent has released the retained worktree."""
        retained = self._store.get_retained_workspace(
            self.source,
            job["issue_key"],
            connection_id=self.connection_id,
        )
        return retained is None or not self._clear_or_find_active_session(
            retained["workspace"]
        )

    def _issue_key_from_capability(
        self, capability: str, *, expected_scope: str = "comment"
    ) -> str | None:
        try:
            if self._comment_capability_key is None:
                return None
            encoded_payload, encoded_signature = capability.split(".", 1)
            signature = _decode_base64(encoded_signature)
            expected = hmac.new(
                self._comment_capability_key,
                encoded_payload.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(signature, expected):
                return None
            payload = json.loads(_decode_base64(encoded_payload))
            issue_key = payload["issue_key"]
            expires_at = payload["expires_at"]
            scope = payload.get("scope", "comment")
            if (
                not isinstance(issue_key, str)
                or not _ISSUE_KEY.fullmatch(issue_key)
                or payload.get("connection_id", "default") != self.connection_id
                or scope != expected_scope
                or isinstance(expires_at, bool)
                or not isinstance(expires_at, int)
                or expires_at <= int(self._now().timestamp())
            ):
                return None
            return issue_key
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def _resume_context(
        self, issue_key: str, backend: str, session: dict[str, Any]
    ) -> ResumeAttachment | None:
        if self._jira_client is None:
            return None
        allow_followup = (
            session.get("role") == "reviewer"
            and session.get("gate_status") == "BUG_COMPLETED"
            and session.get("work_item_kind") == "bug"
        )
        try:
            configuration = create_resume_mcp_configuration(
                backend,
                issue_key,
                f"{self._orchestrator_url}/api/resume-mcp/jira-comment",
                self.create_jira_comment_capability(issue_key),
                followup_endpoint=(
                    f"{self._orchestrator_url}/api/resume-mcp/bug-follow-up"
                    if allow_followup
                    else None
                ),
                followup_capability=(
                    self.create_bug_followup_capability(issue_key)
                    if allow_followup
                    else None
                ),
            )
        except (OSError, ValueError) as error:
            raise WorkspaceRetentionError(
                "Could not prepare Jira MCP for the resumed session", 503
            ) from error
        return ResumeAttachment(configuration.cli_arguments, configuration.cleanup)

    @staticmethod
    def _validate_issue_key(issue_key: str) -> None:
        if not isinstance(issue_key, str) or not _ISSUE_KEY.fullmatch(issue_key):
            raise WorkspaceRetentionError("Invalid Jira issue key", 404)


def _decode_base64(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)
