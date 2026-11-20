# Fabrikam Candidate Reports — Specification

## Problem Statement

Fabrikam’s Consultants prepare a Word report for each candidate on a shortlist. Copying facts from CVs into Word takes time and produces inconsistent results. Fabrikam also revises its template during searches. Consultants need a uniform set of reports, and Managers need a way to put revised templates into use without involving a developer.

## Solution

A Consultant creates a Position with the job title and hiring company, then uploads one or more candidate PDFs. The system prepares a separate report for each Candidate, shows its progress, and provides an editable Word download. Consultants complete their assessment in Word before sharing the shortlist. Managers review and activate new versions of the Word template, including versions that ask for fields the system has never seen.

The approved engineering choices and the prototype behaviors awaiting Fabrikam’s confirmation are recorded in the [decision log](DECISIONS.md).

## User Stories

1. As a Consultant, I want to sign in with my own account, so that I can access candidate material securely.
2. As a Consultant, I want to see the Positions I can work on, so that I can pick up the right shortlist.
3. As a Consultant, I want to create a Position with its job title and hiring company, so that each report carries the correct assignment details.
4. As a Consultant, I want to set which missing fields should keep their labels, so that I can follow up on the information that matters for this Position.
5. As a Consultant, I want to upload several candidate PDFs at once, so that I can prepare a shortlist in one operation.
6. As a Consultant, I want each new upload to create a Candidate, so that candidates with similar names stay distinct.
7. As a Consultant, I want a clear message when an upload exceeds the file limit or cannot be read, so that I can correct the upload.
8. As a Consultant, I want a separate status for each report, so that I can see which Candidates still need attention.
9. As a Consultant, I want to see when work is waiting for the model, so that a queued report remains distinguishable from a failed one.
10. As a Consultant, I want a clear warning when an application letter yields a partial report, so that I can request the full CV.
11. As a Consultant, I want to upload a replacement CV on an existing Candidate, so that I can update the report and keep the Candidate’s identity.
12. As a Consultant, I want to generate another report for a Candidate, so that I can use a revised CV or updated Position settings.
13. As a Consultant, I want the previous successful report to stay downloadable during a rerun, so that I can keep working while the replacement is prepared.
14. As a Consultant, I want to download an editable Word document for each Candidate, so that I can finish the report in Word.
15. As a Consultant, I want the report to preserve Fabrikam’s wording and design, so that the shortlist is ready for client review after I complete it.
16. As a Consultant, I want reports to include supported evidence from the PDF, so that the report does not introduce unsupported personal or career facts.
17. As a Consultant, I want career entries to show employers and the roles held at each employer, so that the hiring company can follow the Candidate’s progression.
18. As a Consultant, I want the reports for a Position to use a consistent layout, so that the hiring company can review them together.
19. As a Manager, I want to perform the same reporting work as a Consultant, so that I can help prepare a shortlist.
20. As a Manager, I want to upload the Word template as Fabrikam authors it, so that the team can keep working in Word.
21. As a Manager, I want to review how fields, fixed wording, and repeated sections were interpreted, so that I can catch problems before anyone uses the template.
22. As a Manager, I want to confirm or cancel a proposed template, so that I control what enters the version history.
23. As a Manager, I want to see which template version is active and reactivate an earlier confirmed version, so that I can recover from a template change.
24. As a Manager, I want to add a new report field by uploading a revised template, so that report requirements can evolve without a code release.
25. As a Manager, I want to delete a Position or Candidate and the associated candidate data, so that Fabrikam can remove material it no longer needs.
26. As Fabrikam’s Head of Research, I want an authenticated hosted demonstration, so that I can evaluate both roles and the complete reporting workflow.

## Implementation Decisions

### Roles and workflow

