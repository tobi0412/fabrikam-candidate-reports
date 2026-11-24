import * as z from "zod/mini";

const id = z.string();
const state = z.enum([
  "queued",
  "running",
  "retry_wait",
  "succeeded",
  "failed",
]);
const errorCode = z.nullable(z.string());
const nextAttempt = z.nullable(z.string());

export const issue = z.object({
  file_index: z.int(),
  code: z.enum([
    "file_too_large",
    "invalid_pdf",
    "pdf_password_required",
    "pdf_empty",
    "pdf_page_limit_exceeded",
  ]),
});

export const errorBody = z.object({
  code: z.string(),
  message: z.string(),
  issues: z.optional(z.array(issue)),
});

export const session = z.object({
  account_id: id,
  username: z.string(),
  role: z.enum(["Consultant", "Manager"]),
  expires_at: z.nullable(z.string()),
});

export const positionSummary = z.object({
  position_id: id,
  job_title: z.string(),
  hiring_company: z.string(),
  created_by: id,
  created_at: z.string(),
});

export const positionList = z.object({ positions: z.array(positionSummary) });

const attempt = z.object({
  job_id: id,
  generation_number: z.int(),
  cv_revision_id: id,
  state,
  next_attempt_at: nextAttempt,
  error_code: errorCode,
});

const artifact = z.object({
  artifact_id: id,
  generation_number: z.int(),
  cv_revision_id: id,
  filename: z.string(),
});

export const candidate = z.object({
  candidate_id: id,
  position_id: id,
  latest_cv_revision_id: id,
  latest_cv_filename: z.string(),
  latest_attempt: attempt,
  available_artifact: z.nullable(artifact),
});

export const positionDetail = z.extend(positionSummary, {
  active_template_version_id: z.nullable(id),
  candidates: z.array(candidate),
});

export const batchResult = z.object({
  accepted: z.array(
    z.object({
      file_index: z.int(),
      candidate_id: id,
      cv_revision_id: id,
      job_id: id,
    })
  ),
  issues: z.array(issue),
});

export const revision = z.object({ candidate_id: id, cv_revision_id: id });

export const generation = z.object({
  job_id: id,
  generation_number: z.int(),
  cv_revision_id: id,
});

const fieldSource = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("cv") }),
  z.object({
    kind: z.literal("position"),
    key: z.enum(["job_title", "hiring_company", "report_date"]),
    date_style: z.optional(
      z.nullable(z.object({ pattern: z.string(), locale: z.string() }))
    ),
  }),
]);

const field = z.object({
  field_id: id,
  label: z.string(),
  description: z.string(),
  source: fieldSource,
  target_context: z.nullable(z.string()),
  can_remove_line: z.boolean(),
});

const group = z.object({
  group_id: id,
  context: z.string(),
  fields: z.array(field),
  get groups() {
    return z.array(group);
  },
});

const heading = z.object({
  id,
  label: z.string(),
  order: z.array(z.int()),
});

const documentOutline = z.object({
  fields: z.record(
    id,
    z.object({ order: z.array(z.int()), headings: z.array(heading) })
  ),
  groups: z.record(id, z.array(z.int())),
});

const summary = z.object({
  fields: z.array(field),
  groups: z.array(group),
  protected_regions: z.array(
    z.object({
      kind: z.enum(["fixed_text", "comments"]),
      context: z.string(),
    })
  ),
  candidate_name_field_id: z.nullable(id),
  document_outline: z.optional(z.nullable(documentOutline)),
});

const reviewChoice = z.object({ id, context: z.string() });

const editorLocation = z.extend(reviewChoice, {
  excerpt: z.string(),
  paragraph_id: z.optional(z.string()),
  target_id: z.optional(z.string()),
  headings: z.optional(z.array(heading)),
});

export const fieldEditorOptions = z.object({
  sections: z.array(
    z.object({
      group_id: z.nullable(id),
      path: z.array(z.string()),
      choices: z.array(editorLocation),
    })
  ),
  current_group_id: z.nullable(id),
  current_choice_id: z.nullable(id),
  removal: z.nullable(
    z.object({
      blocked_reason: z.nullable(z.string()),
      context: z.nullable(z.string()),
      excerpt: z.nullable(z.string()),
      paragraph_id: z.optional(z.nullable(z.string())),
    })
  ),
});

