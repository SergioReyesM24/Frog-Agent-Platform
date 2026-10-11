"""Map Linear issue snapshots into the shared work-item contract."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain import WorkItem, WorkKind
from app.integrations.trackers.linear.client import LinearClient, LinearIssue


@dataclass(frozen=True)
class LinearRepositoryBinding:
    team_id: str
    repository: str
    project_id: str | None = None
    base_branch: str | None = None
    evidence_source: str | None = None

    def __post_init__(self) -> None:
        if not self.team_id.strip() or not self.repository.strip():
            raise ValueError(
                "Linear repository bindings require team_id and repository"
            )
        if self.project_id is not None and not self.project_id.strip():
            raise ValueError("project_id must be nonempty when configured")
        if self.evidence_source is not None and not self.evidence_source.strip():
            raise ValueError("evidence_source must be nonempty when configured")


class LinearRepositoryCatalog:
    """Resolve only explicit Linear team/project IDs to local repo config names."""

    def __init__(self, bindings: Iterable[LinearRepositoryBinding]):
        self._bindings = tuple(bindings)
        keys = [(binding.team_id, binding.project_id) for binding in self._bindings]
        if len(keys) != len(set(keys)):
            raise ValueError(
                "Linear repository catalog has duplicate team/project bindings"
            )

    @classmethod
    def from_config(cls, values: Any) -> LinearRepositoryCatalog:
        if not isinstance(values, list):
            raise TypeError("linear.repositories must be an array of explicit bindings")
        bindings = []
        for value in values:
            if not isinstance(value, dict):
                raise TypeError("Each linear repository binding must be an object")
            bindings.append(
                LinearRepositoryBinding(
                    team_id=_required_text(value, "team_id"),
                    project_id=_optional_text(value.get("project_id")),
                    repository=_required_text(value, "repository"),
                    base_branch=_optional_text(value.get("base_branch")),
                    evidence_source=_optional_text(value.get("evidence_source")),
                )
            )
        return cls(bindings)

    def resolve(self, team_id: str, project_id: str | None) -> LinearRepositoryBinding:
        exact = [
            binding
            for binding in self._bindings
            if binding.team_id == team_id and binding.project_id == project_id
        ]
        if exact:
            return exact[0]
        defaults = [
            binding
            for binding in self._bindings
            if binding.team_id == team_id and binding.project_id is None
        ]
        if len(defaults) == 1:
            return defaults[0]
        if len(defaults) > 1:
            raise ValueError(
                f"Linear team {team_id!r} has ambiguous repository defaults"
            )
        raise ValueError(
            f"No repository is configured for Linear team/project ({team_id!r}, {project_id!r})"
        )


class LinearWorkSource:
    def __init__(
        self,
        client: LinearClient,
        repositories: LinearRepositoryCatalog,
        *,
        bug_labels: Iterable[str] = ("bug",),
    ) -> None:
        self.client = client
        self.repositories = repositories
        self._bug_labels = frozenset(_label_key(label) for label in bug_labels)

    def fetch_work_item(
        self,
        issue_id: str,
        *,
        workspace: Path,
        branch: str | None = None,
    ) -> WorkItem:
        issue = self.client.fetch_issue(issue_id)
        return self.map_issue(issue, workspace=workspace, branch=branch)

    def map_issue(
        self,
        issue: LinearIssue,
        *,
        workspace: Path,
        branch: str | None = None,
    ) -> WorkItem:
        binding = self.repositories.resolve(issue.team_id, issue.project_id)
        kind = (
            WorkKind.BUG
            if self._bug_labels.intersection(
                _label_key(label) for label in issue.labels
            )
            else WorkKind.CHANGE
        )
        return work_item_from_issue(
            issue,
            binding,
            connection_id=self.client.connection_id,
            workspace=workspace,
            branch=branch,
            kind=kind,
        )


def work_item_from_issue(
    issue: LinearIssue,
    binding: LinearRepositoryBinding,
    *,
    connection_id: str,
    workspace: Path,
    branch: str | None = None,
    kind: WorkKind = WorkKind.CHANGE,
) -> WorkItem:
    """Pure mapping seam shared by manual and queued Linear entry points."""
    if binding.team_id != issue.team_id or binding.project_id not in {
        None,
        issue.project_id,
    }:
        raise ValueError("Repository binding does not match the Linear issue")
    branch_name = branch or _branch_name(issue.identifier)
    return WorkItem(
        source="linear",
        connection_id=connection_id,
        external_id=issue.identifier,
        type="issue",
        state=issue.state_name,
        title=issue.title,
        description=issue.description,
        repository=binding.repository,
        base_branch=binding.base_branch,
        branch=branch_name,
        workspace=workspace,
        kind=kind,
        comments=tuple(comment.body for comment in issue.comments if comment.body),
        source_metadata={
            "linear": {
                "issue_id": issue.id,
                "identifier": issue.identifier,
                "url": issue.url,
                "team_id": issue.team_id,
                "team_key": issue.team_key,
                "project_id": issue.project_id,
                "project_name": issue.project_name,
                "state_id": issue.state_id,
                "state_type": issue.state_type,
                "labels": list(issue.labels),
                "evidence_source": binding.evidence_source,
            }
        },
    )


def _branch_name(identifier: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._/-]+", "-", identifier.strip()).strip("-/.")
    if not slug:
        raise ValueError("Linear issue identifier cannot produce a branch name")
    return f"agent/{slug.lower()}"


def _required_text(value: dict, key: str) -> str:
    result = value.get(key)
    if not isinstance(result, str) or not result.strip():
        raise ValueError(f"Linear repository binding requires {key}")
    return result.strip()


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            "Optional Linear repository binding values must be nonempty strings"
        )
    return value.strip()


def _label_key(value: str) -> str:
    return value.strip().casefold()