- A Manager inherits Consultant capabilities. Template upload, confirmation, activation, and deletion of Positions or Candidate data are Manager-only operations. The backend enforces access on protected endpoints, including status and download requests.
- A Position stores a job title, a hiring company, and its creator. Each new PDF upload creates a Candidate with an initial CV revision. A replacement upload creates a revision on the same Candidate. A single upload action can submit multiple PDFs. The per-file upload limit is 15 MiB (15,728,640 bytes) for PDFs and Word templates. Measure the uploaded file contents.
- Validate each PDF in a batch independently. Queue a first report for each valid PDF and show each rejected file with its reason. The Consultant can correct and resubmit the rejected files while the accepted reports progress.
- Uploading a replacement CV saves a revision on the same Candidate. The Consultant selects **Generate again** to queue a new generation. The new job uses the latest CV revision and the Position settings resolved when it is queued.
- Require a request key for Position creation, batch CV uploads, replacement CV uploads, report regeneration, and template uploads. For 24 hours after a successful write, replaying the same request with the same key returns the original IDs to the authorized account. An intentional new submission uses a fresh key.
- Report status distinguishes queued, running, waiting to retry, succeeded, and failed work. Show the latest attempt’s status alongside the available download. A clearly identified cover letter yields a best-effort report with the agreed warning and a replacement action.
- Each generation has a Candidate-linked job and snapshots the exact CV revision, pinned template version, and Position missing-field settings. The snapshot and any completed artifact are immutable. A successful job can advance the available download only to a higher generation sequence. An earlier successful report remains available through a pending or failed rerun. A deleted Candidate stays deleted if a job was in flight.

### Template and report behavior

- A Manager uploads a `.docx` and reviews the proposed mapping. The mapping identifies fixed wording, fields and their sources, consultant prompts, and repeatable paragraph or table structures, including nested entries. Surface ambiguous or unsupported mappings before confirmation. The Manager can cancel the upload.
- For an ambiguous field target, show the Manager the validated locations in their Word context and let them select one. Save the choice to the current proposal and refresh its validation without running analysis again. Block confirmation while any blocking issue remains. For an unsupported Word structure, show where it occurs so the Manager can revise the file in Word and upload it again.
- Keep every confirmed template as a version and allow one active version at a time. A Manager can activate any confirmed version. Generation requires a confirmed version. The prototype pins the active version to a Position when its first generation is requested. Activation and rollback affect which version an unstarted Position will pin.
- Keep checklist choices with the template version they describe. If a checklist save or batch upload uses an outdated effective version, reject the write and refresh the checklist. Retain the selected PDFs so the Consultant can review and resubmit.
- Derive the structured extraction request from the approved mapping. Preserve the supported facts in the source, including partial dates and multiple roles at one employer. Every CV-derived value has supporting source evidence. Unsupported values remain missing and follow the Position’s missing-field settings.
- Render from a copy of the original Word package using deterministic replacements across runs and cloning for repeated blocks. Preserve fixed wording, formatting, page layout settings, tab stops, and headers and footers. Fill named assignment fields from their approved sources. Preserve the template’s Comments section as authored, including the wording and formatting of any consultant prompt.

### Runtime and deployment

- Use a Next.js UI with strict TypeScript and a FastAPI backend with Python 3.12+, strict type hints, and Pydantic v2. The API and worker share the Python codebase and run as separate entry points. The browser uses one origin for the UI and API.
- Provision individual demo accounts with explicit roles through a backend command. Use Argon2id password hashes, opaque session tokens, and PostgreSQL-backed sessions so the server can revoke them. Use `HttpOnly` cookies and enable `Secure` in the hosted environment.
- Use PostgreSQL for application data, file contents, sessions, and the durable queue. Serialize Azure OpenAI calls with one active worker and a PostgreSQL advisory lock.
- Assign a fresh claim token whenever a worker starts a job attempt. A replacement worker invalidates old claims when it requeues interrupted jobs. Save an attempt's output or retry state only while its token is current.
- Share a budget of 9,000 tokens per rolling 60 seconds across template analysis and CV extraction. Before each outbound call, reserve estimated input tokens, including images, plus the maximum output allowance. Preserve active reservations across worker restarts.
- Automatically recover interrupted report and template-analysis jobs from saved inputs. Each job may retry automatically up to twice after its initial HTTP 429. Schedule each retry for the later of the capped exponential backoff and the provider's `Retry-After` minimum, plus independently sampled jitter for that job and retry. Preserve the retry count and scheduled time across worker restarts.
- When a 429 includes a valid `Retry-After`, pause outbound model calls for both workflows until the provider's earliest retry time. Persist that time across restarts. The affected job keeps its own retry schedule.
- On recovery or a scheduled retry, replay the same job from the beginning using its original input snapshot. Reserve tokens for each outbound call again, including calls that succeeded during a previous attempt.
- Extract layout-aware text and coordinates with PyMuPDF first. Normalize wrapped tokens and multi-column order. Use rendered page images with Azure OpenAI for pages whose extracted text is empty, corrupt, or fails quality checks. Keep model credentials server-side and keep CV text, evidence, and report contents out of logs.
- Deploy the web/API and background worker separately on Azure Container Apps Consumption. Host PostgreSQL on Azure Database for PostgreSQL Flexible Server with firewall rules and a TLS connection using `sslmode=require`. Keep the worker without public ingress. The hosted demo targets $0 in out-of-pocket charges within available free allowances or credits.

