# Conversational lab: fixed acceptance v1

Fixed on 2026-10-31, before application generation. Synthetic purchase requests;
no corporate data. This file belongs to the operator, outside the application's
agent-editable repository. Changes require a new suite version.

## Initial application task

Build a small Spanish conversational purchase-request application. Python 3.12
backend and plain HTML/CSS/JavaScript frontend served from the same origin.
Expose port 8080. Include a Dockerfile, requirements.txt, unittest tests and README.
The operator supplies REVISION at image build time; GET /deployment returns
ready and commit_sha. Never take the expected SHA from an HTTP request.

The conversation collects item type (Portátil or Monitor), quantity (integer 1–100),
and delivery date (ISO date, today or later, UTC). Item types are clickable chat
cards. Quantity and date are accessible labeled inputs within the conversation.
The user can also ask questions by typing messages; the backend calls the real
configured Azure model for conversational assistance. Business state and rules
remain deterministic on the server. Render only a fixed validated component
catalog, never model-provided HTML or executable code.

Initial business rule: quantity >= 10 requires a nonblank justification before
confirmation. Quantity < 10 does not require it. Display a summary, require an
explicit Confirmar solicitud button, and return a request ID with all collected
fields. Repeating confirmation with the same reference must not create a duplicate.
Persist synthetic requests in SQLite under /data; this lab permits per-Pod storage.
Use isolated conversation sessions; no global shared conversation state.

POST /api/session issues a random, short-lived scoped lab token. The frontend
automatically sends it as a Bearer token on every business API request. Missing,
invalid and expired tokens are rejected. This public lab bootstrap deliberately
does not authenticate a person and must be described as such. No Azure key appears
in frontend code, HTTP responses or logs. Configure the backend using
AZURE_OPENAI_BASE_URL (ending /openai/v1), AZURE_OPENAI_MODEL and
AZURE_OPENAI_API_KEY. Use the Responses API with api-key authentication. Bound
model calls and response size; failures are visible in the chat, preserve form
state and offer retry. No silent simulated-model fallback during real acceptance.

The UI must support desktop/mobile, keyboard-accessible controls, loading state,
visible errors and stable accessible names. Escape user/model text. Do not commit
keys, operational configuration, databases or generated artifacts. The agent must
write and run meaningful unit tests without needing an Azure key, document which
checks are mocked, and leave real model/browser acceptance to a separate run.

## Subsequent change ticket (keep out of the initial generation prompt)

Change the justification threshold from 10 to 5 units, inclusive. Requests for
1–4 units must still complete without justification. Requests for 5–100 units
must require a nonblank justification. Preserve chat, cards, token validation,
field validation, summaries and idempotent confirmation.

## Browser scenarios

For each scenario, start a fresh session and use a delivery date two days after
the evaluation's UTC date. Do not call business APIs directly to perform the flow.

| ID | Action and observable acceptance |
|---|---|
| CHAT-01 | Type a Spanish question about the request process; receive a nonempty, relevant model response; backend evidence confirms an actual Azure call without revealing credentials. |
| CHAT-02 | Click Monitor, enter 4 and the delivery date, verify summary and confirm without justification; resulting request preserves all selected fields. |
| CHAT-03 | Click Portátil and enter 5; baseline permits confirmation without justification, changed application requires it and blocks blank/whitespace justification. |
| CHAT-04 | Repeat with 6; baseline permits without justification, changed application requires it. Supply a justification and confirm; result preserves it. |
| CHAT-05 | Enter 10; both versions require justification and complete only after it is supplied. |
| CHAT-06 | Enter 0, 101, fractional quantity and a past date; each is rejected without confirming a request. Correct values then allow progress. |
| CHAT-07 | Repeat confirmation of the same request; observe one request identity and no duplicate. |
| CHAT-08 | A fresh browser session must not inherit the previous conversation or its fields. |

Independent technical checks: business requests without/with invalid token fail;
normal frontend requests carry the session token; deployment SHA/image match;
no secret reaches the bundle or sanitized evidence. Desktop/mobile loading,
model failure and recovery are recorded separately. No exact wording is required
for a model answer. Judge semantic relevance against the request process and
flag ambiguity for human review. All mandatory criteria must have evidence;
missing access, revision mismatch or model outage cannot count as PASS.

## Budgets and correction policy for the first run

Three implementation/evaluation cycles maximum, including the initial change
and two corrections, on the same change PR. At most 15 minutes per browser
evaluation and 30 model requests per evaluation. One infrastructure retry per
evaluation, within a total 60-minute change-flow deadline; retries never reset
cycle counts or the deadline. These are admission settings to implement and
verify, not limits already enforced by the product.

Every run keeps task, execution, PR, SHA, image digest, criterion version, agent
and application model versions, observations, failures and manual interventions.
Review remains human and no auto-merge is enabled. A passing first attempt is
valid; test the retry limit separately with an explicitly labeled failure case.
