Create a regression test for work item {{source}} {{external_id}}.

Title: {{title}}
Description:
{{description}}

Investigation:
{{investigation_json}}

Follow-up finding:
{{followup_json}}

Previously protected regression tests:
{{protected_tests_json}}

Configured test command:
{{test_command_json}}

Repository root: `{{workspace}}`. Working directory: `{{test_writer_directory}}`.
{{test_writer_instructions}}
Read production code and investigation to make a deterministic test that fails because of the reported behavior. Include nearby affected variants and controls when supported by the evidence; do not add speculative cases.

{{test_execution_instructions}}
When the configured environment lets you run the test, if it fails because of unrelated environment or initialization, prepare that context in the test using existing fixture conventions. A valid RED is an assertion demonstrating the reported behavior, not an import, setup, or infrastructure error. Use installed dependencies and do not access external services.

Only create the new test under the configured test directory. Do not change production code, configuration, dependencies, existing files, or protected regression tests. The orchestrator inspects the diff and runs your new file before allowing later phases. If no deterministic failing test can be written, do not invent one or modify files; explain what prevents it and what information is missing.
