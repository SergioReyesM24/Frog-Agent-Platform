"""Execute validated workflows in order, independent of work-item sources.

Cancellation leaves the workflow INTERRUPTED and propagates to the caller.
User-requested cancellation also records the active step as INTERRUPTED.
Backend and runner exceptions become sanitized FAILED results so a run is not
left RUNNING after an operational error.
"""

import asyncio
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

from app.agents.backend import AgentBackend
from app.agents.policy import AgentPolicy
from app.agents.prompts import generic_agent_prompt
from app.domain import AgentRequest, AgentResult, RunIdentity, WorkItem
from app.runtime.process_runner import (
    ProcessCancelled,
    ProcessRequest,
    ProcessRunner,
    RunCancelled,
)
from app.runtime.redaction import redact_output
from app.storage.persistence import RunStore
from app.testing.profiles import RepositoryTestProfile, TestWriterContext
from app.workflows.models import AgentStep, CommandStep, Workflow

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StepExecutionResult:
    id: str
    type: str
    status: str
    exit_code: int | None
    backend: str | None
    duration_seconds: float
    started_at: str
    finished_at: str
    error: str | None = None


@dataclass(frozen=True)
class WorkflowExecutionResult:
    status: str
    failed_step: str | None
    step_results: list[StepExecutionResult]
    run_id: int
    error: str | None = None
    agent_results: dict[str, AgentResult] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentExecutionContext:
    cwd: Path
    on_output: Callable[[str, str], None]
    cancel_event: threading.Event | None
    test_command: tuple[str, ...]
    managed_test_runtime: bool
    test_writer_context: Callable[[Path], TestWriterContext] | None = None
    on_activity: Callable[[dict], None] | None = None


@dataclass(frozen=True)
class AgentStepDisposition:
    status: str = "SUCCESS"
    error: str | None = None


@dataclass(frozen=True)
class PreparedAgentStep:
    request: AgentRequest
    process_result: Callable[[AgentResult], AgentStepDisposition] = field(
        default_factory=lambda: lambda _result: AgentStepDisposition()
    )
    omit_prompt: bool = False
    omit_output: bool = False


AgentStepPlanner = Callable[
    [WorkItem, AgentStep, AgentExecutionContext], PreparedAgentStep
]


def generic_agent_plan(
    item: WorkItem, step: AgentStep, context: AgentExecutionContext
) -> PreparedAgentStep:
    """Prepare a neutral agent request for workflows without a domain planner."""
    request = AgentRequest(
        work_item=item,
        role=step.agent,
        prompt=generic_agent_prompt(item, step.agent, context.test_command),
        cwd=context.cwd,
        policy=AgentPolicy(),
        on_output=context.on_output,
        cancel_event=context.cancel_event,
        on_activity=context.on_activity,
    )
    return PreparedAgentStep(request)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExecutionMetadata(TypedDict, total=False):
    workflow_family: str | None
    parent_run_id: int | None
    group_id: str | None
    execution_kind: str | None


def _execution_metadata(work_item: WorkItem) -> ExecutionMetadata:
    """Pass only explicit grouping semantics through workflow persistence."""
    execution = work_item.source_metadata.get("execution", {})
    if not isinstance(execution, dict):
        return {}
    allowed = {
        "workflow_family",
        "parent_run_id",
        "group_id",
        "execution_kind",
    }
    metadata = {key: execution[key] for key in allowed if key in execution}
    for key in ("workflow_family", "group_id", "execution_kind"):
        value = metadata.get(key)
        if value is not None and not isinstance(value, str):
            raise TypeError(f"execution.{key} must be a string or None")
    parent_run_id = metadata.get("parent_run_id")
    if parent_run_id is not None and (
        isinstance(parent_run_id, bool) or not isinstance(parent_run_id, int)
    ):
        raise TypeError("execution.parent_run_id must be an integer or None")
    return cast(ExecutionMetadata, metadata)


