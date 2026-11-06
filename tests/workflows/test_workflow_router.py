import tempfile
import unittest
from pathlib import Path

from app.domain import WorkItem, WorkKind
from app.paths import PROJECT_ROOT
from app.workflows.router import WorkflowRouter


class WorkflowRouterTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.default = self.workflow("workflows/simple-change.yaml")

    def workflow(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("name: change\nsteps: []\n", encoding="utf-8")
        return path

    def item(
        self,
        source="jira",
        item_type="Bug",
        external_id="PROJECT-1",
        kind=WorkKind.CHANGE,
    ):
        return WorkItem(
            source=source,
            external_id=external_id,
            type=item_type,
            state="ready",
            title="Change",
            description="Description",
            repository="service",
            branch="agent/change",
            workspace=self.root,
            kind=kind,
        )

    def test_uses_bundled_default_when_routing_is_absent(self):
        empty_root = self.root / "empty"
        empty_root.mkdir()
        router = WorkflowRouter(empty_root)
        bundled = (
            PROJECT_ROOT / "workflows" / "simple-change.yaml"
        )

        self.assertFalse((empty_root / "workflows").exists())
        self.assertEqual(router.for_item(self.item()).workflow_path, bundled)

    def test_branch_only_route_inherits_bundled_workflow_without_local_files(self):
        root = self.root / "empty"
        root.mkdir()
        router = WorkflowRouter(root, {"by_source_and_type": {"jira": {"Incidencia": {"base_branch": "develop"}}}})
        route = router.for_source_and_type("jira", "Incidencia")
        self.assertEqual(route.workflow_path, PROJECT_ROOT / "workflows/simple-change.yaml")
        self.assertEqual(route.base_branch, "develop")
        self.assertFalse((root / "workflows").exists())
        with self.assertRaises(ValueError):
            router.require_source_and_type("native_api", "unpublished")

    def test_pull_request_review_uses_safe_bundled_workflow_by_default(self):
        empty_root = self.root / "empty"
        empty_root.mkdir()
        (empty_root / "workflows").mkdir()
        (empty_root / "workflows" / "simple-change.yaml").write_text(
            "name: simple\nsteps:\n  - id: review\n    type: agent\n    agent: reviewer\n",
            encoding="utf-8",
        )
        router = WorkflowRouter(
            empty_root,
            {"default": "workflows/simple-change.yaml"},
        )
        bundled = (
            PROJECT_ROOT / "workflows" / "pr-review.yaml"
        )

        self.assertEqual(
            router.for_item(
                self.item("bitbucket_pr", "code_review", "P:repo#4", WorkKind.CODE_REVIEW)
            ).workflow_path,
            bundled,
        )

    def test_uses_configured_default_for_unmatched_items(self):
        configured = self.workflow("workflows/custom.yaml")
        router = WorkflowRouter(self.root, {"default": "workflows/custom.yaml"})

        self.assertEqual(router.for_item(self.item()).workflow_path, configured)
        self.assertEqual(
            router.for_item(
                self.item("external", "request", "free-form")
            ).workflow_path,
            configured,
        )

    def test_routes_by_source_and_type_without_inspecting_external_id(self):
        bug = self.workflow("workflows/bug.yaml")
        review = self.workflow("workflows/pr-review.yaml")
        router = WorkflowRouter(
            self.root,
            {
                "default": "workflows/simple-change.yaml",
                "by_source_and_type": {
                    "jira": {"Bug": "workflows/bug.yaml"},
                    "bitbucket_pr": {"code_review": "workflows/pr-review.yaml"},
                },
            },
        )

        self.assertEqual(
            router.for_item(self.item("jira", "Bug", "anything")).workflow_path,
            bug,
        )
        self.assertEqual(
            router.for_item(self.item("jira", "Story")).workflow_path, self.default
        )
        self.assertEqual(
            router.for_item(
                self.item("bitbucket_pr", "code_review", "repo/pull/42", WorkKind.CODE_REVIEW)
            ).workflow_path,
            review,
        )
        self.assertEqual(
            router.for_item(self.item("bitbucket_pr", "Bug", "42")).workflow_path,
            self.default,
        )

    def test_route_can_override_base_branch_and_string_routes_keep_default(self):
        bug = self.workflow("workflows/bug.yaml")
        router = WorkflowRouter(
            self.root,
            {
                "default": "workflows/simple-change.yaml",
                "by_source_and_type": {
                    "jira": {
                        "Bug": {
                            "workflow": "workflows/bug.yaml",
                            "base_branch": "release/1.x",
                        },
                        "Task": "workflows/simple-change.yaml",
                    }
                },
            },
        )

        bug_route = router.for_item(self.item("jira", "Bug"))
        task_route = router.for_item(self.item("jira", "Task"))

        self.assertEqual(bug_route.workflow_path, bug)
        self.assertEqual(bug_route.base_branch, "release/1.x")
        self.assertEqual(task_route.workflow_path, self.default)
        self.assertIsNone(task_route.base_branch)

    def test_rejects_invalid_routing_configuration(self):
        invalid = (
            ([], TypeError, "routing"),
            ({}, ValueError, "routing.default"),
            ({"default": ""}, ValueError, "routing.default"),
            ({"default": 42}, ValueError, "routing.default"),
            (
                {"default": "workflows/simple-change.yaml", "by_source_and_type": []},
                TypeError,
                "routing.by_source_and_type",
            ),
            (
                {
                    "default": "workflows/simple-change.yaml",
                    "by_source_and_type": {"jira": []},
                },
                TypeError,
                "routing.by_source_and_type.jira",
            ),
            (
                {
                    "default": "workflows/simple-change.yaml",
                    "by_source_and_type": {"jira": {"Bug": ""}},
                },
                ValueError,
                "routing.by_source_and_type.jira.Bug",
            ),
            (
                {
                    "default": "workflows/simple-change.yaml",
                    "by_source_and_type": {
                        "jira": {
                            "Bug": {
                                "workflow": "workflows/simple-change.yaml",
                                "base_branch": " ",
                            }
                        }
                    },
                },
                ValueError,
                "routing.by_source_and_type.jira.Bug.base_branch",
            ),
            (
                {
                    "default": "workflows/simple-change.yaml",
                    "by_source_and_type": {
                        "jira": {
                            "Bug": {"workflow": "workflows/bug.yaml", "extra": True}
                        }
                    },
                },
                ValueError,
                "unknown fields",
            ),
            ({"default": str(self.default)}, ValueError, "routing.default"),
            ({"default": "../outside.yaml"}, ValueError, "routing.default"),
        )
        for routing, error, field in invalid:
            with self.subTest(routing=routing), self.assertRaisesRegex(error, field):
                WorkflowRouter(self.root, routing)

    def test_base_branch_route_is_source_neutral(self):
        configured = self.workflow("workflows/custom.yaml")
        router = WorkflowRouter(
            self.root,
            {
                "default": "workflows/simple-change.yaml",
                "by_source_and_type": {
                    "linear": {
                        "issue": {
                            "workflow": "workflows/custom.yaml",
                            "base_branch": "release/1.x",
                        }
                    }
                },
            },
        )
        route = router.for_item(self.item("linear", "issue"))
        self.assertEqual(route.workflow_path, configured)
        self.assertEqual(route.base_branch, "release/1.x")

    def test_rejects_missing_default_or_override_file(self):
        for routing, field in (
            ({"default": "workflows/missing.yaml"}, "routing.default"),
            (
                {
                    "default": "workflows/simple-change.yaml",
                    "by_source_and_type": {"jira": {"Bug": "workflows/missing.yaml"}},
                },
                "routing.by_source_and_type.jira.Bug.workflow",
            ),
        ):
            with (
                self.subTest(routing=routing),
                self.assertRaisesRegex(FileNotFoundError, field),
            ):
                WorkflowRouter(self.root, routing)