## Testing Decisions

The implementation contracts specify shared fixture inputs, expected Word
and API outputs, and cross-branch acceptance cases.
[Synthetic fixtures](docs/contracts.md#synthetic-fixtures-and-expected-results) ·
[Cross-branch acceptance](docs/contracts.md#acceptance-cases-across-branches)

- **API integration.** Use `pytest` against PostgreSQL and stub Azure OpenAI. Exercise sign-in and the role matrix, template upload and activation, Position creation, batch upload and CV revision, queue processing, HTTP 429 retries, promotion order, and Word download. Verify active template rollback and Position pinning through the same workflow. Assert externally visible behavior and persisted outcomes.
- **Unit and document fidelity.** Use synthetic fixtures with no real candidate PII. Inspect the generated Word package for preserved fonts, navy rules, headers and footers, tab stops, and nested career blocks. Check line removal, blank-label retention, and the verbatim comments prompt. Cover wrapped tokens, multi-column extraction, selective image fallback, partial dates, missing evidence, and concurrent roles.
- **Manual demo.** Use the six supplied PDFs locally to verify the full workflow, including the updated CV and the application letter. Automated tests consume no model tokens. The repository has no existing application test suite.

### Upload size limit

- For batch CV, replacement CV, and template uploads, submit an otherwise valid synthetic file of exactly 15,728,640 bytes. Verify that the API accepts it. Repeat at 15,728,641 bytes and verify that the API reports `file_too_large` and creates no record or job for that file.
- Submit a batch with an oversized PDF and another PDF within the limit. Verify that the error appears only for the oversized file and that the other file creates a Candidate and a job. Verify that the portal displays the limit as **15 MiB per file**.

### Batch CV uploads

- Submit a batch with one valid synthetic PDF, one unreadable file, and another valid synthetic PDF. Verify that the response identifies the accepted Candidates and jobs at indexes 0 and 2 and the file error at index 1. Verify that only the two accepted PDFs create Candidates, revisions, and jobs.
- Submit a batch containing only unreadable files. Verify that the response identifies the rejected files and that no Candidates, revisions, or jobs are created.
- In the portal, verify that the accepted Candidates show their progress and the rejected file displays its error. Replace the rejected file and submit it alone. Verify that exactly one more Candidate and first generation are created.

### Template changes before submission

- Open an unstarted Position while template v1 is active. Edit its checklist and select synthetic PDFs. Activate v2 as a Manager. Submit the old checklist and the old batch. Verify that both writes return `409 template_version_changed` with v2, save no selections, and create no Candidates or jobs.
- Verify that the portal retains the selected PDFs and shows v2's checklist without carrying over v1's selections. Save the v2 choices and resubmit. Verify that the jobs use v2 and the saved choices. Under the prototype pinning policy, activate a different template and verify that further batches on this Position still use v2.

### Replacement CVs and regeneration

- Start with a Candidate whose first report is downloadable. Upload a replacement CV. Verify that the Candidate ID stays the same, the latest CV revision changes, and there is no new job. Verify that the original report is still downloadable.
- After saving the replacement CV, change the Position's missing-field settings and select **Generate again**. Verify that the new job snapshots the replacement revision and the updated settings. While it runs, verify that the download still contains the first report. Complete the job and verify that the new download reflects the replacement CV and settings.

### Request deduplication

- Lose the response after a mixed synthetic batch upload commits. Resend the same batch with the same key. Verify that the API returns the original Candidate, CV revision, and job IDs with the original file errors. Verify that sending the same request concurrently also creates one set of records and jobs.
- Reuse a live key with different content within the same operation and target. Verify that the API returns `409 idempotency_conflict` and creates no additional records or jobs. Submit an intentional regeneration twice using two different keys. Verify that each creates a separate generation.
- Advance a fake clock to just before the 24-hour mark and resend a successful Position creation with the same key. Verify that it returns the original Position ID. Resend at the 24-hour mark and verify that the request creates a new Position.
- Delete a Candidate created by a synthetic batch upload. Replay the batch while the key is still live. Verify that the API returns `404` and creates no Candidates or jobs.

### Template review

- Upload a synthetic Word template with two valid targets for a field. Verify that the Manager can see both locations in context and that confirmation is blocked. Select one location in the portal and reload the review. Verify that the choice persists, the issue clears, and no new analysis job runs. Confirm and activate the version, then verify that a generated report fills the chosen location and preserves the other location.
- Submit a selection from an outdated review after another Manager has saved a choice. Verify that the API rejects the submission and preserves the saved choice. Verify that a Consultant cannot save any selection and that an unsupported structure still blocks confirmation.
- Confirm a revised template without activating it. Verify that the portal lists the version and keeps the previous version active. Activate the revised template and run a new Position with the synthetic CV. Download the report and verify that the new membership field appears. Verify its evidence against the saved CV revision.

### Session and Position payloads

- Sign in with either role. Verify that Position creation uses the signed-in account as creator and stores the trimmed title and company. Inspect the saved Position as the other Consultant under the shared-access fallback.
- On an unstarted Position with a template active, save a keep-label choice, reload the Position, and verify that the choice persists. Submit an invalid ID and verify that the selection is unchanged. Save an empty list and verify that the selection clears.

### Shared model budget

- Use a fake clock and stub model estimates. Reserve 6,000 tokens for a template analysis call and another 3,000 tokens ten seconds later for a CV extraction call. Include image input and maximum output tokens in the second reservation. Verify that both calls reach the adapter.
- Restart the worker before either reservation expires. Queue another call estimated at 500 tokens. Verify that the call waits until 60 seconds after the first reservation, then reaches the adapter when that reservation expires.
- Submit a single call estimated at more than 9,000 tokens against an empty window. Verify that it returns `model_request_over_budget` without contacting the provider.

### Worker recovery and retry

- Stop the worker after the text call succeeds and before the image call starts in a synthetic report job. Change the Position settings or upload a new CV revision while the worker is down. Start a replacement worker. Verify that it repeats the text call, runs the image call, and publishes one artifact for the same job using the saved settings and CV revision.
- Hold a stubbed provider response until the worker loses its advisory-lock connection and a replacement claims the same job. Submit a completion with the old token in one test and a retry update in another. Verify that neither changes the job or creates an artifact. Complete the job with the new token and verify that one report is available to download.
- Stub a success for the text call and an HTTP 429 for the image call. Advance the fake clock to the scheduled retry time with enough budget for both calls. Verify that the same job runs the text and image calls in that order and records a new reservation for each. Verify that the job succeeds when both calls succeed.
- Stub HTTP 429 for the initial attempt and both retries. Restart the worker while the second retry is waiting. Verify that the status still shows the same scheduled time, the second retry runs at or after that time, and its HTTP 429 fails the job without scheduling a third retry.
- Use a fake clock and distinct stubbed jitter values for two jobs and both of their retries. Give both jobs the same `Retry-After` delay on the initial rejection, greater than the backoff cap. Omit it on the next rejection and choose a cap below the second uncapped delay. Measure each scheduled delay from its own rejection. Verify that the first uses the provider minimum plus that retry's jitter and the second uses the cap plus its own jitter.

### Shared model pause

- Stub a template analysis 429 with a `Retry-After` of 30 seconds and set the job's own retry time to 35 seconds through the jitter fixture. Restart the worker during the pause with a CV extraction job ready and enough token budget. Verify that no call reaches the adapter before 30 seconds. Verify that extraction can run at 30 seconds with its retry count still at zero. The template job remains in `retry_wait` until at least 35 seconds.
- With an empty shared pause, stub a 429 without a valid `Retry-After`. Verify that the affected job waits and another ready job can call the provider immediately if it has token budget.
- Seed a future shared pause, then apply a provider retry time earlier than the saved value. Verify that the saved pause keeps the later time.
- Stub a 429 with `Retry-After` on a job's final retry. Verify that the job fails and the worker still pauses outbound calls until the provider minimum passes.

## Out of Scope

- Editing extracted values or consultant comments in the web UI.
- Sending candidate reports to hiring companies from the application.
- Production identity-provider integration while Fabrikam’s requirements are pending.

## Further Notes

The supplied Word templates encode their career examples as tab-aligned paragraphs, with separate company, role, and narrative runs. The current template also has a client-name field in the confidentiality notice and a separately styled consultant prompt. Both versions are useful for showing how the system reads new document structures while keeping Fabrikam’s source design intact. Keep the supplied reference materials local and outside version control.
