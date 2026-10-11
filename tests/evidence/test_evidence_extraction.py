import unittest
from typing import Any

from app.evidence.extraction import (
    IdentifierExtractor,
    environment_from_ticket_text,
)
from app.integrations.trackers.jira.evidence import EvidenceSourceResolver


class IdentifierExtractorTest(unittest.TestCase):
    def test_extracts_multiple_types_and_values_in_text_order(self):
        extractor = IdentifierExtractor(
            {
                "session_id": [r"session[=: ]+(?P<value>[A-Za-z0-9-]+)"],
                "trace_id": [r"trace[=: ]+(?P<value>[A-Za-z0-9-]+)"],
            }
        )

        identifiers = extractor.extract(
            "trace=trace-1 then session=session-1",
            "session=session-2",
            ["trace=trace-1 and trace=trace-2"],
        )

        self.assertEqual(
            identifiers,
            {
                "session_id": ["session-1", "session-2"],
                "trace_id": ["trace-1", "trace-2"],
            },
        )

    def test_deduplicates_across_patterns_and_ignores_empty_captures(self):
        extractor = IdentifierExtractor(
            {
                "request_id": [
                    r"request=(?P<value>[A-Za-z0-9-]*)",
                    r"rid=(?P<value>[A-Za-z0-9-]+)",
                ]
            }
        )

        identifiers = extractor.extract("request= rid=req-1", "request=req-1", [])

        self.assertEqual(identifiers, {"request_id": ["req-1"]})

    def test_omits_identifier_types_without_matches(self):
        extractor = IdentifierExtractor({"session_id": [r"session=(?P<value>\w+)"]})

        self.assertEqual(extractor.extract("", "no identifiers"), {})

    def test_requires_named_value_group(self):
        with self.assertRaisesRegex(ValueError, "'value' group"):
            IdentifierExtractor({"session_id": [r"session=(\w+)"]})


class TicketEnvironmentTest(unittest.TestCase):
    def test_does_not_accept_entorno_prefix(self):
        identifiers = {"session_id": ["session-1"]}
        for marker in ("[Entorno dev]", "[ENTORNO: prep]"):
            with self.subTest(marker=marker):
                self.assertEqual(
                    environment_from_ticket_text(
                        f"{marker} session_id=session-1", "", (), identifiers
                    ),
                    "pro",
                )

    def test_resolves_direct_environment_aliases(self):
        identifiers = {"session_id": ["session-1"]}
        for alias in ("des", "dev", "desa"):
            with self.subTest(alias=alias):
                self.assertEqual(
                    environment_from_ticket_text(
                        f"[{alias}] session_id=session-1", "", (), identifiers
                    ),
                    "dev",
                )
        for alias in ("pre", "prep", "cert"):
            with self.subTest(alias=alias):
                self.assertEqual(
                    environment_from_ticket_text(
                        f"[{alias}] session_id=session-1", "", (), identifiers
                    ),
                    "pre",
                )
        self.assertEqual(
            environment_from_ticket_text(
                "[pro] session_id=session-1", "", (), identifiers
            ),
            "pro",
        )

    def test_uses_first_marker_in_title_description_then_comments(self):
        environment = environment_from_ticket_text(
            "[pre] Bug",
            "[dev] session_id=session-1",
            ["[cert]"],
            {"session_id": ["session-1"]},
        )

        self.assertEqual(environment, "pre")

    def test_requires_marker_before_identifier_and_defaults_to_pro(self):
        identifiers = {"session_id": ["session-1"]}
        after_identifier = environment_from_ticket_text(
            "session_id=session-1 [dev]", "", (), identifiers
        )
        plain_word = environment_from_ticket_text(
            "dev session_id=session-1", "", (), identifiers
        )
        environment = environment_from_ticket_text(
            "Bug in backend",
            "No environment specified session_id=session-1",
            ["Reproduces locally"],
            identifiers,
        )

        self.assertEqual(after_identifier, "pro")
        self.assertEqual(plain_word, "pro")
        self.assertEqual(environment, "pro")


class EvidenceSourceResolverTest(unittest.TestCase):
    def test_resolves_project_from_the_last_issue_key_separator(self):
        source: Any = object()
        resolver = EvidenceSourceResolver(
            {"IAG-SEG": "insurance-logs"},
            {"insurance-logs": source},
        )

        self.assertIs(resolver.for_issue("IAG-SEG-123"), source)

    def test_returns_none_when_project_or_source_is_not_configured(self):
        source: Any = object()
        resolver = EvidenceSourceResolver(
            {"KNOWN": "configured", "MISSING": "absent"},
            {"configured": source},
        )

        self.assertIsNone(resolver.for_issue("UNKNOWN-123"))
        self.assertIsNone(resolver.for_issue("MISSING-123"))
        self.assertIsNone(resolver.for_issue("not-a-jira-key"))


if __name__ == "__main__":
    unittest.main()
