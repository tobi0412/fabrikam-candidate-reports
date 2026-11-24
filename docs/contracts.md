# Contracts for the first implementation

The decision log records Fabrikam's answers and the delivery and
engineering decisions. [Decision log](../DECISIONS.md)

The shared baseline contains the Python types, OpenAPI schema, and synthetic
fixtures. Word and extraction consume the Python types. The portal consumes
the HTTP schema. [Work packages](implementation.md#work-packages)

## Shared Python interfaces

The public types live under `backend/fabrikam/contracts/`. The type owner
sets validation rules and reviews changes to that module. Implementations
import the contract modules without importing the API, database, or worker.
The worker composes the engines and injects a claim-bound model executor.
The API owns persistence and the HTTP projections of these types.

Use strict Pydantic v2 models with unknown properties forbidden at JSON
boundaries. Validate shape and scalar types there. Owners validate rules that
depend on the Word package, extraction request, PDF, or stored state at the
boundaries below. The declarations give the public members and signatures.
Operations that wait for the model are asynchronous.

### Word mapping

The Word engine owns `contracts/word.py` and implements these functions
under `fabrikam.docx`. It also owns the upload format check
`validate_docx_upload(docx_bytes: bytes) -> None`, which raises
`UploadFormatError("invalid_docx")` from `contracts/uploads.py`.
This check opens and parses a Word OPC package, including its main document.
Structure support and mapping integrity are review checks. The API
applies the byte limit before calling either upload format validator.

```python
type WordRegion = TextTarget | BlockTarget
type InsertionAnchor = Literal["after_tab", "empty_cell"]
type FieldTarget = Annotated[
	TextTarget | InsertionTarget, PydanticField(discriminator="kind")
]
type PositionKey = Literal["job_title", "hiring_company", "report_date"]
type MappingIssueCode = Literal[
	"ambiguous_target", "target_not_found", "overlapping_targets",
	"unsupported_structure", "no_removable_block",
]

class ElementPath(ContractModel):
	part: str
	children: tuple[int, ...]

class TextTarget(ContractModel):
	kind: Literal["text"]
	paragraph: ElementPath
	start: int
	end: int

class InsertionTarget(ContractModel):
	kind: Literal["insert"]
	paragraph: ElementPath
	anchor: InsertionAnchor

class BlockTarget(ContractModel):
	kind: Literal["block"]
	container: ElementPath
	start: int
	end: int

class CVSource(ContractModel):
	kind: Literal["cv"]

class ReportDateStyle(ContractModel):
	pattern: str = "yyyy-MM-dd"
	locale: str = "en"

class PositionSource(ContractModel):
	kind: Literal["position"]
	key: PositionKey
	date_style: ReportDateStyle | None = None

class Field(ContractModel):
	id: str
	label: str
	description: str
	source: Annotated[CVSource | PositionSource, PydanticField(discriminator="kind")]
	target: FieldTarget | None
	removable_block: BlockTarget | None
	required_target: FieldTarget | None = None

class RepeatGroup(ContractModel):
	id: str
	block: BlockTarget
	fields: tuple[Field, ...]
	groups: tuple[RepeatGroup, ...]

class ProtectedRegion(ContractModel):
	kind: Literal["fixed_text", "comments"]
	region: Annotated[WordRegion, PydanticField(discriminator="kind")]

class TemplateMapping(ContractModel):
	docx_sha256: str
	fields: tuple[Field, ...]
	groups: tuple[RepeatGroup, ...]
	protected_regions: tuple[ProtectedRegion, ...]
	candidate_name_field_id: str | None
	cleared_markers: tuple[TextTarget, ...] = ()
	report_guidance: tuple[TextTarget, ...] = ()
	omitted_examples: tuple[BlockTarget, ...] = ()

class TargetChoice(ContractModel):
	id: str
	context: str
	target: FieldTarget
	removable_block: BlockTarget | None

class MappingIssue(ContractModel):
	code: MappingIssueCode
	message: str
	severity: Literal["warning", "blocking"]
	field_id: str | None
	group_id: str | None
	location: str | None
	choices: tuple[TargetChoice, ...]

class MappingReview(ContractModel):
	mapping: TemplateMapping
	issues: tuple[MappingIssue, ...]

async def analyze_template(docx_bytes: bytes, *, executor: ModelExecutor) -> MappingReview: ...
def editable_targets(docx_bytes: bytes, review: MappingReview) -> tuple[EditableFieldTargets, ...]: ...
def render_mapping_preview(docx_bytes: bytes, review: MappingReview) -> bytes: ...
def select_mapping_target(
	docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
) -> MappingReview: ...
def validate_approved_mapping(docx_bytes: bytes, mapping: TemplateMapping) -> None: ...
```

`ContractModel` denotes the common Pydantic base. Import Pydantic's
`Field` as `PydanticField` to distinguish it from the Word `Field` type.
Quoted literals and IDs are case-sensitive.

- The Word engine assigns the lowercase SHA-256 digest of the original
  DOCX bytes and validates it before review selection, confirmation, and
  rendering. The proposed mapping is validated against the uploaded bytes
  before any choice can reach the portal.
- Field and group IDs share one namespace within a mapping. Require
  `[a-z][a-z0-9_]*` and nonblank labels and descriptions. The optional
  Candidate name designation references a root CV field. Persist IDs under
  the confirmed version. The API never assumes a built-in list of CV IDs.
- Resolve locators against the unmodified package. `part` is the ZIP entry
  name, such as `word/document.xml`. `children` follows zero-based
  element-child indexes from the root, excluding comments and processing
  instructions. A text range uses zero-based Unicode code point offsets
  into the paragraph's concatenated `w:t` text. A block range indexes full
  element children such as paragraphs or table rows. Both ranges are
  half-open, nonempty, and in bounds.
- An insertion target locates the blank after a label and trailing tab,
  with an optional colon before the tab, or
  the first paragraph in a labeled empty table cell. The engine validates
  the anchor against the source paragraph and uses the neighboring run
  formatting. Saved text replacement targets remain valid.
- For templates with explicit placeholders or blank anchors, the engine
  resolves Word locators locally and sends slot IDs and context to the
  model. In mixed templates, it also offers sample text after a colon or
  tab label, or in a table cell beside a label, in paragraphs without
  explicit slots. It also offers the sample name in the paragraph
  immediately after a standalone Candidate, Candidate name, or Full name
  label. That sample requires a unique root CV name target. The model
  classifies other samples as fields or fixed wording. Unclassified or
  unsupported samples block approval.
  The Manager can correct a field using eligible locations in the saved
  document. A field tied to an exact source location retains its
  `required_target` through correction and final validation. When the
  document has no supported location, the review directs the Manager to
  edit the source in Word. Templates without explicit slots use the Word
  inventory to resolve model-proposed spans.
- A field target sits within the nearest owning item and outside its child
  groups. Sibling group blocks are disjoint. A nested group belongs entirely
  to its parent prototype. An optional removable block contains the field's
  whole labeled line and target, and has no other field, group, or protected
  content. The Word engine blocks all other editable overlaps. Fixed
  wording inside a repeated prototype can be copied verbatim. The engine
  protects the `Comments` heading and following sibling content, including
  entire tables and nested content. Protection ends at a Word section
  break, the end of the container, or a sibling Word heading at the same
  or higher level. After an unstyled `Comments` heading, the next styled
  heading or outline heading ends protection. For a heading in a table
  cell, protection also covers subsequent cells in the same row. The
  inventory path retains proposed protected regions that extend beyond
  the locally protected content. Protected Comments belong outside
  editable and repeated regions.
- The first engine supports ordinary text runs in body, table-cell,
  header, and footer paragraphs. Repeat complete paragraphs and table
  rows under one container, including nested blocks. Report a blocking
  `unsupported_structure` when a target uses a text box, field code,
  tracked revision, or a block that cuts across containers or merged
  cells. Editable spans cannot cross tabs, breaks, or other non-text
  runs. Preserve those elements outside the spans.
- An unresolved field has `target: null` and a blocking issue. If at least
  two choices pass locator, containment, and overlap checks, report
  `ambiguous_target` with those choices. When no supported target resolves,
  report the blocking issue and its location when known. When a CV value
  is missing, omit its optional line using the rules below. A review can offer choices for unresolved fields, including
  duplicate assignments. Return eligible locations
  in document order and exclude protected regions.
- Selection is pure with respect to persistence and uses the current
  review. A choice ID is opaque and belongs to one field in that review.
  The engine raises `InvalidMappingChoice` for an unoffered choice. It
  revalidates the selected mapping and recomputes issues and remaining
  choices from the same package. The API checks proposal state and revision
  and commits the result. The approved-mapping check raises
  `MappingValidationError` for a digest mismatch, a blocking structural
  issue, or any unresolved target.
- A package that opens but contains an unsupported target can reach review
  with a blocking issue. An invalid model response or an analysis failure
  without a review becomes a failed job. A Manager confirms a review with
  zero blocking issues. Confirmation freezes the bytes and mapping together.

### Template review display

The Word engine owns these types in `contracts/word.py`. The API
serializes this summary in the HTTP review. It returns blocking issues
from `MappingReview` with their choice IDs and context. Locator data
stays in the backend.

```python
class ReviewField(ContractModel):
	field_id: str
	label: str
	description: str
	source: Annotated[CVSource | PositionSource, PydanticField(discriminator="kind")]
	target_context: str | None
	can_remove_line: bool

class ReviewGroup(ContractModel):
	group_id: str
	context: str
	fields: tuple[ReviewField, ...]
	groups: tuple[ReviewGroup, ...]

class ReviewRegion(ContractModel):
	kind: Literal["fixed_text", "comments"]
	context: str

class MappingSummary(ContractModel):
	fields: tuple[ReviewField, ...]
	groups: tuple[ReviewGroup, ...]
	protected_regions: tuple[ReviewRegion, ...]
	candidate_name_field_id: str | None

def describe_mapping(docx_bytes: bytes, review: MappingReview) -> MappingSummary: ...
```

The engine derives display context from the saved DOCX, using the
enclosing section or block and visible label or text. An unresolved
field has no selected target context. Preserve mapping order in the
summary. Render Word context as plain text in the portal.

The field editor offers location choices per existing section, including
sections with zero choices. Section paths expose nesting without exposing
Word coordinates. Add and edit apply a server-issued choice in the same
revision as the metadata. Remove projects the local Word excerpt that will
remain. Cleared marker targets affect only rendering and do not enter the
CV extraction request.

### Extraction and evidence

The extraction engine owns `contracts/extraction.py` and implements
`extract_cv` under `fabrikam.extraction`. The Word engine derives the
request from the approved mapping under `fabrikam.docx`.
`validate_pdf_upload(pdf_bytes: bytes) -> None` belongs to
`fabrikam.extraction`. It raises `UploadFormatError("pdf_page_limit_exceeded")`
for PDFs with more than 10 pages and `UploadFormatError("invalid_pdf")` for
bytes that PyMuPDF cannot open and read as a PDF with at least one page,
with password-locked PDFs reported as `pdf_password_required` and zero pages as `pdf_empty`. A readable PDF can have empty text.

```python
class RequestedField(ContractModel):
	id: str
	description: str

class RequestedGroup(ContractModel):
	id: str
	fields: tuple[RequestedField, ...]
	groups: tuple[RequestedGroup, ...]

class RequestedReportDate(RequestedField):
	style: ReportDateStyle

class ExtractionRequest(ContractModel):
	template_version_id: str
	report_dates: tuple[RequestedReportDate, ...] = ()
	fields: tuple[RequestedField, ...]
	groups: tuple[RequestedGroup, ...]

class TextEvidence(ContractModel):
	kind: Literal["text"]
	page: int
	quote: str

class ImageEvidence(ContractModel):
	kind: Literal["image"]
	page: int
	bbox: tuple[float, float, float, float]
	transcription: str

type Evidence = Annotated[TextEvidence | ImageEvidence, PydanticField(discriminator="kind")]

class SupportedValue(ContractModel):
	value: str
	evidence: tuple[Evidence, ...]

class ResultItem(ContractModel):
	fields: dict[str, SupportedValue | None]
	groups: dict[str, tuple[ResultItem, ...]]

class ExtractionResult(ContractModel):
	is_cv: bool
	root: ResultItem
	report_dates: dict[str, str] = Field(default_factory=dict)

def build_extraction_request(
	template_version_id: str, mapping: TemplateMapping
) -> ExtractionRequest: ...

async def extract_cv(
	pdf_bytes: bytes,
	request: ExtractionRequest,
	*,
	executor: ModelExecutor,
	selection: CvSelection | None = None,
	save_selection: SaveCvSelection | None = None,
) -> ExtractionResult: ...
```

- The request includes every CV field ID and description at its owning
  scope. Approved report-date fields are sent separately in report_dates with their
  descriptions, calendar patterns, and locales. The generator returns their formatted
  values using the UTC job date. Job title and hiring company come from the saved
  assignment. Retain the recursive CV group tree.
  Extract into that tree. Keep items in source order, including concurrent
  roles and roles that continue on a later page. Preserve partial dates
  as strings. Keep an employer and its roles in the same item subtree.
- The extractor normalizes the layout-aware text before sending it and
  uses that same text for quote verification. Read each column top to
  bottom, left column first for the English fixtures. Join a wrapped
  token where the layout identifies continuation. Apply Unicode NFC and
  collapse whitespace for quote comparison. A quote must occur on its
  indicated, one-based page. A matching quote must support the value in
  that item and its group context. Support cannot come from another
  employer's role or from plausible content outside the CV.
- Use text for usable pages. Send images only for pages with missing,
  corrupt, or unusable text or reading order. Mark a page for fallback
  when normalized text has no letter or digit, contains U+FFFD or CID
  placeholders, or has overlapping text blocks with different text
  that cannot be read in sequence. An image reference must
  identify a page image sent for this response. The finite coordinates
  `[left, top, right, bottom]` are fractions of the full image with origin
  at its top left. Require `0 <= left < right <= 1` and
  `0 <= top < bottom <= 1`. Require a nonblank transcription that
  supports the associated value in that context. The model transcribes
  the region. The extractor validates the provenance, coordinates, and
  support in that transcription.
- For a CV, the extractor checks the field and group keys at each result item
  against the request. Reject unknown keys, wrong nesting, and malformed
  result structure as `ExtractionError("invalid_extraction_result")`.
  Validate raw value and evidence entries before creating a
  `SupportedValue`. Discard an entry if its page,
  quote, region, transcription, or item context fails validation. Return
  `null` for a blank value or one with no supporting entries. Normalize
  absent requested fields to `null` and absent requested groups to empty
  tuples, serialized as JSON arrays. Omit a repeated item with no
  supported fields or supported child items.
- Classify all available text and fallback images in a separate call.
  Validate the decision and regions against the original PDF. For a CV,
  send only the selected text lines and image crops for mapped extraction.
  Convert crop citations back to the original page before validation.
  The worker uses `save_selection` to persist a new decision before
  extraction. An existing `CvSelection` skips the classification call
  and is checked against the same PDF before use.
- Return `is_cv: true` when the complete usable source establishes that the
  document contains a CV, including a sparse CV or a CV with an introductory
  letter. Require a nonempty list of valid `cv_regions` and use evidence
  only from those regions. Return `is_cv: false` and an
  empty result when the source is a standalone letter, another non-CV, or
  inconclusive. Require an empty `cv_regions` list for `false`. Decide
  independently of which facts the template requests.
- The engine propagates model execution failures. The worker invokes
  rendering only when `is_cv` is true. For `false`, publish
  a terminal job failure with `not_a_cv` under the current claim. Retain
  the uploaded revision for replacement on the same Candidate. Save no
  new report artifact or extracted evidence for that generation.

### Rendering

The Word engine owns `contracts/render.py` and implements `render_report`
under `fabrikam.docx`. The worker supplies the saved job title and hiring company
and derives the report date from the generation job’s creation timestamp in UTC.

```python
class PositionValues(ContractModel):
	job_title: str
	hiring_company: str
	report_date: date

class RenderedReport(ContractModel):
	docx_bytes: bytes
	candidate_name: str | None

def render_report(
	docx_bytes: bytes,
	mapping: TemplateMapping,
	position: PositionValues,
	extraction: ExtractionResult,
) -> RenderedReport: ...
```

- The renderer checks the approved mapping, its digest, the result
  scopes, and the CV classification before editing. It raises
  `RenderError` if validation or rendering fails. It reads only
  validated values and copies the designated root Candidate name into
  result metadata.
- Clone a group prototype once per result item, recursively within its
  parent clone. Keep the result order. Remove the prototype when there
  are zero items. Replace each target literally as XML text. Preserve
  surrounding runs and use the first affected run's formatting for the
  inserted value. Set `xml:space="preserve"` for significant spaces.
  Preserve tab stops, styles, fixed wording, headers,
  footers, and Comments. Strip mapped drafting notes and omit standalone note
  paragraphs, including within each copy of a repeated record.
- The confirmed mapping defines the missing-value behavior for every
  Position. For a missing CV value with a valid `removable_block`,
  remove that entire line. Otherwise omit an ordinary field paragraph when
  all its values are missing. Preserve supported values, protected wording
  and structural Word content on shared lines. The same rule applies inside
  each repeated item. Remove empty repeat prototypes independently of
  the field rules.
- A root CV field marked `candidate_name_copy` has its own Word target
  and takes its value from `candidate_name_field_id`. Extraction requests
  the primary name once. A missing primary name follows each placement's
  local blank-or-remove rule. Other fields cannot claim the same Word span.
- Persist supported values and evidence under the successful
  generation's job and CV revision. Save the report and metadata in
  the same transaction. Download names use that artifact's metadata.

### Model executor

The model adapter owns `contracts/model.py` and provides the provider
implementation under `fabrikam.model`. The worker implements
`ModelExecutor`. Each `execute` call represents one physical request.
The engine chooses prompts and response shape. The adapter translates
them for Azure and the engine validates returned JSON.

```python
class ModelImage(ContractModel):
	page: int
	png_bytes: bytes

class ModelRequest(ContractModel):
	purpose: Literal["template_analysis", "cv_extraction"]
	system_prompt: str
	input_text: str
	images: tuple[ModelImage, ...]
	response_schema: dict[str, JsonValue]
	max_output_tokens: int

class ModelResponse(ContractModel):
	output_json: str

class ModelRateLimited(Exception):
	rejected_at: datetime
	retry_not_before: datetime | None

class ModelExecutionError(Exception):
	code: ModelFailure | Literal["model_request_over_budget", "model_call_failed"]

class ModelExecutor(Protocol):
	async def execute(self, request: ModelRequest) -> ModelResponse: ...

class ModelProvider(Protocol):
	def estimate_input_tokens(self, request: ModelRequest) -> int: ...
	async def send(self, request: ModelRequest) -> ModelResponse: ...
```

`JsonValue` is the Pydantic JSON value type. Validate a positive output
allowance, a nonnegative input estimate, and distinct one-based image page
numbers before reserving tokens. The estimate includes schema, prompts,
and images. The adapter sends once per reservation and turns a 429 into
`ModelRateLimited`. It parses a nonnegative seconds value or an HTTP
date in `Retry-After` into an absolute UTC time, with a past date due
at rejection. An absent or invalid header produces `None`. Other
provider failures carry a ModelFailure code for the rejected request, transport
failure, or unusable response.

The executor checks the lock and claim before a call, acquires budget
and observes the shared pause, then sends through the provider. It
raises `ModelExecutionError("model_request_over_budget")` when a single
request exceeds the budget. The worker aborts any abandoned attempt
and applies the durable job rules below. Model inputs, output JSON,
and raw provider error bodies stay out of response errors and logs.

## Jobs, artifacts, and model execution

- Each report job snapshots the Candidate ID, CV revision ID, active
  template version ID, and Position values when queued. The immutable
  version provides the mapping and its missing-field rules. Allocate
  the generation number during enqueue. Use the saved inputs for all
  attempts.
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
- Eligibility for download requires a report created from a CV. For an
  existing prototype database, treat a completed artifact whose stored
  extraction kind differs from `cv` as ineligible. If the Candidate's
  pointer references it, select the highest eligible generation or
  clear the pointer. Report that attempt as `failed` with `not_a_cv`.
  Keep stored history and the inputs to already-queued jobs.
- Both pipelines receive a worker-injected `ModelExecutor`. Each physical
  request goes through `execute(request)`. The provider adapter estimates
  input tokens, including images, and the worker includes the maximum output
  allowance in the reservation. Count all template and extraction reservations
  younger than 60 seconds in one shared 9,000-token budget. Persist each
  reservation before sending and keep it until expiry, including after a 429
  or a worker restart. If adding a reservation would exceed the budget, wait
  for sufficient capacity. A request that alone exceeds 9,000 returns
  `model_request_over_budget` without sending. Pipelines may reduce or split it.
- A 429 stops the attempt. Start the retry count at zero. On rejection,
  use `retry_count + 1` as retry number `n`. If `n` is at most two,
  set `retry_wait` and persist the retry number and scheduled time.
  Use `min(5 * 2**(n - 1), 8)` seconds of backoff from rejection.
  Take the later of that time and the parsed provider minimum when
  present. Add independent jitter sampled uniformly from 0 to 5,000
  milliseconds, inclusive. If `n` exceeds two, mark the job `failed`.
  Inject the clock and jitter source for tests.
- For every 429 with a valid `Retry-After`, persist the later of the parsed
  provider retry time and any saved shared pause. Apply this update even
  when the job has exhausted its retries. If the header is absent or invalid,
  leave the shared pause as it is. The shared time uses the provider minimum.
  Use backoff and jitter only for the affected job's retry time.
  The shared pause is quota state for the active worker. Updating it
  never updates a superseded or canceled job.
- Before each outbound model call, check the shared pause and the rolling
  budget. Wait until both allow the call. Time spent waiting for a shared
  pause leaves other jobs' retry counts and schedules intact.

## HTTP workflow

The API owns the OpenAPI schema under `backend/`. Every route below has
the `/api/v1` prefix. IDs are nonblank, opaque, case-sensitive strings.
The JSON field names and enum values are case-sensitive. Dates are
RFC 3339 UTC timestamps ending in `Z`. Counts, indexes, revisions, and
generation numbers are JSON integers. Request objects reject unknown
fields and wrong scalar types. Nullable response fields are always
present. Lists use empty arrays when there are no items. No route
accepts query parameters in the first implementation.

### Roles and route matrix

**Both** means an authenticated Consultant or Manager. **Manager** means
an authenticated Manager. Apply the shared Position access policy to lists, individual Positions,
and their Candidate routes.
The path `{id}` identifies the resource named in the path. The template
activation and draft creation routes identify a version. Other template item routes
identify a proposal. The last column lists route-specific errors in
addition to the common status rules below.

| Method and path                       | Access      | Request                    | Success                                                  | Route-specific errors                                                                          |
| ------------------------------------- | ----------- | -------------------------- | -------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `POST /session`                       | Credentials | JSON `SignIn`              | `200 Session` and cookie                                 | `401 invalid_credentials`                                                                      |
| `GET /session`                        | Both        | Empty                      | `200 Session`                                            |                                                                                                |
| `DELETE /session`                     | Both        | Empty                      | `204` and cleared cookie                                 |                                                                                                |
| `GET /positions`                      | Both        | Empty                      | `200 {"positions": PositionSummary[]}`                   |                                                                                                |
| `POST /positions`                     | Both        | JSON `PositionValues`, key | `201 PositionSummary`                                    |                                                                                                |
| `GET /positions/{id}`                 | Both        | Empty                      | `200 PositionDetail`                                     |                                                                                                |
| `POST /positions/{id}/candidates`     | Both        | Multipart `files`, key     | `201 BatchResult`                                        | `409 no_active_template`, `422 invalid_batch`                                                  |
| `GET /candidates/{id}`                | Both        | Empty                      | `200 CandidateStatus`                                    |                                                                                                |
| `POST /candidates/{id}/cv-revisions`  | Both        | Multipart `file`, key      | `201 RevisionCreated`                                    | `413 file_too_large`, `413 pdf_page_limit_exceeded`, `422 invalid_pdf`                         |
| `POST /candidates/{id}/generations`   | Both        | Empty, key                 | `202 GenerationQueued`                                   | `409 no_active_template` if an effective version is unavailable                                |
| `GET /candidates/{id}/report`         | Both        | Empty                      | `200` DOCX attachment                                    | `404 report_not_available`                                                                     |
| `GET /templates`                      | Manager     | Empty                      | `200 TemplateList`                                       |                                                                                                |
| `POST /templates`                     | Manager     | Multipart `file`, key      | `202 TemplateProposal`                                   | `413 file_too_large`, `422 invalid_docx`                                                       |
| `GET /templates/{id}`                 | Manager     | Empty                      | `200 TemplateProposal`                                   |                                                                                                |
| `POST /templates/{id}/document-view`  | Manager     | Document view request      | `200` paginated Word view with optional location anchors | `409 template_proposal_changed`, `422 document_view_unavailable`, `503 document_view_busy`     |
| `POST /templates/{id}/retry-analysis` | Manager     | JSON `TemplateRevision`    | `202 TemplateProposal`                                   | `409 template_proposal_changed`, `409 template_analysis_not_retryable`                         |
| `POST /templates/{id}/preview`        | Manager     | JSON `TemplateRevision`    | `200` DOCX attachment                                    | `409 template_not_reviewable`, `409 template_proposal_changed`, `409 template_mapping_blocked` |
| `PATCH /templates/{id}/mapping`       | Manager     | JSON `MappingSelection`    | `200 TemplateProposal`                                   | `409 template_not_reviewable`, `409 template_proposal_changed`, `422 invalid_mapping_choice`   |
| `POST /templates/{id}/field-editor`   | Manager     | JSON `FieldOptionsRequest` | `200 FieldEditorOptions`                                 | `409 template_not_reviewable`, `409 template_proposal_changed`, `422 invalid_field_edit`       |
| `PATCH /templates/{id}/fields`        | Manager     | JSON `FieldMutation`       | `200 TemplateProposal`                                   | `409 template_not_reviewable`, `409 template_proposal_changed`, `422 invalid_field_edit`       |
| `POST /templates/{id}/draft`          | Manager     | Empty                      | `201 TemplateProposal`                                   | `409 template_source_unavailable`                                                              |
| `POST /templates/{id}/confirm`        | Manager     | JSON `ConfirmTemplate`     | `200 TemplateVersion`                                    | `409 template_not_reviewable`, `409 template_proposal_changed`, `409 template_mapping_blocked` |
| `POST /templates/{id}/activate`       | Manager     | Empty                      | `200 TemplateVersion`                                    |                                                                                                |
| `POST /templates/{id}/cancel`         | Manager     | Empty                      | `204`                                                    | `409 template_already_confirmed`                                                               |
| `DELETE /templates/{id}`              | Manager     | JSON `TemplateRevision`    | `204`                                                    | `409 template_already_confirmed`, `409 template_proposal_changed`                              |
| `DELETE /positions/{id}`              | Manager     | Empty                      | `204`                                                    |                                                                                                |
| `DELETE /candidates/{id}`             | Manager     | Empty                      | `204`                                                    |                                                                                                |

### Common HTTP rules

- **Session and role.** Protected routes return `401 authentication_required`
  for a missing, expired, or revoked session. A signed-in Consultant on
  a Manager route receives `403 forbidden`, regardless of resource
  existence. An allowed caller receives `404 not_found` for a missing,
  deleted, or inaccessible path resource, except where an operation defines
  an idempotent success for an absent resource.
- **Origin.** Every `POST`, `PATCH`, and `DELETE` requires `Origin` to
  equal the configured web/API origin, including scheme and port. Reject
  missing, null, or mismatched origins with `403 invalid_origin` before
  mutation. This also applies to sign-in and request replays.
- **Transport.** A body labeled JSON uses `application/json`. Multipart
  uses `multipart/form-data` with a boundary. Return
  `415 unsupported_media_type` for a different media type and
  `400 request_json_invalid` for invalid JSON. Multipart failures distinguish
  a missing boundary, invalid encoding, and an incomplete upload. Field validation
  identifies missing, extra, duplicate, and invalid properties. Unexpected query
  parameters and request bodies on empty routes have separate codes. A `204`
  response has an empty body.
- **Order.** Check session and role on protected routes, then origin on
  mutation routes. Check path access before returning a cached result.
  Check the body envelope and key before new writes. A live-key replay
  compares the fingerprint before evaluating current mutable preconditions,
  including the active template. On a new batch submission, check for an
  active template before the per-file results determine the outcome.
- **Errors.** Use JSON `{"code": string, "message": string}`, with extra
  fields only for the proposal revision conflict and batch error below. Never
  include credentials, CV text, evidence, Word contents, or raw parser and
  provider errors. Keep upload filenames out of logs.
  An unexpected backend failure returns
  `500 internal_error`. All API responses, including Word downloads and
  errors, use `Cache-Control: no-store`.

### Session payloads

The hosted demo and local development use the password and cookie contract below.

In optional Entra mode, Container Apps handles sign-in and sign-out through `/.auth/login/aad`
and `/.auth/logout`. The gateway redirects signed-out browsers to Microsoft.
`GET /session` returns the assigned role, a tenant-and-object scoped account ID,
and `expires_at: null` because the gateway owns the session lifetime. A signed-in
user without a portal role receives 403. Password session creation and deletion
are disabled in this mode.

`SignIn` has `username: string` and `password: string`. Trim the
username and require both strings to be nonempty. Match the username
case-sensitively and verify the password as supplied. Return
`401 invalid_credentials` for an unknown username or a wrong password. After ten attempts in a five-minute window, the hosted demo returns `429 login_rate_limited`.

`Session` has `account_id: string`, `username: string`,
`role: "Consultant" | "Manager"`, and `expires_at: timestamp`.
Set the opaque token in the `fabrikam_session` cookie with
`Path=/api/v1`, `HttpOnly`, `SameSite=Lax`, and `Secure` when hosted.
Use a fixed 24-hour expiry from issuance for the row and cookie.
Successful sign-in issues a fresh token and revokes the browser's
previous session if it supplied one. The GET route reads the session
without extending it. Logout revokes that session row and clears the
cookie using the same path and attributes. Later access using that
token returns `401 authentication_required`.

```json
{
  "account_id": "account-1",
  "username": "demo-consultant",
  "role": "Consultant",
  "expires_at": "2026-11-21T12:00:00Z"
}
```

### Position payloads

- `PositionValues` has `job_title: string` and
  `hiring_company: string`. Trim surrounding whitespace and require
  both values to be nonblank. Derive the creator from the session.
  Creation works before any template is active.
- `PositionSummary` has `position_id: string`, both `PositionValues`
  fields, `created_by: string` as the account ID, and
  `created_at: timestamp`. List newest first, breaking timestamp ties
  by ID ascending.
- `PositionDetail` adds `active_template_version_id: string | null`
  and `candidates: CandidateStatus[]`. The template ID reflects the active
  version when read. Order Candidates by creation time, oldest first,
  with ties by ID ascending.

```json
{
  "position_id": "position-1",
  "job_title": "Platform Lead",
  "hiring_company": "Example Hiring",
  "created_by": "account-1",
  "created_at": "2026-11-20T12:00:00Z",
  "active_template_version_id": "version-2",
  "candidates": []
}
```

### Mutations and repeats

- Each route marked **key** requires a single `Idempotency-Key` header.
  Trim surrounding HTTP whitespace. A missing or blank key returns
  `400 idempotency_key_required`. A duplicate header or a value outside
  1–128 visible ASCII characters returns `400 invalid_idempotency_key`.
  Compare keys case-sensitively within account, operation, and target ID
  when present. Scope Position creation and template upload to account
  and operation.
- Hash canonical request values after normalizing their fields. For
  Position creation, include the trimmed title and company. For files,
  include the SHA-256 of each part's full bytes, its normalized filename,
  and order for a batch, including rejected parts. Regeneration has a fixed empty
  fingerprint scoped to its Candidate. Ignore boundary strings and
  client-declared MIME types. Identical file parts within a single batch
  still represent separate submissions.
- Commit the scoped key, fingerprint, and response status and body in
  the same transaction as the mutation. Serialize concurrent requests
  with the same scoped key. An unsuccessful submission with no mutation,
  including an all-invalid batch, does not consume the key.
- A live key lasts 24 hours from the original commit. A matching
  fingerprint returns the original status and body. A different
  fingerprint returns `409 idempotency_conflict`. At or after expiry,
  treat the key as new. Use a fresh key for an intentional submission.
- If the target or any resource in a saved result is deleted, remove
  the cached response and fingerprint in the deletion transaction.
  Retain the scoped key and expiry. A replay during the window returns
  `404 not_found` and creates nothing. This applies when a single
  Candidate from a saved batch is deleted.
- Preserve live batch keys from the prototype through their original
  expiry. If a request under the current multipart format matches a
  live key but the stored fingerprint includes the former version
  field, return `409 idempotency_conflict` and create no Candidates
  or jobs.

### Active template at enqueue

Resolve the active confirmed template in the same transaction that queues
each new batch or regeneration. Serialize enqueue with activation so the
saved version is the one active at that transaction's turn. Every job in a
batch snapshots that version. If no version is active, return
`409 no_active_template` without saving Candidates or jobs. An already
committed request replay returns its saved response after authorization.

Apply the active version on every Position, including one with existing
reports. A queued job and its retries use the job's saved version. A
successful earlier CV report remains available until a higher generation
succeeds. Activation and rollback affect newly enqueued work.

### Upload size limit

Accept up to 15,728,640 bytes of file contents per PDF or DOCX. Check
size before validating format. Use the bytes and parser result to
validate format. The client-supplied filename and MIME type are
metadata. Normalize a filename to its final path component using either
slash as a separator, remove control characters, trim, and apply
Unicode NFC. Use `upload.pdf` or `upload.docx` if no usable name remains.
Cap memory use when measuring and hashing rejected parts.

Batch uploads have one or more file parts named `files` in the
submitted order.
A replacement CV and a template upload each have one file part named
`file`. Reject unexpected names, missing required parts, wrong part
kinds, and repeated singleton parts as `422 upload_parts_invalid`.
The byte limit applies to each file independently. A single-file
upload over the limit returns `413 file_too_large`. In a batch the
oversized file gets an issue entry.

Accept CV PDFs with up to 10 pages. A replacement upload with more pages
returns `413 pdf_page_limit_exceeded`. In a batch, the PDF gets an issue entry
with the same code. The worker also applies the limit when reading a saved CV.

### Batch CV uploads

`BatchResult` has `accepted: AcceptedFile[]` and `issues: FileIssue[]`.
`AcceptedFile` has `file_index: int`, `candidate_id: string`,
`cv_revision_id: string`, and `job_id: string`. A `FileIssue` has
`file_index: int` and `code: "file_too_large" | "invalid_pdf" | "pdf_password_required" | "pdf_empty" | "pdf_page_limit_exceeded"`.
Use a zero-based index and preserve input order within each array.

When at least one file passes format and size validation, return `201`.
Save a distinct Candidate, initial revision, and generation 1 job for
each accepted PDF. Commit all accepted records and the saved response
together. When every file fails upload validation, return
`422 invalid_batch` with the `issues` array. A single-file replacement
with invalid contents returns `422 invalid_pdf`.

A readable PDF can pass upload validation and later fail CV classification.
That outcome appears on the Candidate's job as `not_a_cv`. Any other
accepted PDFs continue independently.

```json
{
  "accepted": [
    {
      "file_index": 0,
      "candidate_id": "candidate-1",
      "cv_revision_id": "cv-1",
      "job_id": "job-1"
    },
    {
      "file_index": 2,
      "candidate_id": "candidate-2",
      "cv_revision_id": "cv-2",
      "job_id": "job-2"
    }
  ],
  "issues": [{ "file_index": 1, "code": "invalid_pdf" }]
}
```

```json
{
  "code": "invalid_batch",
  "message": "No PDFs could be accepted.",
  "issues": [{ "file_index": 0, "code": "invalid_pdf" }]
}
```

### Replacement CVs and regeneration

- `RevisionCreated` has `candidate_id: string` and
  `cv_revision_id: string`. Save the replacement and update
  `latest_cv_revision_id` together. Leave jobs and artifacts intact.
- `GenerationQueued` has `job_id: string`, `generation_number: int`,
  and `cv_revision_id: string`. In the enqueue transaction, allocate
  the next sequence for that Candidate and snapshot the latest saved
  revision, active confirmed template, and Position values.

### Template review

`TemplateList` has `active_version_id: string | null`,
`proposals: TemplateProposal[]`, and `versions: TemplateVersion[]`.
Return proposals and versions newest first by upload and confirmation
time respectively, breaking ties by ID ascending.

`TemplateVersion` has `template_version_id: string`,
`proposal_id: string`, `filename: string`,
`confirmed_at: timestamp`, and `is_active: bool`.
`is_active` reflects the current selection when read, including after
a repeated confirmation. A proposal remains readable after confirmation
or cancellation.

`TemplateProposal` has these fields.

| Field                           | Type and meaning                                                                                          |
| ------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `proposal_id`, `filename`       | Strings. ID and normalized upload name.                                                                   |
| `revision`                      | Integer. Starts at 0. Increments on recovery enqueue, review publication and each saved selection.        |
| `analysis_job_id`               | String. The original analysis job.                                                                        |
| `analysis_state`                | `JobState \| null`. Null when cancellation stopped it before a terminal outcome.                          |
| `next_attempt_at`, `error_code` | `timestamp \| null` and `AnalysisErrorCode \| null`. Set only in `retry_wait` and `failed`, respectively. |
| `review_state`                  | `pending`, `reviewable`, `confirmed`, or `canceled`.                                                      |
| `confirmed_version_id`          | String or null. Set on confirmation.                                                                      |
| `mapping`                       | `MappingSummary \| null`. Present for reviewable and confirmed proposals.                                 |
| `issues`                        | `ReviewIssue[]`. Empty if there is no mapping.                                                            |
| `editable_targets`              | Array of field IDs with eligible `ReviewChoice[]` entries for the current draft.                          |
| `can_retry_analysis`            | Boolean. An eligible failed analysis can retry using the stored source.                                   |

The Word engine supplies a display projection from the saved package.
`MappingSummary` has `fields: ReviewField[]`, `groups: ReviewGroup[]`,
`protected_regions: ReviewRegion[]`, and
`candidate_name_field_id: string | null`. A `ReviewField` has
`field_id: string`, `label: string`, `description: string`,
`source: CVSource | PositionSource` as defined in the Python contract,
`target_context: string | null`, and `can_remove_line: bool`.
A `ReviewGroup` has `group_id: string`, `context: string`,
`fields: ReviewField[]`, and `groups: ReviewGroup[]`.
A `ReviewRegion` has `kind: "fixed_text" | "comments"` and
`context: string`. Context values are plain text derived from the
source Word package. Raw XML locators stay in the Word mapping.

A `ReviewIssue` has `code: MappingIssueCode`, `message: string`,
`severity: "warning" | "blocking"`, nullable string
`field_id`, `group_id`, and `location`, and
`choices: ReviewChoice[]`. Each `ReviewChoice` has
`id: string` and `context: string`. A blocking issue for an editable
field can include the same eligible choices shown in `editable_targets`.
Use the Word engine's validated IDs and plain-text descriptions.

- **Upload and poll.** Upload creates a pending proposal and queued
  analysis job. It returns revision 0, `mapping: null`, and
  `issues: []`. Publishing the initial review advances revision 0 to 1
  and sets `reviewable` even if issues remain. An invalid model assignment
  can receive one semantic repair. A genuine ambiguity can go directly to
  review. Manual corrections run the Word validator without a model call.
- **Retry.** Submit `{expected_revision}` for an eligible failed proposal.
  Requeue its existing job with the saved Word source and increment the
  proposal revision. Repeating the request while this recovery is in
  flight returns its current status. Publishing the new draft advances
  the revision again.
- **Word view.** Send `expected_revision` and `mode`. The `original` mode opens the stored source layout. The `draft` mode inserts illustrative values at valid mapped locations. The `field` mode also takes the same `change` as `PATCH /fields`. The `location` mode takes `field_id` and `choice_id` as in `PATCH /mapping`. Both pending modes apply the existing edit validation to a disposable copy. The response contains ordered `pages` with dimensions in PDF points, a base64 JPEG and screen reader text. The `locations` map provides zero-based page indices and a top offset as a fraction of page height for a paragraph or field. Locations may be absent when the renderer cannot resolve them. The route creates no artefacts or database changes and all responses use `Cache-Control: no-store`.
- **Preview.** Submit `{expected_revision}` for a reviewable draft with
  zero blockers. Render synthetic values through the production Word engine
  and return `Fabrikam_Template_Preview.docx`. The preview creates no
  Candidate, report artifact or template version.
- **Select.** `MappingSelection` has `expected_revision: int`,
  `field_id: string`, and `choice_id: string`. Require a nonnegative
  revision. Require a reviewable proposal, then check the revision and
  the offered choice. Commit the selection and refreshed mapping and
  issues together, increment the revision, and return the new proposal.
  Use the saved DOCX without a model call or a new analysis job. On a stale
  revision, return `409 template_proposal_changed` with
  `current_revision: int`. A selection that fails validation leaves the
  review intact.
- **Confirm.** `ConfirmTemplate` has a nonnegative
  `expected_revision: int`. Check the current state, then the revision
  and blockers in the transaction that saves the immutable version.
  A stale reviewable proposal returns the same revision conflict as
  selection. A valid repeat against an already confirmed proposal returns
  its saved version even if the submitted revision is stale. Confirmation
  creates one version and leaves activation as a separate operation.
- **Activate.** Set the confirmed version in the path as the single
  active version atomically. Return that version with `is_active: true`.
  Activating it again succeeds. A proposal ID or unknown version ID
  returns `404 not_found`. Activating an earlier version selects it for
  the next generation on every Position.
- **Cancel.** Cancel any pending or reviewable proposal. Invalidate
  in-flight work and discard the unconfirmed mapping and DOCX. Keep
  proposal metadata for status and request replay. A canceled proposal
  remains canceled on repeat. A confirmed proposal cannot be canceled.
- **Delete.** Delete a pending, failed, canceled or reviewable proposal at the
  expected revision. Remove its Word source, review and analysis job in one
  transaction. An already absent proposal returns `204`. Replaying an unexpired
  upload key for a deleted proposal returns `404 not_found`. A fresh upload
  requires a new key. Confirmed proposals stay linked to their versions in
  Version history and return `409 template_already_confirmed` on deletion.

```json
{
  "proposal_id": "proposal-1",
  "filename": "v2-ambiguous.docx",
  "revision": 0,
  "analysis_job_id": "analysis-1",
  "analysis_state": "queued",
  "next_attempt_at": null,
  "error_code": null,
  "review_state": "pending",
  "confirmed_version_id": null,
  "mapping": null,
  "issues": []
}
```

```json
{
  "expected_revision": 1,
  "field_id": "professional_membership",
  "choice_id": "choice-1"
}
```

```json
{
  "code": "template_proposal_changed",
  "message": "Reload the current template review.",
  "current_revision": 2
}
```

### Status and downloads

`JobState` is `queued`, `running`, `retry_wait`, `succeeded`, or
`failed`. The status response carries the persisted failure code. Model errors
identify access or deployment problems, timeouts, connection or transport failures,
response format errors, filtering, and truncation. Template errors identify the
Word mapping validation or review step that failed. CV and rendering errors
identify selection, evidence, field scope, and document failures. A previously
saved CV above the page limit reports `pdf_page_limit_exceeded`. See the enums
in `backend/fabrikam/contracts/failures.py` and the endpoint schemas in
`docs/openapi.json` for the complete code sets. Existing jobs retain legacy codes.

`CandidateStatus` has `candidate_id: string`, `position_id: string`,
`latest_cv_revision_id: string`, `latest_cv_filename: string`,
`latest_attempt: ReportAttempt`, and
`available_artifact: ReportArtifact | null`. The latest attempt is
the highest generation queued. The available artifact is the highest
successful CV generation, regardless of completion order.

`ReportAttempt` has `job_id: string`, `generation_number: int`,
`cv_revision_id: string`, `state: JobState`,
`next_attempt_at: timestamp | null`, and
`error_code: ReportErrorCode | null`. Set the time in `retry_wait`
and the error in `failed`. For `not_a_cv`, the portal displays
**Upload the candidate's full CV to generate a report.** Offer the
replacement upload on that Candidate. The report route returns
`404 report_not_available` when no successful CV report is available.

`ReportArtifact` has `artifact_id: string`, `generation_number: int`,
`cv_revision_id: string`, and `filename: string`.

```json
{
  "candidate_id": "candidate-1",
  "position_id": "position-1",
  "latest_cv_revision_id": "cv-3",
  "latest_cv_filename": "example-letter.pdf",
  "latest_attempt": {
    "job_id": "job-3",
    "generation_number": 2,
    "cv_revision_id": "cv-3",
    "state": "failed",
    "next_attempt_at": null,
    "error_code": "not_a_cv"
  },
  "available_artifact": {
    "artifact_id": "artifact-1",
    "generation_number": 1,
    "cv_revision_id": "cv-1",
    "filename": "Alex_Example_Platform_Lead_Fabrikam.docx"
  }
}
```

The report route returns bytes as
`application/vnd.openxmlformats-officedocument.wordprocessingml.document`
and sets `Content-Disposition: attachment`. Build the filename from
the artifact's supported Candidate name and snapshotted job title.
In each component, apply Unicode NFC, replace runs of characters other
than Unicode letters or digits with a single underscore, then strip
leading and trailing underscores. Use `Candidate` or `Position` for
an empty component, respectively. Join with underscores and append
`_Fabrikam.docx`. Send the UTF-8 name in `filename*` and a safe ASCII
`filename` fallback. A failed or pending rerun can have a different
CV revision from the available download.

### Deletion

Candidate deletion removes all its revisions, evidence, jobs, artifacts,
and download pointers. Position deletion also removes that Position's
Candidates and their associated data. Remove
affected cached responses and invalidate in-flight attempts in the same
transaction. Keep shared template versions available. Repeating a delete
against a missing resource returns `404 not_found`.

## Synthetic fixtures and expected results

Generate the fixtures at test time from the contents below. Use synthetic
names and values throughout. Stub the model provider at `ModelProvider.send`
so tests can exercise the real parser, engine validation, renderer, worker,
and API without Azure calls. Use a fake clock for expiry, retry, and budget
checks. Seed `demo-consultant` and `demo-consultant-2` with the
Consultant role and `demo-manager` with the Manager role. Supply their
synthetic passwords through the test setup. The shared Position has job
title `Platform Lead` and hiring company `Example Hiring`.

### Word templates

Use the following document order. Each row is a paragraph unless marked
otherwise. Bracketed strings are ordinary editable Word text. Reuse the same
layout in `v2.docx` and add its two paragraphs before **Comments**.
Use a navy paragraph rule (`18365D`) under the report title, a header
`Fabrikam Search`, a footer `Confidential`, and explicit tab stops at
720 and 1440 twips on the career paragraphs.

| Template | Paragraph contents in document order | Mapping and expected preservation                                                                                                                                                                         |
| -------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Both     | `Candidate report`                   | Fixed title and navy rule.                                                                                                                                                                                |
| Both     | `Candidate: [NAME]`                  | Root CV field `candidate_name` and designated filename source. Embedded target.                                                                                                                           |
| Both     | `Assignment: [TITLE]`                | Position source `job_title`, field ID `assignment_title`.                                                                                                                                                 |
| Both     | `Confidential for [COMPANY].`        | Position source `hiring_company`, field ID `client_name`. Protect the surrounding notice.                                                                                                                 |
| Both     | `Career`                             | Fixed heading.                                                                                                                                                                                            |
| Both     | `Employer<TAB>[EMPLOYER]`            | First paragraph of group `employment`, CV field `employer`.                                                                                                                                               |
| Both     | `Role<TAB>[ROLE] — [DATES]`          | Last paragraph of `employment` and the single-paragraph prototype of child group `roles`. CV fields `title` and `dates`.                                                                                  |
| v2       | `Membership: [MEMBERSHIP]`           | Root CV field `professional_membership`. Split its target into `[MEMBER` and `SHIP]` in two runs. Give the first target run bold Calibri and the second italic Calibri. Keep the label in a separate run. |
| v2       | `Location: [LOCATION]`               | Root CV field `location`. Map the whole paragraph as a removable block.                                                                                                                                   |
| Both     | `Comments`                           | Protect the heading and the paragraph beneath it as one block.                                                                                                                                            |
| v1       | Empty paragraph                      | Preserve blank Comments.                                                                                                                                                                                  |
| v2       | `[Add your assessment in Word]`      | Preserve the prompt verbatim in gray italic.                                                                                                                                                              |

Give the membership field no removable block to exercise automatic line removal.
Other root fields and nested fields have embedded targets. In `v2`, missing Location and Membership lines both disappear. For comparable table coverage, create
`v1-table.docx` by putting the two career prototypes in separate rows
of one table. Put the employer and role values in their respective row
cells with the same ordering. Clone complete rows and keep the original
cell and row properties.

Use the visible labels in the Word table above for the stubbed fields.
The CV field descriptions in the stub are listed below. The descriptions
travel with the requested field IDs so the model can interpret a new field.

| Field ID                  | Description                                                    |
| ------------------------- | -------------------------------------------------------------- |
| `candidate_name`          | Full name shown on the document                                |
| `employer`                | Employer name for this career entry                            |
| `title`                   | Title of this role at the employer                             |
| `dates`                   | Date range for this role as written in the CV                  |
| `professional_membership` | Name of the professional organization the Candidate belongs to |
| `location`                | Candidate's stated location                                    |

- `v2-ambiguous.docx` adds a second `Membership: [MEMBERSHIP]`
  paragraph after the location. Add the headings `Qualifications` and
  `Career summary` immediately before the first and second membership
  paragraphs, respectively. The analysis stub proposes both locations for
  the one field. Expect a blocking `ambiguous_target` for
  `professional_membership` and the two choices below in document order.
  Use choice IDs `choice-1` and `choice-2` in the stub. A real review
  treats IDs as opaque. Select `choice-1` and expect the issue to clear.
  The first target renders the value. The second paragraph remains
  `Membership: [MEMBERSHIP]`.
- `v2-unsupported.docx` moves the membership target into a text box in
  the same section. Expect blocking `unsupported_structure`, a location
  identifying the section and text box, and no choices. Confirmation
  remains blocked. The bytes open as DOCX and the upload queues analysis.
- `broken.docx` contains plain text. Expect `422 invalid_docx` at
  upload. For mapping unit tests, also pair the `v1` mapping with the
  `v2` bytes and assert an approved-mapping validation error. Use an
  adjusted digest and put two fields on the same `w:t` range in another
  case. Expect blocking `overlapping_targets` and no approved mapping.

```json
{
  "code": "ambiguous_target",
  "message": "Two editable targets match the membership field.",
  "severity": "blocking",
  "field_id": "professional_membership",
  "group_id": null,
  "location": null,
  "choices": [
    { "id": "choice-1", "context": "Qualifications / Membership" },
    { "id": "choice-2", "context": "Career summary / Membership" }
  ]
}
```

### Candidate PDFs and model stubs

Use the listed lines in order within each page. Quote the normalized
source text, with one evidence entry per supported field. The
role quotes include the date so they distinguish the two role items.
Use `Alex Example` as a synthetic name. Embed a Unicode font with a
text map for the en dash and soft hyphen so those characters survive
PDF extraction.

| Filename                                             | Contents                                                                                                                                                                                                                                        | Result                                                                                                                                                                                                                                                   |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `example-cv.pdf`                                     | Page 1 lines `Alex Example`, `Example Systems`, `Engineer, 2021–Present`, `Member of the Synthetic Engineering Guild`. Page 2 line `Lead Engineer, Mar 2023–Present`, a continuation under Example Systems.                                     | `is_cv: true`. One employer and two concurrent roles in CV order. Membership is supported in v2. Location is missing. No image request.                                                                                                                  |
| `example-cv-revised.pdf`                             | Same pages as `example-cv.pdf` with `Principal Engineer, Mar 2023–Present` replacing the page 2 line.                                                                                                                                           | Same tree and evidence pages, with the second `title` and associated quotes updated. No image request.                                                                                                                                                   |
| `example-letter.pdf`                                 | Page 1 lines `Application letter`, `I am applying for the Platform Lead position.`, `Regards,`, `Alex Example`.                                                                                                                                 | Return `is_cv: false`. The worker returns `not_a_cv` before rendering.                                                                                                                                                                                   |
| `example-cv-missing.pdf`                             | Same two pages as `example-cv.pdf` without the membership line.                                                                                                                                                                                 | `is_cv: true`. Keep the roles and dates. Membership and location are missing if requested.                                                                                                                                                               |
| `example-invoice.pdf`                                | Page 1 lines `Invoice 1001`, `Consulting services`, `Total: 200`.                                                                                                                                                                               | `is_cv: false`. The worker returns `not_a_cv`.                                                                                                                                                                                                           |
| `example-unverified.pdf`                             | Page 1 shows only `Alex Example`.                                                                                                                                                                                                               | `is_cv: false`. A name alone does not establish that the document is a CV. The worker returns `not_a_cv`.                                                                                                                                                |
| `example-columns.pdf`                                | Page 1 left column has `Alex Example`, `Example Systems`, `Engineer, 2021–Present`. Right column starts with `Member of the Synthetic Engi­neering Guild`, with a line break at the soft hyphen.                                                | Text request reads those four lines in that order. The normalized membership quote matches. `is_cv: true` with the same root fields and one role, no images.                                                                                             |
| `example-scan.pdf`                                   | Page 1 is the text layer of page 1 of `example-cv.pdf`. Page 2 has only an image with `Lead Engineer, Mar 2023–Present` in its upper left quarter.                                                                                              | Send text for page 1 first and only the image of page 2 next. Keep the page 1 evidence. Use image evidence with page 2, box `[0.05, 0.05, 0.45, 0.20]`, and that exact transcription for the page 2 role and dates. Output matches the normal v2 report. |
| `unreadable.pdf`                                     | Bytes `not a PDF`.                                                                                                                                                                                                                              | `invalid_pdf`. No model request.                                                                                                                                                                                                                         |
| `cv-at-limit.pdf`, `cv-over-limit.pdf`               | Insert PDF comment bytes before the final `startxref` line to reach 15,728,640 and 15,728,641 bytes respectively. Keep the cross-reference offset and EOF marker intact. Verify both files open before testing the API.                         | At-limit succeeds. Over-limit returns `file_too_large`.                                                                                                                                                                                                  |
| `template-at-limit.docx`, `template-over-limit.docx` | Copy `v1.docx` and add an unreferenced XML part with a declared content type. Store the ZIP entry uncompressed. Set its byte length so each package reaches 15,728,640 and 15,728,641 bytes respectively. Verify both main document parts open. | At-limit queues analysis. Over-limit returns `file_too_large`.                                                                                                                                                                                           |

For the wrapped token, use `Engi` followed by U+00AD at the end of the
first line and `neering Guild` on the next. The normalizer drops the soft
hyphen and joins the token. For the scan, the stub must refer to a page
actually sent as an image. Check page numbers independently of which
pages were included in the model call.

Use the result below for `example-cv.pdf` with `v2`. The `v1`
request and result omit the membership and location entries. Neither
request includes `assignment_title` or `client_name`.

```json
{
  "is_cv": true,
  "root": {
    "fields": {
      "candidate_name": {
        "value": "Alex Example",
        "evidence": [{ "kind": "text", "page": 1, "quote": "Alex Example" }]
      },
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
                      {
                        "kind": "text",
                        "page": 1,
                        "quote": "Engineer, 2021–Present"
                      }
                    ]
                  },
                  "dates": {
                    "value": "2021–Present",
                    "evidence": [
                      {
                        "kind": "text",
                        "page": 1,
                        "quote": "Engineer, 2021–Present"
                      }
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
                        "quote": "Lead Engineer, Mar 2023–Present"
                      }
                    ]
                  },
                  "dates": {
                    "value": "Mar 2023–Present",
                    "evidence": [
                      {
                        "kind": "text",
                        "page": 2,
                        "quote": "Lead Engineer, Mar 2023–Present"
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

Derive the negative model fixtures from those responses.

| Change to the stub                                                                                             | Expected result                                                                                              |
| -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Omit `location` and the employer's `roles` key.                                                                | Normalize `location` to null and `roles` to an empty array. Render the employer and omit its role prototype. |
| Return a location value of `London` with an empty evidence array, or quote the membership line as its support. | Normalize location to null in both cases.                                                                    |
| Move the page 2 title quote to page 1. Leave its date evidence intact.                                         | Null the second title, retain its date, and keep it under the employer.                                      |
| On `example-scan.pdf`, move the page 2 title's image reference to page 1, or set the right coordinate to 1.2.  | Null the title. Keep the valid page 2 date and page 1 facts.                                                 |
| Add `location` to the v1 result or put `roles` beside root `employment`.                                       | Fail with `invalid_extraction_result` and publish no new artifact.                                           |
| Remove all support for `candidate_name` in the otherwise verified CV result.                                   | Keep the report eligible. Download as `Candidate_Platform_Lead_Fabrikam.docx`.                               |
| Classify the letter, invoice, or unverified document with its fixture kind.                                    | End the job with `not_a_cv`. Save no artifact or extracted evidence.                                         |

### Expected downloads

For `example-cv.pdf`, the assignment and notice read
`Assignment: Platform Lead` and `Confidential for Example Hiring.`
The Candidate line reads `Candidate: Alex Example`. The career section
has one employer followed by two roles. Each occupies its own paragraph,
or its own row in the table fixture.

```text
Employer	Example Systems
Role	Engineer — 2021–Present
Role	Lead Engineer — Mar 2023–Present
```

The download is `Alex_Example_Platform_Lead_Fabrikam.docx`. In v1,
the report has neither field and Comments are blank. In v2,
`Membership: Synthetic Engineering Guild` appears with the value in
bold Calibri, and the missing Location line is removed. With
`example-cv-missing.pdf`, v2 omits both the Membership and Location lines. Both v2 reports keep the gray italic Comments
prompt. Inspect the changed parts as XML and compare the copied header,
footer, layout, title rule, and neighboring run and tab properties with
the source. Check that filled targets contain the expected values and the
other membership location in the ambiguity case remains as authored.

The replacement CV changes the second role to Principal Engineer. A
non-CV generation has no Word output.

### API fixture sequences

For the classification boundary, also test a sparse CV and a combined
application letter and CV. For the sparse CV, use a page headed
`Curriculum Vitae` with `Engineer at Example Systems, 2021` under
`Experience`. Expect `is_cv: true` and a report with missing fields handled
by the mapping. For the combined PDF, prepend `example-letter.pdf`
to `example-cv.pdf`. Expect `is_cv: true` and the usual report with evidence
from the CV pages at their new page numbers.

| Setup and request                                                                                                                                                             | Expected result                                                                                                                                                                                                                            |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Activate v1. Submit `[example-cv.pdf, unreadable.pdf, example-letter.pdf]` with a fresh key.                                                                                  | `201` with accepted indexes 0 and 2 and `invalid_pdf` at index 1. Two Candidates, revisions, and generation 1 jobs use v1. The CV produces a report. The letter fails with `not_a_cv` and its download returns `404 report_not_available`. |
| Activate v2 before the v1 jobs run. Replay the committed batch and key, then send a new batch and regenerate the first Candidate.                                             | Old jobs use v1. The replay returns the same IDs and file issue. Swapping files with the live key returns `409 idempotency_conflict`. Both new submissions use v2 on the existing Position.                                                |
| Roll back to v1 and regenerate while the v2 job is waiting to retry.                                                                                                          | The retry uses its saved v2 version. The new generation uses v1. The highest successful generation remains downloadable.                                                                                                                   |
| Submit `[cv-over-limit.pdf, example-cv.pdf]` with an active template.                                                                                                         | `201` with `file_too_large` at index 0 and one accepted item at index 1.                                                                                                                                                                   |
| Submit `[unreadable.pdf]` with an active template. Retry on the same key with the corrected file.                                                                             | First return `422 invalid_batch` and create no Candidates or jobs. The corrected request creates one Candidate, revision, and job.                                                                                                         |
| Upload `v2-ambiguous.docx` and read the completed analysis. Confirm revision 1, select choice 1 at revision 1, and repeat both requests at revision 1.                        | Initial confirmation returns `409 template_mapping_blocked`. Selection returns revision 2. Both stale writes return `409 template_proposal_changed` with revision 2. The analysis runs once.                                               |
| Confirm revision 2 twice and activate it. Upload `example-cv.pdf` to an existing Position and `example-cv-missing.pdf` to two Positions.                                      | One confirmed version. The same app build renders membership when present. Both missing-value reports omit the Membership and Location lines.                                                                                              |
| Upload the letter as a replacement for a Candidate with a CV report. Select **Generate again**, then replace the letter with `example-cv-revised.pdf` and generate once more. | Saving a replacement queues nothing. The letter's generation fails with `not_a_cv` and the prior CV report remains available. The valid replacement succeeds on the same Candidate and the download includes Principal Engineer.           |

## Acceptance cases across branches

Run these cases through the boundaries in the related work packages. The
product specification also covers setup, replay, quota, and worker
recovery. [Product acceptance cases](../SPEC.md#testing-decisions)

| Scenario                                                                                                           | Observable result                                                                                                                                                                                                   |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Sign in, inspect the session, then sign out.                                                                       | Cookie attributes and session fields match the contract. Logout returns 204. The same token returns `401 authentication_required` for status and download. Repeat at the session expiry boundary with a fake clock. |
| Send a mutation with a foreign or missing origin, including a matching request replay.                             | `403 invalid_origin`. The route returns no cached data and performs no write.                                                                                                                                       |
| Open a Position before template activation.                                                                        | Detail has `active_template_version_id: null`. A well-formed batch returns `409 no_active_template`.                                                                                                                |
| A second Consultant opens the first Consultant's Position and Candidate and requests a report.                     | Both roles can collaborate. The saved creator is the first Consultant. Manager-only routes return `403 forbidden` to either Consultant.                                                                             |
| Submit a batch with the wrong field name or zero file parts, or repeat the singleton `file` part on a replacement. | `422 upload_parts_invalid`. No key or records are saved. Correct the request with the same key and it succeeds.                                                                                                     |
| Open a report route before the first generation finishes.                                                          | An allowed caller gets `404 report_not_available`. An unauthenticated caller gets 401, before looking up the artifact.                                                                                              |
| Two Managers select against the same proposal revision.                                                            | One gets the updated review. The other gets the new revision in the conflict. Confirmation of the new revision creates one version.                                                                                 |
| Cancel during analysis.                                                                                            | A late result cannot publish mapping or confirm. Repeating cancel returns 204.                                                                                                                                      |
| Generation 2 succeeds before generation 1.                                                                         | Both successful artifacts exist. Generation 2 remains available on the download route.                                                                                                                              |
| Delete a Candidate or Position during generation.                                                                  | Status and download return 404. Late completion creates no artifact. Replaying a live key for a batch that contained the deleted Candidate returns 404.                                                             |
| The former worker submits a result after takeover.                                                                 | Its stale token cannot publish a report or update retry state. The current claim can finish the same job.                                                                                                           |
| A non-CV replacement fails after a CV report succeeded.                                                            | Status shows `not_a_cv` on the new generation. The download still serves the earlier CV report and its filename.                                                                                                    |
