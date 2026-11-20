# Fabrikam Candidate Reports — Decision Log

## Client clarifications and delivery decisions

Fabrikam answered the six questions in writing. Where Fabrikam delegated the
choice, the decision below applies to this delivery.

### Q1 · Missing fields

**Client answer.** Position-specific settings would be useful in the future.
For this delivery, use one rule per field across Positions.

**Decision and rationale.** The approved Word mapping defines the rule.
Remove a missing field's standalone line when that line can be removed
safely. Leave the label and surrounding text in place if the target shares
a line or other Word structure. Blank the target in that case. This keeps
reports free of empty standalone lines and preserves surrounding content.
Apply the same rule whenever a given template version is used. A revised
template can introduce fields and their rules through the existing review.

### Q2 · Template changes mid-search

**Client answer.** New and regenerated reports use the template in use.

**Decision and rationale.** Resolve the active confirmed template inside
the transaction that queues each generation. Save that version with the job.
Activation changes what the next generation uses on every Position.
Queued work and retries use the saved version so a job stays reproducible.
A Consultant can use **Generate again** to bring an existing report onto the
active layout. [Generation acceptance cases](SPEC.md#active-template-at-generation)

### Q8 · Demo sign-in

**Client answer.** Account creation and sign-in are delegated to the delivery.

**Decision and rationale.** Provision named Consultant and Manager accounts
with the backend account command. Use the app-managed sessions in Q9. The
named accounts let reviewers exercise both roles and let the server revoke
individual access. Keep production single sign-on outside this delivery.

### Q11 · Position access

**Client answer.** Position visibility and collaboration are delegated to the
delivery.

**Decision and rationale.** Authenticated Consultants and Managers can
collaborate across Positions and their Candidate reports. Keep Manager-only
template and deletion permissions. Record each Position's creator for
attribution. Shared access supports shortlist handoffs in the internal demo
with named accounts.

### Q12 · Non-CV documents

**Client answer.** Generate reports exclusively from CVs. Reject any
other document with a clear message.

**Decision and rationale.** Validate the PDF format at upload and classify
its contents in the existing asynchronous generation job. Generate only
after positive CV classification, including for sparse CVs. A cover letter,
another non-CV, or an unverified document type results in `not_a_cv` and
the message **Upload the candidate's full CV to generate a report.** Show
the replacement action on that Candidate. This keeps a mixed batch moving
and gives the Consultant a recovery path. A previously generated report
from a verified CV remains available through a rejected replacement.
Apply the same eligibility rule when upgrading the prototype. Exclude
previously generated non-CV reports from download while retaining their
stored history.
[CV rejection acceptance cases](SPEC.md#documents-that-are-not-cvs)

### Q16 · Report filenames

**Client answer.** Fabrikam has no standard filename and delegated the choice.

**Decision and rationale.** Use `CandidateName_JobTitle_Fabrikam.docx` for
individual downloads. It identifies the Candidate, assignment, and firm
after the report leaves the portal. Use the downloaded report's own metadata
and the documented fallback if the Candidate name is unavailable.
[Download contract](docs/contracts.md#status-and-downloads)

### Open for a later rollout

- Whether to offer missing-field settings per Position.
- Which identity provider to use if production sign-in requires single sign-on.

## Adopted engineering decisions

### Q3 · Consultant comments in Word drafts

**Decision**

Preserve the template’s Comments section as authored. If it contains a consultant prompt, keep its wording and formatting. If the template leaves the section blank, keep it blank.

**Consequence**

The previous template’s section stays empty, and the current template’s gray italic prompt remains available for the consultant to replace or clear in Word before sharing the report.

### Q4 · Template interpretation and Word rendering

**Decision**

Have the model propose a mapping for each uploaded template. A Manager reviews the mapping before the version can be used. The mapping identifies fixed wording, fillable fields and their sources, consultant prompts, and repeatable blocks. Render each report by editing a copy of the original Word package. Replace fields across Word runs and clone the original paragraph or table blocks for repeated entries.

**Consequence**

New fields can enter the extraction request through a template change. Deterministic rendering preserves the source layout and formatting. Ambiguous or unsupported structures need to be surfaced at review and may prevent activation.

### Q5 · PDF extraction and evidence

**Decision**

Start with PyMuPDF (`fitz`) text blocks and coordinates. Normalize wrapped tokens and multi-column reading order. Render individual pages for multimodal Azure OpenAI extraction only when text is empty, corrupt, or fails basic quality checks. Require a supporting CV quote or source reference for every extracted field in the structured JSON. Leave unsupported fields null or missing.

**Consequence**

Text-first processing keeps routine model requests smaller. The image path handles damaged text layers and layouts that defeat text extraction. Evidence travels with extracted values as candidate data and stays out of logs.

### Q6 · Durable queue and Azure OpenAI budget

**Decision**

Route template analysis and candidate extraction through a shared durable queue with one active worker. Apply the shared model budget in Q23. After an HTTP 429, allow up to two automatic retries per job. Schedule each retry using the greater of the capped exponential backoff and the provider's `Retry-After` delay, if supplied. Add an independently sampled random delay for each job and retry. Expose queue and retry status.

**Consequence**

The two workflows share one quota. A replacement worker automatically recovers interrupted jobs using their saved inputs. A worker restart preserves budget accounting, retry counts, and scheduled retry times. [Worker acceptance cases](SPEC.md#worker-recovery-and-retry)

### Q7 · PostgreSQL and the file limit

**Decision**

Use PostgreSQL for application records, sessions, generation jobs, and PDF and Word file contents. Enforce a per-file upload limit for PDFs and Word templates. Read the connection string from the server-side `DATABASE_URL`. [Upload size limit](SPEC.md#upload-size-limit)

**Consequence**

An upload and its queued work can be committed together. Keeping files in PostgreSQL simplifies the prototype’s storage setup and increases database and backup size as volume grows. The local placeholder is in `.env.example`. The actual connection string belongs in the developer’s `.env` or hosted server configuration.

### Q9 · App-managed demo sign-in

**Decision**

Provision individual demo accounts through a backend command that prompts for passwords. Store Argon2id password hashes. Use opaque tokens with PostgreSQL-backed sessions and `HttpOnly` cookies, with `Secure` enabled on the hosted deployment. Enforce the authenticated role on the server.

**Consequence**

Logout and revocation take effect server-side. The application owns password handling, session issuance, and revocation for the demo.

### Q10 · Azure deployment and operating cost

**Decision**

Deploy the web/API and the background worker as separate Azure Container Apps on the Consumption workload profile. Give the web/API public HTTPS ingress and use app-managed sign-in. Disable ingress for the worker. Use a PostgreSQL advisory lock so only one worker processes the shared model queue. Use Azure Database for PostgreSQL Flexible Server with firewall rules scoped to the Container Apps outbound IPs and TLS via `sslmode=require`.

**Consequence**

The web/API and worker can restart independently. The database allowlist must be refreshed if Azure changes the outbound IPs. The deployment targets $0 out of pocket through available free allowances or credits. Actual cost depends on subscription eligibility and consumption. The existing settings cover server-side model access and the hosted database connection. [Container Apps pricing](https://azure.microsoft.com/en-us/pricing/details/container-apps/) · [Azure free offers](https://azure.microsoft.com/en-us/pricing/purchase-options/azure-account) · [Container Apps networking](https://learn.microsoft.com/en-us/azure/container-apps/networking)

### Q13 · Application stack

**Decision**

Use Next.js with strict TypeScript for the UI and FastAPI with Python 3.12+, strict type hints, and Pydantic v2 for the backend. Serve the UI and API on the same origin. Run the API and worker as separate entry points in the same Python codebase.

**Consequence**

The API and worker can share validation, database access, and business rules. The team maintains two build toolchains.

### Q14 · Report generations and promotion

**Decision**

Record each generation as a Candidate-linked job and, on success, a separate artifact. Snapshot `cv_revision_id`, `template_version_id`, and the Position values when the job is queued. The saved template version contains the mapping and its missing-field rules. Keep those inputs and the completed artifact immutable. Promote a successful artifact to the active download only if its generation sequence exceeds that of the active artifact. Keep the most recent successful report available while a newer attempt is queued, running, or failed.

**Consequence**

Job results can be traced back to their inputs. A delayed job cannot displace a newer successful report. Consultants retain an immediate download while reviewing the status of a rerun.

### Q15 · Verification strategy

**Decision**

Use `pytest` API integration tests against PostgreSQL with stubbed Azure OpenAI responses. Cover role enforcement, template upload and activation, Position creation, CV upload and revision, durable queue processing, HTTP 429 retries, stale job completion, and Word downloads. Use focused unit and Word fidelity tests with synthetic fixtures. Reserve the six supplied PDFs for local manual and demo verification.

**Consequence**

Automated testing is deterministic and uses zero model tokens. Tests need a PostgreSQL instance and synthetic Word and CV fixtures that contain no real candidate PII.

### Q18 · Partial success for CV batches

**Decision**

Validate each PDF independently. Create a Candidate and CV revision and enqueue the first generation for each file that passes PDF validation. Check whether it is a CV during generation under Q12. Report each rejected file with its position in the batch and a reason.

**Consequence**

The Consultant can track the accepted Candidates immediately and resubmit only corrected files. A matching replay returns the original accepted IDs and file errors. [Batch upload acceptance](SPEC.md#batch-cv-uploads)

### Q18 · Explicit generation after a replacement CV

**Decision**

Save a replacement CV as a new revision of the existing Candidate. The Consultant selects **Generate again** to queue a report from the latest saved revision and the template active at enqueue time.

**Consequence**

The Consultant can save a replacement and choose when to generate. The most recent successful CV report remains downloadable through a pending or failed rerun. [Replacement CV acceptance](SPEC.md#replacement-cvs-and-regeneration)

### Q19 · Template changes before upload

Fabrikam's answers to Q1 and Q2 supersede the earlier checklist refresh
decision. A batch uses the version active when the API queues its jobs.
A matching replay under the current upload contract returns the original
result. Keep live keys from the prototype through expiry so retries
across the request format change cannot create duplicate Candidates.
[Active template contract](docs/contracts.md#active-template-at-enqueue) ·
[Request key contract](docs/contracts.md#mutations-and-repeats)

### Q20 · Resolving template mapping ambiguities in the portal

**Decision**

A Manager can resolve an ambiguous field target by selecting one of the Word engine's validated targets in the portal. Save the selection on the current proposal revision and revalidate the mapping against the original Word file. A blocking issue prevents confirmation. If the Word engine encounters an unsupported structure, the Manager revises the file in Word and uploads it again.

**Consequence**

The Manager can resolve a supported ambiguity without a new upload or another model call. Confirmation saves the reviewed mapping as an immutable version. Activation uses the existing template-version workflow. [Template review acceptance](SPEC.md#template-review)

### Q22 · Deduplicating repeated submissions

**Decision**

Require a request key for Position creation, batch CV uploads, replacement CV uploads, report regeneration, and template uploads. Save the key and result with the successful write. For 24 hours after that commit, the same account can resend the same request with the same key and receive the original result IDs. An intentional new submission uses a fresh key.

**Consequence**

A lost response or concurrent retry does not create a second set of records or enqueue extra model work. The portal keeps the same key when retrying a submission. The server rechecks access before returning a saved result. [Request deduplication acceptance](SPEC.md#request-deduplication)

### Q22 · Worker claims during recovery

**Decision**

Use a dedicated PostgreSQL session to hold the worker advisory lock. Assign a fresh claim token whenever a report or template-analysis job enters `running`. On takeover, requeue interrupted jobs and invalidate their old tokens before claiming work. Accept each attempt's state changes and output only while its token is current.

**Consequence**

The replacement worker replays the same job. Late results and retry updates from an earlier attempt leave the job and its output intact. [Worker recovery acceptance](SPEC.md#worker-recovery-and-retry)

### Q23 · Shared token budget

**Decision**

Share a 9,000-token budget per rolling 60 seconds across template analysis and CV extraction. Before each outbound model call, reserve estimated input tokens, including images, plus the maximum output allowance. Keep each reservation for the full window across worker restarts.

**Consequence**

The budget leaves 1,000 TPM of headroom below the challenge limit. A request waits when the window lacks capacity. The approved HTTP 429 retry policy still applies. [Shared budget acceptance](SPEC.md#shared-model-budget)

### Q23 · Whole-job replay

**Decision**

After an interruption or a scheduled HTTP 429 retry, start the same job at the beginning of its pipeline using the original input snapshot. Preserve the job identity, retry count, and any scheduled retry time.

**Consequence**

A model call that completed before the interruption or 429 can run again. Each repeated call needs a new reservation in the same rolling budget. [Worker acceptance cases](SPEC.md#worker-recovery-and-retry)

### Q23 · Shared model pause after a 429

**Decision**

When Azure OpenAI returns HTTP 429 with a valid `Retry-After`, persist the provider's earliest retry time as a shared pause for template analysis and CV extraction. Keep the later time if a pause is already recorded. A 429 without a valid header uses the affected job's retry policy and leaves any existing shared pause in effect.

**Consequence**

Both workflows wait through a worker restart until the provider's minimum passes. The affected job still follows its own backoff and jitter schedule. Waiting for the shared pause uses none of the waiting job's retries. [Shared pause acceptance](SPEC.md#shared-model-pause)
