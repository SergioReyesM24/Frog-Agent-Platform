"""Prepare provider-neutral evidence lookups from reported work item text."""

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Protocol

from app.evidence.extraction import (
    IdentifierExtractor,
    environment_from_ticket_text,
)
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.evidence.query import EvidenceQuery


class EvidenceProvider(Protocol):
    async def collect(self, query: EvidenceQuery) -> EvidenceBundle: ...


class EvidenceCollector:
    def __init__(
        self,
        identifier_patterns: Mapping[str, Sequence[str]],
        provider: EvidenceProvider,
        *,
        max_records: int = 100,
    ):
        if max_records <= 0:
            raise ValueError("max_records must be positive")
        self._max_records = max_records
        self._extractor = IdentifierExtractor(identifier_patterns)
        self._provider = provider

    async def collect(
        self,
        title: str,
        description: str,
        comments: Sequence[str] = (),
        *,
        context: Mapping[str, str],
    ) -> EvidenceBundle:
        identifiers = self._extractor.extract(
            title, description, comments
        )
        now = datetime.now(timezone.utc).isoformat()
        if not identifiers:
            return EvidenceBundle(
                status=EvidenceStatus.NO_IDENTIFIER,
                source=None,
                identifiers={},
                records=[],
                human_url=None,
                error=None,
                retrieved_at=now,
            )

        environment = environment_from_ticket_text(
            title, description, comments, identifiers
        )
        query = EvidenceQuery(
            identifiers={name: tuple(values) for name, values in identifiers.items()},
            context=dict(context),
            environment=environment,
            max_records=self._max_records,
        )
        return await self._provider.collect(query)
