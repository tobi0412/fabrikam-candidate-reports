import { expect, test, type Route } from "@playwright/test";
import type {
  Candidate,
  JobState,
  Position,
  Proposal,
  Session,
  TemplateList,
} from "../lib/contract";

const created = "2026-11-20T12:00:00Z";
const position: Position = {
  position_id: "pos",
  job_title: "Platform Lead",
  hiring_company: "Example Hiring",
  created_by: "account",
  created_at: created,
  effective_template_version_id: "v1",
  pinned_template_version_id: null,
  available_keep_label_fields: [],
  keep_label_field_ids: [],
  candidates: [],
};

function account(role: Session["role"]): Session {
  return {
    role,
    username: "demo",
    account_id: "account",
    expires_at: "2026-11-21T12:00:00Z",
  };
}

function file(name: string) {
  return {
    name,
    mimeType: "application/pdf",
    buffer: Buffer.from("synthetic fixture"),
  };
}

async function respond(route: Route, data: unknown, status = 200) {
  await route.fulfill({ status, json: data });
}

test("a Consultant retains rejected files, reviews a changed template, and keeps the previous download", async ({
  page,
}) => {
  const detail = structuredClone(position);
  let batchRequests = 0;
  const batchKeys: string[] = [];
  let attemptState: JobState = "queued";

  const candidate: Candidate = {
    candidate_id: "candidate",
    position_id: "pos",
    latest_cv_revision_id: "revision-1",
    latest_cv_filename: "cv.pdf",
    latest_attempt: {
      job_id: "job-1",
      generation_number: 1,
      cv_revision_id: "revision-1",
      state: "queued",
      next_attempt_at: null,
      warning_code: null,
      error_code: null,
    },
    available_artifact: null,
  };

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Consultant"));
    if (path === "/positions/pos") {
      candidate.latest_attempt.state = attemptState;
      return respond(route, detail);
    }
    if (path === "/positions/pos/candidates") {
      batchRequests += 1;
      const key = request.headers()["idempotency-key"];
      expect(key).toBeTruthy();
      batchKeys.push(key);
      const body = request.postData() ?? "";
      if (batchRequests === 1) return route.abort();
      if (batchRequests === 2) {
        expect(body).toContain("v1");
        detail.effective_template_version_id = "v2";
        detail.available_keep_label_fields = [
          { field_id: "location", label: "Location", group_path: [] },
        ];
        return respond(
          route,
          {
            code: "template_version_changed",
            message: "Review the current template.",
          },
          409
        );
      }
      if (batchRequests === 3) {
        expect(body).toContain("v2");
        detail.candidates = [candidate];
        detail.pinned_template_version_id = "v2";
        return respond(
          route,
          {
            accepted: [
              {
                file_index: 0,
                candidate_id: "candidate",
                cv_revision_id: "revision-1",
                job_id: "job-1",
              },
            ],
            issues: [{ file_index: 1, code: "invalid_pdf" }],
          },
          201
        );
      }
      expect(body).toContain("fixed.pdf");
      expect(body).not.toContain("broken.pdf");
      expect(body).not.toContain('filename="cv.pdf"');
      return respond(
        route,
        {
          accepted: [
            {
              file_index: 0,
              candidate_id: "corrected",
              cv_revision_id: "other",
              job_id: "job-2",
            },
          ],
          issues: [],
        },
        201
      );
    }
    if (path === "/candidates/candidate/cv-revisions") {
      candidate.latest_cv_revision_id = "revision-2";
      candidate.latest_cv_filename = "replacement.pdf";
      return respond(
        route,
        { candidate_id: "candidate", cv_revision_id: "revision-2" },
        201
      );
    }
    if (path === "/candidates/candidate/generations") {
      candidate.latest_attempt = {
        ...candidate.latest_attempt,
        job_id: "job-3",
        generation_number: 2,
        cv_revision_id: "revision-2",
      };
      attemptState = "queued";
      return respond(
        route,
        { job_id: "job-3", generation_number: 2, cv_revision_id: "revision-2" },
        202
      );
    }
    return route.abort();
  });

  await page.goto("/positions/pos");
  await expect(
    page.getByRole("heading", { name: "Platform Lead" })
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Templates" })).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Delete Position" })
  ).toHaveCount(0);
  await expect(page.getByText("PDF · 15 MiB per file")).toBeVisible();
  await page
    .getByLabel("Add PDF files")
    .setInputFiles([file("cv.pdf"), file("broken.pdf")]);
  const submit = page.getByRole("button", { name: "Upload PDFs" });
  await submit.click();
  await expect(
    page.getByText("The request could not be completed. Try again.")
  ).toBeVisible();
  await submit.click();
  expect(batchKeys[1]).toBe(batchKeys[0]);
  await expect(page.getByRole("checkbox", { name: "Location" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Remove broken.pdf" })
  ).toBeVisible();
  await expect(page.getByText(/active template changed/)).toBeVisible();
  await submit.click();
  await expect(
    page.getByRole("heading", { name: "cv.pdf", exact: true })
  ).toBeVisible();
  expect(batchKeys[2]).not.toBe(batchKeys[1]);
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
  await expect(page.getByText("This PDF could not be read.")).toBeVisible();
  await page.getByLabel("Replace broken.pdf").setInputFiles(file("fixed.pdf"));
  await submit.click();
  await expect(
    page.getByRole("button", { name: "Remove fixed.pdf" })
  ).toHaveCount(0);

  attemptState = "retry_wait";
  candidate.latest_attempt.next_attempt_at = "2026-11-20T12:00:07Z";
  await expect(
    page.getByText("Waiting to retry", { exact: true })
  ).toBeVisible();
  await expect(page.getByText(/Next attempt/)).toBeVisible();

  attemptState = "succeeded";
  candidate.latest_attempt.next_attempt_at = null;
  candidate.available_artifact = {
    artifact_id: "artifact",
    cv_revision_id: "revision-1",
    generation_number: 1,
    filename: "Alex_Example_Platform_Lead_Fabrikam.docx",
    warning_code: "cover_letter_partial",
  };
  const download = page.getByRole("link", { name: "Download Word report" });
  await expect(download).toHaveAttribute(
    "href",
    "/api/v1/candidates/candidate/report"
  );
  await expect(page.getByText(/partial data extracted/)).toBeVisible();
  await page
    .getByLabel("Replacement CV")
    .setInputFiles(file("replacement.pdf"));
  await page.getByRole("button", { name: "Save replacement" }).click();
  await expect(page.getByText(/A newer CV is saved/)).toBeVisible();
  await page.getByRole("button", { name: "Generate again" }).click();
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
  await expect(download).toBeVisible();
  attemptState = "failed";
  candidate.latest_attempt.error_code = "model_call_failed";
  await expect(page.getByText("Failed", { exact: true })).toBeVisible();
  await expect(download).toBeVisible();
  await expect(page.getByText(/Generation 1 · Alex/)).toBeVisible();
});

