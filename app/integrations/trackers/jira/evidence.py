"""Resolve evidence sources from Jira project keys."""

from collections.abc import Mapping

from app.evidence.configuration import ElasticSourceConfig


class EvidenceSourceResolver:
    """Resolve the evidence source configured for a Jira project key."""

    def __init__(
        self,
        projects: Mapping[str, str],
        sources: Mapping[str, ElasticSourceConfig],
    ) -> None:
        self._projects = projects
        self._sources = sources

    def for_issue(self, issue_key: str) -> ElasticSourceConfig | None:
        """Return the configured source, or ``None`` when none is mapped."""
        if "-" not in issue_key:
            return None
        project_key = issue_key.rsplit("-", 1)[0]
        source_name = self._projects.get(project_key)
        if source_name is None:
            return None
        return self._sources.get(source_name)
