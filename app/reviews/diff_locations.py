"""Destination lines introduced by a standard Git unified diff."""

import ast
import re

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def added_lines_from_diff(diff: str) -> dict[str, frozenset[int]]:
    locations: dict[str, set[int]] = {}
    path = None
    destination = None
    remaining = 0
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, destination, remaining = None, None, 0
        elif destination is None and line.startswith("+++ "):
            value = line[4:]
            if value.startswith('"'):
                try:
                    value = ast.literal_eval(value)
                except (ValueError, SyntaxError):
                    continue
            if isinstance(value, str) and value.startswith("b/"):
                path = value[2:]
                locations.setdefault(path, set())
        elif match := _HUNK.match(line):
            destination = int(match[1])
            remaining = int(match[2]) if match[2] is not None else 1
        elif destination is not None and remaining > 0:
            if line.startswith("+"):
                if path is not None and destination > 0:
                    locations[path].add(destination)
                destination += 1
                remaining -= 1
            elif line.startswith(" "):
                destination += 1
                remaining -= 1
            elif not line.startswith(("-", "\\")):
                destination = None
        if remaining == 0:
            destination = None
    return {path: frozenset(lines) for path, lines in locations.items()}
