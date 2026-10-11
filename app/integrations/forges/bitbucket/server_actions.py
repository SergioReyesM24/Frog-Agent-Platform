"""Bitbucket-owned presentation capabilities for local run views."""

from collections.abc import Mapping
from typing import Any


class BitbucketRunPresenter:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def present(self, run: Mapping[str, Any]) -> Mapping[str, Any]:
        if run.get("workflow_family") == "bitbucket_pr_fix":
            return {"display_name": "Corrección automática de PR"}
        if self._client is None:
            return {}
        external_id = run.get("external_id")
        if not isinstance(external_id, str):
            return {}
        try:
            ref = self._client.pull_request_ref(external_id)
        except (KeyError, TypeError, ValueError):
            return {}
        return {
            "pull_request_url": ref.url,
            "external_url": ref.url,
            "external_link_label": "Ver PR en Bitbucket",
        }
