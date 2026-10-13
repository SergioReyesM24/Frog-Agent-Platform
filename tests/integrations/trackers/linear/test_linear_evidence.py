import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.domain import RunIdentity, WorkItem, WorkKind
from app.evidence.models import EvidenceBundle, EvidenceStatus
from app.integrations.trackers.linear.composition import _collect_linear_evidence
from app.integrations.trackers.linear.source import LinearRepositoryBinding
from app.repositories.git.workspace import GitError
from app.run_registry import RunRegistry


class LinearEvidenceCompositionTest(unittest.TestCase):
    @staticmethod
    def _item(kind: WorkKind = WorkKind.BUG) -> WorkItem:
        return WorkItem(
            source="linear",
            connection_id="workspace-1",
            external_id="ENG-42",
            type="issue",
            state="Todo",
            title="Investigate session=session-42",
            description="",
            repository="payments",
            branch="agent/ENG-42",
            workspace=Path("worktree"),
            kind=kind,
            comments=("session=session-42",),
        )

    def test_bug_uses_selected_json_source_and_records_registry_event(self):
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / "logs.json"
            records.write_text(
                json.dumps([{"session": "session-42", "message": "matching log"}]),
                encoding="utf-8",
            )
            configuration = {
                "evidence": {
                    "identifier_patterns": {
                        "session_id": [r"session=(?P<value>[A-Za-z0-9-]+)"]
                    },
                    "sources": {
                        "application-logs": {
                            "type": "json_file",
                            "path": str(records),
                            "identifier_mapping": {"session_id": "session"},
                        }
                    },
                }
            }
            binding = LinearRepositoryBinding(
                "team-1", "payments", "project-1", evidence_source="application-logs"
            )
            item = self._item()
            registry = RunRegistry()
            identity = RunIdentity(item.source, item.connection_id, item.external_id)
            registry.start(identity)

            _collect_linear_evidence(
                item, binding, configuration, registry, project_id="project-1"
            )

        self.assertEqual(item.evidence.status, EvidenceStatus.EVIDENCE_FOUND)
        self.assertEqual(item.evidence.source, "application-logs")
        self.assertEqual(item.evidence.identifiers, {"session_id": ["session-42"]})
        self.assertEqual(item.evidence.records[0].message, "matching log")
        run = registry.get(identity)
        self.assertIn(
            "Evidence: evidence_found (1 records)", run["events"][-1]["message"]
        )

    def test_bug_without_binding_source_gets_neutral_missing_source_bundle(self):
        item = self._item()
        binding = LinearRepositoryBinding("team-1", "payments", "project-1")

        _collect_linear_evidence(item, binding, {}, None, project_id="project-1")

        self.assertEqual(item.evidence.status, EvidenceStatus.NO_SOURCE_CONFIGURED)
        self.assertIsNone(item.evidence.source)

    def test_invalid_source_binding_is_rejected(self):
        item = self._item()
        binding = LinearRepositoryBinding(
            "team-1", "payments", "project-1", evidence_source="missing"
        )

        with self.assertRaisesRegex(GitError, "unknown evidence source"):
            _collect_linear_evidence(
                item, binding, {"evidence": {}}, None, project_id="project-1"
            )

    def test_non_bug_does_not_collect_or_validate_evidence(self):
        item = self._item(WorkKind.CHANGE)
        binding = LinearRepositoryBinding(
            "team-1", "payments", "project-1", evidence_source="missing"
        )

        _collect_linear_evidence(
            item, binding, {"evidence": "invalid"}, None, project_id="project-1"
        )

        self.assertIsNone(item.evidence)

    def test_team_binding_uses_project_from_resolved_issue_for_evidence_context(self):
        item = self._item()
        binding = LinearRepositoryBinding(
            "team-1", "payments", project_id=None, evidence_source="application-logs"
        )
        contexts = []

        class Collector:
            async def collect(self, *_args, context):
                contexts.append(context)
                return EvidenceBundle(EvidenceStatus.NO_EVIDENCE_FOUND, None, {}, [])

        with patch(
            "app.integrations.trackers.linear.composition.create_evidence_collector",
            return_value=Collector(),
        ):
            _collect_linear_evidence(
                item,
                binding,
                {
                    "evidence": {
                        "identifier_patterns": {
                            "session_id": [r"session=(?P<value>[A-Za-z0-9-]+)"]
                        },
                        "sources": {
                            "application-logs": {
                                "type": "json_file",
                                "path": "unused",
                                "identifier_mapping": {"session_id": "session"},
                            }
                        },
                    }
                },
                None,
                project_id="actual-project",
            )

        self.assertEqual(
            contexts,
            [
                {
                    "source": "linear",
                    "team_id": "team-1",
                    "project_id": "actual-project",
                }
            ],
        )
