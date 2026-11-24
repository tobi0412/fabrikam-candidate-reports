# Correct a template mapping on the Templates page

A Manager who uploaded a readable Word template can recover its failed analysis, correct field locations, and check the resulting Word file using the saved upload. The original file and proposal ID identify the draft across retries, edits, and browser sessions.

## Manager workflow

1. A recoverable failed proposal offers **Retry analysis**. Reuse the stored Word bytes. Show progress on the existing proposal and handle repeated clicks as one recovery attempt. For a source that genuinely needs a Word edit, explain the limitation and offer a new upload.
2. A reviewable proposal lists blockers first. For a duplicate assignment, identify the affected fields and show nearby Word labels for eligible locations. The Manager can keep one assignment and change the other. Offer eligible locations even when the model missed a suggestion. Make nested group context visible. Preserve unrelated accepted assignments.
3. **Save and check** applies a field correction against the saved revision, then runs deterministic validation. Show what remains, keep the draft across reloads, and show a conflict if another Manager edited it first. Saving a correction makes zero model calls.
4. When blockers are clear, **Preview sample Word report** downloads a DOCX rendered from this revision with recognizable synthetic values and the production renderer. Preview has no Candidate, report-history, confirmation, or activation side effects. Confirmation and activation remain explicit Manager actions.

**Describe a correction** proposes a name, extraction instruction, source or Word location change for one existing field. Review the suggestion and select **Apply correction** to save it. The mapping issue list shows blockers. The Word outline labels groups that repeat.

## Workflow and contracts

- Introduce LangGraph only for template analysis. Analyze, validate, and allow one semantic repair for a recoverable invalid model assignment. Send the validator code, relevant field and slot IDs, and the minimum context needed for that correction. Validate the result with the same Word rules. Accept a valid review containing genuine ambiguities immediately. If repair is exhausted, retain safe assignments and produce actionable issues wherever the Word inventory supports a manual correction. A partial draft must never be approvable merely because invalid assignments were removed.
- PostgreSQL owns jobs, claims, drafts, revisions, and confirmation. Route every Azure request through the existing quota and 429 handling. A retry or restart must respect the semantic repair limit for that analysis attempt. Human edits operate on the persisted draft. Protect authored Comments, fixed content, and repeat boundaries, and reject forged locations. Keep document text and model payloads out of logs and diagnostics.
- Use the existing Manager-only template resource under `/api/v1/templates/{id}`. Extend the existing `PATCH /mapping` using its current `expected_revision`, `field_id`, and `choice_id` body. Expose additional eligible field choices as appropriate through review issues. Extend to already mapped fields via a proposal property `editable_targets` (array of `{field_id, choices: [{id, context}]}`, empty when unavailable). Choices are server-issued and scoped to the draft. Keep existing responses readable by existing callers.
- Add `POST /retry-analysis` with `{expected_revision}`, returning the proposal (202 for an accepted retry). Only retry an eligible failed analysis with a retained source. Return the current in-flight recovery for a repeat of the same request. Expose eligibility as proposal boolean `can_retry_analysis`. Stale edits use the existing 409 conflict convention.
- `POST /templates/{id}/corrections` queues an instruction against `expected_revision`. Poll `GET /templates/{id}/corrections/{job_id}` for the validated suggestion. Apply through the existing mapping or field route with that revision.
- Add `POST /preview` with `{expected_revision}`, returning a DOCX attachment for a valid reviewable revision. Apply the same Manager authorization, origin checks, revision and final mapping validation as appropriate. Use opaque IDs and contextual labels on the wire. Synchronize OpenAPI and frontend validators.
- Internal Word engine integration points: `editable_targets(docx_bytes, review)` returns field choices; extend `select_mapping_target` to accept them. `render_mapping_preview(docx_bytes, review) -> bytes` uses synthetic data suited to the mapping. Coordinate any interface adjustment with the other owners before integrating.

## Acceptance

- Docker and local PostgreSQL: start with an existing failed proposal with retained source. Recover it on its original ID, reproduce a duplicate, correct it from the page, reload, preview, confirm, and verify that activation is still a separate operation. Reopen the preview DOCX and assert both field values, correct locations, and preserved authored Comments. Verify the previously affected template through an isolated Docker replay without changing its historical records.
- Automated tests stub Azure. Cover valid first pass, successful repair, exhausted repair with an editable draft, genuine ambiguity, rate limit or restart at repair, concurrent Managers and duplicate retry clicks, stale preview, protected/forged locations, canceled or source-less proposals, and Consultant denial. Include a browser workflow for recovery through preview. Check legacy reviews, backend tests on PostgreSQL, frontend typecheck/build and browser tests.
- Coordinator owns integration, durable decision notes, exact Docker verification and reporting. Verify before committing implementation. Keep inputs, generated reports and credentials out of source control.

# Deleting a proposal

Managers can select **Delete proposal** on a pending, failed, canceled or
reviewable proposal. The confirmation names the Word file and defaults to
**Keep proposal**. If the draft changes, review its current state before
reopening the confirmation. Confirmed proposals remain available with their
versions in Version history.
