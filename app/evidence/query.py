"""Provider-neutral evidence lookup request."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class EvidenceQuery:
    identifiers: Mapping[str, tuple[str, ...]]
    context: Mapping[str, str]
    environment: str
    max_records: int

    def __post_init__(self) -> None:
        if not isinstance(self.max_records, int) or isinstance(self.max_records, bool):
            raise TypeError("max_records must be an integer")
        if self.max_records <= 0:
            raise ValueError("max_records must be a positive integer")

