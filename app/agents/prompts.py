"""Provider-neutral prompt construction for uncustomized agent steps."""

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.domain import WorkItem


def generic_agent_prompt(
    item: WorkItem, role: str, test_command: Sequence[str] = ()
) -> str:
    prompt = (
        f"Act as the {role} for work item {item.external_id}.\n\n"
        f"Title: {item.title}\n\nDescription:\n{item.description}\n\n"
        "Inspect the repository context available in your workspace, follow the "
        "requested workflow step, and report the result clearly."
    )
    if role == "implementer" and test_command:
        prompt += (
            "\n\nBefore reporting the implementation complete, run tests relevant "
            "to your changes from the repository root using the prepared test "
            "environment. The configured test command is this argv array: "
            f"{json.dumps(list(test_command))}. Use the test runner's supported "
            "test selection to run a focused subset when possible; if it has no "
            "test selection, run the configured command as given. Do not replace "
            "its executable or install dependencies. If a test fails, investigate "
            "and fix failures caused by your changes, rerun the relevant tests, "
            "and report the command and result. The workflow will also run its "
            "full test step afterward."
        )
    return prompt


def render_prompt_template(path: Path, values: Mapping[str, str]) -> str:
    """Render named scalar placeholders from an explicitly selected template."""
    template = path.read_text(encoding="utf-8")
    return re.sub(r"\{\{([a-z_]+)\}\}", lambda match: values[match.group(1)], template)


