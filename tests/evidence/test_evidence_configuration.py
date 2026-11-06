import unittest

from app.configuration import read_configuration_file
from app.evidence import EvidenceStatus, load_evidence_config
from app.evidence.configuration import ElasticSourceConfig
from app.evidence.models import EvidenceBundle, LogRecord
from app.paths import PROJECT_ROOT


def valid_config():
    return {
        "evidence": {
            "identifier_patterns": {
                "session_id": [r"session[=: ]+(?P<value>[A-Za-z0-9-]+)"]
            },
            "projects": {"APP": "logs"},
            "sources": {
                "logs": {
                    "type": "elasticsearch",
                    "url": "https://elastic.example.test/",
                    "index": "logs-*",
                    "token_env": "ELASTIC_TOKEN",
                    "identifier_mapping": {"session_id": "session.id"},
                }
            },
        }
    }


class EvidenceConfigurationTest(unittest.TestCase):
    def test_missing_block_is_an_empty_configuration(self):
        evidence = load_evidence_config({"jira": {"jql": "project = APP"}})

        self.assertEqual(evidence.identifier_patterns, {})
        self.assertEqual(evidence.projects, {})
        self.assertEqual(evidence.sources, {})

    def test_example_configuration_does_not_include_an_organization_specific_source(self):
        example_path = PROJECT_ROOT / "config.example.json"
        configuration = read_configuration_file(example_path)

        evidence = load_evidence_config(configuration)
        self.assertEqual(evidence.projects, {})
        self.assertEqual(evidence.sources, {})

    def test_accepts_discover_url_with_non_credential_query(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["human_url"] = (
            "https://kibana.example.test/app/discover?query=session.id%3Asession-1"
        )

        evidence = load_evidence_config(config)
        self.assertEqual(
            evidence.sources["logs"].human_url,
            "https://kibana.example.test/app/discover?query=session.id%3Asession-1",
        )

    def test_rejects_query_parameters_on_elasticsearch_base_url(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["url"] = (
            "https://elastic.example.test?token=secret"
        )

        with self.assertRaisesRegex(ValueError, "base URL without query"):
            load_evidence_config(config)

    def test_parses_patterns_sources_and_defaults(self):
        evidence = load_evidence_config(valid_config())

        self.assertEqual(
            evidence.identifier_patterns["session_id"],
            [r"session[=: ]+(?P<value>[A-Za-z0-9-]+)"],
        )
        self.assertEqual(evidence.projects, {"APP": "logs"})
        source = evidence.sources["logs"]
        self.assertIsInstance(source, ElasticSourceConfig)
        self.assertEqual(source.type, "elasticsearch")
        self.assertEqual(source.url, "https://elastic.example.test")
        self.assertEqual(source.timestamp_field, "@timestamp")
        self.assertEqual(source.lookback_hours, 72)
        self.assertEqual(source.max_records, 100)
        self.assertEqual(source.timeout_seconds, 10)
        self.assertTrue(source.verify_tls)
        self.assertEqual(source.static_filters, {})

    def test_basic_auth_does_not_require_a_token_environment_variable(self):
        config = valid_config()
        source_config = config["evidence"]["sources"]["logs"]
        source_config.pop("token_env")
        source_config["auth_scheme"] = "basic"

        source = load_evidence_config(config).sources["logs"]

        self.assertEqual(source.auth_scheme, "basic")
        self.assertIsNone(source.token_env)

    def test_selects_environment_url_and_basic_credential_names(self):
        config = valid_config()
        source_config = config["evidence"]["sources"]["logs"]
        source_config.pop("url")
        source_config.pop("token_env")
        source_config["auth_scheme"] = "basic"
        source_config["urls"] = {
            "dev": "https://elastic-dev.example.test",
            "pre": "https://elastic-pre.example.test",
            "pro": "https://elastic-pro.example.test",
        }

        evidence = load_evidence_config(config)
        source = evidence.sources["logs"].for_environment("pre")

        self.assertIsNotNone(source)
        self.assertEqual(source.url, "https://elastic-pre.example.test")
        self.assertEqual(source.username_env, "ELASTIC_PRE_USERNAME")
        self.assertEqual(source.password_env, "ELASTIC_PRE_PASSWORD")

    def test_returns_no_endpoint_when_ticket_environment_url_is_missing(self):
        config = valid_config()
        source_config = config["evidence"]["sources"]["logs"]
        source_config.pop("url")
        source_config["urls"] = {"pro": "https://elastic-pro.example.test"}

        source = load_evidence_config(config).sources["logs"]

        self.assertIsNone(source.for_environment("pre"))

    def test_requires_a_pro_url_for_tickets_without_an_environment_marker(self):
        config = valid_config()
        source_config = config["evidence"]["sources"]["logs"]
        source_config.pop("url")
        source_config["urls"] = {"dev": "https://elastic-dev.example.test"}

        with self.assertRaisesRegex(ValueError, "must define 'pro'"):
            load_evidence_config(config)

    def test_rejects_configuring_single_and_per_environment_urls(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["urls"] = {
            "dev": "https://elastic-dev.example.test"
        }

        with self.assertRaisesRegex(ValueError, "either url or urls, not both"):
            load_evidence_config(config)

    def test_can_disable_tls_verification_for_a_source(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["verify_tls"] = False

        source = load_evidence_config(config).sources["logs"]

        self.assertFalse(source.verify_tls)

    def test_rejects_non_boolean_tls_verification_setting(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["verify_tls"] = "false"

        with self.assertRaisesRegex(TypeError, "verify_tls must be a boolean"):
            load_evidence_config(config)

    def test_rejects_pattern_without_value_group(self):
        config = valid_config()
        config["evidence"]["identifier_patterns"]["session_id"] = [r"session=(\w+)"]

        with self.assertRaisesRegex(ValueError, "named 'value' group"):
            load_evidence_config(config)

    def test_rejects_invalid_regular_expression(self):
        config = valid_config()
        config["evidence"]["identifier_patterns"]["session_id"] = ["("]

        with self.assertRaisesRegex(ValueError, "is invalid"):
            load_evidence_config(config)

    def test_rejects_mapping_for_undefined_identifier(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["identifier_mapping"] = {
            "trace_id": "trace.id"
        }

        with self.assertRaisesRegex(ValueError, "no matching identifier pattern"):
            load_evidence_config(config)

    def test_rejects_project_with_unknown_source(self):
        config = valid_config()
        config["evidence"]["projects"]["APP"] = "missing"

        with self.assertRaisesRegex(ValueError, "references unknown source"):
            load_evidence_config(config)

    def test_rejects_non_elastic_token_variable_names(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["token_env"] = "API_TOKEN"

        with self.assertRaisesRegex(ValueError, "ELASTIC_ environment variable"):
            load_evidence_config(config)

    def test_rejects_embedded_url_credentials(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["url"] = (
            "https://user:password@elastic.example.test"
        )

        with self.assertRaisesRegex(ValueError, "without embedded credentials"):
            load_evidence_config(config)

    def test_rejects_credentials_in_human_url_query(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["human_url"] = (
            "https://kibana.example.test/app/discover?api_key=secret"
        )

        with self.assertRaisesRegex(ValueError, "credential query parameters"):
            load_evidence_config(config)

    def test_rejects_non_positive_limits_and_unknown_source_keys(self):
        config = valid_config()
        config["evidence"]["sources"]["logs"]["max_records"] = 0
        with self.assertRaisesRegex(
            ValueError, "max_records must be a positive integer"
        ):
            load_evidence_config(config)

        config = valid_config()
        config["evidence"]["sources"]["logs"]["unexpected"] = True
        with self.assertRaisesRegex(ValueError, "unknown key"):
            load_evidence_config(config)

    def test_configuration_and_record_repr_hide_credentials_and_error(self):
        source = load_evidence_config(valid_config()).sources["logs"]
        self.assertNotIn("ELASTIC_TOKEN", repr(source))

        record = LogRecord(message="safe summary")
        bundle = EvidenceBundle(
            EvidenceStatus.EVIDENCE_FOUND,
            "logs",
            {"session_id": ["session-1"]},
            [record],
            error="internal error containing secret-value",
        )
        representation = repr(bundle)
        self.assertNotIn("secret-value", representation)
        self.assertTrue(bundle.retrieved_at.endswith("+00:00"))


if __name__ == "__main__":
    unittest.main()
