import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from app.agents.backend import FakeAgentBackend
from app.agents.mcp.session import submission_session_for
from app.agents.policy import AgentPolicy, SubmissionContract, SubmissionMode
from app.domain import AgentResult
from app.integrations.forges.bitbucket.client import (
    BitbucketCredentials,
    PullRequestContext,
    PullRequestRef,
)
from app.integrations.forges.bitbucket.composition import create_bitbucket_workspace
from app.integrations.forges.bitbucket.fix import BitbucketFixProcessor
from app.integrations.forges.bitbucket.fix_requests import BitbucketFixRequests
from app.integrations.forges.bitbucket.poller import BitbucketPoller
from app.integrations.forges.bitbucket.workspace import BitbucketWorkspace
from app.run_registry import RunRegistry
from app.storage.persistence import RunStore
from tests.integrations.forges.bitbucket.test_bitbucket_workspace import git


class FixBackend(FakeAgentBackend):
    def __init__(self, result):
        super().__init__(result)
        self.responses = []

    async def execute(self, request):
        self.calls.append(request)
        result = self.responses.pop(0) if self.responses else self.result
        if result.parsed_output["payload"]["status"] == "fixed":
            (request.cwd / "src.py").write_text("value = 2\n", encoding="utf-8")
        return result


class FixClient:
    base_url = "https://bb"
    credentials = BitbucketCredentials("reviewer", "token")

    def __init__(self, context):
        self.context = context
        self.replies = []
        self.reply_calls = []
        self.fail_reply = False

    def pull_request_context(self, ref):
        return self.context

    def add_comment(self, ref, text, **kwargs):
        if self.fail_reply:
            raise RuntimeError("Temporary reply failure")
        self.replies.append(text)
        self.reply_calls.append((text, kwargs))


class BitbucketFixTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.seed = self.root / "seed"
        self.remote = self.root / "remote.git"
        self.branch = "feature/IAGAVSEG-704-restaurar-integracion"
        git("init", "-b", self.branch, str(self.seed), cwd=self.root)
        git("config", "user.email", "test@example.com", cwd=self.seed)
        git("config", "user.name", "Test", cwd=self.seed)
        (self.seed / "src.py").write_text("value = 1\n", encoding="utf-8")
        git("add", "src.py", cwd=self.seed)
        git("commit", "-m", "initial", cwd=self.seed)
        self.head = git("rev-parse", "HEAD", cwd=self.seed)
        git("clone", "--bare", str(self.seed), str(self.remote), cwd=self.root)
        repo = {"id": 1, "slug": "repo"}
        self.comment = {
            "id": 42,
            "author": {"slug": "reviewer"},
            "threadResolved": True,
            "threadResolvedDate": 2000,
            "text": "<!-- agent-review:v1:0123456789abcdef -->\n<!-- agent-review:v1:fix:0123456789abcdef -->\nCorrect value",
        }
        self.context = PullRequestContext(
            PullRequestRef("PAY", "repo", 7, "https://bb/pr/7"),
            {
                "state": "OPEN",
                "fromRef": {
                    "id": f"refs/heads/{self.branch}",
                    "latestCommit": self.head,
                    "repository": repo,
                },
                "toRef": {
                    "id": f"refs/heads/{self.branch}",
                    "latestCommit": self.head,
                    "repository": repo,
                },
            },
            [{"id": 1, "createdDate": 1000, "comment": self.comment}],
            [],
            [],
        )
        self.store = RunStore(self.root / "state.db")
        self.client = FixClient(self.context)
        self.fix_requests.request_pr_fix(self.context.ref.external_id, self.comment)
        self.workspace = BitbucketWorkspace(
            self.root / "cache",
            self.client.credentials,
            connection_id=self.client.base_url,
        )
        self.backend = FixBackend(
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                parsed_output={
                    "kind": "pr_fix",
                    "payload": {"status": "fixed", "summary": "Valor corregido."},
                },
            )
        )
        config = self.root / "config.json"
        config.write_text(
            json.dumps({"agents": {"implementer": {"backend": "fake"}}}),
            encoding="utf-8",
        )
        self.processor = BitbucketFixProcessor(
            self.client,
            self.workspace,
            config,
            self.store,
            RunRegistry(),
            {"fake": self.backend},
        )
        self.config_path = config
        self.validation_ok = True
        self.validation_exit_codes = []
        self.setup_exit_code = 0

    @property
    def fix_requests(self):
        return BitbucketFixRequests(self.store, self.client.base_url)

    def run_request(self, request=None):
        from app.runtime.process_runner import ProcessResult
        from app.workflows.engine import WorkflowEngine

        async def setup(*args, **kwargs):
            workspace = args[0]
            python = (
                workspace
                / ".venv"
                / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            )
            python.parent.mkdir(parents=True, exist_ok=True)
            python.touch()
            (workspace / ".venv" / ".gitignore").write_text("*\n", encoding="utf-8")
            return ProcessResult(self.setup_exit_code, "", "", 0)

        async def command(*args):
            exit_code = (
                self.validation_exit_codes.pop(0)
                if self.validation_exit_codes
                else 0
                if self.validation_ok
                else 1
            )
            output = (
                "FAILED tests/test_validators.py::test_postal_code - AssertionError\n"
                if exit_code
                else "2 passed\n"
            )
            request = args[0]
            git("config", "user.email", "test@example.com", cwd=request.cwd)
            git("config", "user.name", "Test", cwd=request.cwd)
            report = Path(request.args[request.args.index("--junitxml") + 1])
            report.write_text(
                '<testsuite><testcase name="validation">'
                + (
                    '<failure type="AssertionError">failed</failure>'
                    if exit_code
                    else ""
                )
                + "</testcase></testsuite>",
                encoding="utf-8",
            )
            return ProcessResult(
                exit_code, output, "pytest output\n" if exit_code else "", 0
            )

        with (
            patch.object(self.workspace, "_clone_url", return_value=str(self.remote)),
            patch.object(
                self.workspace,
                "_git_auth_environment",
                side_effect=lambda: nullcontext(os.environ.copy()),
            ),
            patch("app.testing.profiles.prepare_python_workspace", side_effect=setup),
            patch.object(WorkflowEngine, "_command_request", return_value=None),
            patch("app.runtime.process_runner.ProcessRunner.run", side_effect=command),
        ):
            self.processor._run(
                self.context,
                request
                if request is not None
                else self.fix_requests.pending_pr_fixes(self.context.ref.external_id)[
                    0
                ],
            )

    def test_fix_validates_commits_pushes_and_replies_once(self):
        self.run_request()
        sha = git("rev-parse", self.branch, cwd=self.remote)
        self.assertNotEqual(sha, self.head)
        self.assertEqual(
            git("show", f"{self.branch}:src.py", cwd=self.remote), "value = 2"
        )
        self.assertEqual(
            git("show", "-s", "--format=%s", sha, cwd=self.remote),
            "IAGAVSEG-704: fix: apply PR #7 finding 42",
        )
        self.assertIn(sha, self.client.replies[-1])
        self.fix_requests.request_pr_fix(self.context.ref.external_id, self.comment)
        self.assertEqual(
            self.fix_requests.pending_pr_fixes(self.context.ref.external_id), []
        )

    def test_fix_requires_one_jira_key_in_the_source_branch(self):
        self.context.details["fromRef"]["id"] = "refs/heads/topic"
        with self.assertLogs("app.integrations.forges.bitbucket.fix", level="ERROR"):
            self.run_request()
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)
        self.assertIn("exactamente una clave Jira", self.client.replies[-1])

    def test_neutral_commit_policy_fixes_and_pushes_branch_without_tracker_key(self):
        branch = "feature/free-form"
        git("branch", branch, self.head, cwd=self.seed)
        git("push", str(self.remote), f"{branch}:{branch}", cwd=self.seed)
        self.context.details["fromRef"]["id"] = f"refs/heads/{branch}"

        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["pr_fix"] = {"commit_policy": "neutral"}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.processor.config = config
        self.workspace = create_bitbucket_workspace(
            self.root / "cache",
            self.client.credentials,
            config,
            connection_id=self.client.base_url,
        )
        self.processor.workspace = self.workspace

        self.run_request()

        sha = git("rev-parse", branch, cwd=self.remote)
        self.assertNotEqual(sha, self.head)
        self.assertEqual(git("show", f"{branch}:src.py", cwd=self.remote), "value = 2")
        self.assertEqual(
            git("show", "-s", "--format=%s", sha, cwd=self.remote),
            "fix: apply PR #7 finding 42",
        )
        self.assertIn(sha, self.client.replies[-1])

    def test_fix_submission_is_required_and_round_trips_through_mcp(self):
        policy = AgentPolicy(
            submission=SubmissionContract(SubmissionMode.PR_FIX, required=True)
        )
        with submission_session_for(policy) as session:
            self.assertIsNotNone(session)
            self.assertEqual(session.tool_name, "submit_pr_fix")
            self.assertIsNotNone(session.read_result().error)
            session._result_path.write_text(
                json.dumps(
                    {
                        "mode": "pr_fix",
                        "calls": 1,
                        "payload": {
                            "status": "already_resolved",
                            "summary": "Ya está corregido.",
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(session.read_result().value["kind"], "pr_fix")

    def test_repeated_validation_failure_uses_bounded_agent_attempts(self):
        self.validation_ok = False
        with self.assertLogs("app.integrations.forges.bitbucket.fix", level="ERROR"):
            self.run_request()
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)
        self.assertIn("tests siguen fallando", self.client.replies[-1])
        self.assertEqual(len(self.backend.calls), 3)
        workflow_rows = self.store.list_runs(20)
        self.assertEqual(len({row["work_item_id"] for row in workflow_rows}), 1)
        fix_item = self.store.find_by_external_id(
            "bitbucket_pr",
            self.context.ref.external_id,
            connection_id=self.client.base_url,
        )
        self.assertRegex(
            fix_item["source_metadata"]["fix_execution_id"], r"^[0-9a-f]{32}$"
        )
        self.assertNotIn("fix_execution_id", self.backend.calls[0].prompt)
        self.assertEqual(
            {row["workflow_name"] for row in workflow_rows},
            {
                "bitbucket-pr-fix-attempt-1",
                "pr-fix-validation",
                "bitbucket-pr-fix-attempt-2",
                "bitbucket-pr-fix-attempt-3",
            },
        )
        self.assertEqual(
            self.processor.registry.get(
                self.context.ref.external_id,
                source="bitbucket_pr",
                connection_id=self.client.base_url,
            )["status"],
            "FAILED",
        )

    def test_test_failure_returns_diagnostics_to_implementer_and_revalidates(self):
        self.validation_exit_codes = [1, 0]
        self.backend.responses = [
            self.backend.result,
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                parsed_output={
                    "kind": "pr_fix",
                    "payload": {
                        "status": "fixed",
                        "summary": "Ajustado para pasar la prueba.",
                    },
                },
            ),
        ]

        self.run_request()

        self.assertEqual(len(self.backend.calls), 2)
        retry_prompt = self.backend.calls[1].prompt
        self.assertIn("validation_retry", retry_prompt)
        self.assertIn("FAILED tests/test_validators.py::test_postal_code", retry_prompt)
        self.assertIn("Ajustado para pasar la prueba.", self.client.replies[-1])
        self.assertNotEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)

    def test_cannot_fix_stops_retries_and_does_not_publish(self):
        self.validation_exit_codes = [1]
        self.backend.responses = [
            self.backend.result,
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                parsed_output={
                    "kind": "pr_fix",
                    "payload": {
                        "status": "cannot_fix",
                        "summary": "El fallo no está relacionado con el cambio.",
                    },
                },
            ),
        ]

        self.run_request()

        self.assertEqual(len(self.backend.calls), 2)
        self.assertIn("no puede corregir los tests", self.client.replies[-1])
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)

    def test_unrelated_test_failure_does_not_discard_the_validated_fix(self):
        self.validation_exit_codes = [1]
        self.backend.responses = [
            self.backend.result,
            AgentResult(
                True,
                0,
                "",
                "",
                "",
                parsed_output={
                    "kind": "pr_fix",
                    "payload": {
                        "status": "tests_unrelated",
                        "summary": "test_date_validation no depende del cambio de inmuebles.",
                    },
                },
            ),
        ]

        self.run_request()

        self.assertEqual(len(self.backend.calls), 2)
        validation_runs = [
            row
            for row in self.store.list_runs(20)
            if row["workflow_name"] == "pr-fix-validation"
        ]
        self.assertEqual(len(validation_runs), 1)
        sha = git("rev-parse", self.branch, cwd=self.remote)
        self.assertNotEqual(sha, self.head)
        self.assertEqual(
            git("show", f"{self.branch}:src.py", cwd=self.remote), "value = 2"
        )
        self.assertIn("test_date_validation", self.client.replies[-1])
        self.assertEqual(self.client.replies[-1].count("test_date_validation"), 1)
        self.assertIn("no ha quedado en verde", self.client.replies[-1])
        self.assertIn("publicada", self.client.replies[-1])
        self.assertIn(sha, self.client.replies[-1])
        self.assertNotIn("pruebas correctas", self.client.replies[-1])

    def test_setup_failure_does_not_retry_implementer(self):
        self.setup_exit_code = 1

        self.run_request()

        self.assertEqual(len(self.backend.calls), 1)
        self.assertIn("preparación o ejecución", self.client.replies[-1])
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)

    def test_result_for_resolved_comment_is_posted_outside_the_thread(self):
        request = {"comment_id": 42, "comment": dict(self.comment)}
        self.comment.pop("threadResolved")
        self.processor._reply(self.context, request, "Mejora aplicada.")

        text, kwargs = self.client.reply_calls[-1]
        self.assertNotIn("parent_comment_id", kwargs)
        self.assertIn("Resultado de la propuesta #42", text)

    def test_result_for_open_comment_remains_a_thread_reply(self):
        self.comment["threadResolved"] = False
        request = {"comment_id": 42, "comment": self.comment}

        self.processor._reply(self.context, request, "Mejora aplicada.")

        _, kwargs = self.client.reply_calls[-1]
        self.assertEqual(kwargs, {"parent_comment_id": 42})

    def test_failed_result_delivery_retries_without_new_correction_run(self):
        key = self.context.ref.external_id
        self.fix_requests.update_pr_fix(
            key,
            42,
            "RESULT_READY",
            result="No se aplicó la mejora. La validación falló.",
            delivery={"outcome": "FAILED"},
        )
        self.client.fail_reply = True
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.run_request()
        self.assertEqual(self.backend.calls, [])
        self.assertIsNone(
            self.processor.registry.get(
                key, source="bitbucket_pr", connection_id=self.client.base_url
            )
        )
        self.assertEqual(
            self.fix_requests.pending_pr_fixes(key)[0]["status"], "RESULT_READY"
        )
        self.client.fail_reply = False
        self.run_request()
        self.assertIsNone(
            self.processor.registry.get(
                key, source="bitbucket_pr", connection_id=self.client.base_url
            )
        )
        self.fix_requests.request_pr_fix(key, self.comment)
        self.assertEqual(self.fix_requests.pending_pr_fixes(key), [])

    def test_already_resolved_does_not_commit_or_run_validation(self):
        self.backend.result.parsed_output["payload"]["status"] = "already_resolved"
        self.run_request()
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), self.head)

    def test_reply_failure_after_push_does_not_rerun_agent_after_restart(self):
        self.client.fail_reply = True
        with (
            self.assertLogs("app.integrations.forges.bitbucket.fix", level="ERROR"),
            self.assertRaises(RuntimeError),
        ):
            self.run_request()
        sha = git("rev-parse", self.branch, cwd=self.remote)
        self.processor.store = self.store = RunStore(self.root / "state.db")
        self.client.fail_reply = False
        self.run_request()
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), sha)

    def test_committed_legacy_sha_survives_restart_without_rerunning_agent(self):
        key = self.context.ref.external_id
        legacy = self.workspace._legacy_mirror_path(self.context.ref)
        legacy.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--mirror", str(self.remote), str(legacy), cwd=self.root)
        checkout = self.root / "durable-fix"
        git("clone", str(legacy), str(checkout), cwd=self.root)
        git("config", "user.email", "test@example.com", cwd=checkout)
        git("config", "user.name", "Test", cwd=checkout)
        (checkout / "src.py").write_text("value = 2\n", encoding="utf-8")
        git("add", "src.py", cwd=checkout)
        git(
            "commit",
            "-m",
            "IAGAVSEG-704: fix: apply PR #7 finding 42",
            cwd=checkout,
        )
        sha = git("rev-parse", "HEAD", cwd=checkout)
        git("push", "origin", self.branch, cwd=checkout)
        git(
            "update-ref",
            "refs/agent-fixes/7/42",
            sha,
            cwd=legacy,
        )
        delivery = {
            "sha": sha,
            "fromRef": dict(self.context.details["fromRef"]),
            "summary": "Valor corregido.",
        }
        self.fix_requests.update_pr_fix(key, 42, "COMMITTED", delivery=delivery)

        reopened_store = RunStore(self.root / "state.db")
        scoped_workspace = create_bitbucket_workspace(
            self.root / "cache",
            self.client.credentials,
            self.processor.config,
            connection_id=self.client.base_url,
        )
        restarted_backend = FixBackend(self.backend.result)
        restarted_processor = BitbucketFixProcessor(
            self.client,
            scoped_workspace,
            self.config_path,
            reopened_store,
            RunRegistry(),
            {"fake": restarted_backend},
        )
        self.store = reopened_store
        self.workspace = scoped_workspace
        self.processor = restarted_processor
        claim = self.fix_requests.claim_pr_fix(key, 42)
        self.assertIsNotNone(claim)
        self.assertEqual(claim["status"], "COMMITTED")

        self.run_request(claim)

        self.assertEqual(restarted_backend.calls, [])
        self.assertEqual(git("rev-parse", self.branch, cwd=self.remote), sha)
        self.assertIn(sha, self.client.replies[-1])
        self.assertEqual(self.fix_requests.pending_pr_fixes(key), [])
        self.assertTrue(legacy.is_dir())

    def test_failed_push_repairs_legacy_commit_before_retrying(self):
        original = self.workspace.commit_fix

        def legacy_commit(worktree, context, comment_id, files):
            original_sha = original(worktree, context, comment_id, files)
            git(
                "commit",
                "--amend",
                "-m",
                "fix: apply PR #7 finding 42",
                cwd=worktree,
            )
            sha = git("rev-parse", "HEAD", cwd=worktree)
            git(
                "update-ref",
                f"refs/agent-fixes/{context.ref.pull_request_id}/{comment_id}",
                sha,
                cwd=worktree,
            )
            self.assertNotEqual(sha, original_sha)
            return sha

        with (
            patch.object(self.workspace, "commit_fix", side_effect=legacy_commit),
            patch.object(
                self.workspace,
                "prepare_fix_commit",
                side_effect=lambda _context, sha, _comment_id: sha,
            ),
            patch.object(
                self.workspace, "push_fix", side_effect=RuntimeError("Push unavailable")
            ),
            self.assertLogs("app.integrations.forges.bitbucket.fix", level="ERROR"),
            self.assertRaises(RuntimeError),
        ):
            self.run_request()
        job = self.fix_requests.pending_pr_fixes(self.context.ref.external_id)[0]
        self.assertEqual(job["status"], "COMMITTED")
        legacy_sha = job["delivery"]["sha"]
        self.run_request()
        sha = git("rev-parse", self.branch, cwd=self.remote)
        self.assertNotEqual(sha, legacy_sha)
        self.assertEqual(
            git("show", "-s", "--format=%s", sha, cwd=self.remote),
            "IAGAVSEG-704: fix: apply PR #7 finding 42",
        )
        self.assertEqual(len(self.backend.calls), 1)

    def test_branch_change_during_correction_does_not_publish_old_commit(self):
        original = self.workspace.commit_fix

        def concurrent_commit(*args):
            sha = original(*args)
            (self.seed / "src.py").write_text("value = 3\n", encoding="utf-8")
            git("commit", "-am", "Concurrent change", cwd=self.seed)
            head = git("rev-parse", "HEAD", cwd=self.seed)
            git("push", str(self.remote), self.branch, cwd=self.seed)
            self.context.details["fromRef"]["latestCommit"] = head
            return sha

        with patch.object(self.workspace, "commit_fix", side_effect=concurrent_commit):
            self.run_request()
        self.assertEqual(
            git("show", f"{self.branch}:src.py", cwd=self.remote), "value = 3"
        )
        self.assertIn("rama de la PR cambió", self.client.replies[-1])


