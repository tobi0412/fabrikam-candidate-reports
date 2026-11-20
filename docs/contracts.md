# Contracts for the first implementation

The decision log records the engineering decisions and Fabrikam's pending
clarifications. [Decision log](../DECISIONS.md)

The shared baseline contains the Python types, OpenAPI schema, and synthetic
fixtures. Word and extraction consume the Python types. The portal consumes
the HTTP schema. [Work packages](implementation.md#work-packages)

## Word mapping and extraction

| Type                | Required behavior                                                                                                                                                                                                                                                                                                              |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `TemplateMapping`   | Bind the mapping to the SHA-256 digest of the original DOCX bytes. Each field and group ID is unique within the mapping and scoped by the confirmed template version. The mapping lists protected regions and may designate a root CV field as the Candidate name for downloads.                                               |
| `Field`             | Specify an ID, a description, a target, and a source. Source is `cv` or a Position key from `job_title` and `hiring_company`. Use strings for the first release so partial dates and other CV wording survive. A field may define a removable label-and-value block.                                                           |
| `RepeatGroup`       | Specify an ID, a source Word block, the fields that belong to each item, and its child groups. The source block contains the targets and child blocks for one prototype item.                                                                                                                                                  |
| `ExtractionRequest` | Identify the confirmed version. Carry CV field IDs, descriptions, and the recursive group tree from the approved mapping.                                                                                                                                                                                                      |
| `ExtractionResult`  | Carry `document_kind` as `cv`, `cover_letter`, or `unknown`, and a root result item. A result item maps declared field IDs to a supported value or `null`. It maps group IDs to ordered lists of child items. Normalize omitted fields to `null` and omitted groups to empty lists. Reject unknown IDs.                        |
| `SupportedValue`    | Carry a nonempty value and at least one evidence entry on the same item. Text evidence has a one-based page and a quote that matches that page after the same text normalization. Image evidence has a one-based page, normalized bounding box, and transcription. Validate that its region belongs to a submitted page image. |

A Word locator uses an OPC part path and zero-based element-child indexes
from the part root. A text target identifies a paragraph and a half-open
character range in the concatenated `w:t` text. A block identifies a container
and a half-open range of complete child elements, such as paragraphs or table
rows. Resolve locators against the unmodified package before editing. Groups
may contain child groups, and a removable field block may contain its own text
target. Reject other overlaps among editable ranges and any intersection with
protected regions. When a field has no removable block, a missing value blanks
the editable target and preserves its surrounding content. Expose that limit
in the review.

### Shared synthetic case

The baseline fixture uses Position job title `Platform Lead`. Template
`v1` maps a Candidate name and a career block with nested roles. Template `v2`
adds `professional_membership` and `location` beside protected Comments.
The synthetic CV contains two roles at one employer and text supporting the
membership. It has no location. The relevant portion of the `v2` result is:

```json
{
  "document_kind": "cv",
  "root": {
    "fields": {
      "professional_membership": {
        "value": "Synthetic Engineering Guild",
        "evidence": [
          {
            "kind": "text",
            "page": 1,
            "quote": "Member of the Synthetic Engineering Guild"
          }
        ]
      },
      "location": null
    },
    "groups": {
      "employment": [
        {
          "fields": {
            "employer": {
              "value": "Example Systems",
              "evidence": [
                { "kind": "text", "page": 1, "quote": "Example Systems" }
              ]
            }
          },
          "groups": {
            "roles": [
              {
                "fields": {
                  "title": {
                    "value": "Engineer",
                    "evidence": [
                      { "kind": "text", "page": 1, "quote": "Engineer, 2021" }
                    ]
                  }
                },
                "groups": {}
              },
              {
                "fields": {
                  "title": {
                    "value": "Lead Engineer",
                    "evidence": [
                      {
                        "kind": "text",
                        "page": 2,
                        "quote": "Lead Engineer, 2023"
                      }
                    ]
                  }
                },
                "groups": {}
              }
            ]
          }
        }
      ]
    }
  }
}
```

Split the membership target across runs in the fixture. Give the location
field its own removable paragraph. Verify that the first report path works with
`v1`, and that `v2` renders the new membership using the same app build.
Verify that the location paragraph disappears by default, that checking
`location` keeps the blank label, and that both cases preserve Comments.

## Jobs, artifacts, and model execution

- Each report job snapshots the Candidate ID, CV revision ID, template version
  ID, Position values, and resolved keep-label IDs. Allocate the generation
  number during enqueue. Use the original snapshot for all attempts.
- Report and template-analysis jobs use `queued`, `running`, `retry_wait`,
  `succeeded`, and `failed`. A retrying job carries its next eligible time.
- A replacement worker automatically recovers interrupted jobs with their
  saved inputs. Preserve their retry count and any scheduled retry across
  restarts.
- Recovery or a scheduled retry starts the pipeline from the beginning
  under the same job ID and original snapshot. For report jobs, keep the
  same generation number. For template analysis, use the same proposal and
  saved DOCX. Each repeated outbound call uses a new reservation.
- Hold the PostgreSQL advisory lock on a dedicated connection. After acquiring
  the lock, requeue interrupted `running` jobs and clear their tokens in one
  transaction before claiming work. Leave `retry_wait` jobs on their saved
  schedule. Move an eligible `queued` or due `retry_wait` job to `running`
  and assign a fresh claim token in the same transaction.
- Every attempt write checks the job ID, `running` state, and token in the
  transaction that writes the result. This applies to retry updates, report
  artifacts and download pointers, and template-analysis results. Clear the
  token when the job leaves `running`. If the worker loses its lock
  connection, abandon the attempt and stop sending new model requests.
- Persist a successful generation and its unique immutable artifact in one
  transaction. Advance the download pointer in that transaction only when the
  new artifact has the higher generation number. A deleted Candidate or
  Position, a canceled template proposal, or a stale claim invalidates any
  late result.
- Both pipelines receive a worker-injected `ModelExecutor`. Each physical
  request goes through `execute(request)`. The provider adapter estimates
  input tokens, including images, and the worker includes the maximum output
  allowance in the reservation. Count all template and extraction reservations
  younger than 60 seconds in one shared 9,000-token budget. Persist each
  reservation before sending and keep it until expiry, including after a 429
  or a worker restart. If adding a reservation would exceed the budget, wait
  for sufficient capacity. A request that alone exceeds 9,000 returns
  `model_request_over_budget` without sending. Pipelines may reduce or split it.
- A 429 stops the attempt. If either automatic retry remains, set
  `retry_wait`. Schedule it after the later of the provider's
  `Retry-After` minimum and the capped exponential backoff, plus an
  independent random delay for that job and retry. Persist the retry count
  and calculated time. If both retries return 429, mark the job `failed`.
- For every 429 with a valid `Retry-After`, persist the later of the parsed
  provider retry time and any saved shared pause. Apply this update even
  when the job has exhausted its retries. If the header is absent or invalid,
  leave the shared pause as it is. The shared time uses the provider minimum.
  Use backoff and jitter only for the affected job's retry time.
- Before each outbound model call, check the shared pause and the rolling
  budget. Wait until both allow the call. Time spent waiting for a shared
  pause leaves other jobs' retry counts and schedules intact.

## HTTP workflow

Use the routes and role matrix in the [implementation spec](implementation.md#api-persistence-and-worker-entry-point).
Apply Position access consistently to lists, individual Positions, and their
Candidate status, revision, generation, and download routes. Check the
current authorization on each submission and replay.

### Mutations and repeats

- Require `Idempotency-Key` on Position creation, batch and replacement CV
  uploads, regeneration, and template upload. Return `400 idempotency_key_required`
  when the header is missing or blank. Scope the key to the authenticated account,
  operation, and target resource when present.
- Commit the scoped key, normalized request fingerprint, and response status and
  result in the same transaction as the mutation. Include file hashes and batch
  order in the fingerprint. Serialize concurrent requests with the same scoped
  key so one successful write can create resources. A failed transaction leaves
  the key available for retry.
- A key is live for 24 hours from the original commit. Check current access
  before returning a saved result. For a live key, the same fingerprint returns
  the original status and result, including any batch file errors. A different
  fingerprint returns `409 idempotency_conflict`. Treat a key at or after expiry as
  new. An intentional new submission uses a fresh key.
- If a target or a saved result is deleted, retain only the scoped key and
  expiry for the rest of the window. Remove the fingerprint and cached result
  as part of deletion. A replay during that window returns `404` and creates
  nothing.

### Effective template and checklist

Position detail returns `effective_template_version_id` and the available and
saved keep-label choices for that version. Under the prototype pinning policy,
the effective version is the active template for an unstarted Position and the
pinned template after the first generation is queued.

Checklist edits and batch uploads submit `expected_template_version_id`.
For a new write, resolve and check the effective version in the
transaction that saves choices or commits accepted files and their jobs.
Order concurrent activation and submission so the version compared is the
version used for the write. If no version is available, return
`409 no_active_template`. If the expected version differs, return
`409 template_version_changed` with the current `effective_template_version_id`.
Either conflict leaves the Position, selections, and jobs untouched.

Store checklist selections by Position and template version. The first batch
that queues a generation pins its checked version under the prototype policy.
A batch with no accepted files leaves the Position unstarted. A matching replay
of a committed batch returns the saved result after current authorization,
including when the active template has changed.

### Upload size limit

Accept up to 15,728,640 bytes of file contents per PDF or DOCX. A file over the
limit returns `413 file_too_large` for a replacement CV or template upload.
For a batch of CVs, report `file_too_large` in that file's `issues` entry and
choose the overall response status using the batch rules below.

### Batch CV uploads

Validate each PDF independently. In one transaction, create a Candidate and
initial CV revision for each valid PDF, enqueue its first generation, and save
the result under the request key. Persist file contents and create records only
for accepted items. A batch-level authorization, request, or template error
prevents the write.

Return `201` when at least one PDF is accepted. Each result array preserves
request order. Each entry carries the zero-based `file_index`.
`accepted` entries carry Candidate, CV revision, and job IDs. `issues` entries
carry a stable file error code, such as `file_too_large` or `invalid_pdf`.
When every file is accepted, return an empty `issues` array.

```json
{
  "accepted": [
    {
      "file_index": 0,
      "candidate_id": "candidate-1",
      "cv_revision_id": "cv-1",
      "job_id": "job-1"
    }
  ],
  "issues": [{ "file_index": 1, "code": "file_too_large" }]
}
```

Return `422 invalid_batch` with the file issues when no PDF passes validation.
In that case the batch creates no records or jobs.

```json
{
  "code": "invalid_batch",
  "message": "One or more PDFs could not be accepted.",
  "issues": [{ "file_index": 0, "code": "invalid_pdf" }]
}
```

### Replacement CVs and regeneration

`POST /candidates/{id}/cv-revisions` creates a revision on the existing
Candidate and updates `latest_cv_revision_id` in the same transaction. Return
`201` with the Candidate and CV revision IDs. An upload leaves job and artifact
records untouched.

`POST /candidates/{id}/generations` enqueues a generation from the Candidate's
latest saved CV revision. Resolve the template version and Position settings
in the enqueue transaction and save them with the job snapshot. Return `202`
with the job ID, generation number, and CV revision ID. Each operation uses its
own request key under the [request deduplication contract](#mutations-and-repeats).

### Template review

Expose the proposal ID, revision, job state, and review state separately. A proposal
starts as `pending`. On analysis completion it becomes `reviewable`, with a
mapping and review issues. Each issue has a code, message, optional field or
group ID, and severity `warning` or `blocking`. An `ambiguous_target` issue
lists the Word engine's valid targets for the field. Each choice has an opaque
ID and plain-text context from the original DOCX. For a structure the engine
does not support, report its location and keep the blocking issue. A failed
analysis leaves the proposal pending with a failed job. A Manager can cancel
pending or reviewable proposals.

```json
{
  "proposal_id": "proposal-1",
  "revision": 1,
  "analysis_state": "succeeded",
  "review_state": "reviewable",
  "confirmed_version_id": null,
  "issues": [
    {
      "code": "ambiguous_target",
      "message": "Two editable targets match the membership field.",
      "field_id": "professional_membership",
      "severity": "blocking",
      "choices": [
        { "id": "choice-1", "context": "Qualifications / Membership" },
        { "id": "choice-2", "context": "Career summary / Membership" }
      ]
    }
  ]
}
```

To resolve the issue, a Manager sends `PATCH /templates/{id}/mapping` with
`expected_revision`, `field_id`, and `choice_id`. Accept only a choice offered
for that field in the current reviewable proposal. The Word engine applies the
selection and revalidates the mapping against the saved DOCX. Save the
selection, mapping, and refreshed issues together, increment the proposal
revision, and return the updated review. Check the expected revision as part of
the write. Other blocking issues may remain.
The selection uses no model calls and creates no analysis job.

Return `409 template_proposal_changed` when the expected revision is stale and
`422 invalid_mapping_choice` when the choice is invalid. A rejected selection
leaves the saved review intact.

To confirm a reviewable proposal, check its expected revision and absence of
blocking issues in the transaction that saves the immutable version. Return
`409 template_proposal_changed` for a stale reviewable proposal. Repeated
confirmation returns the saved version. Activation takes a confirmed version
ID, updates the active selection, and can be repeated for the same version.
Lists distinguish confirmed and active.

### Status and downloads

Represent the latest CV revision, latest attempt, and available artifact
independently. After a replacement upload, the latest attempt can still
describe the older CV revision. After the Consultant starts generation,
the new attempt can be waiting for a retry while generation 1 supplies the
available download:

```json
{
  "candidate_id": "candidate-1",
  "latest_cv_revision_id": "cv-2",
  "latest_attempt": {
    "job_id": "job-2",
    "generation_number": 2,
    "cv_revision_id": "cv-2",
    "state": "retry_wait",
    "next_attempt_at": "2026-11-20T12:01:00Z",
    "warning_code": null
  },
  "available_artifact": {
    "artifact_id": "artifact-1",
    "generation_number": 1,
    "cv_revision_id": "cv-1",
    "warning_code": "cover_letter_partial"
  }
}
```

The worker uses the extraction document kind to apply the cover-letter policy.
Warnings belong to the job and CV revision that produced them. If the available
artifact carries a warning, display it beside that download. Build the download
filename from the artifact's supported Candidate name and saved job title.
Use `Candidate` when the name is missing or unusable. Sanitize filename
components before sending the attachment header.

## Acceptance cases across branches

| Scenario                                                     | Expected result                                                                                           |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| Worker stops during a report                                 | A replacement automatically completes the same job using its saved inputs.                                |
| A former worker returns after the replacement claims its job | The old token cannot publish a result or change the retry state.                                          |
| Generation 2 succeeds before generation 1                    | Both successful artifacts exist. Generation 2 remains downloadable.                                       |
| Delete a Candidate or its Position during processing         | The late completion creates no artifact.                                                                  |
| Cancel a proposal during analysis                            | The late mapping leaves the proposal canceled.                                                            |
| Worker restarts while a second retry is waiting              | The retry count and next eligible time persist. The job waits until that time before it retries.          |
| Two jobs receive the same Retry-After                        | With distinct test jitter values, the jobs have different retry times. Both respect the provider minimum. |
| A job receives a 429 on both automatic retries               | The job becomes failed without scheduling a third retry.                                                  |
| Mixed batch response is lost after commit                    | Replay returns the original accepted IDs and file issues. No extra jobs are created.                      |
| First batch has a stale template version and a fresh key     | The API returns a template version conflict and commits nothing.                                          |
| A new CV is queued while a partial report is downloadable    | The portal shows the new attempt's state. The partial warning and filename describe the old artifact.     |
