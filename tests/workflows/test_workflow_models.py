import tempfile
import unittest
from pathlib import Path

from app.paths import PROJECT_ROOT
from app.workflows.models import (
    AgentStep,
    CommandStep,
    WorkflowLoader,
    WorkflowValidationError,
)


class WorkflowLoaderTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "workflow.yaml"

    def load(self, text):
        self.path.write_text(text, encoding="utf-8")
        return WorkflowLoader.load(self.path)

    def test_loads_initial_workflow_with_repository_test_reference(self):
        workflow = WorkflowLoader.load(
            PROJECT_ROOT / "workflows" / "simple-change.yaml"
        )
        self.assertEqual(workflow.name, "simple-change")
        self.assertEqual(
            [step.id for step in workflow.steps],
            ["setup", "implement", "setup-after-agent", "tests"],
        )
        self.assertIsInstance(workflow.steps[0], CommandStep)
        self.assertEqual(workflow.steps[0].command, "repository_setup")
        self.assertIsInstance(workflow.steps[1], AgentStep)
        self.assertEqual(workflow.steps[1].agent, "implementer")
        self.assertEqual(workflow.steps[2].command, "repository_setup")
        self.assertIsInstance(workflow.steps[3], CommandStep)
        self.assertEqual(workflow.steps[3].command, "repository_tests")
        self.assertIsNone(workflow.steps[3].executable)
        self.assertIsNone(workflow.steps[3].args)

    def test_loads_pull_request_timeout_in_minutes(self):
        workflow = WorkflowLoader.load(
            PROJECT_ROOT / "workflows" / "pr-review.yaml"
        )
        self.assertEqual(workflow.name, "pr-review")
        self.assertEqual(workflow.steps[0].timeout_minutes, 30)
        self.assertEqual(workflow.steps[0].timeout_seconds, 1800)

    def test_loads_explicit_command_and_timeouts(self):
        workflow = self.load(
            "name: fix_2\nsteps:\n"
            "  - {id: implement, type: agent, agent: implementer, timeout_minutes: 2}\n"
            "  - id: tests\n    type: command\n    executable: python\n"
            "    args: ['-m', pytest]\n    timeout_minutes: 0.5\n"
        )
        self.assertEqual(workflow.steps[0].timeout_minutes, 2)
        self.assertEqual(workflow.steps[0].timeout_seconds, 120)
        self.assertEqual(workflow.steps[1].executable, "python")
        self.assertEqual(workflow.steps[1].args, ["-m", "pytest"])
        self.assertEqual(workflow.steps[1].timeout_minutes, 0.5)
        self.assertEqual(workflow.steps[1].timeout_seconds, 30)

    def test_rejects_invalid_yaml_and_unsafe_tags(self):
        for text in (
            "name: [\n",
            "name: !!python/object/apply:os.system ['echo hi']\n",
        ):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(WorkflowValidationError, "Invalid YAML"),
            ):
                self.load(text)

    def test_rejects_invalid_structure_and_steps(self):
        invalid = (
            ("", "workflow"),
            ("[]", "workflow"),
            ("name: change\nsteps: []\n", "steps"),
            ("name: change\nsteps: [1]\n", "steps.0"),
            ("name: change\nsteps: [{type: agent, agent: implementer}]\n", "id"),
            ("name: change\nsteps: [{id: task, agent: implementer}]\n", "type"),
            ("name: change\nsteps: [{id: task, type: git}]\n", "git"),
            ("name: change\nsteps: [{id: task, type: agent}]\n", "agent"),
            (
                "name: change\nsteps: [{id: task, type: command}]\n",
                "executable and args",
            ),
        )
        for text, message in invalid:
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(WorkflowValidationError, message),
            ):
                self.load(text)

    def test_rejects_duplicate_step_ids(self):
        with self.assertRaisesRegex(WorkflowValidationError, "Duplicate step id: task"):
            self.load(
                "name: change\nsteps:\n"
                "  - {id: task, type: agent, agent: implementer}\n"
                "  - {id: task, type: command, command: repository_tests}\n"
            )

    def test_rejects_invalid_names_and_extra_fields(self):
        for name in ("../escape", "a/b", "a\\b", "with space", " ", "-option"):
            with self.subTest(name=name):
                for field in ("name", "id"):
                    with self.subTest(field=field):
                        text = (
                            f"name: {name!r}\nsteps: [{{id: task, type: agent, agent: implementer}}]\n"
                            if field == "name"
                            else f"name: change\nsteps: [{{id: {name!r}, type: agent, agent: implementer}}]\n"
                        )
                        with self.assertRaisesRegex(WorkflowValidationError, field):
                            self.load(text)

        for text, field in (
            (
                "name: change\nsteps: [{id: task, type: agent, agent: implementer}]\nextra: yes\n",
                "extra",
            ),
            (
                "name: change\nsteps: [{id: task, type: agent, agent: implementer, command: repository_tests}]\n",
                "command",
            ),
            (
                (
                    "name: change\nsteps: [{id: task, type: agent, agent: implementer, "
                    "timeout_seconds: 2}]\n"
                ),
                "timeout_seconds",
            ),
        ):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(WorkflowValidationError, field),
            ):
                self.load(text)

    def test_rejects_invalid_command_forms(self):
        for command, message in (
            ("command: unknown", "repository_tests"),
            ("command: repository_tests, args: []", "cannot include"),
            ("executable: python", "executable and args"),
            ("args: []", "executable and args"),
            ("executable: python, args: '-m pytest'", "args"),
            ("executable: python, args: [1]", "args.0"),
            ("executable: '  ', args: []", "executable"),
            ("executable: python, args: ['']", "args.0"),
        ):
            with (
                self.subTest(command=command),
                self.assertRaisesRegex(WorkflowValidationError, message),
            ):
                self.load(
                    f"name: change\nsteps: [{{id: tests, type: command, {command}}}]\n"
                )

    def test_rejects_nonpositive_and_invalid_timeouts(self):
        for timeout in (0, -1, "forever", ".inf"):
            with (
                self.subTest(timeout=timeout),
                self.assertRaisesRegex(WorkflowValidationError, "timeout_minutes"),
            ):
                self.load(
                    "name: change\nsteps:\n"
                    "  - {id: task, type: agent, agent: implementer, "
                    f"timeout_minutes: {timeout}}}\n"
                )

    def test_requires_type_in_direct_step_models(self):
        with self.assertRaisesRegex(ValueError, "type"):
            AgentStep(id="implement", agent="implementer")
        with self.assertRaisesRegex(ValueError, "type"):
            CommandStep(id="tests", command="repository_tests")

    def test_reports_unreadable_workflow(self):
        with self.assertRaisesRegex(WorkflowValidationError, "Cannot read workflow"):
            WorkflowLoader.load(self.path)