test("a Manager reloads stale mapping, confirms the choice, then activates and rolls back", async ({
  page,
}) => {
  const review: Proposal = {
    proposal_id: "proposal",
    filename: "new-template.docx",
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
    issues: [
      {
        code: "ambiguous_target",
        severity: "blocking",
        field_id: "membership",
        group_id: null,
        location: null,
        message: "Choose the membership field.",
        choices: [
          { id: "one", context: "Qualifications" },
          { id: "two", context: "Career summary" },
        ],
      },
    ],
  };
  const data: TemplateList = {
    active_version_id: "older",
    proposals: [review],
    versions: [
      {
        template_version_id: "older",
        proposal_id: "older-proposal",
        filename: "older-template.docx",
        confirmed_at: created,
        is_active: true,
      },
    ],
  };
  let selected = false;
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Manager"));
    if (path === "/templates") return respond(route, data);
    if (path.endsWith("/mapping")) {
      if (!selected) {
        expect(request.postDataJSON().expected_revision).toBe(1);
        selected = true;
        review.revision = 2;
        return respond(
          route,
          { code: "template_proposal_changed", message: "Reload the review." },
          409
        );
      }
      expect(request.postDataJSON()).toEqual({
        expected_revision: 2,
        field_id: "membership",
        choice_id: "two",
      });
      review.revision = 3;
      review.issues = [];
      return respond(route, review);
    }
    if (path.endsWith("/confirm")) {
      expect(request.postDataJSON().expected_revision).toBe(3);
      const saved = {
        template_version_id: "new",
        proposal_id: "proposal",
        filename: review.filename,
        confirmed_at: created,
        is_active: false,
      };
      data.versions.unshift(saved);
      review.review_state = "confirmed";
      review.confirmed_version_id = saved.template_version_id;
      return respond(route, saved);
    }
    if (path.endsWith("/activate")) {
      const id = path.split("/")[2];
      for (const version of data.versions)
        version.is_active = version.template_version_id === id;
      return respond(
        route,
        data.versions.find((version) => version.is_active)
      );
    }
    return route.abort();
  });
  await page.goto("/templates");
  await expect(page.getByRole("link", { name: "Templates" })).toBeVisible();
  const confirm = page.getByRole("button", { name: "Confirm template" });
  await expect(confirm).toBeDisabled();
  await page
    .getByRole("listitem")
    .filter({ hasText: "Qualifications" })
    .getByRole("button", { name: "Use this location" })
    .click();
  await expect(page.getByText(/Another Manager saved/)).toBeVisible();
  await page
    .getByRole("listitem")
    .filter({ hasText: "Career summary" })
    .getByRole("button", { name: "Use this location" })
    .click();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  const older = page
    .getByRole("listitem")
    .filter({ hasText: "older-template.docx" });
  const newer = page
    .getByRole("listitem")
    .filter({ hasText: "new-template.docx" });
  await expect(older.getByText("Active", { exact: true })).toBeVisible();
  await newer.getByRole("button", { name: "Activate" }).click();
  await expect(newer.getByText("Active", { exact: true })).toBeVisible();
  await older.getByRole("button", { name: "Activate" }).click();
  await expect(older.getByText("Active", { exact: true })).toBeVisible();
});
