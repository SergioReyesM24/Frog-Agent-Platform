"""Local stdio MCP server for staging agent-authored comments."""

import argparse
import json
import threading
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from app.agents.submission import (
    BugReviewSubmission,
    InvestigationSubmission,
    IssueCommentSubmission,
    PrFixSubmission,
    ReviewSubmission,
)

# The handoff stages agent output; only the orchestrator publishes it externally.
_STAGED_SUBMISSION_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    openWorldHint=False,
)


def _record_submission(
    result_file: Path,
    mode: str,
    payload: dict[str, Any],
    lock: threading.Lock,
) -> str:
    with lock:
        state: dict[str, Any] = (
            json.loads(result_file.read_text(encoding="utf-8"))
            if result_file.exists()
            else {"mode": mode, "calls": 0, "payload": None, "error": None}
        )
        if state.get("mode") != mode:
            raise ValueError("MCP submission mode changed during execution")
        state["calls"] += 1
        if state["calls"] == 1:
            state["payload"] = payload
            message = (
                "Propuesta recibida. Finaliza la ejecución sin repetir la llamada."
            )
        else:
            state["error"] = "The submission tool may only be called once"
            message = state["error"]

        temporary_file = result_file.with_suffix(".tmp")
        temporary_file.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )
        temporary_file.replace(result_file)
        if state["calls"] > 1:
            raise ValueError(message)
        return message


def _server(
    mode: Literal["review", "bug_review", "issue_comment", "investigation", "pr_fix"],
    result_file: Path,
) -> FastMCP:
    server = FastMCP("orchestrator_submission")
    lock = threading.Lock()

    if mode == "pr_fix":

        @server.tool(
            description="Stage exactly one result for the requested PR finding correction.",
            annotations=_STAGED_SUBMISSION_ANNOTATIONS,
        )
        def submit_pr_fix(submission: PrFixSubmission) -> str:
            return _record_submission(
                result_file, mode, submission.model_dump(mode="json"), lock
            )

    elif mode == "review":

        @server.tool(
            description=(
                "Submit exactly one validated review for the current pull request. "
                "This stages the review; the orchestrator publishes it after the agent succeeds."
            ),
            annotations=_STAGED_SUBMISSION_ANNOTATIONS,
        )
        def submit_review(submission: ReviewSubmission) -> str:
            return _record_submission(
                result_file,
                mode,
                submission.model_dump(mode="json"),
                lock,
            )

    elif mode == "bug_review":

        @server.tool(
            description=(
                "Submit exactly one structured review of a verified bug fix. "
                "Choose needs_changes when the implementation should not be delivered."
            ),
            annotations=_STAGED_SUBMISSION_ANNOTATIONS,
        )
        def submit_bug_review(submission: BugReviewSubmission) -> str:
            return _record_submission(
                result_file,
                mode,
                submission.model_dump(mode="json"),
                lock,
            )

    elif mode == "investigation":

        @server.tool(
            description=(
                "Submit exactly one structured investigation for the current bug. "
                "Use needs_evidence when a hypothesis cannot be justified."
            ),
            annotations=_STAGED_SUBMISSION_ANNOTATIONS,
        )
        def submit_investigation(submission: InvestigationSubmission) -> str:
            return _record_submission(
                result_file,
                mode,
                submission.model_dump(mode="json"),
                lock,
            )

    else:

        @server.tool(
            description=(
                "Stage a comment for the current work item when the task explicitly "
                "requests one. The orchestrator publishes it only after the workflow succeeds."
            ),
            annotations=_STAGED_SUBMISSION_ANNOTATIONS,
        )
        def submit_issue_comment(body: str) -> str:
            comment = IssueCommentSubmission(body=body)
            return _record_submission(
                result_file,
                mode,
                comment.model_dump(mode="json"),
                lock,
            )

    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("review", "bug_review", "issue_comment", "investigation", "pr_fix"),
        required=True,
    )
    parser.add_argument("--result-file", type=Path, required=True)
    arguments = parser.parse_args()
    _server(arguments.mode, arguments.result_file).run(transport="stdio")


if __name__ == "__main__":
    main()