class WorkflowEngine:
    """Run sequential steps; observer failures do not alter execution."""

    def __init__(
        self,
        runner: ProcessRunner,
        agents: Mapping[str, AgentBackend],
        store: RunStore,
        repository_commands: Mapping[str, list[str]],
        on_change: Callable[[dict], None] | None = None,
        command_env: dict[str, str] | None = None,
        cancel_event: threading.Event | None = None,
        agent_planner: AgentStepPlanner | None = None,
        repository_test_profile: RepositoryTestProfile | None = None,
        execution_id: str | None = None,
    ) -> None:
        self._runner = runner
        self._agents = agents
        self._store = store
        self._repository_commands = repository_commands
        self._on_change = on_change
        self._command_env = dict(command_env) if command_env is not None else None
        self._cancel_event = cancel_event
        self._repository_test_profile = repository_test_profile
        self._agent_planner = agent_planner or generic_agent_plan
        self._execution_id = execution_id

    def _emit(self, work_item_id: int, kind: str, **fields: object) -> None:
        event = {"kind": kind, "timestamp": _now(), **fields}
        self._store.record_event(work_item_id, kind, event)
        if self._on_change is not None:
            try:
                self._on_change(dict(event))
            except Exception:
                _logger.exception(
                    "Workflow change observer failed for run %s", event.get("run_id")
                )

    async def _run_agent(
        self,
        item: WorkItem,
        step: AgentStep,
        step_run_id: int,
        backend: AgentBackend,
        on_output: Callable[[str, str], None],
        *,
        run_id: int,
        work_item_id: int,
    ) -> tuple[AgentResult, PreparedAgentStep]:
        profile = self._repository_test_profile
        command = (
            profile.agent_test_command
            if profile is not None
            else tuple(self._repository_commands.get(item.repository, []))
        )
        context = AgentExecutionContext(
            cwd=item.workspace,
            on_output=on_output,
            cancel_event=self._cancel_event,
            test_command=tuple(command),
            managed_test_runtime=(
                profile.managed_test_runtime if profile is not None else False
            ),
            test_writer_context=(
                self._repository_test_profile.test_writer_context
                if self._repository_test_profile is not None
                else None
            ),
            on_activity=lambda activity: self._emit(work_item_id, "agent_activity", run_id=run_id,
                step_id=step.id, activity=activity),
        )
        prepared = self._agent_planner(item, step, context)
        started_at = _now()
        result: AgentResult | None = None
        try:
            execution = backend.execute(prepared.request)
            result = (
                await asyncio.wait_for(execution, step.timeout_seconds)
                if step.timeout_seconds is not None
                else await execution
            )
            if not isinstance(result, AgentResult):
                raise TypeError("Agent backend returned an invalid execution result")
            return result, prepared
        finally:
            self._store.record_agent_run(
                step_run_id,
                backend.name,
                step.agent,
                "[Agent prompt omitted]"
                if prepared.omit_prompt
                else prepared.request.prompt,
                (
                    ""
                    if prepared.omit_output
                    else result.raw_output
                    if result is not None
                    else ""
                ),
                result.parsed_output if result is not None else None,
                result.exit_code if result is not None else None,
                started_at,
                _now(),
                result.session_id if result is not None else None,
            )
            self._emit(
                work_item_id,
                "agent_finished",
                run_id=run_id,
                step_id=step.id,
                step_run_id=step_run_id,
                backend=backend.name,
            )

    _generic_agent_plan = staticmethod(generic_agent_plan)

    def _command_request(
        self,
        item: WorkItem,
        step: CommandStep,
        on_output: Callable[[str, str], None],
    ) -> ProcessRequest:
        if step.command == "repository_setup":
            raise ValueError("repository_setup is executed as a workflow operation")
        if step.command == "repository_tests":
            command = self._repository_commands.get(item.repository)
            if not command or not command[0]:
                raise ValueError("Repository test command is not configured")
            executable, *args = command
        else:
            assert step.executable is not None and step.args is not None
            executable, args = step.executable, step.args
        return ProcessRequest(
            executable=executable,
            args=list(args),
            cwd=item.workspace,
            timeout_seconds=step.timeout_seconds,
            env=self._command_env,
            on_output=on_output,
            cancel_event=self._cancel_event,
        )

    async def execute(
        self,
        work_item: WorkItem,
        workflow: Workflow,
        *,
        work_item_id: int | None = None,
        before_step: Callable[[WorkItem, AgentStep | CommandStep], str | None]
        | None = None,
    ) -> WorkflowExecutionResult:
        """Run a task execution, creating its durable identity when needed."""
        work_item_id = work_item_id or self._store.save_work_item(work_item)
        execution_id = self._execution_id
        owns_execution = execution_id is None
        if owns_execution:
            identity = RunIdentity(
                work_item.source, work_item.connection_id, work_item.external_id
            )
            execution_id = uuid4().hex
            self._store.create_task_execution(
                execution_id,
                identity,
                self._store.next_task_execution_attempt(identity),
                work_item.source_revision or work_item.branch or "unknown",
                {
                    "workflow_name": workflow.name,
                    "execution_kind": _execution_metadata(work_item).get("execution_kind"),
                },
                work_item_db_id=work_item_id,
            )
            self._store.update_task_execution(execution_id, "RUNNING")
        try:
            result = await self._execute(
                work_item,
                workflow,
                work_item_id=work_item_id,
                before_step=before_step,
                execution_id=execution_id,
            )
        except BaseException as error:
            if owns_execution and execution_id is not None:
                status = "CANCELLED" if isinstance(error, ProcessCancelled) else "FAILED"
                self._store.finish_task_execution(execution_id, status, str(error))
            raise
        if owns_execution and execution_id is not None:
            terminal_status = result.status
            if terminal_status not in {"SUCCESS", "FAILED"}:
                terminal_status = "FAILED"
            self._store.finish_task_execution(execution_id, terminal_status, result.error)
        return result

    async def _execute(
        self,
        work_item: WorkItem,
        workflow: Workflow,
        *,
        work_item_id: int,
        before_step: Callable[[WorkItem, AgentStep | CommandStep], str | None]
        | None,
        execution_id: str | None,
    ) -> WorkflowExecutionResult:
        """Return a workflow result; persist and re-raise external cancellation."""
        execution = _execution_metadata(work_item)
        run_id = self._store.start_workflow(
            work_item_id,
            workflow.name,
            execution_id=execution_id,
            **execution,
        )
        if work_item.evidence is not None:
            self._store.record_evidence(work_item_id, work_item.evidence)
        self._emit(
            work_item_id,
            "workflow_started",
            run_id=run_id,
            status="RUNNING",
            workflow=workflow.name,
            source=work_item.source,
            connection_id=work_item.connection_id,
            external_id=work_item.external_id,
            **execution,
        )
        step_results: list[StepExecutionResult] = []
        agent_results: dict[str, AgentResult] = {}
        failed_step: str | None = None
        error: str | None = None
        needs_evidence = False

        for step in workflow.steps:
            if before_step is not None:
                try:
                    rejection = before_step(work_item, step)
                except ProcessCancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - persist guard failures in the run
                    failed_step = step.id
                    error = f"Step precondition failed ({type(exc).__name__})"
                    break
                if rejection is not None:
                    failed_step, error = step.id, rejection
                    break
            backend = (
                self._agents.get(step.agent) if isinstance(step, AgentStep) else None
            )
            backend_name = backend.name if backend is not None else None
            step_run_id = self._store.start_step(run_id, step.id, step.type)
            started_at = _now()
            started = time.monotonic()
            self._emit(
                work_item_id,
                "step_started",
                run_id=run_id,
                step_id=step.id,
                type=step.type,
                role=step.agent if isinstance(step, AgentStep) else None,
                backend=backend_name,
                status="RUNNING",
            )
            exit_code: int | None = None
            stdout = ""
            stderr = ""
            captured: dict[str, list[str]] = {"stdout": [], "stderr": []}

            def capture_output(
                stream: str,
                output: str,
                *,
                captured_streams: dict[str, list[str]] = captured,
                current_step_run_id: int = step_run_id,
            ) -> None:
                captured_streams[stream].append(output)
                self._store.append_step_output(current_step_run_id, stream, output)

            timed_out = False
            step_error: str | None = None
            try:
                if self._cancel_event is not None and self._cancel_event.is_set():
                    raise RunCancelled("Work item cancelled")
                if isinstance(step, AgentStep):
                    if backend is None:
                        raise ValueError("Agent role is not configured")
                    agent_result, prepared_agent_step = await self._run_agent(
                        work_item, step, step_run_id, backend, capture_output,
                        run_id=run_id, work_item_id=work_item_id,
                    )
                    agent_results[step.id] = agent_result
                    exit_code = agent_result.exit_code
                    stdout, stderr = agent_result.stdout, agent_result.stderr
                    success = agent_result.success and exit_code == 0
                    if not success:
                        step_error = agent_result.error or (
                            f"Agent backend reported failure (exit {exit_code})"
                        )
                    else:
                        disposition = prepared_agent_step.process_result(agent_result)
                        if disposition.status == "NEEDS_EVIDENCE":
                            needs_evidence = True
                        elif disposition.status == "FAILED":
                            success = False
                            step_error = (
                                disposition.error or "Agent result was rejected"
                            )
                        elif disposition.status != "SUCCESS":
                            raise ValueError(
                                "Agent planner returned an unknown disposition"
                            )
                else:
                    if step.command == "repository_setup":
                        if self._repository_test_profile is not None:
                            process_result = (
                                await self._repository_test_profile.prepare(
                                    work_item.workspace,
                                    timeout_seconds=step.timeout_seconds,
                                    cancel_event=self._cancel_event,
                                    on_output=capture_output,
                                )
                            )
                        else:
                            raise ValueError(
                                "Local repository setup requires an explicit test profile"
                            )
                    elif (
                        step.command == "repository_tests"
                        and self._repository_test_profile is not None
                    ):
                        with tempfile.TemporaryDirectory(
                            prefix="frog-workflow-tests-"
                        ) as directory:
                            report_path = Path(directory) / "results.xml"
                            process_result = (
                                await self._repository_test_profile.validate_repository(
                                    work_item.workspace,
                                    report_path,
                                    timeout_seconds=step.timeout_seconds,
                                    cancel_event=self._cancel_event,
                                    on_output=capture_output,
                                )
                            )
                    else:
                        process_result = await self._runner.run(
                            self._command_request(work_item, step, capture_output)
                        )
                    exit_code = process_result.exit_code
                    stdout, stderr = process_result.stdout, process_result.stderr
                    timed_out = process_result.timed_out
                    success = exit_code == 0 and not timed_out
                    if timed_out:
                        step_error = "Command timed out"
                    elif not success:
                        step_error = f"Command exited with code {exit_code}"
                if self._cancel_event is not None and self._cancel_event.is_set():
                    raise RunCancelled("Work item cancelled")
                status = (
                    "NEEDS_EVIDENCE"
                    if success and needs_evidence
                    else "SUCCESS"
                    if success
                    else "FAILED"
                )
            except (ProcessCancelled, asyncio.CancelledError) as cancellation_error:
                self._store.finish_step(
                    step_run_id,
                    "INTERRUPTED"
                    if isinstance(cancellation_error, RunCancelled)
                    else "FAILED",
                    stdout="".join(captured["stdout"]),
                    stderr="".join(captured["stderr"]),
                )
                self._emit(
                    work_item_id,
                    "step_finished",
                    run_id=run_id,
                    step_id=step.id,
                    type=step.type,
                    backend=backend_name,
                    status="INTERRUPTED",
                    exit_code=None,
                    duration_seconds=time.monotonic() - started,
                    started_at=started_at,
                )
                self._store.finish_workflow(run_id, "INTERRUPTED")
                self._emit(
                    work_item_id,
                    "workflow_finished",
                    run_id=run_id,
                    status="INTERRUPTED",
                    failed_step=step.id,
                )
                raise
            except Exception as exc:
                stdout = "".join(captured["stdout"])
                stderr = "".join(captured["stderr"])
                status = "FAILED"
                step_error = (
                    f"{step.type.capitalize()} timed out"
                    if isinstance(exc, TimeoutError)
                    else f"{step.type} step failed ({type(exc).__name__})"
                )
                _logger.exception(
                    "%s",
                    redact_output(
                        f"Workflow run {run_id} step {step.id}: {step_error}"
                    ),
                    exc_info=False,
                )

            self._store.finish_step(step_run_id, status, exit_code, stdout, stderr)
            step_result = StepExecutionResult(
                id=step.id,
                type=step.type,
                status=status,
                exit_code=exit_code,
                backend=backend_name,
                duration_seconds=time.monotonic() - started,
                started_at=started_at,
                finished_at=_now(),
                error=step_error,
            )
            step_results.append(step_result)
            self._emit(
                work_item_id,
                "step_finished",
                run_id=run_id,
                step_id=step.id,
                type=step.type,
                backend=backend_name,
                status=status,
                exit_code=exit_code,
                duration_seconds=step_result.duration_seconds,
                started_at=started_at,
                error=step_error,
            )
            if status in {"FAILED", "NEEDS_EVIDENCE"}:
                failed_step, error = step.id, step_error
                break

        workflow_status = (
            "NEEDS_EVIDENCE"
            if needs_evidence
            else "FAILED"
            if failed_step is not None
            else "SUCCESS"
        )
        self._store.finish_workflow(run_id, workflow_status)
        self._emit(
            work_item_id,
            "workflow_finished",
            run_id=run_id,
            status=workflow_status,
            failed_step=failed_step,
            error=error,
        )
        return WorkflowExecutionResult(
            workflow_status, failed_step, step_results, run_id, error, agent_results
        )
