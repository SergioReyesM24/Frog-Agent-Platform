import unittest

from app.configuration import read_configuration_file
from app.paths import PROJECT_ROOT
from app.workflows.models import WorkflowLoader
from app.workflows.router import WorkflowRouter


class ExampleConfigTest(unittest.TestCase):
    def test_example_is_json_and_references_the_bundled_workflow(self):
        root = PROJECT_ROOT
        config = read_configuration_file(root / "config.example.json")

        workflow = WorkflowLoader.load(root / config["routing"]["default"])
        bug_route = WorkflowRouter(root, config["routing"]).for_source_and_type(
            "jira", "Bug"
        )

        self.assertNotIn("jira_projects", config)
        self.assertIn("bitbucket", config)
        self.assertNotIn("base_branch", config["jira"])
        self.assertEqual(
            bug_route.workflow_path,
            root / "workflows" / "bug-investigation.yaml",
        )
        self.assertEqual(bug_route.base_branch, "develop")
        self.assertEqual(workflow.name, "simple-change")
        self.assertEqual(config["agents"]["implementer"]["backend"], "codex_cli")
        self.assertEqual(config["database_path"], "data/orchestrator.db")
        self.assertEqual(config["execution"], {"backend": "local"})
        self.assertEqual(config["agent_runner"], {"backend": "local"})
        self.assertEqual(config["server"]["port"], 8000)
        self.assertEqual(config["workspace_root"], "./workspaces")
        self.assertEqual(config["test_command"][0], "python")
        self.assertEqual(config["repository_runtime"], {"mode": "local"})
