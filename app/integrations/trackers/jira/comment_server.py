"""Expose a ticket-scoped Jira comment tool to a resumed local agent session."""

import argparse

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from app.agents.submission import BugFollowUpFinding


def _server(
    issue_key: str,
    endpoint: str,
    capability: str,
    followup_endpoint: str | None = None,
    followup_capability: str | None = None,
) -> FastMCP:
    if (followup_endpoint is None) != (followup_capability is None):
        raise ValueError(
            "Follow-up endpoint and capability must be configured together"
        )
    server = FastMCP("orchestrator_jira_comment")

    @server.tool(
        description=(
            f"Publish a comment on Jira ticket {issue_key}. "
            "This writes directly to Jira."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            openWorldHint=True,
        ),
    )
    async def post_jira_comment(comment: str) -> str:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {capability}"},
                json={"body": comment},
            )
            if response.status_code == 401:
                raise RuntimeError(
                    "The orchestrator rejected this session's temporary Jira "
                    "authorization. Reopen the session from the panel to refresh it."
                )
            response.raise_for_status()
        return f"Comment posted on {issue_key}."

    if followup_endpoint is not None and followup_capability is not None:

        @server.tool(
            description=(
                f"Queue a protected regression and fix workflow for a follow-up bug "
                f"on Jira ticket {issue_key}. Call this only after the user explicitly "
                "asks you to process the finding. The workflow runs asynchronously "
                "after the resumed session releases its workspace."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                openWorldHint=False,
            ),
        )
        async def submit_followup_finding(finding: BugFollowUpFinding) -> str:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    followup_endpoint,
                    headers={"Authorization": f"Bearer {followup_capability}"},
                    json=finding.model_dump(mode="json"),
                )
                if response.status_code == 401:
                    raise RuntimeError(
                        "The orchestrator rejected this session's temporary "
                        "authorization. Reopen the session from the panel to refresh it."
                    )
                response.raise_for_status()
            queued = response.json()
            return (
                f"Follow-up {queued['followup_id']} queued for {issue_key}; "
                "close the resumed session so the orchestrator can run its regression "
                "and fix gates."
            )

    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--issue-key", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--capability", required=True)
    parser.add_argument("--followup-endpoint")
    parser.add_argument("--followup-capability")
    arguments = parser.parse_args()
    _server(
        arguments.issue_key,
        arguments.endpoint,
        arguments.capability,
        arguments.followup_endpoint,
        arguments.followup_capability,
    ).run(transport="stdio")


if __name__ == "__main__":
    main()
