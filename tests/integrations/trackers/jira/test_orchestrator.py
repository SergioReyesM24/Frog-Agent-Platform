import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import ANY, AsyncMock, Mock, patch

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, RunIdentity, WorkItem, WorkKind
from app.evidence.elastic import ElasticEvidenceProvider
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.integrations.forges.bitbucket.client import BitbucketCredentials
from app.integrations.trackers.jira.client import JiraClient, JiraIssue
from app.integrations.trackers.jira.orchestrator import process_ready_issue, run
from app.integrations.trackers.jira.repository_routing import (
    ConfiguredJiraRepositoryResolver,
    JiraRepositoryResolver,
)
from app.repositories.catalog import (
    Repository,
    default_python_test_command,
)
from app.repositories.git.workspace import GitError, GitWorkspace
from app.repositories.namespace import scope_git_workspace
from app.run_registry import RunRegistry
from app.runtime.process_runner import ProcessResult, ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.models import AgentStep, Workflow
from app.workflows.plans import RegressionBug
from app.workflows.router import WorkflowRoute
from app.workflows.tasks import (
    TaskExecutionContext,
    TaskExecutionPlan,
    _commit_summary,
    execute_task,
)

JIRA = JiraClient("https://jira.invalid", "test-token")


def git(directory, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=directory, capture_output=True, text=True, check=True
    ).stdout.strip()


class OrchestratorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        remote = self.root / "remote.git"
        seed = self.root / "seed"
        self.seed = seed
        git(self.root, "init", "--bare", str(remote))
        git(self.root, "init", "-b", "main", str(seed))
        git(seed, "config", "user.name", "Test")
        git(seed, "config", "user.email", "test@example.com")
        (seed / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
        (seed / "requirements.txt").write_text("", encoding="utf-8")
        (seed / ".gitignore").write_text("__pycache__/\n.venv/\n", encoding="utf-8")
        git(seed, "add", ".")
        git(seed, "commit", "-m", "initial")
        git(seed, "remote", "add", "origin", str(remote))
        git(seed, "push", "origin", "main")
        self.remote = remote
        self.workspace_root = self.root / "workspaces"
        self.tests = [
            default_python_test_command()[0],
            "-c",
            "from example import VALUE; assert VALUE == 2",
        ]
        self.resolver = ConfiguredJiraRepositoryResolver(
            {
                "workspace_root": str(self.workspace_root),
                "repositories": {
                    "backend": {
                        "url": str(remote),
                        "local_path": str(self.root / "backend"),
                        "base_branch": "main",
                        "test_command": self.tests,
                    },
                    "frontend": {
                        "url": str(remote),
                        "local_path": str(self.root / "frontend"),
                        "base_branch": "main",
                        "test_command": [
                            default_python_test_command()[0],
                            "-c",
                            "pass",
                        ],
                    },
                },
                "jira_projects": {
                    "WEB": {"repository": "frontend"},
                    "ABC": {"repository": "backend"},
                    "DYNAMIC": {
                        "component_repositories": {
                            "Backend API": "backend",
                            "Web UI": "frontend",
                        }
                    },
                },
            }
        )
        self.registry = RunRegistry()
        self.real_run = subprocess.run
        self.real_process_run = ProcessRunner.run

    def scoped_git(self, key, resolver=None):
        repository = (resolver or self.resolver).for_issue(key)
        return scope_git_workspace(
            repository.git, RunIdentity("jira", JIRA.connection_id, key)
        )

    def test_commit_summary_uses_short_implementer_summary(self):
        workflow = Workflow(
            name="change",
            steps=[AgentStep(id="implement", type="agent", agent="implementer")],
        )
        agent_result = AgentResult(
            True,
            0,
            "Implemented the change.\nCommit summary: Clarify conversation evaluation",
            "",
            "",
        )

        summary = _commit_summary(
            "IAGAVSEG-706",
            workflow,
            {"implement": agent_result},
            "v2 monitor",
        )

        self.assertEqual(summary, "Clarify conversation evaluation")
        self.assertLessEqual(len("[IAGAVSEG-706] " + summary), 72)

    def test_commit_summary_falls_back_when_missing_or_too_long(self):
        workflow = Workflow(
            name="change",
            steps=[AgentStep(id="implement", type="agent", agent="implementer")],
        )
        for output in ("No summary provided", "Commit summary: " + "long " * 20):
            with self.subTest(output=output):
                agent_result = AgentResult(True, 0, output, "", "")
                summary = _commit_summary(
                    "IAGAVSEG-706",
                    workflow,
                    {"implement": agent_result},
                    "v2 monitor",
                )
                self.assertEqual(summary, "v2 monitor")

    def test_neutral_work_item_uses_generic_bug_gate_without_jira_client(self):
        item = WorkItem(
            source="linear",
            external_id="opaque-task",
            type="Bug",
            kind=WorkKind.BUG,
            state="ready",
            title="Investigate a regression",
            description="",
            repository="backend",
            branch="agent/opaque-task",
            workspace=self.workspace_root,
        )
        investigator = AgentStep(id="investigate", type="agent", agent="investigator")
        test_writer = AgentStep(id="write-tests", type="agent", agent="test_writer")
        implementer = AgentStep(id="implement", type="agent", agent="implementer")
        invalid_workflow = Workflow(
            name="incomplete-regression",
            steps=[investigator, test_writer, implementer],
        )
        git_workspace = Mock()
        git_workspace.base_branch = "main"
        git_workspace.prepare.return_value = (
            self.workspace_root / "opaque-task",
            "agent/opaque-task",
        )
        retention = Mock()
        reporter = Mock()
        context = TaskExecutionContext(
            configuration={},
            config_root=self.root,
            store=Mock(),
            retention=retention,
            reporter=reporter,
            agent_planner=Mock(),
            agents_factory=Mock(),
            agent_failure_classifier=Mock(return_value=("agent", "AGENT_FAILED")),
            test_profile_factory=Mock(),
            runtime_environment={},
        )
        plan = TaskExecutionPlan(
            workflow_route=WorkflowRoute(self.root / "unused.yaml"),
            workflow=invalid_workflow,
            test_command=tuple(self.tests),
            bug_execution=RegressionBug(investigator, test_writer, implementer),
        )

        with self.assertRaisesRegex(GitError, "Regression plans require"):
            execute_task(item, plan, git_workspace, context)

        git_workspace.prepare.assert_called_once_with(
            "opaque-task", None, branch_name=None
        )
        retention.register.assert_called_once_with(
            git_workspace, "opaque-task", "agent/opaque-task"
        )
        reporter.failed.assert_not_called()

    def test_neutral_change_item_uses_opaque_identity_without_jira_client(self):
        item = WorkItem(
            source="linear",
            external_id="opaque-task",
            type="Change",
            kind=WorkKind.CHANGE,
            state="ready",
            title="Update a module",
            description="",
            repository="backend",
            branch="agent/opaque-task",
            workspace=self.workspace_root,
        )
        workflow = Workflow(
            name="change",
            steps=[AgentStep(id="implement", type="agent", agent="implementer")],
        )
        git_workspace = Mock()
        git_workspace.base_branch = "main"
        git_workspace.prepare.return_value = (
            self.workspace_root / "opaque-task",
            "agent/opaque-task",
        )
        registry = Mock()
        context = TaskExecutionContext(
            configuration={},
            config_root=self.root,
            store=Mock(),
            retention=Mock(),
            reporter=Mock(),
            agent_planner=Mock(),
            agents_factory=Mock(side_effect=ValueError("no configured agents")),
            agent_failure_classifier=Mock(return_value=("agent", "AGENT_FAILED")),
            test_profile_factory=Mock(),
            runtime_environment={},
            registry=registry,
        )
        plan = TaskExecutionPlan(
            workflow_route=WorkflowRoute(self.root / "change.yaml"),
            workflow=workflow,
            test_command=tuple(self.tests),
        )

        with self.assertRaisesRegex(GitError, "no configured agents"):
            execute_task(item, plan, git_workspace, context)

        identity = RunIdentity("linear", "default", "opaque-task")
        self.assertIn(
            identity, [call.args[0] for call in registry.update.call_args_list]
        )
        git_workspace.prepare.assert_called_once_with(
            "opaque-task", ANY, branch_name=None
        )

    async def execute(self, runner, request):
        if request.executable == "codex.cmd":
            self.assertEqual(
                request.args[:4],
                ["exec", "--sandbox", "workspace-write", "--json"],
            )
            (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
            (request.cwd / "new.txt").write_text("new\n", encoding="utf-8")
            return ProcessResult(0, "", "", 0.0)
        return await self.real_process_run(runner, request)

    def run_issue(
        self,
        key="ABC-1",
        execute=None,
        regression_outcome="red",
        config_path=None,
        comment_error=None,
        components=(),
        resolver=None,
        item_type="Bug",
        comments=(),
        environment_setup_result=None,
    ):
        regression_runs = 0

        async def setup_bug_environment(workspace, *args):
            if environment_setup_result is not None:
                return environment_setup_result
            return await self.prepare_python_workspace(workspace, *args)

        async def run_process(runner, request):
            nonlocal regression_runs
            if "--junitxml" in request.args:
                report_path = Path(request.args[request.args.index("--junitxml") + 1])
                is_regression_test = any(
                    argument.replace("\\", "/") == "tests/test_regression.py"
                    for argument in request.args
                )
                reports = {
                    "red": (
                        1,
                        (
                            '<testsuites><testsuite failures="1" errors="0">'
                            '<testcase><failure type="AssertionError">assertion</failure></testcase>'
                            "</testsuite></testsuites>"
                        ),
                        False,
                    ),
                    "pass": (
                        0,
                        (
                            '<testsuites><testsuite failures="0" errors="0">'
                            "<testcase />"
                            "</testsuite></testsuites>"
                        ),
                        False,
                    ),
                    "collection_error": (
                        2,
                        (
                            '<testsuites><testsuite failures="0" errors="1">'
                            "<testcase><error>collection</error></testcase>"
                            "</testsuite></testsuites>"
                        ),
                        False,
                    ),
                    "timeout": (None, "", True),
                    "command_error": (127, "", False),
                    "mutate_test": (
                        1,
                        (
                            '<testsuites><testsuite failures="1" errors="0">'
                            '<testcase><failure type="AssertionError">assertion</failure></testcase>'
                            "</testsuite></testsuites>"
                        ),
                        False,
                    ),
                    "runtime_failure": (
                        1,
                        (
                            '<testsuites><testsuite failures="1" errors="0">'
                            '<testcase><failure message="ValueError: service name is missing">'
                            "ValueError: service name is missing"
                            "</failure></testcase></testsuite></testsuites>"
                        ),
                        False,
                    ),
                }
                if is_regression_test:
                    regression_runs += 1
                    if regression_runs == 1:
                        outcome = (
                            regression_outcome
                            if regression_outcome in reports
                            else "red"
                        )
                    elif regression_outcome == "green_fail":
                        outcome = "red"
                    elif regression_outcome == "mutate_green":
                        outcome = "pass"
                    else:
                        outcome = "pass"
                else:
                    outcome = "red" if regression_outcome == "suite_fail" else "pass"
                exit_code, report, timed_out = reports[outcome]
                if regression_outcome == "mutate_test" and regression_runs == 1:
                    (request.cwd / "tests" / "test_regression.py").write_text(
                        "def test_changed_during_run():\n    assert True\n",
                        encoding="utf-8",
                    )
                if regression_outcome == "mutate_green" and regression_runs == 2:
                    (request.cwd / "tests" / "test_regression.py").write_text(
                        "def test_changed_during_run():\n    assert True\n",
                        encoding="utf-8",
                    )
                if regression_outcome == "mutate_suite" and not is_regression_test:
                    (request.cwd / "tests" / "test_regression.py").write_text(
                        "def test_changed_during_run():\n    assert True\n",
                        encoding="utf-8",
                    )
                if report:
                    report_path.write_text(report, encoding="utf-8")
                return ProcessResult(exit_code, "", "", 0.01, timed_out)
            return await (execute or self.execute)(runner, request)

        selected_resolver = resolver or self.resolver
        uses_bug_workflow = (
            config_path is not None
            and item_type in {"Bug", "Incidencia"}
            and (config_path.parent / "workflows" / "bug-investigation.yaml").is_file()
        )
        if uses_bug_workflow:
            selected_resolver.for_issue(key).test_command = [
                default_python_test_command()[0],
                "-m",
                "pytest",
            ]

        prepare_engine_environment = (
            patch(
                "app.testing.python_setup.prepare_python_workspace",
                new=AsyncMock(side_effect=setup_bug_environment),
            )
            if uses_bug_workflow
            else nullcontext()
        )
        prepare_regression_environment = (
            patch(
                "app.testing.profiles.prepare_python_workspace",
                new=AsyncMock(side_effect=setup_bug_environment),
            )
            if uses_bug_workflow
            else nullcontext()
        )
        resolve_regression_executable = (
            patch(
                "app.testing.profiles._resolve_python_interpreter",
                return_value="python.exe",
            )
            if uses_bug_workflow
            else nullcontext()
        )

        with (
            patch.dict(
                os.environ,
                {
                    "GIT_AUTHOR_NAME": "Test",
                    "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test",
                    "GIT_COMMITTER_EMAIL": "test@example.com",
                    "JIRA_TOKEN": "private-token",
                },
            ),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue(
                    key, "Update example", "Do work", item_type, components, comments
                ),
            ),
            patch(
                "app.integrations.trackers.jira.client.JiraClient.comment_on_issue", side_effect=comment_error
            ) as comment,
            patch("app.agents.backend.shutil.which", return_value="codex.cmd"),
            patch.object(ProcessRunner, "run", run_process),
            prepare_engine_environment,
            resolve_regression_executable,
            prepare_regression_environment,
        ):
            result = run(
                key,
                selected_resolver,
                registry=self.registry,
                config_path=config_path,
                jira_client=JIRA,
            )
        self.assertNotIn(
            "private-token",
            str(
                self.registry.get(key, source="jira", connection_id=JIRA.connection_id)
            ),
        )
        self.assertNotIn("private-token", str(comment.call_args))
        self.jira_comments = [call.args[1] for call in comment.call_args_list]
        return result, comment.call_args.args[1]

    async def prepare_python_workspace(self, workspace, *_args):
        (workspace / ".venv").mkdir(exist_ok=True)
        return ProcessResult(0, "", "", 0.01)

    def bug_workflow_config(self):
        workflow_dir = self.root / "workflows"
        workflow_dir.mkdir()
        (workflow_dir / "bug-investigation.yaml").write_text(
            "name: bug-investigation\nsteps:\n"
            "  - {id: prepare_repository, type: command, command: repository_setup}\n"
            "  - {id: investigate, type: agent, agent: investigator}\n"
            "  - {id: write_regression_test, type: agent, agent: test_writer}\n"
            "  - {id: implement_fix, type: agent, agent: implementer}\n",
            encoding="utf-8",
        )
        (workflow_dir / "simple-change.yaml").write_text(
            "name: simple-change\nsteps:\n"
            "  - {id: tests, type: command, command: repository_tests}\n",
            encoding="utf-8",
        )
        path = self.root / "config.json"
        path.write_text(
            json.dumps(
                {
                    "agents": {
                        "investigator": {"backend": "fake"},
                        "test_writer": {"backend": "writer"},
                        "implementer": {"backend": "implementation"},
                        "reviewer": {"backend": "review"},
                    },
                    "routing": {
                        "default": "workflows/simple-change.yaml",
                        "by_source_and_type": {
                            "jira": {
                                "Bug": "workflows/bug-investigation.yaml",
                                "Incidencia": "workflows/bug-investigation.yaml",
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        return path

    def fake_investigator(self, status="reproducible"):
        payload = {
            "status": status,
            "suspected_component": "PolicyService"
            if status == "reproducible"
            else None,
            "hypothesis": "Retry race" if status == "reproducible" else None,
            "evidence": ["example.py:1"] if status == "reproducible" else [],
            "suggested_reproduction": (
                "Send concurrent retries" if status == "reproducible" else None
            ),
            "missing_evidence": ["logs"],
        }
        return FakeAgentBackend(
            AgentResult(
                True, 0, "", "", "", {"kind": "investigation", "payload": payload}
            )
        )

    def environment_checking_investigator(self):
        class EnvironmentCheckingInvestigator(FakeAgentBackend):
            async def execute(inner_self, request):
                self.assertTrue((request.work_item.workspace / ".venv").is_dir())
                return await super(EnvironmentCheckingInvestigator, inner_self).execute(
                    request
                )

        return EnvironmentCheckingInvestigator(self.fake_investigator().result)

    def fake_test_writer(self):
        class WritingTestWriter(FakeAgentBackend):
            async def execute(inner_self, request):
                self.assertTrue((request.work_item.workspace / ".venv").is_dir())
                self.assertEqual(request.cwd, request.work_item.workspace / "tests")
                path = request.cwd / "test_regression.py"
                path.write_text(
                    "def test_bug_regression():\n"
                    "    from example import VALUE\n"
                    "    assert VALUE == 2\n",
                    encoding="utf-8",
                )
                return await super(WritingTestWriter, inner_self).execute(request)

        return WritingTestWriter(AgentResult(True, 0, "", "", ""))

    def fake_implementer(
        self, *, modify_protected_test=False, success=True, create_commit=False
    ):
        class WritingImplementer(FakeAgentBackend):
            async def execute(inner_self, request):
                (request.work_item.workspace / "example.py").write_text(
                    "VALUE = 2\n", encoding="utf-8"
                )
                if modify_protected_test:
                    protected = request.work_item.source_metadata[
                        "protected_regression_test"
                    ]["path"]
                    (request.work_item.workspace / protected).write_text(
                        "def test_changed():\n    assert True\n",
                        encoding="utf-8",
                    )
                if create_commit:
                    await asyncio.to_thread(
                        subprocess.run,
                        [
                            "git",
                            "-c",
                            "user.name=Test",
                            "-c",
                            "user.email=test@example.com",
                            "add",
                            "example.py",
                        ],
                        cwd=request.work_item.workspace,
                        capture_output=True,
                        check=True,
                    )
                    await asyncio.to_thread(
                        subprocess.run,
                        [
                            "git",
                            "-c",
                            "user.name=Test",
                            "-c",
                            "user.email=test@example.com",
                            "commit",
                            "-m",
                            "agent local commit",
                        ],
                        cwd=request.work_item.workspace,
                        capture_output=True,
                        check=True,
                    )
                if not success:
                    return AgentResult(False, 1, "", "failed", "failed")
                return await super(WritingImplementer, inner_self).execute(request)

        return WritingImplementer(AgentResult(True, 0, "", "", ""))

    def fake_reviewer(self, status="approved"):
        findings = (
            [
                {
                    "severity": "high",
                    "file": "example.py",
                    "line": 1,
                    "description": "The fix misses a concurrent retry.",
                }
            ]
            if status == "needs_changes"
            else []
        )
        return FakeAgentBackend(
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                {
                    "kind": "bug_review",
                    "payload": {
                        "status": status,
                        "summary": (
                            "La corrección conserva la selección indicada al crear la simulación "
                            "y mantiene el comportamiento de los casos relacionados revisados."
                        ),
                        "findings": findings,
                    },
                },
            )
        )

    def bug_backends(self, investigator, writer=None, implementer=None, reviewer=None):
        return {
            "fake": investigator,
            "writer": writer or self.fake_test_writer(),
            "implementation": implementer or self.fake_implementer(),
            "review": reviewer or self.fake_reviewer(),
        }

    def test_bug_fix_is_reviewed_before_commit_and_push(self):
        config_path = self.bug_workflow_config()
        investigator = self.fake_investigator()
        writer = self.fake_test_writer()
        reviewer = self.fake_reviewer()
        comments = ("Inspect master for the production flow", "New human follow-up")
        backends = self.bug_backends(investigator, writer, reviewer=reviewer)
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=backends,
            ),
            patch(
                "app.repositories.git.workspace.GitWorkspace.commit", return_value="a" * 40
            ) as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push", return_value="pushed") as push,
        ):
            result, comment = self.run_issue(config_path=config_path, comments=comments)
        self.assertTrue(result)
        self.assertIn("Incidencia corregida y cambios publicados", comment)
        self.assertIn("Qué ocurría", comment)
        self.assertIn("Qué se cambió", comment)
        self.assertIn("La corrección conserva la selección indicada", comment)
        self.assertIn("Comprobación", comment)
        self.assertIn("La prueba de regresión pasa tras el cambio", comment)
        self.assertIn("La evidencia disponible no permite confirmar", comment)
        self.assertIn("la causa se reprodujo y corrigió en el código", comment)
        self.assertNotIn("Protected test:", comment)
        self.assertNotIn("SHA-256", comment)
        self.assertNotIn("RED verification", comment)
        self.assertEqual(len(self.jira_comments), 1)
        self.assertIn("no_source_configured", investigator.calls[0].prompt)
        self.assertEqual(investigator.calls[0].role, "investigator")
        self.assertEqual(writer.calls[0].role, "test_writer")
        self.assertIn("Retry race", writer.calls[0].prompt)
        self.assertEqual(reviewer.calls[0].role, "reviewer")
        self.assertIn('"red": "PASS"', reviewer.calls[0].prompt)
        self.assertIn('"full_suite": "PASS"', reviewer.calls[0].prompt)
        self.assertIn("test_bug_regression", reviewer.calls[0].prompt)
        for backend in backends.values():
            self.assertIn("comments", backend.calls[0].prompt.lower())
            self.assertIn(comments[0], backend.calls[0].prompt)
            self.assertIn(comments[1], backend.calls[0].prompt)
        registry_run = self.registry.get(
            "ABC-1", source="jira", connection_id=JIRA.connection_id
        )
        gate_events = [
            event["message"]
            for event in registry_run["events"]
            if event["message"]
            in {
                "RED_CONFIRMED",
                "GREEN_CONFIRMED",
                "FIX_VERIFIED",
                "REVIEW_APPROVED",
                "COMMIT_SUCCESS",
                "PUSH_SUCCESS",
                "BUG_COMPLETED",
            }
        ]
        self.assertEqual(
            gate_events,
            [
                "RED_CONFIRMED",
                "GREEN_CONFIRMED",
                "FIX_VERIFIED",
                "REVIEW_APPROVED",
                "COMMIT_SUCCESS",
                "PUSH_SUCCESS",
                "BUG_COMPLETED",
            ],
        )
        self.assertEqual(registry_run["status"], "BUG_COMPLETED")
        self.assertEqual(registry_run["gate_status"], "BUG_COMPLETED")
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        store = RunStore(self.root / "data" / "orchestrator.db")
        runs = store.list_runs()
        review_run = store.get_run(runs[0]["id"])
        fix_run = store.get_run(runs[1]["id"])
        red_run = store.get_run(runs[2]["id"])
        workspace_record = store.workspaces_for_run(
            RunIdentity("jira", JIRA.connection_id, "ABC-1")
        )[0]
        self.assertEqual(
            [step["step_id"] for step in red_run["steps"]],
            ["prepare_repository", "investigate", "write_regression_test"],
        )
        self.assertEqual(
            [step["step_id"] for step in fix_run["steps"]], ["implement_fix"]
        )
        self.assertEqual(
            [step["step_id"] for step in review_run["steps"]], ["review_fix"]
        )
        self.assertEqual(review_run["workflow_name"], "bug-review")
        protected = next(
            event
            for event in history["events"]
            if event["type"] == "regression_test_protected"
        )
        self.assertEqual(protected["payload"]["path"], "tests/test_regression.py")
        self.assertEqual(
            protected["payload"]["sha256"],
            hashlib.sha256(
                (
                    Path(workspace_record["workspace"]) / "tests" / "test_regression.py"
                ).read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(protected["payload"]["verification"], "RED")
        self.assertEqual(history["gate_status"], "BUG_COMPLETED")
        self.assertEqual(
            [
                event["payload"]["status"]
                for event in history["events"]
                if event["type"] == "bug_stage"
            ],
            [
                "RED_CONFIRMED",
                "GREEN_CONFIRMED",
                "FIX_VERIFIED",
                "REVIEW_APPROVED",
                "COMMIT_SUCCESS",
                "PUSH_SUCCESS",
                "BUG_COMPLETED",
            ],
        )
        commit.assert_called_once()
        push.assert_called_once()

    def test_jira_incidencia_uses_bug_investigation_and_red_gate(self):
        config_path = self.bug_workflow_config()
        investigator = self.fake_investigator()
        writer = self.fake_test_writer()
        reviewer = self.fake_reviewer()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(investigator, writer, reviewer=reviewer),
            ),
            patch(
                "app.repositories.git.workspace.GitWorkspace.commit", return_value="a" * 40
            ) as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push", return_value="pushed") as push,
        ):
            result, comment = self.run_issue(
                config_path=config_path, item_type="Incidencia"
            )
        self.assertTrue(result)
        self.assertEqual(len(investigator.calls), 1)
        self.assertEqual(len(writer.calls), 1)
        self.assertIn("Comprobación", comment)
        self.assertEqual(len(self.jira_comments), 1)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "BUG_COMPLETED",
        )
        commit.assert_called_once()
        push.assert_called_once()

    def test_reviewer_needs_changes_stops_before_commit_and_push(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(
                    self.fake_investigator(),
                    reviewer=self.fake_reviewer("needs_changes"),
                ),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Bug workflow: NEEDS_CHANGES", comment)
        self.assertIn("concurrent retry", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "NEEDS_CHANGES",
        )
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "gate_status"
            ],
            "NEEDS_CHANGES",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_reviewer_changes_untracked_file_stops_before_commit_and_push(self):
        class ModifyingReviewer(FakeAgentBackend):
            async def execute(inner_self, request):
                (request.cwd / "reviewer-note.txt").write_text(
                    "must not be kept\n", encoding="utf-8"
                )
                return await super(ModifyingReviewer, inner_self).execute(request)

        reviewer = ModifyingReviewer(self.fake_reviewer().result)
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(
                    self.fake_investigator(), reviewer=reviewer
                ),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Bug workflow: REVIEWER_MODIFIED_FILES", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "REVIEWER_MODIFIED_FILES",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_reviewer_failure_and_invalid_submission_stop_before_publish(self):
        config_path = self.bug_workflow_config()
        invalid_reviewer = FakeAgentBackend(
            AgentResult(True, 0, "", "", "", {"kind": "bug_review", "payload": {}})
        )
        for key, reviewer in (
            ("ABC-31", FakeAgentBackend(AgentResult(False, 1, "", "error", "error"))),
            ("ABC-32", invalid_reviewer),
        ):
            with self.subTest(key=key):
                with (
                    patch(
                        "app.agents.configuration.available_backends",
                        return_value=self.bug_backends(
                            self.fake_investigator(), reviewer=reviewer
                        ),
                    ),
                    patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
                    patch("app.repositories.git.workspace.GitWorkspace.push") as push,
                ):
                    result, comment = self.run_issue(key, config_path=config_path)
                self.assertFalse(result)
                self.assertIn("Bug workflow: REVIEW_FAILED", comment)
                self.assertEqual(
                    self.registry.get(
                        key, source="jira", connection_id=JIRA.connection_id
                    )["gate_status"],
                    "REVIEW_FAILED",
                )
                commit.assert_not_called()
                push.assert_not_called()

    def test_implementer_cannot_modify_the_protected_test(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(
                    self.fake_investigator(),
                    implementer=self.fake_implementer(modify_protected_test=True),
                ),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Bug workflow: PROTECTED_TEST_MODIFIED", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "PROTECTED_TEST_MODIFIED",
        )
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "PROTECTED_TEST_MODIFIED",
        )
        self.assertEqual(
            RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
                "jira", "ABC-1", connection_id=JIRA.connection_id
            )["gate_status"],
            "PROTECTED_TEST_MODIFIED",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_failed_green_stops_before_full_suite_and_never_publishes(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(self.fake_investigator()),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(
                config_path=config_path, regression_outcome="green_fail"
            )
        self.assertFalse(result)
        self.assertIn("Bug workflow: FIX_FAILED", comment)
        self.assertIn("verify green", comment)
        self.assertEqual(len(self.jira_comments), 1)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "gate_status"
            ],
            "FIX_FAILED",
        )
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["gate_status"], "FIX_FAILED")
        commit.assert_not_called()
        push.assert_not_called()

    def test_failed_full_suite_persists_regression_failed_and_never_publishes(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(self.fake_investigator()),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(
                config_path=config_path, regression_outcome="suite_fail"
            )
        self.assertFalse(result)
        self.assertIn("Bug workflow: REGRESSION_FAILED", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "gate_status"
            ],
            "REGRESSION_FAILED",
        )
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["gate_status"], "REGRESSION_FAILED")
        commit.assert_not_called()
        push.assert_not_called()

    def test_protected_test_is_rechecked_after_green_and_full_suite(self):
        config_path = self.bug_workflow_config()
        for index, outcome in enumerate(("mutate_green", "mutate_suite"), start=20):
            with self.subTest(outcome=outcome):
                key = f"ABC-{index}"
                with (
                    patch(
                        "app.agents.configuration.available_backends",
                        return_value=self.bug_backends(self.fake_investigator()),
                    ),
                    patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
                    patch("app.repositories.git.workspace.GitWorkspace.push") as push,
                ):
                    result, comment = self.run_issue(
                        key,
                        config_path=config_path,
                        regression_outcome=outcome,
                    )
                self.assertFalse(result)
                self.assertIn("Bug workflow: PROTECTED_TEST_MODIFIED", comment)
                self.assertEqual(
                    self.registry.get(
                        key, source="jira", connection_id=JIRA.connection_id
                    )["gate_status"],
                    "PROTECTED_TEST_MODIFIED",
                )
                commit.assert_not_called()
                push.assert_not_called()

    def test_failed_implementer_never_publishes(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(
                    self.fake_investigator(),
                    implementer=self.fake_implementer(success=False),
                ),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Bug workflow: FIX_FAILED", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "gate_status"
            ],
            "FIX_FAILED",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_implementer_local_commit_is_rejected_without_push(self):
        config_path = self.bug_workflow_config()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(
                    self.fake_investigator(),
                    implementer=self.fake_implementer(create_commit=True),
                ),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Implementer created a local commit", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "gate_status"
            ],
            "FIX_FAILED",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_bug_investigator_step_can_use_another_id(self):
        config_path = self.bug_workflow_config()
        workflow = self.root / "workflows" / "bug-investigation.yaml"
        workflow.write_text(
            workflow.read_text(encoding="utf-8").replace(
                "id: investigate", "id: inspect_bug"
            ),
            encoding="utf-8",
        )
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(self.fake_investigator()),
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertTrue(result)
        self.assertIn("Incidencia corregida y cambios publicados", comment)
        self.assertEqual(len(self.jira_comments), 1)

    def test_bug_environment_is_ready_before_investigator_starts(self):
        config_path = self.bug_workflow_config()
        investigator = self.environment_checking_investigator()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(investigator),
        ):
            result, comment = self.run_issue(config_path=config_path)

        self.assertTrue(result, comment)
        self.assertEqual(investigator.calls[0].role, "investigator")

    def test_bug_setup_failure_stops_before_investigator(self):
        config_path = self.bug_workflow_config()
        investigator = self.environment_checking_investigator()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(investigator),
        ):
            result, _comment = self.run_issue(
                config_path=config_path,
                environment_setup_result=ProcessResult(
                    1, "", "dependency installation failed", 0.01
                ),
            )

        self.assertFalse(result)
        self.assertEqual(investigator.calls, [])
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "ENVIRONMENT_SETUP_FAILED",
        )

    def test_bug_needs_evidence_stops_without_commit_or_push(self):
        config_path = self.bug_workflow_config()
        investigator = self.fake_investigator("needs_evidence")
        writer = self.fake_test_writer()
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(investigator, writer),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn(
            "La investigación se ha detenido porque faltan datos para confirmar la causa",
            comment,
        )
        self.assertIn("Información necesaria: logs", comment)
        self.assertEqual(len(self.jira_comments), 1)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "NEEDS_EVIDENCE",
        )
        self.assertEqual(writer.calls, [])
        commit.assert_not_called()
        push.assert_not_called()

    def test_investigator_changes_are_rejected_even_when_it_needs_evidence(self):
        config_path = self.bug_workflow_config()
        submitted = self.fake_investigator("needs_evidence")

        class WritingInvestigator(FakeAgentBackend):
            async def execute(inner_self, request):
                (request.cwd / "diagnostic-output.txt").write_text(
                    "temporary result\n", encoding="utf-8"
                )
                return await super(WritingInvestigator, inner_self).execute(request)

        investigator = WritingInvestigator(submitted.result)
        writer = self.fake_test_writer()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(investigator, writer),
        ):
            result, comment = self.run_issue(config_path=config_path)

        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        self.assertEqual(writer.calls, [])
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "FAILED",
        )
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "INVESTIGATOR_MODIFIED_WORKTREE",
        )

    def test_bug_investigator_changes_files_and_fails_without_publication(self):
        config_path = self.bug_workflow_config()

        class WritingInvestigator(FakeAgentBackend):
            async def execute(self, request):
                (request.cwd / "example.py").write_text(
                    "VALUE = 99\n", encoding="utf-8"
                )
                return await super().execute(request)

        investigator = WritingInvestigator(self.fake_investigator().result)
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(investigator),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "status"
            ],
            "FAILED",
        )
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "INVESTIGATOR_MODIFIED_WORKTREE",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_bug_investigator_creates_local_commit_and_fails(self):
        config_path = self.bug_workflow_config()

        class CommittingInvestigator(FakeAgentBackend):
            async def execute(self, request):
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "git",
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.com",
                        "commit",
                        "--allow-empty",
                        "-m",
                        "unexpected",
                    ],
                    cwd=request.cwd,
                    capture_output=True,
                    check=True,
                )
                return await super().execute(request)

        investigator = CommittingInvestigator(self.fake_investigator().result)
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(investigator),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        commit.assert_not_called()
        push.assert_not_called()

    def test_failed_bug_workflow_never_commits_or_pushes(self):
        config_path = self.bug_workflow_config()
        investigator = FakeAgentBackend(AgentResult(False, 1, "", "failure", "failure"))
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value=self.bug_backends(investigator),
            ),
            patch("app.repositories.git.workspace.GitWorkspace.commit") as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push") as push,
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "WORKFLOW_FAILED",
        )
        commit.assert_not_called()
        push.assert_not_called()

    def test_investigation_accepts_free_form_evidence_references(self):
        config_path = self.bug_workflow_config()
        investigator = self.fake_investigator()
        investigator.result.parsed_output["payload"]["evidence"] = [
            "missing.py:12-18 — retry handling"
        ]
        writer = self.fake_test_writer()
        investigator.result = AgentResult(
            success=True,
            exit_code=0,
            stdout="Private investigator report with detailed reasoning",
            stderr="",
            raw_output="Private investigator report with detailed reasoning",
            parsed_output=investigator.result.parsed_output,
        )
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(investigator, writer),
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertTrue(result)
        self.assertIn("Incidencia corregida y cambios publicados", comment)
        self.assertEqual(len(writer.calls), 1)

    def test_invalid_reproduction_comment_does_not_publish_test_writer_output(self):
        config_path = self.bug_workflow_config()
        message = "No he podido crear una prueba determinista que falle."
        writer = FakeAgentBackend(AgentResult(True, 0, message, "", message))
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(self.fake_investigator(), writer),
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        self.assertIn("Error: INVALID_REPRODUCTION", comment)
        self.assertNotIn("TestWriter report:", comment)
        self.assertNotIn(message, comment)

    def test_test_setup_exception_is_not_accepted_as_red(self):
        config_path = self.bug_workflow_config()
        implementer = self.fake_implementer()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(
                self.fake_investigator(), implementer=implementer
            ),
        ):
            result, comment = self.run_issue(
                config_path=config_path, regression_outcome="runtime_failure"
            )

        self.assertFalse(result)
        self.assertIn("Consulta los logs del run", comment)
        self.assertNotIn("ValueError: service name is missing", comment)
        self.assertEqual(implementer.calls, [])

    def test_test_writer_that_changes_production_code_is_rejected(self):
        config_path = self.bug_workflow_config()

        class ProductionWritingTestWriter(FakeAgentBackend):
            async def execute(inner_self, request):
                (request.work_item.workspace / "example.py").write_text(
                    "VALUE = 99\n", encoding="utf-8"
                )
                (request.cwd / "test_regression.py").write_text(
                    "def test_bug_regression():\n    assert False\n",
                    encoding="utf-8",
                )
                return await super().execute(request)

        writer = ProductionWritingTestWriter(AgentResult(True, 0, "", "", ""))
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(self.fake_investigator(), writer),
        ):
            result, comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertIn("TEST_WRITER_MODIFIED_OUTSIDE_TESTS", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "TEST_WRITER_MODIFIED_OUTSIDE_TESTS",
        )
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["status"], "FAILED")

    def test_passing_reproduction_stops_with_invalid_reproduction(self):
        config_path = self.bug_workflow_config()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(self.fake_investigator()),
        ):
            result, comment = self.run_issue(
                config_path=config_path, regression_outcome="pass"
            )
        self.assertFalse(result)
        self.assertIn("INVALID_REPRODUCTION", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "INVALID_REPRODUCTION",
        )
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["status"], "FAILED")
        self.assertEqual(
            [step["status"] for step in history["steps"]],
            ["SUCCESS", "SUCCESS", "SUCCESS"],
        )
        self.assertNotIn(
            "regression_test_protected", [event["type"] for event in history["events"]]
        )

    def test_collection_timeout_and_command_failures_are_not_red(self):
        config_path = self.bug_workflow_config()
        for index, outcome in enumerate(
            ("collection_error", "timeout", "command_error"), start=30
        ):
            with self.subTest(outcome=outcome):
                key = f"ABC-{index}"
                with patch(
                    "app.agents.configuration.available_backends",
                    return_value=self.bug_backends(self.fake_investigator()),
                ):
                    result, comment = self.run_issue(
                        key,
                        config_path=config_path,
                        regression_outcome=outcome,
                    )
                self.assertFalse(result)
                self.assertIn("REGRESSION_TEST_INFRASTRUCTURE_FAILED", comment)
                self.assertEqual(
                    self.registry.get(
                        key, source="jira", connection_id=JIRA.connection_id
                    )["error"],
                    "REGRESSION_TEST_INFRASTRUCTURE_FAILED",
                )
                history = RunStore(
                    self.root / "data" / "orchestrator.db"
                ).find_latest_run("jira", key, connection_id=JIRA.connection_id)
                self.assertEqual(history["status"], "FAILED")

    def test_regression_test_content_is_rechecked_after_execution(self):
        config_path = self.bug_workflow_config()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(self.fake_investigator()),
        ):
            result, comment = self.run_issue(
                config_path=config_path, regression_outcome="mutate_test"
            )
        self.assertFalse(result)
        self.assertIn("REGRESSION_TEST_MODIFIED_WORKTREE", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "REGRESSION_TEST_MODIFIED_WORKTREE",
        )

    def test_bug_workflow_cannot_add_an_implementer_step(self):
        config_path = self.bug_workflow_config()
        workflow_path = self.root / "workflows" / "bug-investigation.yaml"
        workflow_path.write_text(
            workflow_path.read_text(encoding="utf-8")
            + "  - {id: implement, type: agent, agent: implementer}\n",
            encoding="utf-8",
        )
        investigator = self.fake_investigator()
        writer = self.fake_test_writer()
        with patch(
            "app.agents.configuration.available_backends",
            return_value=self.bug_backends(investigator, writer),
        ):
            result, _comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "WORKFLOW_FAILED",
        )
        self.assertEqual(writer.calls, [])

    def test_alternate_bug_route_cannot_run_implementer_before_red(self):
        config_path = self.bug_workflow_config()
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["routing"]["by_source_and_type"]["jira"]["Bug"] = (
            "workflows/simple-change.yaml"
        )
        config["agents"]["implementer"] = {"backend": "implementation"}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        (self.root / "workflows" / "simple-change.yaml").write_text(
            "name: simple-change\nsteps:\n"
            "  - {id: implement, type: agent, agent: implementer}\n",
            encoding="utf-8",
        )
        implementer = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
        with patch(
            "app.agents.configuration.available_backends",
            return_value={"implementation": implementer},
        ):
            result, _comment = self.run_issue(config_path=config_path)
        self.assertFalse(result)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "WORKFLOW_FAILED",
        )
        self.assertEqual(implementer.calls, [])

    def test_failed_task_gate_publishes_reviewed_changes_and_marks_failure(self):
        config_path = self.bug_workflow_config()
        (self.root / "workflows" / "bug-investigation.yaml").write_text(
            "name: bug-gate\nsteps:\n"
            "  - {id: change, type: agent, agent: implementer}\n"
            "  - {id: gate, type: command, executable: git, args: [--definitely-invalid]}\n",
            encoding="utf-8",
        )
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["agents"]["implementer"] = {"backend": "fake"}
        config["routing"]["by_source_and_type"]["jira"]["Task"] = (
            "workflows/bug-investigation.yaml"
        )
        config_path.write_text(json.dumps(config), encoding="utf-8")

        class WritingAgent(FakeAgentBackend):
            async def execute(self, request):
                (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
                return await super().execute(request)

        agent = WritingAgent(AgentResult(True, 0, "", "", ""))
        with (
            patch(
                "app.agents.configuration.available_backends",
                return_value={
                    "fake": agent,
                    "writer": self.fake_test_writer(),
                    "review": self.fake_reviewer(),
                },
            ),
            patch(
                "app.repositories.git.workspace.GitWorkspace.commit", return_value="a" * 40
            ) as commit,
            patch("app.repositories.git.workspace.GitWorkspace.push", return_value="pushed") as push,
        ):
            result, comment = self.run_issue(config_path=config_path, item_type="Task")
        self.assertFalse(result)
        self.assertIn("Failed step: gate", comment)
        self.assertEqual(
            self.registry.get("ABC-1", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "WORKFLOW_FAILED",
        )
        self.assertIn("Publishing the reviewed changes", comment)
        commit.assert_called_once()
        push.assert_called_once()

    def test_workflow_route_selects_its_base_branch_before_worktree_creation(self):
        git(self.seed, "checkout", "-b", "workflow-base")
        (self.seed / "workflow-base-marker.txt").write_text(
            "from workflow-base\n", encoding="utf-8"
        )
        git(self.seed, "add", "workflow-base-marker.txt")
        git(self.seed, "commit", "-m", "Add workflow base marker")
        git(self.seed, "push", "origin", "workflow-base")
        git(self.seed, "checkout", "main")

        resolver = ConfiguredJiraRepositoryResolver(
            {
                "workspace_root": str(self.workspace_root),
                "repositories": {
                    "backend": {
                        "url": str(self.remote),
                        "local_path": str(self.root / "route-backend"),
                        "base_branch": "main",
                        "test_command": [sys.executable, "-c", "pass"],
                    }
                },
                "jira_projects": {"ABC": {"repository": "backend"}},
            }
        )
        config_path = self.bug_workflow_config()
        (self.root / "workflows" / "task.yaml").write_text(
            json.dumps(
                {
                    "name": "task",
                    "steps": [
                        {
                            "id": "generate",
                            "type": "command",
                            "executable": sys.executable,
                            "args": [
                                "-c",
                                "from pathlib import Path; Path('workflow-output.txt').write_text('done')",
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["agents"] = {}
        config["routing"]["by_source_and_type"]["jira"]["Task"] = {
            "workflow": "workflows/task.yaml",
            "base_branch": "workflow-base",
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")

        result, _comment = self.run_issue(
            config_path=config_path,
            resolver=resolver,
            item_type="Task",
        )

        # This command-only flow has no agent to review the generated diff.
        self.assertFalse(result)
        snapshot = self.registry.get(
            "ABC-1", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["base_branch"], "workflow-base")
        self.assertTrue(
            Path(snapshot["workspace"], "workflow-base-marker.txt").is_file()
        )

    def test_resolves_after_jira_and_publishes_tracked_and_untracked(self):
        self.assertFalse((self.root / "frontend").exists())
        result, comment = self.run_issue("WEB-2", item_type="Task")
        self.assertTrue(result)
        self.assertIn("Execution: SUCCESS", comment)
        self.assertIn("Repo: frontend", comment)
        expected_git = self.scoped_git("WEB-2")
        expected_branch = expected_git.default_branch("WEB-2")
        self.assertIn(f"Branch: {expected_branch}", comment)
        self.assertIn("Tests: PASS", comment)
        self.assertIn("Push: SUCCESS", comment)
        snapshot = self.registry.get(
            "WEB-2", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["status"], "SUCCESS")
        self.assertEqual(snapshot["repository"], "frontend")
        self.assertEqual(snapshot["base_branch"], "main")
        self.assertEqual(snapshot["branch"], expected_branch)
        self.assertEqual(
            snapshot["workspace"],
            str(expected_git.workspace_root / "WEB-2"),
        )
        self.assertEqual(snapshot["changed_files"], ["example.py", "new.txt"])
        self.assertEqual(snapshot["tests_status"], "PASS")
        self.assertEqual(snapshot["push_status"], "SUCCESS")
        self.assertEqual(
            snapshot["commit_sha"],
            git(self.remote, "rev-parse", f"refs/heads/{expected_branch}"),
        )
        self.assertIsNotNone(snapshot["finished_at"])
        self.assertTrue(all(event["timestamp"] for event in snapshot["events"]))
        phases = [event["message"] for event in snapshot["events"]]
        for phase in (
            "Loading Jira",
            "Resolving Repository",
            "Fetching Repository",
            "Preparing Branch",
            "Preparing Worktree",
            "Running Agent",
            "Checking Changes",
            "Running Tests",
            "Committing",
            "Pushing",
            "Success",
        ):
            self.assertIn(phase, phases)
        self.assertFalse((self.root / "backend").exists())
        persisted = RunStore(self.workspace_root / "data" / "orchestrator.db")
        history = persisted.find_latest_run(
            "jira", "WEB-2", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["type"], "Task")
        self.assertEqual(history["repository"], "frontend")
        self.assertEqual(history["base_branch"], "main")
        self.assertEqual(history["workflow_name"], "simple-change")
        self.assertEqual(
            next(
                event["payload"]["files"]
                for event in history["events"]
                if event["type"] == "changes_reviewed"
            ),
            ["example.py", "new.txt"],
        )
        self.assertEqual(
            [event["type"] for event in history["events"]][-2:],
            ["commit_created", "push_completed"],
        )
        self.assertEqual(
            history["events"][-2]["payload"]["sha"], snapshot["commit_sha"]
        )

    def test_bug_collects_evidence_and_persists_query_metadata(self):
        config_path = self.root / "config.json"
        workflow_dir = self.root / "workflows"
        workflow_dir.mkdir()
        (workflow_dir / "evidence.yaml").write_text(
            "name: evidence-only\nsteps:\n"
            "  - {id: inspect, type: command, executable: git, args: [status, --short]}\n",
            encoding="utf-8",
        )
        config_path.write_text(
            json.dumps(
                {
                    "routing": {"default": "workflows/evidence.yaml"},
                    "evidence": {
                        "identifier_patterns": {"session_id": [r"Do (?P<value>work)"]},
                        "projects": {"ABC": "logs"},
                        "sources": {
                            "logs": {
                                "type": "elasticsearch",
                                "url": "https://elastic.example.invalid",
                                "index": "logs-*",
                                "token_env": "ELASTIC_TOKEN",
                                "identifier_mapping": {"session_id": "session.id"},
                                "human_url": "https://kibana.example.invalid/app/discover",
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        async def collect(_provider, query):
            return EvidenceBundle(
                status=EvidenceStatus.EVIDENCE_FOUND,
                source="elasticsearch",
                identifiers={
                    name: list(values) for name, values in query.identifiers.items()
                },
                records=[LogRecord(message="private log")],
                human_url="https://kibana.example.invalid/app/discover",
            )

        with patch.object(ElasticEvidenceProvider, "collect", collect):
            self.run_issue(config_path=config_path)

        stored = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-1", connection_id=JIRA.connection_id
        )
        event = next(
            event for event in stored["events"] if event["type"] == "evidence_collected"
        )
        self.assertEqual(event["payload"]["status"], "evidence_found")
        self.assertEqual(event["payload"]["source"], "logs")
        self.assertEqual(event["payload"]["identifiers"], {"session_id": ["work"]})
        self.assertEqual(event["payload"]["record_count"], 1)
        self.assertNotIn("private log", str(stored))

    def test_jira_component_selects_the_repository_for_that_issue(self):
        result, comment = self.run_issue(
            "DYNAMIC-3", components=("Web UI",), item_type="Task"
        )

        self.assertTrue(result)
        self.assertIn("Repo: frontend", comment)
        self.assertEqual(
            self.registry.get(
                "DYNAMIC-3", source="jira", connection_id=JIRA.connection_id
            )["repository"],
            "frontend",
        )

    def test_dynamic_resolver_branch_is_used_for_worktree_commit_and_push(self):
        branch = "feature/DYNAMIC-4-monitor"
        git(self.seed, "checkout", "-b", branch)
        git(self.seed, "push", "origin", branch)
        configured = self.resolver.for_issue("DYNAMIC-4", ("Web UI",))
        dynamic_resolver = JiraRepositoryResolver(
            {"workspace_root": str(self.workspace_root)},
            Mock(),
            BitbucketCredentials("agent", "token"),
        )

        with patch.object(
            dynamic_resolver,
            "for_issue",
            return_value=Repository(
                configured.name,
                configured.git,
                configured.test_command,
                branch,
                branch_is_explicit=True,
            ),
        ):
            result, comment = self.run_issue(
                "DYNAMIC-4",
                components=("Web UI",),
                resolver=dynamic_resolver,
                item_type="Task",
            )

        self.assertTrue(result)
        self.assertIn(f"Branch: {branch}", comment)
        self.assertEqual(
            self.registry.get(
                "DYNAMIC-4", source="jira", connection_id=JIRA.connection_id
            )["branch"],
            branch,
        )
        self.assertTrue(
            git(self.remote, "show-ref", "--verify", f"refs/heads/{branch}")
        )

    def test_routes_jira_issue_type_to_configured_workflow(self):
        workflows = self.root / "workflows"
        workflows.mkdir()
        for name in ("default", "bug"):
            test_step_id = "verify" if name == "bug" else "tests"
            (workflows / f"{name}.yaml").write_text(
                f"name: {name}\nsteps:\n"
                "  - {id: setup, type: command, command: repository_setup}\n"
                "  - {id: implement, type: agent, agent: implementer}\n"
                "  - {id: setup-after-agent, type: command, command: repository_setup}\n"
                f"  - {{id: {test_step_id}, type: command, command: repository_tests}}\n",
                encoding="utf-8",
            )
        config_path = self.root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "routing": {
                        "default": "workflows/default.yaml",
                        "by_source_and_type": {"jira": {"Task": "workflows/bug.yaml"}},
                    }
                }
            ),
            encoding="utf-8",
        )

        result, _ = self.run_issue("ABC-20", config_path=config_path, item_type="Task")

        self.assertTrue(result)
        self.assertEqual(
            self.registry.get(
                "ABC-20", source="jira", connection_id=JIRA.connection_id
            )["workflow_name"],
            "bug",
        )
        self.assertTrue((self.root / "data" / "orchestrator.db").is_file())
        history = RunStore(self.root / "data" / "orchestrator.db").find_latest_run(
            "jira", "ABC-20", connection_id=JIRA.connection_id
        )
        self.assertEqual(history["steps"][-1]["step_id"], "verify")
        self.assertIn("tests_completed", [event["type"] for event in history["events"]])

    def test_invalid_workflow_never_starts_codex(self):
        config_path = self.root / "config.json"
        bad_workflow = self.root / "bad.yaml"
        bad_workflow.write_text("name: [\n", encoding="utf-8")

        async def unexpected_process(runner, request):
            self.fail(f"Unexpected workflow process: {request.executable}")

        for key, config in (
            ("ABC-21", {"routing": {"default": "missing.yaml"}}),
            ("ABC-22", {"routing": {"default": "bad.yaml"}}),
            ("ABC-23", {"agents": {"implementer": {"backend": "unknown"}}}),
        ):
            with self.subTest(key=key):
                config_path.write_text(json.dumps(config), encoding="utf-8")
                result, comment = self.run_issue(
                    key,
                    unexpected_process,
                    config_path=config_path,
                    item_type="Task",
                )
                self.assertFalse(result)
                self.assertEqual(
                    self.registry.get(
                        key, source="jira", connection_id=JIRA.connection_id
                    )["error"],
                    "WORKFLOW_FAILED",
                )
                self.assertIn("Phase: workflow", comment)
                workspace = self.scoped_git(key).workspace_root / key
                if key in {"ABC-21", "ABC-22"}:
                    self.assertFalse(workspace.exists())
                else:
                    self.assertEqual(
                        git(workspace, "log", "-1", "--format=%s"), "initial"
                    )

    def test_jira_report_failure_keeps_workflow_success_and_records_lifecycle_error(
        self,
    ):
        result, comment = self.run_issue(
            "ABC-24",
            comment_error=OSError("Jira comment unavailable"),
            item_type="Task",
        )

        self.assertFalse(result)
        self.assertIn("Execution: SUCCESS", comment)
        self.assertEqual(
            self.registry.get(
                "ABC-24", source="jira", connection_id=JIRA.connection_id
            )["error"],
            "JIRA_FAILED",
        )
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-24", connection_id=JIRA.connection_id)
        self.assertEqual(history["status"], "SUCCESS")
        self.assertEqual(history["events"][-1]["type"], "lifecycle_failed")
        self.assertEqual(history["events"][-1]["payload"]["code"], "JIRA_FAILED")

    def test_failed_workflow_and_jira_report_both_record_lifecycle_errors(self):
        async def fail_codex(runner, request):
            if request.executable == "codex.cmd":
                return ProcessResult(1, "", "", 0.0)
            return await self.real_process_run(runner, request)

        result, _ = self.run_issue(
            "ABC-25",
            fail_codex,
            comment_error=OSError("Jira comment unavailable"),
            item_type="Task",
        )

        self.assertFalse(result)
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-25", connection_id=JIRA.connection_id)
        self.assertEqual(history["status"], "FAILED")
        self.assertEqual(
            [event["payload"]["code"] for event in history["events"][-2:]],
            ["CODEX_FAILED", "JIRA_FAILED"],
        )

    def test_unknown_project_fails_without_preparing_git_or_running_codex(self):
        with (
            patch(
                "app.integrations.trackers.jira.client.JiraClient.fetch_issue",
                return_value=JiraIssue("OTHER-1", "Title", "Body", "Bug", ()),
            ),
            patch("app.integrations.trackers.jira.client.JiraClient.comment_on_issue") as comment,
            patch(
                "app.agents.backend.shutil.which",
                side_effect=AssertionError("Codex ran"),
            ),
        ):
            self.assertFalse(
                run(
                    "OTHER-1",
                    self.resolver,
                    registry=self.registry,
                    jira_client=JIRA,
                )
            )
        self.assertEqual(
            self.registry.get(
                "OTHER-1", source="jira", connection_id=JIRA.connection_id
            )["error"],
            "REPOSITORY_FAILED",
        )
        self.assertEqual(
            self.registry.get(
                "OTHER-1", source="jira", connection_id=JIRA.connection_id
            )["repository"],
            None,
        )
        self.assertIn("Execution: FAILED", comment.call_args.args[1])
        self.assertIn("Phase: repository", comment.call_args.args[1])
        self.assertIn("check the Jira component slug", comment.call_args.args[1])
        self.assertFalse((self.root / "backend").exists())

    def test_codex_failure_and_no_changes_skip_publication(self):
        for key, exit_code, error in (
            ("ABC-10", 1, "CODEX_FAILED"),
            ("ABC-11", 0, "NO_CHANGES"),
        ):
            if exit_code == 0:
                self.resolver.for_issue(key).test_command = [
                    default_python_test_command()[0],
                    "-c",
                    "pass",
                ]

            async def execute(runner, request, codex_exit=exit_code):
                if request.executable == "codex.cmd":
                    return ProcessResult(codex_exit, "", "", 0.0)
                if request.args[:1] == ["-c"] and codex_exit:
                    self.fail("Tests must not run after Codex failure or no changes")
                return await self.real_process_run(runner, request)

            result, comment = self.run_issue(key, execute, item_type="Task")
            self.assertFalse(result)
            self.assertIn("Execution: FAILED", comment)
            self.assertEqual(
                self.registry.get(key, source="jira", connection_id=JIRA.connection_id)[
                    "error"
                ],
                error,
            )
            if error == "CODEX_FAILED":
                self.assertIn("Backend: codex_cli", comment)
                self.assertIn("Error: CODEX_FAILED", comment)
            self.assertIsNone(
                self.registry.get(key, source="jira", connection_id=JIRA.connection_id)[
                    "commit_sha"
                ]
            )
            if error == "NO_CHANGES":
                history = RunStore(
                    self.workspace_root / "data" / "orchestrator.db"
                ).find_latest_run("jira", key, connection_id=JIRA.connection_id)
                self.assertEqual(history["events"][-1]["type"], "lifecycle_failed")
                self.assertEqual(history["events"][-1]["payload"]["code"], error)
            self.assertNotEqual(
                self.real_run(
                    [
                        "git",
                        "show-ref",
                        "--verify",
                        f"refs/heads/{self.scoped_git(key).default_branch(key)}",
                    ],
                    cwd=self.remote,
                    capture_output=True,
                ).returncode,
                0,
            )

    def test_failed_tests_still_commit_and_push_reviewed_changes(self):
        self.resolver.for_issue("ABC-3").test_command = [
            default_python_test_command()[0],
            "-c",
            "raise SystemExit(1)",
        ]
        result, comment = self.run_issue("ABC-3", item_type="Task")
        self.assertFalse(result)
        self.assertIn("Phase: tests", comment)
        self.assertIn("Failed step: tests", comment)
        self.assertIn("Exit code: 1", comment)
        self.assertIn("Commit:", comment)
        self.assertIn("Push: SUCCESS", comment)
        snapshot = self.registry.get(
            "ABC-3", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["error"], "TESTS_FAILED")
        self.assertEqual(snapshot["tests_status"], "FAILED")
        self.assertIsNotNone(snapshot["commit_sha"])
        self.assertEqual(snapshot["push_status"], "SUCCESS")
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-3", connection_id=JIRA.connection_id)
        self.assertEqual(history["status"], "FAILED")
        self.assertEqual(
            [event["type"] for event in history["events"][-3:]],
            ["commit_created", "push_completed", "lifecycle_failed"],
        )
        self.assertEqual(history["events"][-1]["payload"]["code"], "TESTS_FAILED")
        self.assertEqual(
            git(
                self.scoped_git("ABC-3").workspace_root / "ABC-3",
                "log",
                "-1",
                "--format=%s",
            ),
            "[ABC-3] Update example",
        )
        self.assertEqual(
            git(
                self.remote,
                "rev-parse",
                f"refs/heads/{self.scoped_git('ABC-3').default_branch('ABC-3')}",
            ),
            snapshot["commit_sha"],
        )
        self.assertTrue(
            (self.scoped_git("ABC-3").workspace_root / "ABC-3" / "example.py").is_file()
        )

    def test_dependency_setup_failure_after_agent_still_publishes_changes(self):
        real_process_run = self.real_process_run
        install_attempts = 0

        async def fail_second_install(runner, request):
            nonlocal install_attempts
            if request.executable == "codex.cmd":
                (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
                (request.cwd / "new.txt").write_text("new\n", encoding="utf-8")
                return ProcessResult(0, "", "", 0.0)
            if request.args[:2] == ["--system-certs", "pip"]:
                install_attempts += 1
                if install_attempts == 2:
                    return ProcessResult(1, "", "private index unavailable", 0.0)
            return await real_process_run(runner, request)

        result, comment = self.run_issue("ABC-9", fail_second_install, item_type="Task")

        self.assertFalse(result)
        self.assertIn("Phase: workflow", comment)
        self.assertIn("Failed step: setup-after-agent", comment)
        self.assertIn("Commit:", comment)
        self.assertIn("Push: SUCCESS", comment)
        snapshot = self.registry.get(
            "ABC-9", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["error"], "WORKFLOW_FAILED")
        self.assertEqual(snapshot["push_status"], "SUCCESS")
        self.assertEqual(
            git(
                self.remote,
                "rev-parse",
                f"refs/heads/{self.scoped_git('ABC-9').default_branch('ABC-9')}",
            ),
            snapshot["commit_sha"],
        )
        self.assertTrue((self.scoped_git("ABC-9").workspace_root / "ABC-9").is_dir())

    def test_tests_cannot_create_files_after_inspection(self):
        async def execute(runner, request):
            if request.args[:1] == ["-c"]:
                (request.cwd / "generated.txt").write_text("unsafe", encoding="utf-8")
                return ProcessResult(0, "", "", 0.0)
            return await self.execute(runner, request)

        result, comment = self.run_issue("ABC-4", execute, item_type="Task")
        self.assertFalse(result)
        self.assertIn("Phase: verification", comment)
        self.assertEqual(
            self.registry.get("ABC-4", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "GIT_FAILED",
        )
        self.assertIsNone(
            self.registry.get("ABC-4", source="jira", connection_id=JIRA.connection_id)[
                "commit_sha"
            ]
        )
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-4", connection_id=JIRA.connection_id)
        self.assertEqual(history["events"][-1]["payload"]["code"], "GIT_FAILED")

    def test_tests_cannot_change_reviewed_untracked_file_contents(self):
        async def execute(runner, request):
            if request.executable == "codex.cmd":
                (request.cwd / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
                (request.cwd / "generated.txt").write_text(
                    "reviewed\n", encoding="utf-8"
                )
                return ProcessResult(0, "", "", 0.0)
            if request.args[:1] == ["-c"]:
                (request.cwd / "generated.txt").write_text(
                    "changed after review\n", encoding="utf-8"
                )
                return ProcessResult(0, "", "", 0.0)
            return await self.execute(runner, request)

        result, comment = self.run_issue("ABC-5", execute, item_type="Task")

        self.assertFalse(result)
        self.assertIn("Phase: verification", comment)
        snapshot = self.registry.get(
            "ABC-5", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["error"], "GIT_FAILED")
        self.assertIsNone(snapshot["commit_sha"])
        self.assertNotEqual(
            self.real_run(
                [
                    "git",
                    "show-ref",
                    "--verify",
                    f"refs/heads/{self.scoped_git('ABC-5').default_branch('ABC-5')}",
                ],
                cwd=self.remote,
                capture_output=True,
            ).returncode,
            0,
        )

    def test_codex_launch_error_hides_secrets_from_registry_and_jira(self):
        async def execute(runner, request):
            if request.executable == "codex.cmd":
                raise OSError("private-token in process environment")
            return await self.real_process_run(runner, request)

        errors = io.StringIO()
        with redirect_stderr(errors):
            result, comment = self.run_issue("ABC-7", execute, item_type="Task")
        self.assertFalse(result)
        self.assertEqual(
            self.registry.get("ABC-7", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "CODEX_FAILED",
        )
        self.assertNotIn("private-token", comment)
        self.assertIn("backend: codex_cli", comment.lower())
        self.assertIn("error: codex_failed", comment.lower())
        self.assertNotIn("process environment", comment.lower())
        self.assertNotIn("private-token", errors.getvalue())

    def test_tests_output_redacts_jira_credentials_in_console(self):
        async def execute(runner, request):
            if request.args[:1] == ["-c"]:
                self.assertNotIn("JIRA_TOKEN", request.env)
                self.assertNotIn("JIRA_URL", request.env)
                return ProcessResult(
                    0, "token=private-token", "https://jira.invalid/private", 0.0
                )
            return await self.execute(runner, request)

        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, {"JIRA_URL": "https://jira.invalid/private"}),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            result, _ = self.run_issue("ABC-8", execute, item_type="Task")
        self.assertTrue(result)
        self.assertNotIn("private-token", output.getvalue())
        self.assertNotIn("/private", errors.getvalue())

    def test_commit_failure_skips_push_and_push_failure_retains_sha(self):
        with (
            patch.object(
                GitWorkspace, "commit", side_effect=GitError("commit", "secret-token")
            ),
            patch.object(GitWorkspace, "push") as push,
        ):
            result, comment = self.run_issue("ABC-5", item_type="Task")
        push.assert_not_called()
        self.assertFalse(result)
        self.assertIn("Phase: commit", comment)
        self.assertNotIn("secret-token", comment)
        self.assertNotIn(
            "secret-token",
            str(
                self.registry.get(
                    "ABC-5", source="jira", connection_id=JIRA.connection_id
                )
            ),
        )
        self.assertEqual(
            self.registry.get("ABC-5", source="jira", connection_id=JIRA.connection_id)[
                "error"
            ],
            "COMMIT_FAILED",
        )
        self.assertIsNone(
            self.registry.get("ABC-5", source="jira", connection_id=JIRA.connection_id)[
                "push_status"
            ]
        )
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-5", connection_id=JIRA.connection_id)
        self.assertEqual(history["events"][-1]["payload"]["code"], "COMMIT_FAILED")

        with (
            patch.dict(os.environ, {"JIRA_TOKEN": "private-token"}),
            patch.object(
                GitWorkspace,
                "push",
                side_effect=GitError(
                    "push", "remote rejected: non-fast-forward; token=private-token"
                ),
            ),
        ):
            result, comment = self.run_issue("ABC-6", item_type="Task")
        self.assertFalse(result)
        self.assertIn("Phase: push", comment)
        self.assertIn("commit retained:", comment)
        snapshot = self.registry.get(
            "ABC-6", source="jira", connection_id=JIRA.connection_id
        )
        self.assertEqual(snapshot["error"], "PUSH_FAILED")
        self.assertIsNotNone(snapshot["commit_sha"])
        self.assertEqual(
            snapshot["commit_sha"],
            git(self.scoped_git("ABC-6").workspace_root / "ABC-6", "rev-parse", "HEAD"),
        )
        self.assertNotIn("private-token", str(snapshot))
        history = RunStore(
            self.workspace_root / "data" / "orchestrator.db"
        ).find_latest_run("jira", "ABC-6", connection_id=JIRA.connection_id)
        self.assertEqual(
            [event["type"] for event in history["events"]][-2:],
            ["push_failed", "lifecycle_failed"],
        )
        push_failure = history["events"][-2]["payload"]
        self.assertIn("non-fast-forward", push_failure["detail"])
        self.assertNotIn("private-token", push_failure["detail"])
        self.assertEqual(history["events"][-1]["payload"]["code"], "PUSH_FAILED")

    def test_ready_issue_passes_registry_after_claim(self):
        import asyncio

        async def process():
            with (
                patch(
                    "app.integrations.trackers.jira.client.JiraClient.change_issue_label_async",
                    return_value=True,
                ) as label,
                patch("app.integrations.trackers.jira.orchestrator.run", return_value=True) as work,
            ):
                await process_ready_issue(
                    "ABC-1",
                    self.resolver,
                    None,
                    registry=self.registry,
                    jira_client=JIRA,
                )
            self.assertEqual(
                label.call_args_list[0].args,
                ("ABC-1", "agent-ready", "agent-processing"),
            )
            work.assert_called_once_with(
                "ABC-1",
                self.resolver,
                None,
                self.registry,
                cancellation=None,
                config_path=None,
                store=None,
                workspace_retention=None,
                jira_client=JIRA,
            )
            self.assertEqual(
                label.call_args_list[-1].args,
                ("ABC-1", "agent-processing", "agent-done"),
            )

        asyncio.run(process())
