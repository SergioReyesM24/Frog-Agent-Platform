Investigate the reported bug in work item {{source}} {{external_id}} by inspecting the repository and running focused local checks when useful.

Title: {{title}}
Description:
{{description}}

Evidence bundle:
{{evidence_json}}

Use available logs as evidence and compare them with the repository and the report. Distinguish recorded facts from hypotheses; one message alone does not prove a cause.

Follow-up finding, if any:
{{followup_json}}

If there is a follow-up finding, focus this run on it and check whether the same cause affects nearby routes, inputs, or callers. Verify the description against code instead of assuming the cause.

Compare the report and logs with the relevant code. Cite paths, symbols, or approximate lines when known; otherwise describe the related component and state uncertainty. You may run focused existing tests and create temporary scripts or tests outside the worktree, then remove them. Do not change project code, tests, or configuration, install packages, or access external services. The orchestrator checks that the worktree stays clean. Missing logs do not prevent code investigation or proposing a local reproduction.

Write `hypothesis` in clear language: explain what the user sees, the condition that triggers it, and the likely cause. Keep internal names and file details in `evidence`.

Before proposing reproduction, check whether the same route or rule affects nearby cases: input variants, defaults, field precedence, and related callers. In `suggested_reproduction`, include the reported case and relevant controls; state which appear affected, unaffected, or unconfirmed, and support each conclusion with repository evidence. Do not claim a case is unaffected if you could not check it.

Call `submit_investigation` exactly once. Use status `reproducible` when you can identify a likely component, support a hypothesis with code evidence, and describe a verifiable reproduction for the main case and relevant controls. If a local check helps, include its command and result. Use `needs_evidence` only when something prevents identifying a likely component or deterministic test, and explain what is missing. Do not implement changes or add permanent tests; the next step verifies the hypothesis and creates the regression test.
