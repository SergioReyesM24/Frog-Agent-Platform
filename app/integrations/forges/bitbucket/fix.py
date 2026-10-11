"""Correct one explicitly requested PR finding and deliver a validated commit."""

import asyncio
import logging
import os
import threading
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.agents.backend import AgentBackend, configured_agents
from app.agents.submission import PrFixSubmission
from app.configuration import load_configuration
from app.domain import WorkItem, WorkKind
from app.integrations.forges.bitbucket.agent_planning import bitbucket_agent_planner
from app.integrations.forges.bitbucket.client import (
    BitbucketClient,
    PullRequestContext,
    comment_text,
    fix_request_marker,
)
from app.integrations.forges.bitbucket.fix_requests import BitbucketFixRequests
from app.integrations.forges.bitbucket.workspace import BitbucketWorkspace
from app.paths import PROJECT_ROOT
from app.repositories.catalog import default_python_test_command
from app.repositories.runtime import create_repository_runtime
from app.run_registry import RunRegistry
from app.runtime.environment import (
    repository_command_environment,
    repository_setup_environment,
)
from app.runtime.process_runner import ProcessCancelled, ProcessRunner, RunCancelled
from app.storage.persistence import RunStore
from app.testing.configuration import create_repository_test_profile
from app.workflows.engine import WorkflowEngine
from app.workflows.models import CommandStep, Workflow, WorkflowLoader


