# First implementation

The first local release covers one complete reporting workflow. A Manager reviews,
confirms, and activates an uploaded Word template. A Consultant creates a
Position, uploads candidate PDFs, follows individual job status, and downloads
editable reports. The release also covers replacing a CV, regenerating its
report, and activating an earlier template version.

Use synthetic documents and deterministic model responses for automated checks.
Use both supplied Word templates and the six supplied PDFs for local validation.
The prototype policies in the decision log apply during implementation. Record
any client answer and its effect before changing a policy. [Decision log](../DECISIONS.md)

## Shared contracts

Create the package layout, dependency manifests, Python types, OpenAPI schema,
and synthetic contract fixtures in one baseline commit before the implementation
branches diverge. Verify the end-to-end workflow after the branches integrate.

The shared contracts define the Word and extraction data, model execution, job
recovery, HTTP replay, and examples for integration tests. [Contracts for the first implementation](contracts.md)

The API prefix is `/api/v1`. Workflow errors use a stable code and a readable
message. Error messages and logs contain no CV text, evidence, or report
contents. Enforce role and Position access on the server.

## Work packages

### API, persistence, and worker entry point

`feat/web-portal`, first work package. Own persistence, migrations, authentication,
HTTP routes, the worker entry point, and API integration tests under `backend/`.
Call the document and extraction packages through the shared types. Use test
adapters until those packages are available.

| Endpoint                                                                                                                                                   | Access and behavior                                                                                                                                                                                                               |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `POST /session`, `GET /session`, `DELETE /session`                                                                                                         | Sign in with a named demo account, inspect the current session, or sign out. Sign-in authenticates credentials. Session reads and revocation require a valid session.                                                             |
| `GET /positions`, `POST /positions`, `GET /positions/{id}`, `PATCH /positions/{id}/missing-fields`                                                         | Both roles can list, create, open, or update a Position's keep-label settings under the prototype access policy. Store its creator. Position detail returns the effective template and the field IDs available for the checklist. |
| `POST /positions/{id}/candidates`                                                                                                                          | Both roles can submit a batch. Validate each PDF. Create the Candidates, revisions, and first jobs for accepted files in one transaction and return errors for rejected files.                                                    |
| `GET /candidates/{id}`, `POST /candidates/{id}/cv-revisions`, `POST /candidates/{id}/generations`                                                          | Both roles can read Candidate status, save a replacement CV revision, and separately queue a generation using the latest saved CV.                                                                                                |
| `GET /candidates/{id}/report`                                                                                                                              | Both roles can download the most recent successful Word report. Apply the filename policy at download time.                                                                                                                       |
| `POST /templates`, `GET /templates`, `GET /templates/{id}`, `POST /templates/{id}/confirm`, `POST /templates/{id}/activate`, `POST /templates/{id}/cancel` | Managers can queue template analysis, inspect proposals, confirm valid mappings, activate confirmed versions, or cancel pending proposals.                                                                                        |
| `PATCH /templates/{id}/mapping`                                                                                                                            | Managers can select a validated field target on the current proposal revision. The API persists the selection and refreshed validation together.                                                                                  |
| `DELETE /positions/{id}`, `DELETE /candidates/{id}`                                                                                                        | Managers can delete the associated candidate data and jobs.                                                                                                                                                                       |

