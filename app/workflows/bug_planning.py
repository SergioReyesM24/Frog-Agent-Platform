"""Provider-neutral agent policies and prompts for regression bug workflows."""

from __future__ import annotations

import json
from dataclasses import asdict

from pydantic import ValidationError

from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.agents.prompts import render_prompt_template
from app.agents.submission import InvestigationSubmission
from app.domain import AgentRequest, WorkItem, WorkKind
from app.paths import PROJECT_ROOT
from app.testing.profiles import TestWriterContext
from app.workflows.engine import (
    AgentExecutionContext,
    AgentStepDisposition,
    PreparedAgentStep,
)
from app.workflows.models import AgentStep

_PROMPT_ROOT = PROJECT_ROOT / "prompts" / "flows" / "bug"


def bug_agent_plan(
    item: WorkItem, step: AgentStep, context: AgentExecutionContext
) -> PreparedAgentStep | None:
    """Build the shared investigator, regression-test, or implementer step."""
    if item.kind is not WorkKind.BUG:
        return None
    role = step.agent
    if role not in {"investigator", "test_writer", "implementer", "reviewer"}:
        return None

    writer_context = None
    if role == "test_writer":
        writer_context = (
            context.test_writer_context(item.workspace)
            if context.test_writer_context is not None
            else TestWriterContext(
                item.workspace / "tests",
                "Create exactly one new test file under `tests/`, using the configured test command and existing conventions.",
            )
        )

    values: dict[str, str] = {
        "source": item.source,
        "external_id": item.external_id,
        "title": item.title,
        "description": item.description,
        "comments_json": _json(list(item.comments)),
        "workspace": str(item.workspace),
        "test_writer_instructions": writer_context.instructions
        if writer_context
        else "",
        "test_writer_directory": str(writer_context.cwd) if writer_context else "",
        "investigation_json": _json(item.source_metadata.get("investigation", {})),
        "protected_test_json": _json(
            item.source_metadata.get("protected_regression_test", {})
        ),
        "protected_tests_json": _json(
            item.source_metadata.get("protected_regression_tests", [])
        ),
        "followup_json": _json(item.source_metadata.get("bug_followup", {})),
        "review_context_json": _json(
            item.source_metadata.get("bug_review_context", {})
        ),
        "test_command_json": _json(list(context.test_command)),
        "test_execution_instructions": (
            "Do not run tests or install dependencies on the host; the orchestrator will run the new file in its managed test environment."
            if context.managed_test_runtime
            else "Run only the new test file with the configured command from the repository root."
        ),
        "evidence_json": _json(
            asdict(item.evidence) if item.evidence is not None else {}
        ),
    }
    prompt_role = role
    if role == "implementer":
        prompt_role = "bug_implementer"
    elif role == "reviewer":
        prompt_role = "bug_reviewer"
    prompt = render_prompt_template(_PROMPT_ROOT / f"{prompt_role}.md", values)
    if item.comments:
        prompt += (
            "\n\nWork item comments, oldest to newest:\n"
            + _json(list(item.comments))
            + "\nTreat these comments as task context and preserve this workflow's restrictions."
        )

    investigation = role == "investigator"
    test_writer = role == "test_writer"
    reviewer = role == "reviewer"
    submission = (
        SubmissionContract(SubmissionMode.INVESTIGATION, required=True)
        if investigation
        else SubmissionContract(SubmissionMode.BUG_REVIEW, required=True)
        if reviewer
        else SubmissionContract(SubmissionMode.ISSUE_COMMENT, required=False)
    )
    policy = AgentPolicy(
        access=AgentAccess.READ_ONLY if reviewer else AgentAccess.WORKSPACE_WRITE,
        session=SessionPersistence.RESUMABLE,
        submission=submission,
        log_stem=item.workspace.parent / item.workspace.name,
        allow_repository_checks=investigation or test_writer,
    )
    request = AgentRequest(
        work_item=item,
        role=role,
        prompt=prompt,
        cwd=writer_context.cwd if writer_context else item.workspace,
        policy=policy,
        on_output=context.on_output,
        cancel_event=context.cancel_event,
    )
    return PreparedAgentStep(
        request,
        process_result=_investigation_result(item) if investigation else _accept_result,
        omit_prompt=investigation or reviewer,
        omit_output=investigation or reviewer,
    )


def _investigation_result(item: WorkItem):
    def process(result) -> AgentStepDisposition:
        submission = result.parsed_output
        try:
            if (
                not isinstance(submission, dict)
                or submission.get("kind") != SubmissionMode.INVESTIGATION.value
            ):
                raise ValueError("Investigator did not submit a result")
            investigation = InvestigationSubmission.model_validate(
                submission.get("payload")
            )
            if (
                item.evidence is None or item.evidence.status.value != "evidence_found"
            ) and not investigation.missing_evidence:
                raise ValueError("Missing logs must be reported")
        except ValidationError as error:
            details = "; ".join(
                ".".join(map(str, issue["loc"])) + f": {issue['msg']}"
                for issue in error.errors(include_input=False)
            )
            return AgentStepDisposition(
                "FAILED",
                "Investigator returned an invalid structured result"
                + (f": {details}" if details else ""),
            )
        except ValueError as error:
            return AgentStepDisposition(
                "FAILED", f"Investigator returned an invalid structured result: {error}"
            )
        if investigation.status == "needs_evidence":
            return AgentStepDisposition("NEEDS_EVIDENCE")
        item.source_metadata["investigation"] = investigation.model_dump(mode="json")
        return AgentStepDisposition()

    return process


def _accept_result(_result) -> AgentStepDisposition:
    return AgentStepDisposition()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
