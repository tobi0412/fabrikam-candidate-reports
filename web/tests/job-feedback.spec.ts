import { expect, test, type Page } from "@playwright/test";
import type {
  Position,
  Proposal,
  Session,
  TemplateCorrection,
} from "../lib/contract";

const timestamp = "2026-11-20T12:00:00Z";

async function signIn(page: Page, role: Session["role"]) {
  const account: Session = {
    role,
    account_id: "account",
    username: "test-user",
    expires_at: null,
  };
  await page.route("**/api/v1/session", (route) =>
    route.fulfill({ json: account })
  );
}

async function openDrafts(page: Page) {
  await page.goto("/templates");
  await expect(
    page.getByRole("heading", { name: "Templates", exact: true })
  ).toBeVisible();
  const drafts = page.getByRole("link", { name: "Drafts", exact: true });
  if (await drafts.isVisible()) await drafts.click();
}

test("report feedback follows recorded attempts and respects reduced motion", async ({
  page,
}) => {
  const candidate: Position["candidates"][number] = {
    candidate_id: "candidate",
    position_id: "position",
    latest_cv_revision_id: "cv-revision",
    latest_cv_filename: "example.pdf",
    latest_attempt: {
      job_id: "job",
      generation_number: 1,
      cv_revision_id: "cv-revision",
      state: "queued",
      next_attempt_at: null,
      error_code: null,
    },
    available_artifact: null,
  };
  const position: Position = {
    position_id: "position",
    job_title: "Platform Lead",
    hiring_company: "Example Hiring",
    created_by: "account",
    created_at: timestamp,
    active_template_version_id: "active",
    candidates: [candidate],
  };
  await signIn(page, "Consultant");
  await page.route("**/api/v1/positions/position", (route) =>
    route.fulfill({ json: position })
  );
  await page.goto("/positions/position");
  const status = page.getByRole("status", { name: "Latest attempt" });
  const spinner = status.locator(".job-spinner");
  await expect(status).toContainText(
    "Waiting to start preparing the Word report."
  );
  await expect(spinner).toHaveAttribute("aria-hidden", "true");
  await expect(spinner).toHaveCSS("animation-iteration-count", "infinite");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(spinner).toHaveCSS("animation-name", "none");
  await expect(
    page.getByRole("button", { name: "In progress 1" })
  ).toBeVisible();

  candidate.latest_attempt.state = "running";
  await expect(status).toContainText(
    "Using the CV and template to prepare the Word report."
  );
  candidate.latest_attempt.state = "retry_wait";
  candidate.latest_attempt.next_attempt_at = timestamp;
  await expect(status).toContainText(
    "Report preparation will retry automatically."
  );
  await expect(status.locator("time")).toHaveAttribute("datetime", timestamp);

  candidate.latest_attempt.state = "succeeded";
  candidate.latest_attempt.next_attempt_at = null;
  candidate.available_artifact = {
    artifact_id: "artifact",
    generation_number: 1,
    cv_revision_id: "cv-revision",
    filename: "example.docx",
  };
  await expect(status).toHaveText("Report ready");
  await expect(spinner).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Download Word report", exact: true })
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "In progress 0" })
  ).toBeVisible();
});

