"""Durable manual PR evaluations using the existing repository-action queue."""

import asyncio
import hashlib
import json
import logging
import threading
import os
import secrets
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from app.evaluations.models import (
    Criterion, EvaluationEnvironment, EvaluationInput, check_deployment,
    criteria_digest, evaluation_prompt, parse_result, render_result,
)
from app.evaluations.storage import EvaluationStore
from app.evaluations.deployments import DeploymentNotification, DeploymentIdentity, validate_ci_credentials
from app.evaluations.evidence import ScreenshotStore
from app.repositories.action_publication import CorrectionPublisher
from app.runtime.redaction import redact_output, redactions


LOGGER = logging.getLogger(__name__)


def _now():
    return datetime.now(UTC)


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    repository: str = Field(min_length=1, max_length=200)
    pull_request: int = Field(ge=1)
    expected_head_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    environment: str = Field(min_length=1, max_length=100)
    task_context: str = Field(min_length=1, max_length=12000)
    criteria: list[Criterion] = Field(min_length=1, max_length=30)
    source_execution_id: str | None = Field(default=None, min_length=1, max_length=200)


class ChangeEvaluations:
    def __init__(self, actions, *, store=None, publisher_factory=CorrectionPublisher,
                 deployment_check=check_deployment, environment=None):
        self.actions = actions
        self.store = store or EvaluationStore(actions.store.database_url)
        self.screenshots = ScreenshotStore(actions.store.database_url)
        self._publisher_factory = publisher_factory
        self._check_deployment = deployment_check
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.running = False
        self._task_cursor = ""
        self._environment = dict(os.environ if environment is None else environment)
        validate_ci_credentials(actions.configuration, self._environment)

    def options(self, repository):
        self.actions.catalog.repository(repository)
        settings = self.actions.configuration["repositories"][repository].get("evaluation", {})
        environments = settings.get("environments", {})
        if not isinstance(environments, dict):
            raise ValueError("evaluation.environments debe ser un objeto")
        return {"environments": [
            {"id": name, **EvaluationEnvironment.model_validate(value).model_dump()}
            for name, value in environments.items()
        ]}

    def preview(self, repository, number):
        self.actions.catalog.repository(repository)
        publisher = self._publisher_factory(self.actions.configuration, repository)
        snapshot = publisher.fetch_snapshot(number)
        if snapshot.state.lower() != "open":
            raise ValueError("La PR debe estar abierta")
        # Bound what is forwarded to a model; the complete immutable revisions identify it.
        return {"identity": asdict(snapshot.identity), "url": snapshot.url,
                "title": snapshot.title[:1000], "description": snapshot.description[:8000],
                "base_sha": snapshot.base_sha, "head_sha": snapshot.head_sha,
                "changed_files": list(snapshot.changed_files)[:200], "diff": snapshot.diff[:12000],
                "diff_truncated": len(snapshot.diff) > 12000}

    def request(self, request: EvaluationRequest):
        if request.source_execution_id:
            task = self.for_execution(request.source_execution_id)
            plan = task["plan"]
            if (not plan or task["task_status"] != "SUCCESS" or not task["pull_request"]
                    or request.repository != task["repository"]
                    or str(request.pull_request) != task["pull_request"]["identity"]["pull_request_id"]
                    or request.expected_head_sha != task["head_sha"]
                    or request.task_context != plan["task_context"]
                    or criteria_digest(request.criteria) != plan["criteria_hash"]
                    or (plan["trigger"] == "pull_request" and request.environment != plan["environment"])):
                raise ValueError("La evaluación debe conservar el cambio y los criterios originales de la tarea")
        digest = hashlib.sha256(request.model_dump_json(exclude_none=True).encode()).hexdigest()
        with self._lock:
            existing = self.store.get(request.id)
            if existing is not None:
                if existing["request_hash"] != digest:
                    raise ValueError("Ese identificador ya pertenece a otra solicitud")
                return self._present(existing)
            if self._stop.is_set():
                raise ValueError("La admisión de evaluaciones está pausada")
            environments = self.options(request.repository)["environments"]
            selected = next((item for item in environments if item["id"] == request.environment), None)
            if selected is None:
                raise ValueError("Selecciona un entorno configurado para este repositorio")
            environment = EvaluationEnvironment.model_validate({k: v for k, v in selected.items() if k != "id"})
            if environment.agent not in self.actions.describe()["agents"]:
                raise ValueError("El agente evaluador no está configurado")
            pr = self.preview(request.repository, request.pull_request)
            if pr["head_sha"] != request.expected_head_sha:
                raise ValueError("La PR ha cambiado. Consulta de nuevo sus cambios antes de evaluar")
            branches = self.actions.branches(request.repository)
            branch = next((item["name"] for item in branches if item["sha"] == pr["head_sha"]), None)
            if branch is None:
                raise ValueError("La revisión de la PR debe estar publicada en una rama de este repositorio")
            spec = EvaluationInput(environment=environment, head_sha=pr["head_sha"],
                                   branch=branch, criteria=request.criteria)
            prompt = evaluation_prompt(spec, pr, request.task_context) if environment.ci is None else None
            if len(evaluation_prompt(spec, pr, request.task_context)) > 50000:
                raise ValueError("El contexto y los criterios superan el límite de evaluación")
            now = _now()
            waiting = "WAITING_FOR_DEPLOYMENT" if environment.ci else "WAITING_FOR_ENVIRONMENT"
            row = self.store.create({
                "id": request.id, "repository": request.repository,
                "created_at": now.isoformat(), "version": 1, "request_hash": digest,
                "status": waiting,
                "snapshot": {"pull_request": request.pull_request, "pr": pr,
                             "environment_id": request.environment, "input": spec.model_dump(),
                             "criteria_hash": criteria_digest(spec.criteria),
                             "task_context": request.task_context, "prompt": prompt,
                             "source_execution_id": request.source_execution_id},
                "progress": {"status": waiting, "outcome": None,
                             "error": None, "result": None, "report": None,
                             "deadline": (now + timedelta(seconds=environment.readiness_timeout_seconds)).isoformat(),
                             "revision_current": True, "finished_at": None},
            })
            if row["request_hash"] != digest:
                raise ValueError("Ese identificador ya pertenece a otra solicitud")
            return self._present(row)

    def notify_deployment(self, body: DeploymentNotification, token: str):
        try:
            targets = self.options(body.repository)["environments"]
            selected = next(value for value in targets if value["id"] == body.environment)
            target = EvaluationEnvironment.model_validate({k: v for k, v in selected.items() if k != "id"})
            expected = self._environment.get(target.ci.token_env) if target.ci else None
        except (KeyError, ValueError, StopIteration):
            expected = None
        if not expected or not token or not secrets.compare_digest(token.encode(), expected.encode()):
            raise PermissionError("Credencial CI no válida para este repositorio y entorno")
        redactions.register_secret(expected, purpose="CI deployment authentication")
        ci = target.ci
        if ci is None or not ci.allows(body.url, body.pull_request, body.head_sha):
            raise ValueError("La URL no coincide con las plantillas permitidas")
        identifier = hashlib.sha256((body.repository + "\0" + body.environment + "\0" + body.deployment_id).encode()).hexdigest()
        with self._lock:
            existing = self.store.get_deployment(identifier)
            payload = body.model_dump()
            if existing:
                if existing["payload"] != payload:
                    raise ValueError("El identificador de despliegue ya tiene otro contenido")
                row = existing
            else:
                now = _now()
                expiry = datetime.fromisoformat(body.expires_at)
                deployed = datetime.fromisoformat(body.deployed_at)
                if (expiry <= now or deployed > now + timedelta(seconds=60)
                        or expiry <= deployed or expiry > deployed + timedelta(seconds=ci.max_age_seconds)):
                    raise ValueError("La caducidad del despliegue está fuera del plazo permitido")
                row = self.store.record_deployment({"id": identifier, "repository": body.repository,
                    "environment": body.environment, "pull_request": body.pull_request,
                    "head_sha": body.head_sha, "url": body.url, "created_at": now.isoformat(),
                    "expires_at": body.expires_at, "deployed_at": body.deployed_at, "status": "ACTIVE", "payload": payload})
        return {"id": row["id"], "status": row["status"], "expires_at": row["expires_at"]}

    def _bound_spec(self, row):
        return EvaluationInput.model_validate(row["progress"].get("resolved_input") or row["snapshot"]["input"])

    def _require_current_deployment(self, spec):
        if spec.deployment is None:
            return
        stored = self.store.get_deployment(spec.deployment.id)
        if stored is None or stored["status"] != "ACTIVE":
            raise ValueError("El despliegue del CI fue sustituido")
        spec.deployment.require_current()

    def for_execution(self, execution_id):
        row = self.actions.store.get_task_execution(execution_id)
        if row is None:
            raise KeyError("Ejecución no encontrada")
        spec = row["spec"]
        plan = spec["work_item"].get("source_metadata", {}).get("evaluation")
        identifier = hashlib.sha256(("task-evaluation:" + execution_id).encode()).hexdigest()[:32]
        existing = self.store.get(identifier)
        return {"source_execution_id": execution_id, "repository": spec["repository"],
                "plan": plan, "pull_request": row.get("pull_request"),
                "head_sha": row.get("result_commit_sha"), "task_status": row["status"],
                "environments": self.options(spec["repository"])["environments"],
                "evaluation": self._present(existing) if existing else None}

    def ensure_for_execution(self, execution_id, environment=None):
        task = self.for_execution(execution_id)
        if task["evaluation"]:
            return task["evaluation"]
        plan, pr = task["plan"], task["pull_request"]
        if task["task_status"] != "SUCCESS" or not plan or not pr or not task["head_sha"]:
            return None
        selected_environment = environment or plan["environment"]
        if not selected_environment:
            raise ValueError("Selecciona el entorno de evaluación")
        if plan["trigger"] == "pull_request" and selected_environment != plan["environment"]:
            raise ValueError("El entorno automático quedó fijado al crear la tarea")
        return self.request(EvaluationRequest(
            id=hashlib.sha256(("task-evaluation:" + execution_id).encode()).hexdigest()[:32],
            repository=task["repository"], pull_request=int(pr["identity"]["pull_request_id"]),
            expected_head_sha=task["head_sha"], environment=selected_environment,
            task_context=plan["task_context"], criteria=plan["criteria"],
            source_execution_id=execution_id,
        ))

    def reconcile_tasks(self):
        rows = self.actions.store.published_native_evaluation_tasks(self._task_cursor)
        self._task_cursor = rows[-1]["execution_id"] if rows else ""
        for row in rows:
            if self._stop.is_set():
                break
            try:
                self.ensure_for_execution(row["execution_id"])
            except Exception as error:
                # A failed admission must not roll back a published PR or hold its Job.
                LOGGER.warning("Task evaluation admission deferred execution_id=%s error_type=%s",
                               row["execution_id"], type(error).__name__)

    def _present(self, row):
        snapshot = {k: v for k, v in row["snapshot"].items() if k != "prompt"}
        if row["progress"].get("resolved_input"):
            snapshot["input"] = row["progress"]["resolved_input"]
        job = self.actions.action_store.get_action(row["id"])
        run = self.actions.job(row["id"]) if job is not None else None
        if run is not None:
            run = {key: run.get(key) for key in (
                "id", "status", "agent", "error", "runtime_execution_id", "execution_id", "workflow_run_id",
            )}
        return {"id": row["id"], "repository": row["repository"], "created_at": row["created_at"],
                **snapshot, **row["progress"], "execution": run}

    def history(self, repository):
        self.actions.catalog.repository(repository)
        # Reports are fetched on selection, keeping history inexpensive.
        return [{"id": row["id"], "created_at": row["created_at"],
                 "pull_request": row["snapshot"]["pull_request"],
                 "head_sha": row["snapshot"]["input"]["head_sha"],
                 "status": row["progress"]["status"], "outcome": row["progress"]["outcome"]}
                for row in self.store.list(repository)]

    def detail(self, evaluation_id):
        row = self.store.get(evaluation_id)
        if row is None:
            raise KeyError("Evaluación no encontrada")
        progress = dict(row["progress"])
        try:
            self._require_current_deployment(self._bound_spec(row))
        except ValueError as error:
            progress.update(deployment_current=False, error=str(error))
            if progress["status"] not in {"QUEUED", "RUNNING"}:
                progress.update(status="STALE", finished_at=progress.get("finished_at") or _now().isoformat())
            self.store.advance(row, progress)
            row = self.store.get(evaluation_id)
        if progress["status"] not in {"WAITING_FOR_DEPLOYMENT", "WAITING_FOR_ENVIRONMENT", "QUEUED", "RUNNING"}:
            try:
                current = self.preview(row["repository"], row["snapshot"]["pull_request"])
                matches = all(current[key] == row["snapshot"]["pr"][key] for key in ("base_sha", "head_sha"))
            except ValueError:
                matches = False
            except Exception:
                matches = None
            if progress.get("revision_current") != matches:
                progress["revision_current"] = matches
                if matches is False:
                    progress["status"] = "STALE"
                self.store.advance(row, progress)
                row = self.store.get(evaluation_id)
        return self._present(row)

    def advance(self, evaluation_id):
        """One recoverable observation; durable action IDs make queue admission retryable."""
        row = self.store.get(evaluation_id)
        if row is None:
            return
        progress = dict(row["progress"])
        snapshot = row["snapshot"]
        spec = self._bound_spec(row)
        job = self.actions.action_store.get_action(row["id"])
        if job is None and progress["status"] == "WAITING_FOR_DEPLOYMENT":
            if _now() >= datetime.fromisoformat(progress["deadline"]):
                progress.update(status="FAILED", error="El CI no notificó un despliegue válido a tiempo", finished_at=_now().isoformat())
                self.store.advance(row, progress)
                return
            receipt = self.store.deployment_for(row["repository"], snapshot["environment_id"],
                snapshot["pull_request"], spec.head_sha, _now().isoformat())
            if receipt is not None:
                identity = DeploymentIdentity(id=receipt["id"], **{key: receipt["payload"][key]
                    for key in ("url", "head_sha", "image_digest", "expires_at", "deployed_at")})
                target = spec.environment.model_dump(exclude={"ci", "url"})
                resolved = spec.model_copy(update={"environment": EvaluationEnvironment(url=receipt["url"], **target),
                    "deployment": identity})
                progress.update(status="WAITING_FOR_ENVIRONMENT", resolved_input=resolved.model_dump(),
                    deployment_current=True, error=None)
            elif _now() >= datetime.fromisoformat(progress["deadline"]):
                progress.update(status="FAILED", error="El CI no notificó un despliegue válido a tiempo", finished_at=_now().isoformat())
            self.store.advance(row, progress)
            return
        if job is None and progress["status"] == "WAITING_FOR_ENVIRONMENT":
            if _now() >= datetime.fromisoformat(progress["deadline"]):
                progress.update(status="FAILED", error="El despliegue no estuvo listo dentro del plazo", finished_at=_now().isoformat())
                self.store.advance(row, progress)
                return
            try:
                self._require_current_deployment(spec)
                self._check_deployment(spec)
                current = self.preview(row["repository"], snapshot["pull_request"])
                if any(current[key] != snapshot["pr"][key] for key in ("base_sha", "head_sha")):
                    progress.update(status="STALE", revision_current=False, finished_at=_now().isoformat())
                else:
                    job = self.actions.enqueue_evaluation(row["id"], row["repository"], spec,
                        snapshot["prompt"] or evaluation_prompt(spec, snapshot["pr"], snapshot["task_context"]))
                    progress.update(status=job["status"], error=None)
            except Exception as error:
                progress["error"] = redact_output(str(error))[:1000]
                if _now() >= datetime.fromisoformat(progress["deadline"]):
                    progress.update(status="FAILED", finished_at=_now().isoformat())
        elif job is not None and job["status"] in {"QUEUED", "RUNNING"}:
            progress.update(status=job["status"], error=None)
        elif job is not None:
            progress.update(finished_at=job.get("finished_at") or _now().isoformat())
            if job["status"] != "SUCCESS":
                progress.update(status="FAILED", error=job.get("error") or "El evaluador no terminó", outcome=None)
            else:
                try:
                    result = parse_result(job["report"], spec)
                    progress.update(status="COMPLETED", outcome=result.outcome,
                                    result=result.model_dump(), report=render_result(result, spec), error=None)
                    # Do not turn a good historical result into approval for a moving PR.
                except Exception as error:
                    progress.update(status="FAILED", outcome=None, error=redact_output(str(error))[:1000])
                else:
                    try:
                        current = self.preview(row["repository"], snapshot["pull_request"])
                        matches = all(current[key] == snapshot["pr"][key] for key in ("base_sha", "head_sha"))
                    except ValueError:
                        matches = False
                    except Exception:
                        matches = None
                    progress["revision_current"] = matches
                    if matches is False:
                        progress["status"] = "STALE"
        try:
            self._require_current_deployment(spec)
        except ValueError as error:
            progress.update(deployment_current=False, error=str(error))
            if progress["status"] not in {"QUEUED", "RUNNING"}:
                progress.update(status="STALE", finished_at=progress.get("finished_at") or _now().isoformat())
        if progress != row["progress"]:
            self.store.advance(row, progress)

    def drain(self):
        self._stop.set()

    def stop(self):
        self._stop.set()

    async def run(self):
        self.running = True
        try:
            while not self._stop.is_set():
                try:
                    await asyncio.to_thread(self.screenshots.expire)
                    await asyncio.to_thread(self.reconcile_tasks)
                except SQLAlchemyError as error:
                    LOGGER.warning("Task evaluation scan deferred error_type=%s", type(error).__name__)
                for row in self.store.list(active=True):
                    if self._stop.is_set():
                        break
                    await asyncio.to_thread(self.advance, row["id"])
                await asyncio.sleep(2)
        finally:
            self.running = False
            self.store.close()
            self.screenshots.close()
