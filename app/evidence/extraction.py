"""Extract evidence identifiers and environment hints from work-item text."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

_ENVIRONMENT_MARKERS = re.compile(
    r"\[\s*(desa|des|dev|prep|pre|cert|pro)\s*\]",
    re.IGNORECASE,
)
_ENVIRONMENT_BY_MARKER = {
    "desa": "dev",
    "des": "dev",
    "dev": "dev",
    "prep": "pre",
    "pre": "pre",
    "cert": "pre",
    "pro": "pro",
}


def environment_from_ticket_text(
    title: str,
    description: str,
    comments: Sequence[str],
    identifiers: Mapping[str, Sequence[str]],
) -> str:
    """Use the first explicit marker before an identifier; default to production."""
    ticket_text = "\n".join((title, description, *comments))
    marker_matches = list(_ENVIRONMENT_MARKERS.finditer(ticket_text))
    identifier_position = len(ticket_text)
    for values in identifiers.values():
        for value in values:
            position = ticket_text.find(value)
            if position >= 0 and not any(
                marker.start() <= position < marker.end() for marker in marker_matches
            ):
                identifier_position = min(identifier_position, position)

    for match in marker_matches:
        if match.start() < identifier_position:
            return _ENVIRONMENT_BY_MARKER[match.group(1).lower()]
    return "pro"


class IdentifierExtractor:
    """Extract configured identifiers without changing their values."""

    def __init__(self, patterns: Mapping[str, Sequence[str]]) -> None:
        self._patterns: dict[str, tuple[re.Pattern[str], ...]] = {}
        for identifier_type, expressions in patterns.items():
            compiled: list[re.Pattern[str]] = []
            for expression in expressions:
                pattern = re.compile(expression)
                if "value" not in pattern.groupindex:
                    raise ValueError(
                        f"Identifier pattern for {identifier_type!r} must define a 'value' group"
                    )
                compiled.append(pattern)
            self._patterns[identifier_type] = tuple(compiled)

    def extract(
        self,
        summary: str,
        description: str,
        comments: Sequence[str] = (),
    ) -> dict[str, list[str]]:
        """Return matches grouped by type in their order of appearance."""
        texts = (summary, description, *comments)
        found: dict[str, list[str]] = {}

        for identifier_type, patterns in self._patterns.items():
            values: list[str] = []
            seen: set[str] = set()
            for text in texts:
                occurrences: list[tuple[int, int, str]] = []
                for pattern_index, pattern in enumerate(patterns):
                    for match in pattern.finditer(text):
                        value = match.group("value")
                        if value is not None and value.strip():
                            occurrences.append((match.start(), pattern_index, value))
                occurrences.sort(key=lambda occurrence: occurrence[:2])
                for _, _, value in occurrences:
                    if value not in seen:
                        seen.add(value)
                        values.append(value)
            if values:
                found[identifier_type] = values

        return found


