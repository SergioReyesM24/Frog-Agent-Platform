# Conversational lab: supplemental ticket acceptance v1

Added on 2026-10-31 after human review of ticket #2. The original CHAT-01–08
criteria remain unchanged. These checks make the ticket's existing requirement
for coherent labels explicit; they do not redefine a failure as a pass.

| ID | Observable acceptance |
|---|---|
| HUMAN-01 | Before submitting quantity 5, the justification label/help accurately states the rule from 5 inclusive. After empty/whitespace justification is rejected, it must not still state that justification is optional for that request. A clear rule hint describing the threshold is acceptable for both 4 and 5. Changing input values and correcting an error must preserve entered data and permit completion. The threshold comes from the backend, not a second independently hardcoded frontend constant. |
| HUMAN-02 | Repository documentation distinguishes the historical initial specification (threshold 10) from the implemented current behavior (threshold 5), links the operating guide and no longer falsely claims no application exists. |

For final acceptance provide the complete issue #2 text as well as the CHAT
criteria and this supplement to the evaluator. The first candidate prompt
provided CHAT criteria and threshold, but did not include the complete issue.
Its eight positive observations therefore cannot certify every ticket detail.

Report all criteria and limitations, preserving incomplete evaluator attempts.
Human review remains required. Do not alter business logic, mock providers or
relax browser security to make acceptance pass.
