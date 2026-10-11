"""Workflow schema and YAML loading, independent of repository execution.

Execution contract: ``command: repository_tests`` means the selected
repository's ``test_command`` argv (including its configured fallback),
resolved when the step runs in that repository's workspace. The loader does
not read repository configuration or expand this reference. Alternatively,
``executable`` and ``args`` supply an explicit argv without shell parsing.
"""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

_Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
_NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]


class WorkflowValidationError(ValueError):
    """The workflow file could not be parsed or validated."""


class TimeLimitedStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    timeout_minutes: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @property
    def timeout_seconds(self) -> float | None:
        return self.timeout_minutes * 60 if self.timeout_minutes is not None else None


class AgentStep(TimeLimitedStep):
    id: _Identifier
    type: Literal["agent"]
    agent: _Identifier


class CommandStep(TimeLimitedStep):
    id: _Identifier
    type: Literal["command"]
    executable: _NonBlank | None = None
    args: list[_NonBlank] | None = None
    command: Literal["repository_setup", "repository_tests"] | None = None

    @model_validator(mode="after")
    def validate_command(self) -> "CommandStep":
        if self.command is not None:
            if self.executable is not None or self.args is not None:
                raise ValueError("command reference cannot include executable or args")
        elif self.executable is None or self.args is None:
            raise ValueError(
                "command step requires executable and args, or command: "
                "repository_setup or repository_tests"
            )
        return self


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: _Identifier
    steps: list[Annotated[AgentStep | CommandStep, Field(discriminator="type")]] = (
        Field(min_length=1)
    )

    @model_validator(mode="after")
    def validate_step_ids(self) -> "Workflow":
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise ValueError(f"Duplicate step id: {step.id}")
            seen.add(step.id)
        return self


class WorkflowLoader:
    @staticmethod
    def load(path: Path) -> Workflow:
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise WorkflowValidationError(
                f"Cannot read workflow {path}: {exc}"
            ) from exc
        try:
            document = yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise WorkflowValidationError(f"Invalid YAML in {path}: {exc}") from exc
        try:
            return Workflow.model_validate(document)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(map(str, error['loc'])) or 'workflow'}: {error['msg']}"
                for error in exc.errors()
            )
            raise WorkflowValidationError(
                f"Invalid workflow {path}: {details}"
            ) from exc