class FixRetryStoreTest(unittest.TestCase):
    def test_claim_recovery_is_scoped_to_one_provider_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "state.db")
            first = BitbucketFixRequests(store, "https://bb-a.invalid")
            second = BitbucketFixRequests(store, "https://bb-b.invalid")
            comment = {
                "id": 42,
                "threadResolved": True,
                "threadResolvedDate": 2000,
                "text": "<!-- agent-review:v1:0123456789abcdef -->\n"
                "<!-- agent-review:v1:fix:0123456789abcdef -->",
            }
            first.request_pr_fix("PR", comment)
            second.request_pr_fix("PR", comment)
            self.assertIsNotNone(first.claim_pr_fix("PR", 42))
            self.assertIsNotNone(second.claim_pr_fix("PR", 42))

            first.recover_pr_fix_claims()

            self.assertIsNotNone(first.claim_pr_fix("PR", 42))
            self.assertIsNone(second.claim_pr_fix("PR", 42))

    def test_new_resolution_retries_failure_once_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            store = RunStore(path)
            requests = BitbucketFixRequests(store, "https://bb")
            comment = {
                "id": 42,
                "threadResolved": True,
                "threadResolvedDate": None,
                "text": "<!-- agent-review:v1:0123456789abcdef -->\n"
                "<!-- agent-review:v1:fix:0123456789abcdef -->",
            }
            requests.request_pr_fix("PR", comment)
            requests.update_pr_fix("PR", 42, "DONE", retryable=True)
            requests.request_pr_fix("PR", comment)
            self.assertEqual(requests.pending_pr_fixes("PR"), [])
            comment["threadResolvedDate"] = 3000
            requests.request_pr_fix("PR", comment)
            pending = requests.pending_pr_fixes("PR")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["status"], "PENDING")
            self.assertIsNone(pending[0]["result"])
            requests.update_pr_fix("PR", 42, "DONE", retryable=True)
            store = RunStore(path)
            requests = BitbucketFixRequests(store, "https://bb")
            requests.request_pr_fix("PR", comment)
            self.assertEqual(requests.pending_pr_fixes("PR"), [])
            comment["threadResolvedDate"] = 4000
            requests.request_pr_fix("PR", comment)
            self.assertEqual(len(requests.pending_pr_fixes("PR")), 1)

    def test_legacy_failure_can_retry_but_success_and_active_delivery_cannot(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunStore(Path(directory) / "state.db")
            requests = BitbucketFixRequests(store, "https://bb")
            comment = {
                "id": 42,
                "threadResolved": True,
                "threadResolvedDate": 2000,
                "text": "<!-- agent-review:v1:0123456789abcdef -->\n"
                "<!-- agent-review:v1:fix:0123456789abcdef -->",
            }
            requests.request_pr_fix("PR", comment)
            requests.update_pr_fix("PR", 42, "DONE", retryable=True)
            comment["threadResolvedDate"] = 3000
            requests.request_pr_fix("PR", comment)
            self.assertEqual(len(requests.pending_pr_fixes("PR")), 1)
            requests.update_pr_fix("PR", 42, "COMMITTED", delivery={"sha": "abc"})
            comment["threadResolvedDate"] = 4000
            requests.request_pr_fix("PR", comment)
            self.assertEqual(requests.pending_pr_fixes("PR")[0]["status"], "COMMITTED")
            requests.update_pr_fix("PR", 42, "DONE", retryable=False)
            requests.request_pr_fix("PR", comment)
            self.assertEqual(requests.pending_pr_fixes("PR"), [])


class FixPollingTest(unittest.IsolatedAsyncioTestCase):
    async def test_fix_and_review_markers_dispatch_separately_and_ignore_forged_offer(
        self,
    ):
        from tests.integrations.forges.bitbucket.test_bitbucket_poller import (
            FakeBitbucketClient,
        )

        with tempfile.TemporaryDirectory() as directory:
            client = FakeBitbucketClient()
            store = RunStore(Path(directory) / "state.db")
            reviews, fixes = [], []

            async def review(*args):
                reviews.append(args)

            async def fix(context, job):
                fixes.append(job)
                poller.fix_requests.update_pr_fix(
                    context.ref.external_id, job["comment_id"], "DONE"
                )

            poller = BitbucketPoller(60, client, store, review, process_fix=fix)
            await poller._poll_once()
            for comment_id, marker, author in [
                (
                    10,
                    "<!-- agent-review:v1:0123456789abcdef -->\n<!-- agent-review:v1:fix:0123456789abcdef -->",
                    "reviewer",
                ),
                (
                    11,
                    "<!-- agent-review:v1:0123456789abcdef -->\n<!-- agent-review:v1:fix:0123456789abcdef -->",
                    "developer",
                ),
            ]:
                client.context.activities.append(
                    {
                        "id": comment_id,
                        "createdDate": 100,
                        "comment": {
                            "id": comment_id,
                            "text": marker,
                            "author": {"slug": author},
                            "threadResolved": True,
                            "threadResolvedDate": 2000,
                        },
                    }
                )
            await poller._poll_once()
            await poller._poll_once()
            self.assertEqual([job["comment_id"] for job in fixes], [10])
            self.assertEqual(len(reviews), 1)
            client.context.activities.append(
                {
                    "id": 12,
                    "createdDate": 100,
                    "comment": {
                        "id": 12,
                        "text": "<!-- agent-review:v1:rereview-0-0 -->",
                        "author": {"slug": "reviewer"},
                        "threadResolved": True,
                        "threadResolvedDate": 3000,
                    },
                }
            )
            await poller._poll_once()
            self.assertEqual(len(reviews), 2)
            self.assertEqual(len(fixes), 1)

    async def test_pending_fix_keeps_pr_tracked_after_restart_and_unassignment(self):
        from tests.integrations.forges.bitbucket.test_bitbucket_poller import (
            FakeBitbucketClient,
        )

        with tempfile.TemporaryDirectory() as directory:
            client = FakeBitbucketClient()
            client.assigned = []
            store = RunStore(Path(directory) / "state.db")
            requests = BitbucketFixRequests(store, client.base_url)
            requests.request_pr_fix(
                client.ref.external_id,
                {
                    "id": 42,
                    "threadResolved": True,
                    "threadResolvedDate": 2000,
                    "text": "<!-- agent-review:v1:0123456789abcdef -->\n"
                    "<!-- agent-review:v1:fix:0123456789abcdef -->",
                },
            )
            handled = []

            async def review(*args):
                pass

            async def fix(context, job):
                handled.append(job["comment_id"])
                poller.fix_requests.update_pr_fix(
                    context.ref.external_id, job["comment_id"], "DONE"
                )

            poller = BitbucketPoller(60, client, store, review, process_fix=fix)
            await poller._poll_once()
            self.assertEqual(handled, [42])
