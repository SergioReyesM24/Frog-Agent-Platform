import json
import unittest
from pathlib import Path

from app.agents.prompts import generic_agent_prompt
from app.domain import WorkItem


class GenericAgentPromptTest(unittest.TestCase):
    def setUp(self):
        self.item = WorkItem(
            source="linear",
            external_id="SER-11",
            type="issue",
            state="open",
            title="Add a feature",
            description="Implement the requested behavior.",
            repository="service",
            branch="agent/SER-11",
            workspace=Path("."),
        )

    def test_implementer_receives_prepared_test_command_and_instructions(self):
        command = (".venv/bin/python", "-m", "pytest")

        prompt = generic_agent_prompt(self.item, "implementer", command)

        self.assertIn(json.dumps(list(command)), prompt)
        self.assertIn("prepared test environment", prompt)
        self.assertIn("run tests relevant to your changes", prompt)
        self.assertIn("full test step afterward", prompt)

    def test_other_roles_do_not_receive_implementation_test_instructions(self):
        prompt = generic_agent_prompt(
            self.item, "reviewer", (".venv/bin/python", "-m", "pytest")
        )

        self.assertNotIn("run tests relevant to your changes", prompt)


if __name__ == "__main__":
    unittest.main()
