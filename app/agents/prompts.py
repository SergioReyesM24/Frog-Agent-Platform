"""Provider-neutral prompt construction for uncustomized agent steps."""

import re
from collections.abc import Mapping
from pathlib import Path

from app.domain import WorkItem


def generic_agent_prompt(item: WorkItem, role: str) -> str:
    return (
        f"Act as the {role} for work item {item.external_id}.\n\n"
        f"Title: {item.title}\n\nDescription:\n{item.description}\n\n"
        "Inspect the repository context available in your workspace, follow the "
        "requested workflow step, and report the result clearly."
    )


def render_prompt_template(path: Path, values: Mapping[str, str]) -> str:
    """Render named scalar placeholders from an explicitly selected template."""
    template = path.read_text(encoding="utf-8")
    return re.sub(r"\{\{([a-z_]+)\}\}", lambda match: values[match.group(1)], template)


