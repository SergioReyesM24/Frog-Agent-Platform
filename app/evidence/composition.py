"""Bind a configured evidence source to the provider-neutral collector."""

from app.evidence.collector import EvidenceCollector, EvidenceProvider
from app.evidence.configuration import (
    ElasticSourceConfig,
    EvidenceConfig,
    JsonFileSourceConfig,
)
from app.evidence.elastic import ElasticEvidenceProvider
from app.evidence.json_file import JsonFileEvidenceProvider


def create_evidence_collector(
    config: EvidenceConfig, source_name: str
) -> EvidenceCollector:
    """Create a collector with the named source configuration bound to its provider."""
    source = config.sources[source_name]
    provider: EvidenceProvider
    if isinstance(source, ElasticSourceConfig):
        provider = ElasticEvidenceProvider(source)
    elif isinstance(source, JsonFileSourceConfig):
        provider = JsonFileEvidenceProvider(source)
    else:
        raise TypeError(f"Unsupported evidence source configuration: {type(source)!r}")
    return EvidenceCollector(
        config.identifier_patterns,
        provider,
        max_records=source.max_records,
    )
