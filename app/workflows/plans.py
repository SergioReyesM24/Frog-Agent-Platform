"""Shared semantic plans for workflows that repair reported bugs."""

from dataclasses import dataclass
from typing import TypeAlias

from app.domain import WorkKind
from app.repositories.git.workspace import GitError
from app.workflows.models import AgentStep, CommandStep, Workflow


@dataclass(frozen=True)
class InvestigationOnly:
    investigator_step: AgentStep


@dataclass(frozen=True)
class RegressionBug:
    investigator_step: AgentStep
    test_writer_step: AgentStep
    implementer_step: AgentStep


BugExecutionPlan: TypeAlias = InvestigationOnly | RegressionBug


def bug_execution_plan(
    kind: WorkKind, workflow: Workflow
) -> BugExecutionPlan | None:
    """Recognize the supported investigation and RED/GREEN bug workflows."""
    if kind is not WorkKind.BUG:
        return None
    steps = workflow.steps
    agents = [step for step in steps if isinstance(step, AgentStep)]
    if (
        len(steps) == 1
        and isinstance(steps[0], AgentStep)
        and steps[0].agent == "investigator"
    ):
        return InvestigationOnly(steps[0])

    if not ({step.agent for step in agents} & {"test_writer", "implementer"}):
        return None
    if (
        len(steps) == 4
        and isinstance(steps[0], CommandStep)
        and steps[0].command == "repository_setup"
        and len(agents) == 3
        and [step.agent for step in agents]
        == ["investigator", "test_writer", "implementer"]
        and steps[1:] == agents
    ):
        return RegressionBug(*agents)
    raise GitError(
        "workflow",
        "Bug workflows that use TestWriter or Implementer must contain repository_setup, "
        "Investigator, TestWriter, and Implementer in that order",
    )
