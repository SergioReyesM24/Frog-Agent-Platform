"""Load application configuration files with full-line ``//`` comments."""

import json
import re
from pathlib import Path
from typing import Any

_COMMENT_LINE = re.compile(r"(?m)^[ \t]*//[^\r\n]*(?:\r?\n|$)")


def load_configuration(path: Path | str) -> dict[str, Any]:
    """Read a JSON configuration file, ignoring comment-only lines."""
    content = Path(path).read_text(encoding="utf-8")
    configuration = json.loads(_COMMENT_LINE.sub("", content))
    if not isinstance(configuration, dict):
        raise TypeError("Configuration must be a JSON object")
    return configuration