test("template feedback follows saved milestones and stops when review is ready", async ({
  page,
}) => {
  const review: Proposal = {
    proposal_id: "draft",
    filename: "example.docx",
    revision: 0,
    analysis_job_id: "analysis",
    analysis_state: "queued",
    next_attempt_at: null,
    error_code: null,
    review_state: "pending",
    confirmed_version_id: null,
    mapping: null,
    issues: [],
  };
  await signIn(page, "Manager");
  await page.route("**/api/v1/templates", (route) =>
    route.fulfill({
      json: { active_version_id: null, versions: [], proposals: [review] },
    })
  );
  await openDrafts(page);
  const card = page
    .getByRole("article")
    .filter({ has: page.getByRole("heading", { name: review.filename }) });
  const spinner = card.locator(".job-spinner");
  await expect(
    card.getByText("Waiting to start reviewing the Word template.")
  ).toBeVisible();
  await expect(spinner).toBeVisible();
  review.analysis_state = "running";
  await expect(
    card.getByText("Reading the Word template and identifying fields.")
  ).toBeVisible();
  await expect(card.getByText(/fields? in the proposed draft/)).toHaveCount(0);

  review.analysis_milestone = "checking_fields";
  review.analysis_field_count = 3;
  await expect(
    card.getByText("Checking where the proposed fields belong in the template.")
  ).toBeVisible();
  await expect(card.getByText("3 fields in the proposed draft")).toBeVisible();

  review.analysis_state = "retry_wait";
  review.next_attempt_at = timestamp;
  await expect(
    card.getByText("Template analysis will retry automatically.")
  ).toBeVisible();
  await expect(card.getByText(/fields? in the proposed draft/)).toHaveCount(0);

  review.analysis_state = "running";
  review.next_attempt_at = null;
  review.analysis_milestone = "preparing_review";
  review.analysis_field_count = 1;
  await expect(
    card.getByText("Preparing the proposed fields for your review.")
  ).toBeVisible();
  await expect(card.getByText("1 field in the proposed draft")).toBeVisible();

  review.analysis_state = "succeeded";
  review.review_state = "reviewable";
  await expect(card.getByText("Ready for review")).toBeVisible();
  await expect(spinner).toHaveCount(0);
  await expect(card.getByText(/fields? in the proposed draft/)).toHaveCount(0);
});

test("correction feedback distinguishes waiting, checking, retry, and failure", async ({
  page,
}) => {
  const review: Proposal = {
    proposal_id: "draft",
    filename: "example.docx",
    revision: 1,
    analysis_job_id: "analysis",
    analysis_state: "succeeded",
    next_attempt_at: null,
    error_code: null,
    review_state: "reviewable",
    confirmed_version_id: null,
    mapping: {
      fields: [],
      groups: [],
      protected_regions: [],
      candidate_name_field_id: null,
    },
    issues: [],
  };
  const correction: TemplateCorrection = {
    job_id: "correction",
    revision: review.revision,
    state: "queued",
    suggestion: null,
    error_code: null,
  };
  await signIn(page, "Manager");
  await page.route("**/api/v1/templates", (route) =>
    route.fulfill({
      json: { active_version_id: null, versions: [], proposals: [review] },
    })
  );
  await page.route("**/api/v1/templates/draft/document-view", (route) =>
    route.fulfill({ json: { pages: [], locations: {} } })
  );
  await page.route("**/api/v1/templates/draft/corrections", (route) =>
    route.fulfill({ status: 202, json: correction })
  );
  await page.route(
    "**/api/v1/templates/draft/corrections/correction",
    (route) => route.fulfill({ json: correction })
  );
  await openDrafts(page);
  await page.getByLabel("Describe a correction").fill("Use the position name.");
  const submit = page.getByRole("button", { name: "Suggest correction" });
  await submit.click();
  const feedback = page
    .getByRole("status")
    .filter({ has: page.locator(".job-spinner") });
  await expect(feedback).toContainText(
    "Waiting to start checking your correction."
  );
  await expect(submit).toBeDisabled();

  correction.state = "running";
  await expect(feedback).toContainText(
    "Checking your correction against the template."
  );
  correction.state = "retry_wait";
  correction.next_attempt_at = timestamp;
  await expect(feedback).toContainText(
    "The correction request will retry automatically."
  );
  await expect(feedback.locator("time")).toHaveAttribute("datetime", timestamp);

  correction.state = "failed";
  correction.next_attempt_at = null;
  correction.error_code = "model_call_failed";
  await expect(page.getByRole("article").getByRole("alert")).toContainText(
    "The model request failed."
  );
  await expect(feedback).toHaveCount(0);
  await expect(submit).toBeEnabled();
});
