Fix the reported bug for work item {{source}} {{external_id}}.

Title: {{title}}
Description:
{{description}}

Confirmed investigation:
{{investigation_json}}

Follow-up finding:
{{followup_json}}

Protected regression test:
{{protected_test_json}}

Previously protected regression tests:
{{protected_tests_json}}

Read protected tests to understand behavior that must remain intact. You may modify production code and add tests, but do not edit, move, or delete any protected regression test. The orchestrator checks their SHA-256 after the fix, after VERIFY GREEN, and after the full suite. Do not commit or push.

At the end of your response include exactly one final line in this format:
Commit summary: <short description of the fix>
Describe the actual change shown by your diff in 55 characters or fewer. Do not include an issue key, Markdown, or final period.