class BitbucketFixProcessor:
    # One implementation pass plus two bounded repairs for failing tests.
    MAX_VALIDATION_FIX_ATTEMPTS = 3

    def __init__(
        self,
        client: BitbucketClient,
        workspace: BitbucketWorkspace,
        config_path: Path,
        store: RunStore,
        registry: RunRegistry,
        backends: dict[str, AgentBackend],
        cancellation: threading.Event | None = None,
        *,
        environment: Mapping[str, str] | None = None,
    ):
        self.client = client
        self.workspace = workspace
        self.store = store
        self.fix_requests = BitbucketFixRequests(store, client.base_url)
        self.registry = registry
        self.cancellation = cancellation
        self.environment = dict(os.environ if environment is None else environment)
        self.config = load_configuration(config_path)
        settings = self.config.get("agents", {})
        self.agents = configured_agents(
            {"implementer": settings.get("implementer", {"backend": "codex_cli"})},
            backends,
        )

    async def __call__(
        self, context: PullRequestContext, request: dict[str, Any]
    ) -> None:
        await asyncio.to_thread(self._run, context, request)

    def _run(self, context: PullRequestContext, request: dict[str, Any]) -> None:
        key = context.ref.external_id
        comment_id = request["comment_id"]
        if request["status"] == "RESULT_READY":
            # Retrying a comment delivery is not a new correction execution.
            # Leave it pending on API failure, without restarting the agent or
            # adding another misleading SUCCESS/FAILED run to the dashboard.
            context = self.client.pull_request_context(context.ref)
            self._reply(context, request, request["result"])
            self.fix_requests.update_pr_fix(key, comment_id, "DONE")
            return
        self.registry.start(
            key, source="bitbucket_pr", connection_id=self.client.base_url
        )
        cancel = self.registry.cancellation_event(
            key, source="bitbucket_pr", connection_id=self.client.base_url
        )
        try:
            if self.cancellation and self.cancellation.is_set():
                raise ProcessCancelled("Server stopped during correction")
            context = self.client.pull_request_context(context.ref)
            if context.details.get("state") != "OPEN":
                raise ValueError("La PR ya no está abierta.")
            if request["status"] == "COMMITTED":
                self._push(context, request)
            elif request["status"] != "RESULT_READY":
                self._correct(context, request, cancel)
            if cancel is not None and cancel.is_set():
                raise RunCancelled("Correction cancelled")
            # Reload the durable result, including a commit published before a
            # crash or a failed comment request. Never run the agent again then.
            ready = next(
                job
                for job in self.fix_requests.pending_pr_fixes(key)
                if job["comment_id"] == comment_id
            )
            self._reply(context, ready, ready["result"])
            self.fix_requests.update_pr_fix(key, comment_id, "DONE")
            outcome = ready["delivery"].get("outcome", "SUCCESS")
            self.registry.finish(
                key,
                outcome,
                ready["result"] if outcome == "FAILED" else None,
                source="bitbucket_pr",
                connection_id=self.client.base_url,
            )
        except (RunCancelled, ProcessCancelled):
            self.registry.finish(
                key,
                "CANCELLED",
                "Correction cancelled",
                source="bitbucket_pr",
                connection_id=self.client.base_url,
            )
            raise
        except Exception as error:
            logging.getLogger(__name__).exception("PR correction failed for %s", key)
            try:
                self._reply(
                    context,
                    request,
                    "La corrección no ha terminado. "
                    + str(error).replace(self.client.credentials.token, "[redacted]")
                    + "\n\nEl orquestador reintentará la entrega en la siguiente consulta.",
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "Could not publish correction failure"
                )
            self.registry.finish(
                key,
                "FAILED",
                str(error).replace(self.client.credentials.token, "[redacted]"),
                source="bitbucket_pr",
                connection_id=self.client.base_url,
            )
            raise
        finally:
            self.workspace.remove(context.ref)

    def _correct(
        self,
        context: PullRequestContext,
        request: dict[str, Any],
        cancel: threading.Event | None,
    ) -> None:
        key = context.ref.external_id
        comment_id = request["comment_id"]
        try:
            current = next(
                (c for c in context.thread_comments if c["id"] == comment_id), None
            )
            if current is None or fix_request_marker(current) != fix_request_marker(
                request["comment"]
            ):
                raise ValueError("La propuesta ya no está disponible o ha cambiado.")
            worktree, _ = self.workspace.prepare(context)
            head = context.details["fromRef"]["latestCommit"]
            source_ref = deepcopy(context.details["fromRef"])
            execution_id = uuid4().hex
            item = WorkItem(
                source="bitbucket_pr",
                connection_id=self.client.base_url,
                external_id=key,
                type="code_fix",
                kind=WorkKind.CODE_FIX,
                state="open",
                title=f"Apply finding {comment_id}",
                description=comment_text(current),
                repository=context.ref.repository_slug,
                branch=context.details["fromRef"]["id"],
                workspace=worktree,
                source_revision=head,
                source_metadata={
                    "fix_execution_id": execution_id,
                    "execution": {
                        "workflow_family": "pr-fix",
                        "group_id": execution_id,
                        "execution_kind": "code_fix",
                    },
                    "fix_context": {
                        "url": context.ref.url,
                        "head_sha": head,
                        "comment_id": comment_id,
                        "finding": comment_text(current),
                    },
                },
            )
            runner = ProcessRunner(cancel_event=self.cancellation)
            command_environment = repository_command_environment(self.environment)
            repository_runtime = create_repository_runtime(
                self.config, item.repository, worktree, runner, self.environment
            )
            test_command = self.config.get(
                "test_command", default_python_test_command()
            )
            setup_environment = repository_setup_environment(self.environment)
            test_profile = create_repository_test_profile(
                self.config,
                item.repository,
                runner,
                command_environment,
                setup_environment,
                configured_command=test_command,
                repository_runtime=repository_runtime,
            )
            engine = WorkflowEngine(
                runner,
                self.agents,
                self.store,
                {
                    item.repository: self.config.get(
                        "test_command", default_python_test_command()
                    )
                },
                command_env=command_environment,
                cancel_event=cancel,
                agent_planner=bitbucket_agent_planner,
                repository_test_profile=test_profile,
                on_change=lambda change: self.registry.workflow_event(
                    key,
                    change,
                    source="bitbucket_pr",
                    connection_id=self.client.base_url,
                ),
            )
            workflow = WorkflowLoader.load(
                PROJECT_ROOT / "workflows" / "pr-fix.yaml"
            )
            validation = Workflow(
                name="pr-fix-validation",
                steps=[
                    CommandStep(
                        id="setup",
                        type="command",
                        command="repository_setup",
                        timeout_minutes=10,
                    ),
                    CommandStep(
                        id="tests",
                        type="command",
                        command="repository_tests",
                        timeout_minutes=10,
                    ),
                ],
            )
            fix_context = item.source_metadata["fix_context"]
            work_item_id = self.store.save_work_item(item)
            fix_summary = ""
            validation_warning: str | None = None
            retry_context: dict[str, Any] | None = None
            for attempt in range(1, self.MAX_VALIDATION_FIX_ATTEMPTS + 1):
                if attempt > 1:
                    assert retry_context is not None
                    fix_context["validation_retry"] = retry_context
                implementation = Workflow(
                    name=f"bitbucket-pr-fix-attempt-{attempt}",
                    steps=workflow.steps,
                )
                result = asyncio.run(
                    engine.execute(item, implementation, work_item_id=work_item_id)
                )
                if result.status != "SUCCESS":
                    raise ValueError(
                        f"No se pudo completar la corrección: {result.error}"
                    )
                if "parent_run_id" not in item.source_metadata["execution"]:
                    item.source_metadata["execution"]["parent_run_id"] = result.run_id
                agent_result = next(iter(result.agent_results.values()), None)
                if agent_result is None:
                    raise ValueError("La corrección no entregó un resultado de agente.")
                submission = agent_result.parsed_output
                if (
                    not isinstance(submission, dict)
                    or submission.get("kind") != "pr_fix"
                ):
                    raise ValueError(
                        "El agente no entregó un resultado de corrección válido."
                    )
                fix = PrFixSubmission.model_validate(submission["payload"])
                fix_summary = fix.summary
                files = self.workspace.changed_files(worktree, head)
                if fix.status == "tests_unrelated":
                    if retry_context is None:
                        raise ValueError(
                            "El agente clasific\u00f3 tests como ajenos sin recibir un fallo de validaci\u00f3n."
                        )
                    if not files:
                        raise ValueError(
                            "El agente clasific\u00f3 tests como ajenos, pero no hay cambios de la mejora que se puedan publicar."
                        )
                    validation_warning = fix.summary
                    break
                if fix.status != "fixed":
                    if attempt > 1:
                        explanation = (
                            "El agente indicó que no puede corregir los tests"
                            if fix.status == "cannot_fix"
                            else "El agente no confirmó una corrección para los tests"
                        )
                        self._finish_unfixed_request(
                            key,
                            comment_id,
                            f"No se aplicó la mejora. {explanation}: {fix.summary}",
                        )
                        return
                    if files:
                        raise ValueError(
                            "El agente modificó archivos sin confirmar la corrección."
                        )
                    self.fix_requests.update_pr_fix(
                        key,
                        comment_id,
                        "RESULT_READY",
                        result=fix.summary,
                        retryable=fix.status == "cannot_fix",
                        delivery={
                            "outcome": "FAILED"
                            if fix.status == "cannot_fix"
                            else "SUCCESS"
                        },
                    )
                    return
                if not files:
                    raise ValueError(
                        "El agente indicó una corrección sin cambios verificables."
                    )

                verified = asyncio.run(
                    engine.execute(item, validation, work_item_id=work_item_id)
                )
                if verified.status == "SUCCESS":
                    break
                if not self._is_test_command_failure(verified):
                    raise ValueError(
                        "La preparación o ejecución de la validación falló; "
                        f"no se publicó ningún commit: {verified.error}"
                    )
                if attempt == self.MAX_VALIDATION_FIX_ATTEMPTS:
                    raise ValueError(
                        "Los tests siguen fallando después de "
                        f"{self.MAX_VALIDATION_FIX_ATTEMPTS} intentos; "
                        f"no se publicó ningún commit: {verified.error}"
                    )
                next_retry_context = self._validation_retry_context(
                    verified, fix_summary
                )
                retry_context = next_retry_context
            files = self.workspace.changed_files(worktree, head)
            if (cancel and cancel.is_set()) or (
                self.cancellation and self.cancellation.is_set()
            ):
                raise RunCancelled("Correction cancelled")
            sha = self.workspace.commit_fix(worktree, context, comment_id, files)
            delivery = {
                "sha": sha,
                "fromRef": source_ref,
                "summary": fix.summary,
            }
            if validation_warning:
                delivery["validation_warning"] = validation_warning
            self.fix_requests.update_pr_fix(
                key, comment_id, "COMMITTED", delivery=delivery
            )
            request.update(status="COMMITTED", delivery=delivery)
        except (RunCancelled, ProcessCancelled):
            raise
        except Exception as error:
            logging.getLogger(__name__).exception(
                "Could not correct PR finding %s", comment_id
            )
            self.fix_requests.update_pr_fix(
                key,
                comment_id,
                "RESULT_READY",
                delivery={"outcome": "FAILED"},
                retryable=True,
                result="No se aplicó la mejora. "
                + str(error).replace(self.client.credentials.token, "[redacted]"),
            )
            return
        self._push(context, request)

    def _is_test_command_failure(self, result: Any) -> bool:
        if result.status == "SUCCESS" or result.failed_step != "tests":
            return False
        failed = next(
            (step for step in result.step_results if step.id == "tests"), None
        )
        # A missing executable or timeout is an orchestration problem, not a
        # test assertion for the implementation agent to repair.
        return bool(
            failed
            and failed.error
            and failed.error.startswith("Command exited with code ")
        )

    def _validation_retry_context(
        self, result: Any, previous_summary: str
    ) -> dict[str, Any]:
        logs = self.store.get_run_logs(result.run_id)
        test_log = next((log for log in logs if log["step_id"] == "tests"), {})

        def tail(value: str | None) -> str:
            if not value:
                return ""
            value = value.replace(self.client.credentials.token, "[redacted]")
            value = value.replace(self.client.credentials.username, "[redacted]")
            return value[-8000:]

        failed = next(
            (step for step in result.step_results if step.id == "tests"), None
        )
        output = "\n".join(
            value for value in (test_log.get("stdout"), test_log.get("stderr")) if value
        )
        diagnostics = tail(output)
        failure_signature = sorted(
            {
                line.strip()
                for line in diagnostics.splitlines()
                if line.lstrip().startswith(("FAILED ", "ERROR ", "E "))
            }
        )
        return {
            "previous_attempt_summary": previous_summary,
            "failed_step": "tests",
            "exit_code": failed.exit_code if failed else None,
            "error": result.error,
            "failure_signature": failure_signature,
            "stdout_tail": tail(test_log.get("stdout")),
            "stderr_tail": tail(test_log.get("stderr")),
        }

    def _finish_unfixed_request(self, key: str, comment_id: int, result: str) -> None:
        self.fix_requests.update_pr_fix(
            key,
            comment_id,
            "RESULT_READY",
            result=result,
            delivery={"outcome": "FAILED"},
            retryable=True,
        )

    def _push(self, context: PullRequestContext, request: dict[str, Any]) -> None:
        if self.cancellation and self.cancellation.is_set():
            raise ProcessCancelled("Server stopped before publication")
        context = self.client.pull_request_context(context.ref)
        delivery = request["delivery"]
        # Always target the original source repository and branch. A retargeted
        # PR must not redirect a previously prepared commit elsewhere.
        if context.details.get("state") != "OPEN":
            raise ValueError("La PR ya no está abierta.")
        if (
            context.details["fromRef"]["id"] != delivery["fromRef"]["id"]
            or context.details["fromRef"]["repository"]["id"]
            != delivery["fromRef"]["repository"]["id"]
        ):
            raise ValueError(
                "La rama o el repositorio de origen de la PR han cambiado."
            )
        current_head = context.details["fromRef"]["latestCommit"]
        if current_head not in {delivery["fromRef"]["latestCommit"], delivery["sha"]}:
            self.fix_requests.update_pr_fix(
                context.ref.external_id,
                request["comment_id"],
                "RESULT_READY",
                delivery={**delivery, "outcome": "FAILED"},
                retryable=True,
                result="La rama de la PR cambió durante la corrección. No se publicó el commit preparado; solicita una nueva revisión para comprobar el hallazgo sobre el código actual.",
            )
            return
        sha = self.workspace.prepare_fix_commit(
            context, delivery["sha"], request["comment_id"]
        )
        if sha != delivery["sha"]:
            delivery = {**delivery, "sha": sha}
            request["delivery"] = delivery
            self.fix_requests.update_pr_fix(
                context.ref.external_id,
                request["comment_id"],
                "COMMITTED",
                delivery=delivery,
            )
        self.workspace.push_fix(context, delivery["sha"])
        if delivery.get("validation_warning"):
            result = (
                "Mejora aplicada y publicada, pero la validación completa no ha "
                "quedado en verde. El agente comprobó que el fallo pendiente es "
                "ajeno a esta mejora:\n\n"
                f"{delivery['validation_warning']}\n\n"
                f"Commit: `{delivery['sha']}`"
            )
        else:
            result = (
                "Mejora aplicada y pruebas correctas.\n\n"
                f"{delivery['summary']}\n\nCommit: `{delivery['sha']}`"
            )
        self.fix_requests.update_pr_fix(
            context.ref.external_id,
            request["comment_id"],
            "RESULT_READY",
            result=result,
        )

    def _reply(
        self, context: PullRequestContext, request: dict[str, Any], result: str
    ) -> None:
        comment_id = request["comment_id"]
        marker = f"<!-- agent-review:v1:fix-result-{comment_id} -->"
        previous = next(
            (c for c in context.thread_comments if comment_text(c).startswith(marker)),
            None,
        )
        trigger_comment = next(
            (c for c in context.thread_comments if c["id"] == comment_id), None
        )
        source_comment = request.get("comment")
        resolved = bool(
            isinstance(source_comment, dict)
            and source_comment.get("threadResolved") is True
        ) or (
            trigger_comment is not None
            and trigger_comment.get("threadResolved") is True
        )
        kwargs: dict[str, Any]
        if previous is not None:
            kwargs = {"comment_id": previous["id"], "version": previous.get("version")}
        elif resolved:
            kwargs = {}
        else:
            kwargs = {"parent_comment_id": comment_id}
        reply = marker + "\n"
        if resolved:
            reply += f"Resultado de la propuesta #{comment_id}:\n\n"
        self.client.add_comment(context.ref, reply + result, **kwargs)
