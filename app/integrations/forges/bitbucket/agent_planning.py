"""Resolve Bitbucket PR prompts and agent execution policy."""

import json

from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.agents.prompts import render_prompt_template
from app.domain import AgentRequest, WorkItem, WorkKind
from app.paths import PROJECT_ROOT
from app.reviews.execution import review_agent_planner
from app.workflows.engine import (
    AgentExecutionContext,
    AgentStepDisposition,
    PreparedAgentStep,
)
from app.workflows.models import AgentStep

_PROMPT_ROOT = (
    PROJECT_ROOT / "prompts" / "flows" / "bitbucket_pr"
)


def bitbucket_agent_planner(
    item: WorkItem, step: AgentStep, context: AgentExecutionContext
) -> PreparedAgentStep:
    """Prepare a PR review or fix request using its explicit functional kind."""
    if item.kind is WorkKind.CODE_REVIEW and step.agent == "reviewer":
        return review_agent_planner(item, step, context)
    if item.kind is WorkKind.CODE_FIX and step.agent == "implementer":
        prompt_role = "implementer"
        values = {
            "fix_context_json": _json(item.source_metadata["fix_context"]),
        }
        policy = AgentPolicy(
            access=AgentAccess.WORKSPACE_WRITE,
            session=SessionPersistence.TRANSIENT,
            submission=SubmissionContract(SubmissionMode.PR_FIX, required=True),
            log_stem=item.workspace / item.workspace.name,
        )
    else:
        raise ValueError(
            f"No Bitbucket planner is defined for {item.kind.value}/{step.agent}"
        )

    request = AgentRequest(
        work_item=item,
        role=step.agent,
        prompt=render_prompt_template(_PROMPT_ROOT / f"{prompt_role}.md", values),
        cwd=context.cwd,
        policy=policy,
        on_output=context.on_output,
        cancel_event=context.cancel_event,
    )
    return PreparedAgentStep(request, process_result=_accept_result)


def _accept_result(_result) -> AgentStepDisposition:
    return AgentStepDisposition()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
