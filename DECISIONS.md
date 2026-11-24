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

**Decision and rationale.** Assign named users Consultant or Manager app roles in a dedicated single-tenant
Entra registration for Azure. Local development retains the password account command.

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

**Decision and rationale.** Validate the PDF format at upload. In the
generation job, use a single Boolean `is_cv` to decide if the document
contains a CV. Accept sparse CVs. Treat uncertainty as `false` and use
`cv_regions` to restrict evidence to the CV portion of a mixed PDF.
Save the validated decision and regions on the immutable PDF revision.
Reuse either decision for later jobs on that revision.
A `false` result leads to `not_a_cv` and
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

## Adopted engineering decisions

### Q3 · Consultant comments in Word drafts

**Decision**

Preserve the template’s Comments section as authored. If it contains a consultant prompt, keep its wording and formatting. If the template leaves the section blank, keep it blank.

**Consequence**

The previous template’s section stays empty, and the current template’s gray italic prompt remains available for the consultant to replace or clear in Word before sharing the report.

The Word engine protects whole blocks after the Comments heading, including tables and nested content. The protection lasts until the next sibling heading at the same or higher outline level, a Word section break, or the end of the container. After an unstyled Comments heading, any sibling heading with a Word heading style or outline level ends the section. When the heading is in a table cell, subsequent cells in the same row can hold authored notes and are also protected. The inventory path retains proposed protected regions whenever they extend beyond the locally protected content.

### Q4 · Template interpretation and Word rendering

**Decision**

Have the model propose a mapping for each uploaded template. A Manager reviews the mapping before the version can be used. The mapping identifies fixed wording, fillable fields and their sources, consultant prompts, and repeatable blocks. Render each report by editing a copy of the original Word package. Replace fields across Word runs and clone the original paragraph or table blocks for repeated entries.

**Consequence**

New fields can enter the extraction request through a template change. Deterministic rendering preserves the source layout and formatting. Ambiguous or unsupported structures need to be surfaced at review and may prevent activation.

The template analysis request assigns short integer IDs to Word paragraphs and block containers. The model returns spans using these IDs so it can describe more of the template within its output allowance. The worker resolves the IDs against that request's Word inventory and applies the same locator checks before saving a review. Stored mappings continue to use full Word paths.

For templates with recognized placeholders or labeled blanks, the worker resolves Word targets locally and sends slot IDs and short context to the model. In a mixed template, the worker also offers sample values in paragraphs with a colon or tab label and in table cells beside a label. The paragraph immediately after a standalone Candidate, Candidate name, or Full name label can hold a sample name. It requires a unique root CV name target so an approved report replaces or clears the sample identity. The model classifies other samples as fields or fixed wording. An unclassified or unsupported sample blocks approval and points the Manager to the content that needs an explicit placeholder. The worker computes repeat blocks from slot IDs, places fields in their deepest selected group, and protects Comments before approval. Templates with no explicit slots use the inventory path.

An insertion target identifies a blank after a label and trailing tab or a labeled empty table cell. A colon before the trailing tab is optional. The worker validates the anchor against the original Word XML and fills it using the surrounding run formatting. An unavailable CV value follows the same missing-line rule for replacement and insertion targets. A simple label/value table row can be omitted when its mapped values are missing. Preserve rows with other populated fields, protected text or complex Word structures. The Manager can select any valid insertion target offered for a field. Existing replacement mappings remain readable.

### Q5 · PDF extraction and evidence

**Decision**

Start with PyMuPDF (`fitz`) text blocks and coordinates. Normalize wrapped tokens and multi-column reading order. Render individual pages for multimodal Azure OpenAI extraction only when text is empty, corrupt, or fails basic quality checks. Require a supporting CV quote or source reference for every extracted field in the structured JSON. Leave unsupported fields null or missing.

The model classifies the supplied document independently of the requested
fields. A CV classification identifies the CV regions with inclusive line
ranges for normalized text and bounding boxes for fallback page images.
Evidence for a CV value must fit within those regions. The worker stores
validated region coordinates on the PDF revision. The report artifact
stores field evidence in its original source coordinates.

**Consequence**

Text-first processing keeps routine model requests smaller. The image path handles damaged text layers and layouts that defeat text extraction. Evidence travels with extracted values as candidate data and stays out of logs.

**Extraction and Azure adapter details**

Read columns from left to right, with each column in top-to-bottom order.
Join soft-hyphen line wraps and compare NFC text with collapsed whitespace.
Use unique source lines or image positions to bound evidence for sibling
items. When an item has no unique source anchor, use the model's item order
within its parent's bounds. Image transcription comes from the model.
Validate that the cited image was sent, that its region is in bounds, and
that the transcription contains the value.

Render fallback images with a longest side of at most 1,600 pixels. The
classification call can return up to 768 output tokens. For a verified CV,
send only the selected text lines and image crops to the extraction call.
Allow up to 3,072 output tokens for the complete mapped tree.