const fieldDetails = {
  label: z.string(),
  description: z.string(),
  source: fieldSource,
  group_id: z.nullable(id),
  choice_id: id,
};

const editField = z.object({
  kind: z.literal("edit"),
  field_id: id,
  ...fieldDetails,
});

const fieldChange = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("add"), ...fieldDetails }),
  editField,
  z.object({ kind: z.literal("remove"), field_id: id }),
]);

export const templateCorrection = z.object({
  job_id: id,
  revision: z.number(),
  state,
  next_attempt_at: z.optional(nextAttempt),
  suggestion: z.nullable(
    z.object({
      operation: z.discriminatedUnion("kind", [
        editField,
        z.object({ kind: z.literal("location"), field_id: id, choice_id: id }),
      ]),
      context: z.string(),
      paragraph_id: z.string(),
    })
  ),
  error_code: z.nullable(z.string()),
});

export type TemplateCorrection = z.infer<typeof templateCorrection>;
export type FieldEditorOptions = z.infer<typeof fieldEditorOptions>;
export type FieldChange = z.infer<typeof fieldChange>;
export type FieldSource = z.infer<typeof fieldSource>;

export function sourceName(source: FieldSource): string {
  if (source.kind === "cv") return "CV";
  if (source.key === "report_date" && source.date_style) {
    return `Report date (${source.date_style.pattern}, ${source.date_style.locale})`;
  }
  return {
    job_title: "Position job title",
    hiring_company: "Position hiring company",
    report_date: "Report date",
  }[source.key];
}

export const proposal = z.object({
  proposal_id: id,
  filename: z.string(),
  revision: z.int(),
  analysis_job_id: id,
  analysis_state: z.nullable(state),
  analysis_milestone: z.optional(
    z.nullable(z.enum(["checking_fields", "preparing_review"]))
  ),
  analysis_field_count: z.optional(z.nullable(z.int().check(z.gte(0)))),
  next_attempt_at: nextAttempt,
  error_code: errorCode,
  review_state: z.enum(["pending", "reviewable", "confirmed", "canceled"]),
  confirmed_version_id: z.nullable(id),
  mapping: z.nullable(summary),
  issues: z.array(
    z.object({
      code: z.string(),
      message: z.string(),
      severity: z.enum(["warning", "blocking"]),
      field_id: z.nullable(id),
      group_id: z.nullable(id),
      location: z.nullable(z.string()),
      choices: z.array(reviewChoice),
    })
  ),
  can_retry_analysis: z.optional(z.boolean()),
  editable_targets: z.optional(
    z.array(z.object({ field_id: id, choices: z.array(reviewChoice) }))
  ),
});

export const version = z.object({
  template_version_id: id,
  proposal_id: id,
  filename: z.string(),
  confirmed_at: z.string(),
  is_active: z.boolean(),
});

export const templateList = z.object({
  active_version_id: z.nullable(id),
  proposals: z.array(proposal),
  versions: z.array(version),
});

export type Session = z.infer<typeof session>;
export type Position = z.infer<typeof positionDetail>;
export type Candidate = z.infer<typeof candidate>;
export type JobState = z.infer<typeof state>;
export type Proposal = z.infer<typeof proposal>;
export type TemplateVersion = z.infer<typeof version>;
export type TemplateList = z.infer<typeof templateList>;
export type ReviewField = z.infer<typeof field>;
export type ReviewGroup = z.infer<typeof group>;
export type ReviewHeading = z.infer<typeof heading>;
export type ReviewChoice = z.infer<typeof reviewChoice>;
export type FileIssue = z.infer<typeof issue>;

export const documentPages = z.object({
  pages: z.array(
    z.object({
      width: z.number(),
      height: z.number(),
      text: z.string(),
      image: z.string(),
    })
  ),
  locations: z.record(
    z.string(),
    z.object({
      page: z.int(),
      top: z.number(),
    })
  ),
});
export type DocumentPages = z.infer<typeof documentPages>;
