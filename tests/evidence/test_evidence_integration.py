"""Evidence is available during execution without persisting log documents."""

import json
import tempfile
import unittest
from pathlib import Path

from app.agents.backend import FakeAgentBackend
from app.domain import AgentResult, WorkItem
from app.evidence.collector import EvidenceCollector
from app.evidence.composition import create_evidence_collector
from app.evidence.configuration import load_evidence_config
from app.evidence.models import EvidenceBundle, EvidenceStatus, LogRecord
from app.evidence.query import EvidenceQuery
from app.runtime.process_runner import ProcessRunner
from app.storage.persistence import RunStore
from app.workflows.engine import WorkflowEngine
from app.workflows.models import AgentStep, Workflow


class FakeEvidenceProvider:
    def __init__(self):
        self.calls: list[EvidenceQuery] = []

    async def collect(self, query: EvidenceQuery) -> EvidenceBundle:
        self.calls.append(query)
        return EvidenceBundle(
            status=EvidenceStatus.EVIDENCE_FOUND,
            source="logs",
            identifiers={key: list(values) for key, values in query.identifiers.items()},
            records=[LogRecord(message="do-not-store")],
            human_url="https://kibana.example.invalid/app/discover",
        )


class EvidenceIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def item(self, root):
        return WorkItem(
            source="jira",
            external_id="ABC-123",
            type="Bug",
            state="ready",
            title="Session error",
            description="session_id=abc123",
            repository="backend",
            branch="agent/ABC-123",
            workspace=root,
        )

    def collector(self, provider):
        return EvidenceCollector(
            {"session_id": [r"session_id=(?P<value>[a-z0-9]+)"]}, provider
        )

    async def test_collector_builds_neutral_query_and_run_persists_only_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            item = self.item(root)
            item.description = "The session failed during a retry."
            item.comments = ("Jira follow-up: session_id=abc123",)
            provider = FakeEvidenceProvider()
            item.evidence = await self.collector(provider).collect(
                item.title,
                item.description,
                item.comments,
                context={"project": "ABC"},
            )
            self.assertEqual(item.evidence.status, EvidenceStatus.EVIDENCE_FOUND)
            self.assertEqual(provider.calls[0].identifiers, {"session_id": ("abc123",)})
            self.assertEqual(provider.calls[0].context, {"project": "ABC"})
            self.assertEqual(provider.calls[0].environment, "pro")

            store = RunStore(root / "runs.db")
            backend = FakeAgentBackend(AgentResult(True, 0, "", "", ""))
            workflow = Workflow(
                name="test",
                steps=[AgentStep(id="implement", type="agent", agent="implementer")],
            )
            result = await WorkflowEngine(
                ProcessRunner(), {"implementer": backend}, store, {}
            ).execute(item, workflow)
            self.assertEqual(result.status, "SUCCESS")
            self.assertIs(backend.calls[0].work_item.evidence, item.evidence)
            events = store.get_run(result.run_id)["events"]
            evidence = next(
                event for event in events if event["type"] == "evidence_collected"
            )
            self.assertEqual(evidence["payload"]["record_count"], 1)
            self.assertEqual(evidence["payload"]["source"], "logs")
            self.assertEqual(
                evidence["payload"]["human_url"],
                "https://kibana.example.invalid/app/discover",
            )
            database = (root / "runs.db").read_bytes().decode("utf-8", errors="ignore")
            self.assertNotIn("do-not-store", database)

    async def test_missing_identifier_does_not_call_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeEvidenceProvider()
            item = self.item(Path(directory))
            item.description = "No technical reference"
            evidence = await self.collector(provider).collect(
                item.title, item.description, context={"project": "ABC"}
            )
            self.assertEqual(evidence.status, EvidenceStatus.NO_IDENTIFIER)
            self.assertEqual(provider.calls, [])

    async def test_identifiers_in_comments_and_environment_are_in_query(self):
        provider = FakeEvidenceProvider()
        item = self.item(Path("unused"))
        item.description = "The session failed during a retry."
        item.comments = ("Follow-up with [cert] session_id=abc123",)
        await self.collector(provider).collect(
            item.title, item.description, item.comments, context={"project": "ABC"}
        )
        self.assertEqual(provider.calls[0].identifiers, {"session_id": ("abc123",)})
        self.assertEqual(provider.calls[0].environment, "pre")


class JsonFileEvidenceProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_configured_json_provider_matches_identifiers_and_bounds_results(self):

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            path.write_text(
                json.dumps(
                    [
                        {"trace_id": "trace-1", "message": "first"},
                        {"trace_id": "trace-1", "message": "second"},
                        {"trace_id": "other", "message": "ignored"},
                    ]
                ),
                encoding="utf-8",
            )
            config = load_evidence_config(
                {
                    "evidence": {
                        "identifier_patterns": {
                            "trace_id": [r"trace_id=(?P<value>[a-z0-9-]+)"]
                        },
                        "sources": {
                            "local": {
                                "type": "json_file",
                                "path": str(path),
                                "identifier_mapping": {"trace_id": "trace_id"},
                                "max_records": 1,
                            }
                        },
                    }
                }
            )
            result = await create_evidence_collector(config, "local").collect(
                "Failure",
                "trace_id=trace-1",
                context={"project": "local"},
            )
            self.assertEqual(result.status, EvidenceStatus.EVIDENCE_FOUND)
            self.assertEqual([record.message for record in result.records], ["first"])