Use `AzureOpenAIProvider(endpoint=..., deployment=..., api_key=...)` with
the server-side Azure variables in `.env.example`. The deployment must
support images and JSON mode through Azure's v1 Chat Completions endpoint.
The worker also accepts Azure v1 Responses and Chat Completions URLs as
resource configuration and sends its Chat Completions payload to the same host.
The provider supplies the engine's schema in the system prompt. The engine
validates the returned JSON against its own contract.
[Azure JSON mode](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/json-mode) ·
[Azure image inputs](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/gpt-with-vision)

Estimate input at one token per three UTF-8 bytes of prompt, schema, and
user text, plus message overhead and a high-detail image estimate based on
512-pixel tiles. The executor adds the requested output allowance to the
reservation. The provider makes one request per call and returns Azure's
retry time to the worker on HTTP 429.
[Azure image token calculation](https://learn.microsoft.com/en-us/ai-builder/licensing-prompt-tokens)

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

### Q9 · Hosted Entra sign-in and local password sessions

**Decision**

Container Apps authenticates hosted users. FastAPI authorizes the current
platform principal on every protected route and requires a recognized app role.
Manager includes Consultant access. Tenant and user object IDs provide stable
attribution across display-name changes. Entra accounts have no local password.
Local development uses Argon2id and revocable PostgreSQL sessions. Both modes
enforce the same role and origin checks.

**Consequence**

Hosted login and logout use the platform endpoints. Assignment changes become
visible when Entra issues updated claims. The API accepts hosted claims only
behind the authenticated ingress and loopback proxy.

### Q10 · Azure deployment and operating cost

**Decision**

Deploy the web/API and the background worker as separate Azure Container Apps on the Consumption workload profile. Give the web/API public HTTPS ingress and enable Container Apps authentication with Entra. Disable ingress for the worker. Use a PostgreSQL advisory lock so only one worker processes the shared model queue. Use Azure Database for PostgreSQL Flexible Server with firewall rules scoped to the Container Apps outbound IPs and TLS via `sslmode=require`.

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

### Portal transaction boundaries

Use a PostgreSQL transaction advisory lock to order writes that touch the
active version, Positions, submissions, or job attempts. Keep uploads
in spooled files while hashing and counting bytes. Read one bounded file
into memory for format validation after checking the active version.
This keeps replay and activation atomic without holding a transaction open
during an upload.

The worker uses the same database connection for its advisory lock and its
claim, quota, and outcome writes. If that connection is lost, the next
worker recovers the original jobs and gives each attempt a new claim token.
A report artifact stores its evidence with its immutable job and source revision.

Next.js forwards API requests to FastAPI on the server. The browser uses
one origin. The API checks that origin on mutations and stores only hashes
of session tokens. The API and worker accept injected engines for isolated
tests. The worker entry point accepts a model-provider factory for tests
using both integrated engines.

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

### CV page and token limits

Accept CV PDFs with up to 10 pages and 15 MiB. The page ceiling bounds PDF processing before the worker estimates tokens. Each of the six challenge PDFs has one page. Apply the page ceiling to new uploads, replacement uploads, and stored PDFs read by the worker.

Classification and extraction each process the document or the selected CV content in a single request. If the estimated input and maximum output allowance exceed 9,000 tokens, fail the job before sending that request. The portal asks for a shorter CV. Text density, scanned pages, and the approved template affect token use, so the 10-page upload limit still allows PDFs that exceed the model budget. [CV processing limits](README.md#cv-processing-limits)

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

## Implementation details

### Local implementation baseline

The coordinator maintains the shared types in `backend/fabrikam/contracts` and
the HTTP schema in `docs/openapi.json`. Work packages import these interfaces.
The local Python project uses uv and Python 3.12+. Synthetic fixtures are built
in memory. Automated workflows inject a model provider and use a dedicated local
PostgreSQL database. Q17 and Q21 guide implementation pending client feedback.

### Local PostgreSQL setup

Document Docker Compose as the default local startup path. It gives reviewers
the same PostgreSQL version and initializes the application database in a
dedicated volume. The local configuration publishes only the portal on loopback.

Run a setup service after PostgreSQL accepts TCP connections. The API and
worker wait for the setup service to apply pending migrations and provision any
local accounts configured in `.env`. Each role accepts a JSON array of
credentials. Existing single-account variables continue to work. Require unique
usernames across both formats and roles. For an existing account with the same
role, apply password changes and keep its identity. Reject a username that
already has the other role. Keep accounts omitted from the configuration.

Use a separate setup command for native development. Connect to the local
PostgreSQL maintenance database through a Unix socket on the port in
`DATABASE_URL`. Wait for the server to accept the local administrator
connection, create any missing application role and database, then migrate as
the application role. Preserve existing credentials and data on reruns. Compose
provisions its database through the PostgreSQL image. Azure provisions its
database separately and runs the migration command with the application role.

### Release packaging and Azure prerequisites

Package the API, worker, migrations, and account CLI in one Python image. Use a
separate Next.js image. Next.js and FastAPI share a Container App and communicate
over loopback. Azure routes HTTPS to Next.js. The portal can idle at zero
replicas. Keep one worker replica to poll the durable PostgreSQL queue.

Use the existing private Azure Container Registry and provisioned Azure OpenAI
deployment. A user-assigned managed identity pulls the images. Reference the
database URI and the model credential through Container Apps secrets. Give
the model credential to the worker and use a separate PostgreSQL login for
application queries and migrations.

Use PostgreSQL 16 on Burstable `Standard_B1ms` with 32 GiB and seven days of
backup retention. Check the regional SKU and grant eligibility at release.
Bootstrap the apps with no ingress or database clients to discover their
outbound IPs. Run migrations from a temporarily allowlisted runner. Release
images by digest and keep schema changes backward compatible during an
in-place rollout.

Store synthetic smoke data locally until the hosted evaluation is authorized.
The release creates no log analytics workspace. Treat any change to data
retention, identity, or access as a separate product decision.

### Portal · Position activity and Word mapping review

The dashboard uses the Position summary list as its only Position read. The shortlist count appears on Position detail, where the response includes Candidates. Report availability and the latest attempt are shown separately because a failed or pending attempt can coexist with a downloadable report.

Template history displays confirmation dates. Activating a confirmed version affects future jobs. Proposals use their review state because their payload has no upload timestamp. The mapping review shows the Word engine's warnings and blockers alongside CV and Position sources. Missing-field behavior stays in the approved Word mapping.

### CV classification and extraction

Use refined two-stage extraction in production. The first model call decides whether the PDF contains a CV and identifies the pages or page regions that belong to it. If the decision is positive, a separate call extracts the fields requested by the active template from those regions. Text citations resolve to source quotes. Scan citations resolve to original PDF coordinates. The validator rejects unknown or misplaced fields.

The original evaluation used nine fictional PDFs covering text CVs, scans, non-CVs, and mixed documents. A case passed when its CV decision, extracted fields, and source evidence met all expected checks.

| Variant           | How it worked                                                                                                                      | Cases passed |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------- | -----------: |
| Original combined | Decide whether the document contains a CV and extract fields in the same request.                                                  |          6/9 |
| Initial two-stage | Classify and select CV regions first. Extract fields from the selected content in a separate request.                              |          6/9 |
| Refined combined  | Keep classification and extraction together. Add exact template field keys, original PDF page IDs, and numbered source references. |          9/9 |
| Refined two-stage | Use the separate CV decision and apply the same field and citation refinements to the extraction request.                          |          9/9 |

On the nine-PDF set, refined two-stage used 17,541 Azure tokens and took 363 seconds. Refined combined used 24,840 tokens and took 603 seconds. Elapsed time includes waiting for Azure quota.

A separate set of ten fictional PDFs contained six CVs and four non-CVs. Refined two-stage classified all ten correctly and passed all checks on five cases. Refined combined passed six cases end to end and misclassified one cover letter as a CV. After the prompts were tightened to require explicit membership evidence and exclude career details in application letters, the rerun covered only the cases each variant had failed. Refined combined passed three of four. Refined two-stage passed four of five. Each variant still failed four source-citation checks on the scanned CV. [Live evaluation results](README.md#live-azure-extraction-evaluation)

Save the validated CV decision and source regions before extraction. This lets regeneration, rate-limit retries, and worker recovery skip classification for the same PDF revision. Regeneration still extracts fields requested by the template version saved on the job. A replacement PDF requires its own decision. A revision without a saved decision is classified when processed.

### Live extraction evaluation

The opt-in runner builds synthetic PDFs in memory and uses a fixed synthetic v2 template mapping so each run asks Azure for the same fields. It scores the normalized result from the production extraction path, including the page and source of evidence. Template proposal generation and final Word rendering remain separate checks. The runner operates independently of the app database and uses its own rolling 9,000-token-per-minute reservation budget. It sends requests sequentially and permits up to two retries per request for rate limits. The scorecards run offline in the regular test suite.

The runner defaults to refined two-stage and can run refined combined for comparison. Each option uses the same scorecards and quota. The runner starts each synthetic case without a saved selection.

The combined and two-stage prompts distinguish standalone CV sections from career facts in application letters. A professional membership field requires an explicit affiliation in the CV. The value contains the organization name, and the citation shows the affiliation in context. A scan citation uses a numbered line when available. For other spans, the model estimates a bounding box.

Use [the synthetic PDF fixture set](evals/fixtures/synthetic-pdfs/README.md) for
manual portal uploads and comparison against expected classifications, CV fields,
and evidence pages. Store these fictional documents under `evals/fixtures/` to
keep the supplied candidate documents separate.

### Live Word template evaluation

Synthetic templates cover split runs, header and table fields, nested repeat groups, a blank value after a tab, and a dense document. The scorecards compare the approved Word spans, sources, and repeat scopes with independently authored expectations. Each selected nonbasic case must also pass a render check with synthetic extraction values and expected report content. The render check adds zero model calls. Azure's reported usage measures tokens consumed. The mapper's review and approval results are recorded separately so successful model responses and safe but incomplete reviews are visible. If the basic model proposal fails, a separately labeled reference mapping isolates the live CV extraction and Word rendering control.

When explicit slots and authored samples coexist, send them to the model in Word story and paragraph order so the first and last slot of a repeat block can follow the document layout.

The slot proposal assigns every supplied location to a field, an alternate for a field, or permanent wording. Group boundaries and the candidate name reference those assignments. Tell the model to check that the assignment sets are disjoint, and reject conflicting assignments during Word analysis.

The local worker records template-analysis stages with a hashed job identifier, allowlisted outcome codes, timings, and counts. Keep document text, provider payloads, configuration values, and free-form errors out of those events.

### Portal workflow and confirmations

Treat "track the principal flow" as tracking the work in the portal. Positions lead to shortlists, PDF uploads queue report generation, and available Word reports are downloaded from their candidate rows. The shortlist shows counts and filters for the latest attempts in progress, candidates that need attention, and available reports. These filters can overlap because an earlier report can still be available during a new attempt or after a failure. Filtering preserves in-progress CV edits.

Template management follows upload, review, and activation. Show the active template to Managers and keep the server authoritative when it chooses a template for a new job. The position view continues to show the activation requirement when no template is active.

Use in-app confirmations for deleting candidates or positions and canceling proposals. Focus the safe action on open, restore focus when dismissed, and keep request failures in the dialog so users can retry. The portal uses the existing session, role and API contracts for these actions.

### Portal loading during navigation

Keep the portal shell and session mounted in the shared layout during client-side navigation. Show a skeleton matching the Positions directory, position shortlist, or Templates page until the initial data arrives. Show placeholders for account controls while the initial session check is pending. The backend continues to authorize each request, and a 401 from a page request still returns the user to sign-in.

### Template correction workspace design

Keep the saved proposal as the unit of Manager review. Reuse its Word source and analysis job for manual recovery. Increment the proposal revision when accepting a recovery and again when publishing the new draft so an old browser cannot overwrite it. A repeated request for the same in-flight recovery returns its current status.

Use LangGraph for a single repair attempt on problems found by initial template validation. PostgreSQL owns durable job progress, claims and review revisions. Checkpoint the validated partial draft and identifiers needed to resume. An uncertain dispatch after a crash stays spent. The Word engine supplies eligible locations and applies every manual choice with local validation.

Cache public target choices with the corresponding review revision so polling the template list can avoid parsing each Word file. Render previews from that revision with synthetic values. Previewing, confirming a version and activating it are separate Manager actions.

### Template field editor

Build field operations on the saved proposal revision and the deterministic Word validator. The new editor is available for any reviewable field, including a field with zero locations in its current scope. It offers the candidate level and the existing repeat hierarchy. Managers can choose an unclaimed explicit marker or supported blank anchor, or a saved choice belonging to the field. A blocker that points to authored sample text can offer that location after validation in the destination section. General sample suggestions remain available in the earlier location correction flow. The field editor keeps the internal field ID on rename, source change and move. Section and location are saved in one revision. Repeat boundaries are unchanged by field edits.

Removing a field from a Word marker clears exactly the marker in each rendered copy. Removing a field from an insertion anchor leaves it empty. Removing an optional field that overlays literal sample text restores the source text. The Manager sees the resulting Word excerpt before committing. Store only explicitly cleared marker coordinates in the mapping so the saved Word bytes stay intact and another field can reuse the location. Reject removal of the candidate identity field, a field pinned to a source target, or an unresolved field whose unsupported location may still contain a source value.

Create drafts from confirmed or active versions with their exact saved source. For versions with a complete mapping, copy the review and summary into a separate proposal at revision zero with a completed analysis record. Confirming and activating a new version stay separate, and report jobs resolve their already pinned version. Preview uses two synthetic records for each top-level repeat and one nested record per parent, with distinct numbered CV values. Field editing, copying a complete mapping and preview use no model calls.

The Manager adds a field from the relevant section of the outline and edits existing fields in their current section. The review has no drag or section-move control. Word determines the order of fields within a section.

The Manager workspace renders the saved source locally with LibreOfficeKit and serves numbered page rasters with extracted text. Invisible Word bookmarks in a disposable copy export as PDF destinations, so choosing a field can follow its paragraph through pagination and reflow. The original view preserves authored values. The saved and pending views project illustrative values into valid slots, keep one copy of each repeat region and leave unresolved slots visible. The separate Word download applies production repeat expansion and report rules. Extraction instructions have no visual effect. The viewer makes zero model calls.

Pending changes use the same validation as saving and never write a revision. The browser debounces typing by 250 ms, aborts superseded requests and keeps the previous pages visible while the current render loads. Save refreshes the viewer against the returned revision. Cancel discards the pending view. Rasterization means the page uses the renderer's fonts and Word compatibility, with screen reader text and controls provided separately. Linked images, active content and unsupported Word features may be missing, and location jumps depend on the renderer exporting the anchor.

The packaged renderer requires Linux Landlock ABI 3 or later and seccomp. It removes external relationships and embedded active objects from its disposable copy, disables macros, denies socket creation and confines filesystem access to renderer dependencies and a fresh temporary directory. The API refuses conversion when isolation is unavailable. Conversion is bounded by archive size, two simultaneous renders per API process, 15 seconds of wall time, per-process resource limits, 24 pages and a 24 MiB response budget. Word archive preflight runs on uploads and existing packages before opening them. Source and rendered document text stay out of logs.

### Delete template proposals

Keep confirmed proposals with their versions because saved Word sources and approved mappings serve version drafts and pinned report jobs. Delete any unconfirmed proposal and its analysis job under the portal write lock. Require the revision shown when the Manager opened the confirmation. Deleting the job revokes the worker claim. Retain the upload submission tombstone until its normal expiration so a network retry cannot recreate a deleted proposal. Repeated deletion of an absent proposal succeeds.

### Word headings in the review outline

Build the display outline from resolved source locations and semantic Word headings in the document body. Recognize built-in Heading 1–9 styles and explicit outline levels. Retain nested headings and distinguish repeated heading labels by their source coordinates. Leave unplaced fields, standalone table-cell headings, header and footer fields, and fields under unnamed headings outside the named outline. Body headings can contain table-hosted fields. Repeat ownership still comes from the approved mapping, and selecting a heading in the editor filters the eligible single-occurrence locations.

Store the document outline in the existing review summary. When a saved proposal lacks the outline, read its saved Word source and cache the summary against the same proposal revision and state. The outline never enters the extraction, live viewer or report-rendering inputs. No database migration or re-upload is needed.

### Candidate identity at several Word locations

A report can show the same full candidate name on its cover, in its header, and in Personal Details. Each placement has its own validated Word target. All copies use the canonical CV name and its evidence, including when the name is absent. The extraction description identifies the fact; the Word location is displayed separately. Missing-line warnings are suppressed for these linked name placements. Overlapping physical targets, protected Word content and genuine repeat scopes still block approval.

When analysis proposes a personal-details repeat that contains a candidate-name location, the engine treats the fields as single occurrences only if the whole block belongs to a recognized personal-details heading and has no nested repeat. Migration 006 repairs unconfirmed drafts with this sole blocker when exactly one eligible location matches the saved context and all accepted placements continue to pass validation. The repair increments the draft revision. Confirmed versions retain their original mapping.

### Semantic subjects and repeating Word records

During new analysis, the model declares when a slot represents the candidate's full name, another person's fact, or a fact whose subject is unclear. A candidate-name designation links distinct valid root CV targets to one extracted name. A repeated label such as Name is insufficient to link locations. If the model declares ambiguity or contradicts its own primary-name choice, leave the affected target unresolved for Manager review. The location-only repair pass does not decide whose fact a field represents.

A repeat block represents the record that varies in the output. Its boundaries come from locally resolved Word slots or inventory coordinates. A profile can describe one person while credentials and employers for that same person repeat. The slot proposal can omit singleton sections or explicitly mark them as singleton. A candidate identity inside a declared repeating block is a review conflict. Keep the existing checks for valid Word locations, repeat containment, overlap and protected content.

These are analysis inputs. Persist the existing mapping format and keep saved mappings and report snapshots. The historical migration retains its original draft-repair rule for the proposal shape it was written to repair.

### Tab-separated Word placeholders

Treat a leading uppercase `XXXX` followed by a Word tab as a value slot. Resolve it from the visible paragraph and store replacement offsets in the joined Word text. Keep the slot after the tab independently editable, including an authored sample or an empty insertion location. Use the section and adjacent value to interpret the first slot. A date or period still needs CV evidence, and a missing value leaves its column empty. Preserve literal X text elsewhere, including date-format masks, and retain authored Comments. Paired slots cannot be alternatives or remove a line that contains the other slot.

If a confirmed version has an uncovered tab-separated marker, **Create draft** queues fresh analysis of the saved Word source. Review the new proposal, confirm it, and activate that version before regenerating an existing report. The saved template and CV can be reused. Confirmation checks coverage of the tab-separated markers. Existing approved mappings, previously generated reports and queued job version snapshots retain their original behavior.

### Interpret adjacent title and description columns

Template analysis supplies the template model with the slot IDs on each side of a tab-separated XXX or XXXX row, its section, and any adjacent two-column text that may label the columns. In an educational record a course description can identify its institution as the corresponding title, just as a role can identify its employer in career history. Explicit headings such as Year take precedence. Keep both editable values in the same repeating record, keep column headings fixed, and leave unsupported CV values blank.

### Repair nested Word repeat boundaries

When slot analysis maps a child repeat to its parent's Word block and cannot resolve a separate block within a table cell, keep the draft with a blocker that identifies the child. Derive editable Word blocks from slots in the proposed range. Each choice must fit strictly inside the parent and avoid protected Comments. Offer up to 12 choices per repeat for up to four affected repeats.

Use the existing LangGraph repair attempt and checkpoint. Accept only offered choices for every affected repeat. Rebuild field ownership from the selected boundaries and validate the entire mapping. Any remaining field issues go to Manager review. If no valid correction is available, show the blocking repeat issue in Manager review.

### Template review and corrections

Show only blockers in the mapping issues panel. For a missing CV value, remove its approved removable block or omit the ordinary field paragraph when all its mapped values are absent. Apply this rule per repeated item and to previously approved mappings at render time. Preserve protected wording, structural Word content and other populated fields on shared lines. Strip mapped internal drafting directions before delivering the report. Keep one prototype per repeat group in the interactive document and label mapped groups in the outline. Education and Professional Experience can define a repeat with a single authored example. A section that shows only once in the report stays outside the repeat.

Treat a mapped field without a removable line as a valid placement. Template analysis omits the per-field missing-value notice. The API returns only blockers for saved reviews, including drafts analyzed before this change.

Recognize the paired cover placeholders Candidate Name and For the position of Job Title. Bind the heading to the canonical CV name. Replace only the job title value in the next paragraph using the Position job title. Migrate reviewable drafts whose historical fallback pinned Candidate Name to that whole assignment line when both new targets pass Word validation. Keep the saved Word source and other placements.

A Manager can describe a change to one existing field. The worker shares the deployment's token budget and rate-limit retries with analysis and report generation. It receives the instruction and relevant mapping text without CV data. It may suggest an eligible Word location within the field's mapping scope or changes to the field name, extraction instruction or source. The Word engine validates the suggestion on the saved revision. Reviewers see the proposed change and can preview and apply it through the existing mapping or field save. Applying validates the revision again. Clear the submitted instruction when the job finishes. Use the updated worker when exposing the correction action.

Ignore model claims that mark an explicit value slot, unavailable ID, or duplicate fixed sample as fixed wording. A genuine sample that the model assigns as both editable and fixed stays unresolved for Manager review. Retain the valid part of the template mapping and allow confirmation only after its blockers are resolved.

Word value slots beside an explicit tab-separated X marker and explicit candidate-name placeholders in the running header take precedence over conflicting model claims that they are fixed. Reviewable drafts may resolve these older conflicts at their pinned target when the Word validator offers exactly that target. A named header field must already be linked to the canonical candidate name for this draft repair.

For a sample with competing fixed and editable claims and one validated Word span, the normal analysis repair pass asks the model to review that classification using the sample and surrounding paragraph. The model chooses an offered action or leaves the sample for Manager review. When the classification stays open, the review offers filling the value or preserving the authored wording where Word validation permits both. Either action uses the existing revision check and preserves unrelated placements. Repeat-boundary conflicts retain priority in the bounded repair pass.

### Report assignment and cover client

Send the job's saved hiring company and target position as labeled data in the extraction request, alongside the selected CV content and the approved template's field definitions. The prompt permits that context when a field explicitly asks for role relevance. CV values still require source evidence. The CV selection step remains independent of the assignment.

Use the generation job’s creation date in UTC so retries send the same report date. Include that date and the pinned template version ID with that assignment metadata. Use the generation date only when a mapped field explicitly needs date context; CV-sourced values still require CV evidence.

Treat the standalone Client paragraph immediately after the authored cover position line as a hiring-company slot. Fill it from the job's saved Position value, just as for a mapped client slot in the confidentiality notice. A draft created from a confirmed version that missed the cover slot runs fresh template analysis. The Manager confirms and activates the new version before it is used for new generations. Existing reports and queued template snapshots are immutable.

### Selected values in the template viewer

Highlight the selected value in the disposable Word copy. In the original view, highlight the text inside square brackets or double braces when they enclose a mapped placeholder. In the draft view, highlight the illustrative value. Use the saved Word span to identify each field even when several appear in the same paragraph. A blank original slot and a removed value can still be located by their paragraph.

### Reflect on every template analysis

Run reflection after the initial Word mapping and after every repair, including when validation found no issues. The reflection model sees ordered Word text and mapped spans, including paragraphs that the initial scanner missed. Keep protected Comments out of the reflection input. Route new findings with valid editable locations back to repair. The repair model can select the offered Word span, keep the text as written, or leave the finding open for the Manager. Apply the selections through the Word validator and reflect again on the resulting draft. Allow up to two reflection-driven repair rounds. Stop when reflection finds no new repairable issues or the limit is reached, and publish the latest validated draft with any unresolved issues. Template confirmation remains a Manager action.

Checkpoint the draft and repair round before dispatch. The worker retries a rate-limited reflection or repair from the saved stage without repeating earlier stages or consuming another round. An interrupted repair that was already dispatched remains spent. On a multi-batch reflection, checkpoint each completed batch’s findings before dispatching the next batch. Reflection uses the same shared model budget as template analysis.

Treat Fabrikam as the search firm preparing the report. Its name and branding, including standalone `FABRIKAM`, are permanent boilerplate and are not candidate or hiring-company values. When template analysis flags an ambiguous sample as fixed or editable, show the Manager the validated choices inline: fill the value from its mapped source or retain the authored Word text. Do not route this ambiguity through the generic field editor.

During template reflection, trim an exclusive end offset exactly one Unicode character beyond the supplied excerpt to the excerpt boundary. The resulting selection must be nonempty and pass the usual Word target checks. Reject larger overruns.

Give the reflection model the Unicode length of each excerpt and worked examples of selecting a value within a record, including when a caption and its value are in different records. Preserve authored headings, labels, and instructions intended for the report reader.

### Reflect on Word drafts with native tools

On the tool-reflection branch, Azure template analysis uses native function calls after the initial mapping and its targeted repair. The worker owns the editable draft and the Word document used to validate it. Each call receives the current draft status and the results of its preceding actions. The model can inspect source excerpts, select offered field locations, locate a missed value by a unique exact quote, expand a repeat to include its child, or preserve a line shared by two fields. The Manager still reviews and confirms the resulting mapping. Edits apply to the draft used to generate reports. The uploaded Word file remains the source of truth for its text and layout.

Use the existing worker token reservations and retry queue for every tool turn. Save the draft and tool cursor together after each completed turn so a rate-limited request can resume with its preceding edits. Finish already checkpointed legacy reflection batches through their existing workflow. Keep the structured-response workflow available for providers that only support JSON.

When a singular field is blocked by an enclosing repeat, offer to flatten that group only if a dry run can preserve its fields and child groups and restore the field’s exact Word location. The model uses the section content to distinguish a singleton from a genuine repeat. A candidate’s current or latest employment title and employer are CV values. Check both bound and unresolved fields. Offer a source correction only when the actual Word heading, caption and validated slot identify a candidate employment value and the draft uses the corresponding assignment source. Protect cover fields and candidate identity during source changes.

### Career period and employer in a tab-separated record

When the career row labels the right value as the employer and the left side is a date-range mask, bind the entire left mask to this employment period and the right slot to this employer. Interpret a bare XXX or XXXX this way only with employment-section evidence or an explicit period and employer header. Explicit column labels take precedence. A right-side role alone does not establish a date on the left. Preserve both Word spans and their tab, and source both values from the same repeating CV record. Give these evidenced facts to the tool-based mapper even when the first model response swaps labels or omits the repeat. Existing approved versions retain their saved mappings.

A Manager reviews drafts before activation. The career acceptance check reopens the generated Word report and checks that two distinct employment periods remain paired with their respective employers in separate rows. Structural mapping approval alone does not establish that result.

During tool reflection, Word titles and outline headings retain their authored wording. A model can add a field there only at a text slot identified by the Word scanner. The tool shows these allowed quotes to the model and returns a specific rejection when a proposed edit falls outside them.

Report extraction uses a shared schema definition for a supported or null CV fact. Empty field and group maps accept only an empty object. This reduces the reservation for templates with many fields while retaining each field description, evidence rules, output allowance, and the worker's existing token budget.

When Azure explicitly ends a CV extraction at its completion limit, the worker can make one compact JSON retry using the same selected CV regions, field schema, and output allowance. Each request goes through the usual token reservation. Both responses are subject to output validation, and a truncated response supplies no report data.

### Cover report date

A standalone Date or Report date immediately beneath the Word cover’s Private & Confidential notice is an assignment field. New mappings bind the full placeholder to the UTC creation date of the report generation job and render it as YYYY-MM-DD. Retries reuse that date. The Manager can also select Report date in the field editor. Published mappings retain their saved field definitions.

### Model-discovered report dates

Template analysis interprets report-date fields from the surrounding Word text, including masks, sample values, headers and footers. This supersedes the special case for the Date line after the confidentiality notice. When the template demonstrates a date format, the mapping stores its calendar pattern and locale. A bare date placeholder or an older approved mapping without format information uses yyyy-MM-dd.

Report generation sends the approved report-date field IDs, descriptions, formats, and the job’s UTC date to the model together with the selected CV. The model returns the formatted strings under report_dates. Generation validates these against the job date and the approved formats before inserting the returned values into Word. CV facts, including birth dates and employment periods, still require CV evidence. Preview uses the same formats with a sample date.

### Repair invalid CV extraction responses

After the CV classification is saved, allow one targeted repair for a structured extraction response with invalid JSON, an invalid shape, or keys outside the approved mapping. Request fresh compact JSON from the same selected CV regions and pinned schema. Give the model a short instruction based on the validation failure. Validate the repaired response and its source evidence before rendering. If validation still fails, retain the existing generation error.

Follow template analysis by checkpointing the repair before dispatch and marking it started in the token reservation transaction. Persist only the repair status and a fixed reason code. Use the saved CV classification and job snapshot when resuming. An HTTP 429 follows the shared retry policy and resumes the same repair. An interrupted dispatch with an unknown outcome spends the repair.

If the approved template includes report dates, the repair request includes the same date fields, formats and pinned job date as the initial extraction.

### Model-only guidance in Word templates

Template reflection identifies internal drafting and extraction notes by their Word
text spans in any section. Save those spans in the approved mapping. Use nearby
guidance to interpret what evidence a field asks for. When an instruction
occupies a fillable value slot, use the normal field mapping and missing-value rule.

The report renderer clears marked guidance in every rendered copy and removes a
guidance-only paragraph when its Word structure allows removal. Preserve inline
labels, supported field values, and protected wording, including the authored
Comments section. Existing mappings load with no guidance spans. Analyze the
original Word template again to classify notes before approving a replacement
version.

### Employment details from the CV

For each employment record, look across adjacent CV lines for the title, employer,
period, and evidence of responsibilities or achievements. Use the same mapped fields
throughout the repeat and keep details attached to their own role. A company description
requires a source statement about the employer itself. Candidate work belongs in a
mapped role-details field and stays out when the template has no such field.

Use the earliest unshared, uniquely located evidence for the start of a repeated
CV record. Determine record order from the source, independently of the order of
the fields in Word. Evidence claimed by multiple sibling records cannot set their
boundaries. Continue to enforce each record's bounds when retaining cited values.

During template reflection, treat a free-text prompt for duties, reporting lines
or achievements as a fillable CV field in the owning role. When that prompt
occupies an entire plain paragraph, offer removal of the line when its value is
missing. Keep the existing approval and structural checks for that placement.

Recognize standalone italic prose following a tab-separated example row before
selecting repeat boundaries. Give the analyzer the Word locations of these lines
and their relationship to the example row. Use the normal field or guidance
classification. A repeat may identify adjacent alternate examples to omit
when rendering. Validate that those ranges are in the same contiguous example
sequence, use safe paragraph structure, and do not overlap the retained
prototype, protected wording, or fields. Record the ranges in the mapping
against the original Word bytes. When the same multi-row example with the same
prose occurs at both ends of a contiguous sequence, use the first complete
example as the prototype and omit the rest of that sequence in generated copies.
When a saved mapping missed a recognized prose slot, drafting a new version
triggers fresh analysis of its existing Word source.

A trailing Word tab remains part of the layout when detecting headings. Identical
unlabeled placeholder rows under an education or training heading are examples of
one repeated record, with separate fields for the institution or provider and the
qualification or course. Explicit column headings take precedence. An earlier
mapping that treated those rows as independent fields triggers fresh analysis on
**Create draft**.

For a free-text template correction, send the current mapped source excerpts and
offered locations, then append the submitted Manager instruction to the model input.
Continue to validate a proposed edit against the saved draft revision and require
Manager application.

The worker allows two correction turns for an invalid initial Word slot mapping.
Each turn uses the same slot inventory, the latest rejection code, and either up
to five schema issues with property paths and rules or the Word validator's reason
with the relevant slot IDs when available. The worker sends feedback as model input
and logs only the code. All three proposals use the same token budget policy and
validation checks. A third rejection records its specific code on the draft.

Worker failures carry allowlisted public codes from the failing operation to the
saved job, API response and portal. A failed corrected mapping records the final
validation reason on the job. The worker logs each rejected proposal by code
with the existing hashed job identifier. Historical jobs retain the code captured
at the time. Public errors exclude uploaded content and raw provider responses.

### Manager review of mappings on the Word page

Start review on the Word page at the first unresolved location when one exists. Show the selected field name at its destination, for example `Position: [Role applied for ▾]`. Selecting the label opens the picker and identifies the current choice. At an ambiguous location, retain the selected name with a Needs review note. Show Choose field when there is no current selection.

Choosing a field updates the displayed name immediately and saves and validates the draft. Offer Undo after saving. Restore the saved value and show an inline error if the save fails. A suggested field can remain unused without blocking confirmation or requiring dismissal.

Offer Keep original text when the location contains template wording. Display the preserved words in place with a subtle dotted underline. Selecting those words reopens the picker with Keep original text checked. Generated reports preserve the original wording. The picker omits Leave blank.

- Selecting a Word mapping row reveals its saved location in the preview. Editing keeps that location fixed. New fields and mapping issues retain their location controls.

### Portal action confirmations

Show action confirmations in a shared, lower-right toast stack in the signed-in
portal. Dismiss confirmations after five seconds, or eight seconds when they
include a shortcut. Restart the timer when the toast loses both pointer hover
and keyboard focus. Keep validation errors, rejected file details, and job
progress visible where the user can address or follow them.

### Report and template job feedback

Use the existing polled job state to show when report preparation, template
analysis, and template corrections are queued, running, or waiting for an
automatic retry. Show the saved next attempt time during a retry. The shortlist's
In progress count reflects each candidate's latest report attempt. A running
report has one general preparation message because its
job status has no checkpoint that spans CV extraction and report rendering.

For a running template analysis, expose a public milestone derived from the
saved checkpoint and, when available, a count of proposed fields at every
nesting level in the current draft. That count describes the saved draft and
may change during review. Omit the milestone and count when the worker has no
recognized checkpoint. Return only the milestone and count to the portal while
the job runs. Animate the spinner while active for users who allow motion and
use a polite text status for everyone.

### Templates subpages

The Manager's Templates navigation opens Active at `/templates`. It shows the
single confirmed template used for newly queued reports across all positions.
Version history at `/templates/history` shows confirmed versions in confirmation
order, newest first. Review opens a read-only Word document and mapping at
`/templates/history/[id]`. Activate uses the existing activation operation for
any inactive confirmed version. Reviewing a version has no activation or draft
creation side effects.

Drafts at `/templates/drafts` holds unconfirmed proposals, Word uploads, and draft
creation from a selected confirmed version. Confirmation moves the proposal into
Version history. The three views share the Manager's template library and use its
existing data, role checks, and version IDs.
