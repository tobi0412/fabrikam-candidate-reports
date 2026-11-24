# First implementation

The first local release covers one complete reporting workflow. A Manager reviews,
confirms, and activates an uploaded Word template. A Consultant creates a
Position, uploads candidate PDFs, follows individual job status, and downloads
editable reports. The release also covers replacing a CV, regenerating its
report, and activating an earlier template version.

Use a local PostgreSQL instance for the first implementation and integration
tests. Configure the API and worker with the local `DATABASE_URL` and apply
the migrations there. Azure Database for PostgreSQL is for hosted evaluation.

Use synthetic documents and deterministic model responses for automated checks.
Use both supplied Word templates and the six supplied PDFs for local validation.
Implement the delivery rules confirmed in writing and the decisions Fabrikam
delegated. [Decision log](../DECISIONS.md)

## Shared contracts

Create the package layout, dependency manifests, Python types, OpenAPI schema,
and synthetic contract fixtures in one baseline commit before the implementation
branches diverge. Verify the end-to-end workflow after the branches integrate.

The baseline fixes package boundaries and public signatures. Each engine
owns its contract types and validation rules. The API owns HTTP and storage
validation. The worker owns execution, job state, and immutable snapshots.
Use the same synthetic documents, model responses, and expected results
across the work packages. [Python interfaces](contracts.md#shared-python-interfaces) ·
[HTTP contract](contracts.md#http-workflow) ·
[Synthetic fixtures](contracts.md#synthetic-fixtures-and-expected-results)

## Work packages

### API, persistence, and worker entry point

`feat/web-portal`, first work package. Own persistence, migrations, authentication,
HTTP routes, the worker entry point, and API integration tests under `backend/`.
The shared modules under `backend/fabrikam/contracts/` define the boundaries.
Use test adapters until the document, extraction, and model packages are
available.

Implement the documented request and response shapes and generate OpenAPI
from the route declarations. Use the role matrix as the authorization test
matrix. [Routes and roles](contracts.md#roles-and-route-matrix)

Use the portal’s password form in the hosted evaluation and local development. Password accounts use Argon2id and opaque revocable PostgreSQL sessions with `HttpOnly` cookies. Enforce same-origin checks on browser
mutations. Validate PDF and DOCX contents and apply the
[15 MiB per-file limit](contracts.md#upload-size-limit).
Resolve the active version, allocate the generation number, and save the
snapshot in the enqueue transaction. Return a conflict when no template is
active. Updating a CV revision leaves existing jobs and CV reports readable.
[Active template contract](contracts.md#active-template-at-enqueue)

Apply the 24-hour request key contract to Position creation, batch CV upload,
replacement CV upload, regeneration, and template upload.
[Request deduplication contract](contracts.md#mutations-and-repeats)

The worker owns claims, retries, quota reservations, and artifact persistence.
Invalidate interrupted claims before taking work. Check the current token in
the transaction that writes an attempt's result or retry state.
[Job contract](contracts.md#jobs-artifacts-and-model-execution)

**Acceptance.** PostgreSQL integration tests exercise both roles, including
denied template mutations, deletions, and unauthorized downloads. Cover the
[upload size boundary](../SPEC.md#upload-size-limit) and
[mixed and all-invalid batches](../SPEC.md#batch-cv-uploads). Tests also cover
[activation and rollback](../SPEC.md#active-template-at-generation),
[non-CV rejection](../SPEC.md#documents-that-are-not-cvs),
[replacement and regeneration](../SPEC.md#replacement-cvs-and-regeneration),
and deletion during a job. Use a stub
model to verify [whole-job replay and claim replacement](../SPEC.md#worker-recovery-and-retry)
after a worker restart. Verify replay after a later call returns HTTP 429.
Run the [shared model budget cases](../SPEC.md#shared-model-budget) against
the 9,000-token rolling window. Fake-clock tests also cover the two-retry
limit for HTTP 429. Controlled jitter values stagger jobs with the
same `Retry-After` while respecting the server's minimum wait.
Use the [shared pause cases](../SPEC.md#shared-model-pause) to verify that a
provider minimum blocks both workflows through a restart.
Exercise selection against a reviewable proposal. Verify that stale, invalid,
and unauthorized selections leave the saved mapping intact.
Test a missing key and a successful replay on all five routes. Cover
concurrent submissions, lost responses, conflicts, expiration, and deletion
with the [request deduplication cases](../SPEC.md#request-deduplication).
Run the [API fixture sequences](contracts.md#api-fixture-sequences) and the
[cross-branch acceptance cases](contracts.md#acceptance-cases-across-branches).
For an existing prototype database, run the update against its existing data.
Verify that the latest successful CV report is still downloadable if an
earlier prototype build had published a non-CV artifact.

### Word template interpretation and rendering

`feat/docx-engine`. Own `backend/fabrikam/docx/`,
`contracts/word.py`, `contracts/render.py`, and their tests. Describe Candidate
fields, protected wording, Comments, and repeat blocks from the source
Word package. Feed that representation to the worker's model executor and validate its
proposed mapping. Return actionable review issues for ambiguous targets,
overlaps, or unsupported structures. For an ambiguous field target, return only
choices that pass the Word locator and overlap checks, with section or paragraph
context. Revalidate the mapping against the original DOCX after a selection.

`render_report` receives the original Word bytes, approved mapping, Position
values and verified CV extraction. Apply deterministic replacements to a copy
of the package. Replace split-run text without flattening the paragraph.
Clone original paragraphs or table rows for nested repeated items. Preserve
headers, footers, styles, tab stops, Comments, and fixed wording. Remove a
missing field's mapped removable line. Omit an ordinary field paragraph when
all its values are missing. Preserve shared values and protected content. Use the mapping's rule across Positions.

**Acceptance.** Generate synthetic DOCX fixtures at test time. Prove that a
split-run placeholder renders with its surrounding formatting intact, that two
roles under one employer retain their hierarchy, and that both missing-field
behaviors preserve nearby content. Compare protected text and formatting in
the source package and output. Reject a mismatched package digest and
overlapping mapped targets. Show two valid locations for a synthetic ambiguous
field and verify that the resolved mapping renders at the selected location.
[Word fixtures](contracts.md#word-templates) ·
[Expected downloads](contracts.md#expected-downloads)

### PDF extraction and Azure OpenAI adapter

`feat/ai-extractor`. Own `backend/fabrikam/extraction/`,
`backend/fabrikam/model/`, `contracts/extraction.py`, `contracts/model.py`,
and their tests. Implement the server-side model
adapter for both template analysis and extraction. The API worker owns durable
scheduling and storage. The adapter supplies request token estimates and
typed outcomes, including a retryable 429 with its parsed `Retry-After`.

`extract_cv` receives PDF bytes and the mapping-derived `ExtractionRequest`.
Read layout-aware text with PyMuPDF. Preserve reading order and page numbers
through normalization. Send page images for pages whose text fails quality
checks through the worker's model executor. Parse structured responses with strict Pydantic v2 models. Verify quoted
text against the relevant page and validate image evidence references against
the submitted page and region. Keep unsupported facts missing. Return the
Boolean `is_cv` flag and supported values. The worker requires `is_cv: true`
before rendering or saving an artifact.

**Acceptance.** Stub model calls in tests. An unseen field in the mapping reaches
the request and can appear in the result. Tests cover wrapped text, multi-column
order, selective image fallback, nested career roles, partial dates, missing or
invalid evidence, and 429 errors. Test token estimates for requests that
include rendered page images. [PDF fixtures and stubs](contracts.md#candidate-pdfs-and-model-stubs)

### Web app

`feat/web-portal`, second work package in the same branch. Own `web/` and its
tests. Build a strict TypeScript client from the shared HTTP contract using
synthetic responses during UI development. Serve the UI and API on one browser
origin. Implement sign-in, Position list and detail, batch upload, Candidate
status, CV replacement, regeneration, and Word download. Show Manager template
review, activation, and deletion controls. Show retry state and a clear
request to replace a rejected document with the full CV.
For a mixed batch, show accepted Candidates in the Position and keep the
rejected files and their errors visible so the Consultant can retry those files.
After a replacement CV is saved, show the saved revision and **Generate again**.
Show the latest attempt and the available download beside the saved revision.
Use one request key per submission for the five operations that require it.
Reuse the key for retries of that submission and generate a fresh key for an
intentional new submission.

**Acceptance.** In a mixed batch, the Consultant can follow accepted Candidate
progress and resubmit a corrected file on its own. A Consultant can save a
replacement CV and start the new report with **Generate again**. The previous
download stays available during the rerun.
A Manager can select a validated target in its Word context and confirm after
the blockers clear. A stale selection reloads the current review before the
Manager can try again. A Manager can activate a confirmed version and restore
an earlier version. Tests cover both roles and the queued, retrying, failed,
and succeeded views. Run the TypeScript check and production build.

### Hosting

`chore/azure-infra`, after the process commands and database migrations are
defined. Own container packaging, infrastructure files, and the release
runbook. Package the web and API for one origin. Deploy the background worker
with ingress disabled. Configure database connectivity and server-side secret
references.
Use the adopted Azure topology from the decision log.

**Acceptance.** Both processes start locally with the documented setup. In the
hosted smoke test, verify sign-in for both roles over HTTPS and
generate and download a Word report using synthetic data. Document migration,
release, rollback, and the actual Azure resources and cost assumptions.

## Integration order

1. Commit the local reference and environment protections. Verify that Git
   ignores both reference paths and real environment files, allows the
   placeholder environment example, and rejects synthetic leak probes.
2. Commit the README, product specification, implementation contracts, and
   decision log. Check Markdown formatting, example JSON, and the staged
   diff for leaks.
3. Commit the package layout, shared Python types, OpenAPI schema, dependency
   manifests, and synthetic fixture builders. Run Python type checks and
   validate the builder outputs against the contract examples. Regenerate
   OpenAPI and compare it with the committed schema.
4. Start the Word, extraction, and portal work in separate worktrees from the
   same baseline commit. Use the checks in each work package before merging.
   The portal uses test adapters and synthetic API responses during development.
   Start hosting once the process commands and migrations are available.
5. Integrate the Word and extraction packages into the worker and run the
   complete flow through the API and portal against local PostgreSQL. Activate
   a second synthetic template on an existing Position and generate again.
   Verify that the new field appears in the download with traceable evidence
   and that the change works in the same app build.
6. Validate locally against the two supplied Word templates and six PDFs. Open
   the Word outputs to check the career blocks, confidentiality wording, and
   Comments. Include batch progress, a replacement CV, rejection of an
   application letter, and template rollback in the smoke run. Use the provisioned model for this
   targeted check.