Use Argon2id and opaque revocable PostgreSQL sessions. Use `HttpOnly` cookies
and `Secure` cookies when hosted. Enforce same-origin checks on browser
mutations. Validate PDF and DOCX contents and apply the
[15 MiB per-file limit](contracts.md#upload-size-limit).
Return a clear conflict when generation requires an active template and none
is available. Pin the version, allocate the generation number, and persist the
snapshot in a single transaction. Updating a CV revision leaves existing jobs
and outputs readable according to the generation rules. Keep-label settings
belong to a template version. Compare the version the Consultant saw with the
effective version before saving a checklist or batch.
[Effective template contract](contracts.md#effective-template-and-checklist)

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
[template changes before submission](../SPEC.md#template-changes-before-submission),
[replacement and regeneration](../SPEC.md#replacement-cvs-and-regeneration),
prior downloads surviving failed reruns, and deletion during a job. Use a stub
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

### Word template interpretation and rendering

`feat/docx-engine`. Own `backend/fabrikam/docx/` and its tests. Describe candidate
fields, protected wording, Comments, and repeat blocks from the source
Word package. Feed that representation to the worker's model executor and validate its
proposed mapping. Return actionable review issues for ambiguous targets,
overlaps, or unsupported structures. For an ambiguous field target, return only
choices that pass the Word locator and overlap checks, with section or paragraph
context. Revalidate the mapping against the original DOCX after a selection.

`render_report` receives the original Word bytes, approved mapping, Position
values, extracted values, and keep-label IDs. Apply deterministic replacements
to a copy of the package. Replace split-run text without flattening the paragraph.
Clone original paragraphs or table rows for nested repeated items. Preserve
headers, footers, styles, tab stops, Comments, and fixed wording. Omit a missing
labeled line by default. Keep the label and blank the value when the policy
includes its ID.

**Acceptance.** Generate synthetic DOCX fixtures at test time. Prove that a
split-run placeholder renders with its surrounding formatting intact, that two
roles under one employer retain their hierarchy, and that both missing-field
behaviors preserve nearby content. Compare protected text and formatting in
the source package and output. Reject a mismatched package digest and
overlapping mapped targets. Show two valid locations for a synthetic ambiguous
field and verify that the resolved mapping renders at the selected location.

### PDF extraction and Azure OpenAI adapter

`feat/ai-extractor`. Own `backend/fabrikam/extraction/`,
`backend/fabrikam/model/`, and their tests. Implement the server-side model
adapter for both template analysis and extraction. The API worker owns durable
scheduling and storage. The adapter supplies request token estimates and
typed outcomes, including a retryable 429 with its parsed `Retry-After`.

`extract_cv` receives PDF bytes and the mapping-derived `ExtractionRequest`.
Read layout-aware text with PyMuPDF. Preserve reading order and page numbers
through normalization. Send page images for pages whose text fails quality
checks through the worker's model executor. Parse structured responses with strict Pydantic v2 models. Verify quoted
text against the relevant page and validate image evidence references against
the submitted page and region. Keep unsupported facts missing. Return the
document kind and supported values for the worker to apply the cover-letter
policy.

**Acceptance.** Stub model calls in tests. An unseen field in the mapping reaches
the request and can appear in the result. Tests cover wrapped text, multi-column
order, selective image fallback, nested career roles, partial dates, missing or
invalid evidence, and 429 errors. Test token estimates for requests that
include rendered page images.

### Web app

`feat/web-portal`, second work package in the same branch. Own `web/` and its
tests. Build a strict TypeScript client from the shared HTTP contract using
synthetic responses during UI development. Serve the UI and API on one browser
origin. Implement sign-in, Position list and detail, batch upload, Candidate
status, CV replacement, regeneration, and Word download. Show Manager template
review, activation, and deletion controls. Show the cover-letter warning and
replacement action, and show retry state.
For a mixed batch, show accepted Candidates in the Position and keep the
rejected files and their errors visible so the Consultant can retry those files.
On `template_version_changed`, retain the selected PDFs and reload the
checklist. Ask the Consultant to review the new fields before resubmitting.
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
   manifests, and synthetic fixtures. Run Python type checks and fixture
   validation. Regenerate OpenAPI and verify that the result matches the
   committed schema.
4. Start the Word, extraction, and portal work in separate worktrees from the
   same baseline commit. Use the checks in each work package before merging.
   The portal uses test adapters and synthetic API responses during development.
   Start hosting once the process commands and migrations are available.
5. Integrate the Word and extraction packages into the worker and run the
   complete flow through the API and portal against PostgreSQL. Generate a
   report with a second synthetic template that requests a new CV field. The
   change must work with the same application build. Assert that the new value
   appears in the downloaded Word file and that its evidence remains traceable.
6. Validate locally against the two supplied Word templates and six PDFs. Open
   the Word outputs to check the career blocks, confidentiality wording, and
   Comments. Include batch progress, a replacement CV, an application letter,
   and template rollback in the smoke run. Use the provisioned model for this
   targeted check.
