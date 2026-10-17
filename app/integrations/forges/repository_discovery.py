"""Provider-neutral values returned by forge repository discovery."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RemoteRepository:
    provider: str
    external_id: str
    name: str
    clone_url: str
    default_branch: str
    owner: str | None = None
    display_name: str | None = None
    visibility: str | None = None


class RepositoryDiscovery(Protocol):
    def discover(self) -> list[RemoteRepository]: ...
