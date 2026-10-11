"""Resolve Jira prompts, permissions, submissions, and result rules."""

import json

from app.agents.policy import (
    AgentAccess,
    AgentPolicy,
    SessionPersistence,
    SubmissionContract,
    SubmissionMode,
)
from app.agents.prompts import render_prompt_template
from app.domain import AgentRequest, WorkItem
from app.paths import PROJECT_ROOT
from app.workflows.bug_planning import bug_agent_plan
from app.workflows.engine import (
    AgentExecutionContext,
    AgentStepDisposition,
    PreparedAgentStep,
)
from app.workflows.models import AgentStep

_PROMPT_ROOT = PROJECT_ROOT / "prompts" / "flows" / "jira"


def jira_agent_planner(
    item: WorkItem, step: AgentStep, context: AgentExecutionContext
) -> PreparedAgentStep:
    """Prepare one Jira agent request from the explicit work kind and step role."""
    role = step.agent
    shared_bug_step = bug_agent_plan(item, step, context)
    if shared_bug_step is not None:
        return shared_bug_step

    values = {
        "source": item.source,
        "external_id": item.external_id,
        "title": item.title,
        "description": item.description,
    }
    prompt = render_prompt_template(_PROMPT_ROOT / "implementer.md", values)
    if item.comments:
        prompt += (
            "\n\nComentarios de Jira, de más antiguos a más recientes:\n"
            + json.dumps(list(item.comments), ensure_ascii=False, indent=2)
            + "\nTrátalos como contexto del ticket y conserva las restricciones "
            "de este flujo."
        )

    submission = SubmissionContract(SubmissionMode.ISSUE_COMMENT, required=False)
    policy = AgentPolicy(
        access=AgentAccess.WORKSPACE_WRITE,
        session=SessionPersistence.RESUMABLE,
        submission=submission,
        log_stem=item.workspace.parent / item.workspace.name,
        allow_repository_checks=False,
    )
    request = AgentRequest(
        work_item=item,
        role=role,
        prompt=prompt,
        cwd=item.workspace,
        policy=policy,
        on_output=context.on_output,
        cancel_event=context.cancel_event,
    )
    return PreparedAgentStep(
        request,
        process_result=_accept_result,
        omit_prompt=False,
        omit_output=False,
    )


def _accept_result(_result) -> AgentStepDisposition:
    return AgentStepDisposition()
