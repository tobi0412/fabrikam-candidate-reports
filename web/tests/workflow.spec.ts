import { expect, test, type Page, type Route } from "@playwright/test";
import { readFile } from "node:fs/promises";
import type {
  Candidate,
  Position,
  Proposal,
  ReviewField,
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
  active_template_version_id: "v1",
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

async function multipart(route: Route) {
  const request = route.request();
  const body = request.postDataBuffer();
  if (!body) throw new Error("Expected a multipart request.");
  return new Response(Uint8Array.from(body), {
    headers: { "Content-Type": request.headers()["content-type"] },
  }).formData();
}

function candidateCard(page: Page, filename: string) {
  return page.getByRole("article").filter({
    has: page.getByRole("heading", { name: filename, exact: true }),
  });
}

function firstCandidate(
  candidateId: string,
  filename: string,
  positionId = position.position_id
): Candidate {
  const cvRevisionId = `${candidateId}-revision-1`;
  return {
    candidate_id: candidateId,
    position_id: positionId,
    latest_cv_revision_id: cvRevisionId,
    latest_cv_filename: filename,
    latest_attempt: {
      job_id: `${candidateId}-job-1`,
      generation_number: 1,
      cv_revision_id: cvRevisionId,
      state: "queued",
      next_attempt_at: null,
      error_code: null,
    },
    available_artifact: null,
  };
}

function acceptedFile(candidate: Candidate, index: number) {
  return {
    file_index: index,
    candidate_id: candidate.candidate_id,
    cv_revision_id: candidate.latest_cv_revision_id,
    job_id: candidate.latest_attempt.job_id,
  };
}

const fullCvInstruction =
  "Upload the candidate's full CV to generate a report. (not_a_cv)";

test("a Consultant can retry a mixed batch across activation and replace a rejected file", async ({
  page,
}) => {
  const detail: Position = {
    ...position,
    active_template_version_id: null,
    candidates: [],
  };
  const cv = firstCandidate("candidate", "cv.pdf");
  const letter = firstCandidate("letter", "letter.pdf");
  const corrected = firstCandidate("corrected", "fixed.pdf");
  letter.latest_attempt.state = "failed";
  letter.latest_attempt.error_code = "not_a_cv";
  const batchKeys: string[] = [];

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Consultant"));
    if (path === "/positions/pos") return respond(route, detail);
    if (path === "/positions/pos/candidates") {
      const key = request.headers()["idempotency-key"];
      expect(key).toBeTruthy();
      batchKeys.push(key);
      const body = await multipart(route);
      const names = body
        .getAll("files")
        .map((part) => (typeof part === "string" ? part : part.name));
      if (batchKeys.length <= 2) {
        expect([...body.keys()]).toEqual(["files", "files", "files", "files"]);
        expect(names).toEqual([
          "cv.pdf",
          "broken.pdf",
          "letter.pdf",
          "long.pdf",
        ]);
        if (batchKeys.length === 1) return route.abort();
        detail.candidates.push(cv, letter);
        return respond(
          route,
          {
            accepted: [acceptedFile(cv, 0), acceptedFile(letter, 2)],
            issues: [
              { file_index: 1, code: "invalid_pdf" },
              { file_index: 3, code: "pdf_page_limit_exceeded" },
            ],
          },
          201
        );
      }
      expect([...body.keys()]).toEqual(["files"]);
      expect(names).toEqual(["fixed.pdf"]);
      detail.candidates.push(corrected);
      return respond(
        route,
        { accepted: [acceptedFile(corrected, 0)], issues: [] },
        201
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
  await expect(
    page.getByRole("heading", { name: "Keep label if missing" })
  ).toHaveCount(0);
  await expect(
    page.getByText("PDF · Up to 10 pages and 15 MiB per file")
  ).toBeVisible();
  await expect(
    page.getByText(/A Manager must activate a template/)
  ).toBeVisible();
  await page
    .getByLabel("Add PDF files")
    .setInputFiles([
      file("cv.pdf"),
      file("broken.pdf"),
      file("letter.pdf"),
      file("long.pdf"),
    ]);
  const submit = page.getByRole("button", { name: "Upload & generate" });
  await submit.click();
  await expect(
    page.getByText(
      "Your browser could not reach the portal. Check your connection and try again."
    )
  ).toBeVisible();

  detail.active_template_version_id = "v2";
  await submit.click();
  const cvCard = candidateCard(page, "cv.pdf");
  const letterCard = candidateCard(page, "letter.pdf");
  await expect(cvCard.getByText("Queued", { exact: true })).toBeVisible();
  const progress = page.getByRole("group", {
    name: "Filter by report progress",
  });
  await expect(
    progress.getByRole("button", { name: "In progress 1" })
  ).toBeVisible();
  const attention = progress.getByRole("button", { name: "Needs attention 1" });
  await attention.click();
  await expect(attention).toHaveAttribute("aria-pressed", "true");
  await expect(cvCard).toHaveCount(0);
  await expect(letterCard).toBeVisible();
  const notifications = page.getByRole("region", { name: "Notifications" });
  await expect(
    notifications.getByText("2 CVs uploaded. Review the rejected PDFs.")
  ).toBeVisible();
  const viewShortlist = notifications.getByRole("link", {
    name: "View shortlist",
  });
  await viewShortlist.click();
  await expect(page).toHaveURL(/#shortlist-title$/);
  await expect(
    progress.getByRole("button", { name: "All candidates 2" })
  ).toHaveAttribute("aria-pressed", "true");
  await expect(viewShortlist).toHaveCount(0);
  expect(batchKeys[1]).toBe(batchKeys[0]);
  await expect(page.getByText("This PDF could not be read.")).toBeVisible();
  await expect(page.getByText("Exceeds 10 pages.")).toBeVisible();
  await expect(letterCard.getByText("Failed", { exact: true })).toBeVisible();
  await expect(
    letterCard.getByText(fullCvInstruction, { exact: true })
  ).toBeVisible();
  await expect(letterCard.getByLabel("Choose replacement CV")).toBeVisible();
  await expect(
    letterCard.getByRole("link", { name: "Download Word report" })
  ).toHaveCount(0);

  await page.getByLabel("Replace broken.pdf").setInputFiles(file("fixed.pdf"));
  await submit.click();
  await expect(candidateCard(page, "fixed.pdf")).toBeVisible();
  await expect(notifications.getByText("1 CV uploaded.")).toBeVisible();
  await notifications
    .getByRole("button", { name: "Dismiss notification" })
    .click();
  await expect(notifications.getByText("1 CV uploaded.")).toHaveCount(0);
  await expect(page.getByText("Exceeds 10 pages.")).toBeVisible();
  expect(batchKeys[2]).not.toBe(batchKeys[1]);
  await expect(
    page.getByRole("button", { name: "Remove fixed.pdf" })
  ).toHaveCount(0);

  cv.latest_attempt.state = "retry_wait";
  cv.latest_attempt.next_attempt_at = "2026-11-20T12:00:07Z";
  await expect(
    cvCard.getByText("Waiting to retry", { exact: true })
  ).toBeVisible();
  await expect(cvCard.getByText(/Next attempt/)).toBeVisible();

  cv.latest_attempt.state = "failed";
  cv.latest_attempt.next_attempt_at = null;
  cv.latest_attempt.error_code = "model_request_over_budget";
  await expect(
    cvCard.getByText(/Upload a shorter CV and generate again/)
  ).toBeVisible();
  await expect(cvCard.getByLabel("Choose replacement CV")).toBeVisible();
});

test("a failed replacement keeps the previous report until a valid CV succeeds on the same Candidate", async ({
  page,
}) => {
  const cv = firstCandidate("candidate", "cv.pdf");
  cv.latest_attempt.state = "succeeded";
  cv.available_artifact = {
    artifact_id: "artifact-1",
    cv_revision_id: cv.latest_cv_revision_id,
    generation_number: 1,
    filename: "Alex_Example_Platform_Lead_Fabrikam.docx",
  };
  const oldFilename = cv.available_artifact.filename;
  const detail = { ...position, candidates: [cv] };
  const replacements = ["invoice.pdf", "updated-cv.pdf"];
  let savedRevisions = 1;
  const generationKeys: string[] = [];

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Consultant"));
    if (path === "/positions/pos") return respond(route, detail);
    if (path === "/candidates/candidate/cv-revisions") {
      expect(request.headers()["idempotency-key"]).toBeTruthy();
      const body = await multipart(route);
      expect([...body.keys()]).toEqual(["file"]);
      const replacement = body.get("file");
      const filename = replacements[savedRevisions - 1];
      expect(replacement).toHaveProperty("name", filename);
      savedRevisions += 1;
      cv.latest_cv_revision_id = `candidate-revision-${savedRevisions}`;
      cv.latest_cv_filename = filename;
      return respond(
        route,
        {
          candidate_id: cv.candidate_id,
          cv_revision_id: cv.latest_cv_revision_id,
        },
        201
      );
    }
    if (path === "/candidates/candidate/generations") {
      expect(request.postData()).toBeNull();
      const key = request.headers()["idempotency-key"];
      expect(key).toBeTruthy();
      generationKeys.push(key);
      cv.latest_attempt = {
        job_id: `job-${savedRevisions}`,
        generation_number: savedRevisions,
        cv_revision_id: cv.latest_cv_revision_id,
        state: "queued",
        next_attempt_at: null,
        error_code: null,
      };
      const { job_id, generation_number, cv_revision_id } = cv.latest_attempt;
      return respond(route, { job_id, generation_number, cv_revision_id }, 202);
    }
    if (path === "/candidates/candidate/report" && cv.available_artifact) {
      return route.fulfill({
        headers: {
          "Content-Type":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          "Content-Disposition": `attachment; filename="${cv.available_artifact.filename}"`,
        },
        body: "synthetic report",
      });
    }
    return route.abort();
  });

  await page.goto("/positions/pos");
  const originalCard = candidateCard(page, "cv.pdf");
  const manage = originalCard.getByText("Manage candidate", { exact: true });
  await manage.focus();
  await manage.press("Enter");
  await originalCard
    .getByLabel("Choose replacement CV")
    .setInputFiles(file("invoice.pdf"));
  const progress = page.getByRole("group", {
    name: "Filter by report progress",
  });
  await progress.getByRole("button", { name: "In progress 0" }).click();
  await expect(
    page.getByText("No candidates match this filter.")
  ).toBeVisible();
  await progress.getByRole("button", { name: "All candidates 1" }).click();
  await expect(
    originalCard.getByText("invoice.pdf", { exact: true })
  ).toBeVisible();
  await originalCard.getByRole("button", { name: "Save replacement" }).click();
  const invoiceCard = candidateCard(page, "invoice.pdf");
  await expect(
    invoiceCard.getByText(
      "Generation 1 used an earlier CV. A newer CV is saved."
    )
  ).toBeVisible();
  expect(generationKeys).toHaveLength(0);
  detail.active_template_version_id = "v2";
  await invoiceCard.getByRole("button", { name: "Generate again" }).click();
  await expect(invoiceCard.getByText("Queued", { exact: true })).toBeVisible();
  const priorReport = invoiceCard.getByRole("link", {
    name: "Download Word report",
  });
  await expect(priorReport).toBeVisible();
  await expect(
    invoiceCard.getByText(`${oldFilename} (generation 1)`)
  ).toBeVisible();

  cv.latest_attempt.state = "failed";
  cv.latest_attempt.error_code = "not_a_cv";
  await expect(invoiceCard.getByText("Failed", { exact: true })).toBeVisible();
  await expect(
    invoiceCard.getByText(fullCvInstruction, { exact: true })
  ).toBeVisible();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    priorReport.click(),
  ]);
  expect(download.suggestedFilename()).toBe(oldFilename);

  await invoiceCard
    .getByLabel("Choose replacement CV")
    .setInputFiles(file("updated-cv.pdf"));
  await invoiceCard.getByRole("button", { name: "Save replacement" }).click();
  const updatedCard = candidateCard(page, "updated-cv.pdf");
  await expect(
    updatedCard.getByText(
      "Generation 2 used an earlier CV. A newer CV is saved."
    )
  ).toBeVisible();
  expect(generationKeys).toHaveLength(1);
  await updatedCard.getByRole("button", { name: "Generate again" }).click();
  await expect(updatedCard.getByText("Queued", { exact: true })).toBeVisible();
  expect(generationKeys[1]).not.toBe(generationKeys[0]);

  cv.latest_attempt.state = "succeeded";
  cv.available_artifact = {
    artifact_id: "artifact-3",
    cv_revision_id: cv.latest_cv_revision_id,
    generation_number: 3,
    filename: "Alex_Example_Updated_Platform_Lead_Fabrikam.docx",
  };
  await expect(
    updatedCard.getByText("Report ready", { exact: true })
  ).toBeVisible();
  await expect(
    updatedCard.getByText(fullCvInstruction, { exact: true })
  ).toHaveCount(0);
  await expect(
    updatedCard.getByText(`${cv.available_artifact.filename} (generation 3)`)
  ).toBeVisible();
  await expect(page.getByRole("article")).toHaveCount(1);
});

test("a Manager reviews confirmed versions and activates newer and older versions across Positions", async ({
  context,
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
  const details = new Map<string, Position>([
    ["pos", structuredClone(position)],
    [
      "other",
      {
        ...position,
        position_id: "other",
        job_title: "Data Lead",
        candidates: [],
      },
    ],
  ]);
  let selected = false;
  await context.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Manager"));
    if (path === "/templates") return respond(route, data);
    const [, resource, resourceId, action] = path.split("/");
    const detail = details.get(resourceId);
    if (resource === "positions" && detail) {
      if (!action) {
        return respond(route, {
          ...detail,
          active_template_version_id: data.active_version_id,
        });
      }
      if (action === "candidates") {
        const body = await multipart(route);
        expect([...body.keys()]).toEqual(["files"]);
        expect(request.headers()["idempotency-key"]).toBeTruthy();
        expect(data.active_version_id).toBe(
          resourceId === "pos" ? "new" : "older"
        );
        const filename = resourceId === "pos" ? "platform.pdf" : "data.pdf";
        expect(body.get("files")).toHaveProperty("name", filename);
        const cv = firstCandidate(
          `${resourceId}-candidate`,
          filename,
          resourceId
        );
        detail.candidates.push(cv);
        return respond(
          route,
          { accepted: [acceptedFile(cv, 0)], issues: [] },
          201
        );
      }
    }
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
        confirmed_at: "2026-11-21T12:00:00Z",
        is_active: false,
      };
      data.versions.unshift(saved);
      review.review_state = "confirmed";
      review.confirmed_version_id = saved.template_version_id;
      return respond(route, saved);
    }
    if (path.endsWith("/activate")) {
      const id = path.split("/")[2];
      data.active_version_id = id;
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
  const sections = page.getByRole("navigation", { name: "Templates" });
  const activeTemplate = page.getByRole("region", { name: "Active template" });
  await expect(activeTemplate).toContainText("older-template.docx");
  await expect(sections.getByRole("link", { name: "Active" })).toHaveAttribute(
    "aria-current",
    "page"
  );
  await expect(
    page.getByRole("heading", { name: review.filename })
  ).toHaveCount(0);
  await sections.getByRole("link", { name: "Drafts" }).click();
  await expect(page).toHaveURL("/templates/drafts");
  const confirm = page.getByRole("button", { name: "Confirm template" });
  await expect(confirm).toBeDisabled();
  const saveMapping = page.getByRole("button", { name: "Save and check" });
  await page.getByRole("radio", { name: "Qualifications" }).check();
  await saveMapping.click();
  await expect(
    candidateCard(page, review.filename).getByRole("alert")
  ).toContainText("Another Manager saved");
  await expect(saveMapping).toBeDisabled();
  await page.getByRole("radio", { name: "Career summary" }).check();
  await saveMapping.click();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(candidateCard(page, review.filename)).toHaveCount(0);
  await page.getByRole("link", { name: "View version history" }).click();
  await expect(page).toHaveURL("/templates/history");
  const older = page
    .getByRole("listitem")
    .filter({ hasText: "older-template.docx" });
  const newer = page
    .getByRole("listitem")
    .filter({ hasText: "new-template.docx" });
  await expect(older.getByText("Active", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Create draft" })).toHaveCount(
    0
  );
  await expect(page.getByRole("button", { name: "Roll back" })).toHaveCount(0);
  const platform = await context.newPage();
  const engineering = await context.newPage();
  await Promise.all([
    platform.goto("/positions/pos"),
    engineering.goto("/positions/other"),
  ]);
  await platform
    .getByLabel("Add PDF files")
    .setInputFiles(file("platform.pdf"));
  await newer.getByRole("link", { name: "Review" }).click();
  await expect(page).toHaveURL("/templates/history/new");
  await expect(
    page.getByRole("button", { name: "Confirmed mapping" })
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Confirm template" })
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Delete proposal" })
  ).toHaveCount(0);
  expect(data.active_version_id).toBe("older");
  expect(data.proposals).toHaveLength(1);
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Review confirmed version" })
  ).toBeVisible();
  await page.getByRole("button", { name: "Activate" }).click();
  await page.getByRole("link", { name: "Back to version history" }).click();
  await expect(newer.getByText("Active", { exact: true })).toBeVisible();
  await platform.getByRole("button", { name: "Upload & generate" }).click();
  await expect(candidateCard(platform, "platform.pdf")).toBeVisible();

  await engineering.reload();
  await engineering.getByLabel("Add PDF files").setInputFiles(file("data.pdf"));
  await older.getByRole("button", { name: "Activate" }).click();
  await expect(older.getByText("Active", { exact: true })).toBeVisible();
  await page
    .getByRole("navigation", { name: "Workspace" })
    .getByRole("link", { name: "Templates" })
    .click();
  await expect(page).toHaveURL("/templates");
  await expect(activeTemplate).toContainText("older-template.docx");
  await engineering.getByRole("button", { name: "Upload & generate" }).click();
  await expect(candidateCard(engineering, "data.pdf")).toBeVisible();
});

test("a Consultant creates and searches Positions with keyboard focus and inline validation", async ({
  page,
}) => {
  const existing = { ...position, candidates: undefined };
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/session")) return respond(route, account("Consultant"));
    if (!path.endsWith("/positions")) return route.abort();
    if (request.method() === "GET")
      return respond(route, { positions: [existing] });
    expect(request.headers()["idempotency-key"]).toBeTruthy();
    expect(request.postDataJSON()).toEqual({
      job_title: "Design Lead",
      hiring_company: "Contoso",
    });
    return respond(
      route,
      {
        ...existing,
        position_id: "new",
        job_title: "Design Lead",
        hiring_company: "Contoso",
      },
      201
    );
  });

  await page.goto("/");
  const createButton = page.getByRole("button", { name: "New Position" });
  await expect(createButton).toBeEnabled();
  await page.keyboard.press("Tab");
  await expect(
    page.getByRole("link", { name: "Skip to content" })
  ).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();

  await createButton.focus();
  await page.keyboard.press("Enter");
  const title = page.getByLabel("Job title");
  await expect(title).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(createButton).toBeFocused();
  await page.keyboard.press("Enter");
  await title.fill("   ");
  await page.getByRole("button", { name: "Create Position" }).click();
  await expect(page.getByText("Enter a job title.")).toBeVisible();
  await expect(page.getByText("Enter a hiring company.")).toBeVisible();
  await expect(title).toBeFocused();

  await title.fill("  Design Lead ");
  await page.getByLabel("Hiring company").fill(" Contoso  ");
  await page.clock.install();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Design Lead" })).toBeVisible();
  const notifications = page.getByRole("region", { name: "Notifications" });
  const toast = notifications.getByText("Design Lead created.");
  const openShortlist = notifications.getByRole("link", {
    name: "Open shortlist",
  });
  await expect(notifications).toHaveCSS("position", "fixed");
  await expect(toast).toBeVisible();
  await expect(openShortlist).toHaveAttribute("href", "/positions/new");
  await expect(createButton).toBeFocused();
  await toast.hover();
  await page.clock.fastForward(9_000);
  await expect(toast).toBeVisible();
  await openShortlist.focus();
  await page.mouse.move(0, 0);
  await page.clock.fastForward(9_000);
  await expect(toast).toBeVisible();
  await page
    .getByRole("searchbox", { name: "Search Positions" })
    .fill("contoso");
  await page.clock.fastForward(9_000);
  await expect(toast).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Design Lead" })).toBeVisible();
  await expect(page).toHaveURL(/q=contoso(?:#main-content)?$/);
  await expect(page.getByRole("link", { name: "Platform Lead" })).toHaveCount(
    0
  );
  await expect(
    page.getByText("1 of 2 positions", { exact: true })
  ).toBeVisible();
});

test("a Manager can drop CVs and must confirm Candidate removal", async ({
  page,
}) => {
  const cv = firstCandidate("candidate", "queued.pdf");
  const detail = { ...position, candidates: [cv] };
  let deletionCount = 0;
  page.on("dialog", (dialog) => {
    throw new Error(`Unexpected browser dialog: ${dialog.type()}`);
  });
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/session")) return respond(route, account("Manager"));
    if (path.endsWith("/positions/pos")) return respond(route, detail);
    if (
      path.endsWith("/candidates/candidate") &&
      request.method() === "DELETE"
    ) {
      deletionCount += 1;
      if (deletionCount === 1)
        return respond(
          route,
          { code: "internal_error", message: "Try deleting again." },
          500
        );
      detail.candidates = [];
      return route.fulfill({ status: 204 });
    }
    return route.abort();
  });
  await page.goto("/positions/pos");
  await expect(page.getByRole("heading", { name: "Upload CVs" })).toBeVisible();
  const dropZone = page.locator(".drop-zone");
  const transfer = await page.evaluateHandle(() => {
    const data = new DataTransfer();
    data.items.add(
      new File(["synthetic fixture"], "drop.pdf", { type: "application/pdf" })
    );
    return data;
  });
  await dropZone.dispatchEvent("dragenter", { dataTransfer: transfer });
  await expect(dropZone).toHaveClass(/dragging/);
  await dropZone.dispatchEvent("drop", { dataTransfer: transfer });
  await transfer.dispose();
  await expect(
    page.getByRole("button", { name: "Upload & generate" })
  ).toBeEnabled();
  await expect(
    page.getByRole("strong").filter({ hasText: /^drop\.pdf$/ })
  ).toBeVisible();
  await page.getByRole("button", { name: "Remove drop.pdf" }).click();

  const card = candidateCard(page, "queued.pdf");
  await card.getByText("Manage candidate", { exact: true }).click();
  const remove = card.getByRole("button", {
    name: "Delete candidate",
    exact: true,
  });
  const confirmation = page.getByRole("dialog", { name: "Delete candidate?" });
  await remove.click();
  await expect(
    confirmation.getByRole("button", { name: "Keep candidate" })
  ).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(confirmation).toBeHidden();
  await expect(remove).toBeFocused();
  await expect(card).toBeVisible();
  expect(deletionCount).toBe(0);
  await remove.click();
  const confirm = confirmation.getByRole("button", {
    name: "Delete candidate",
  });
  await confirm.click();
  await expect(confirmation.getByRole("alert")).toHaveText(
    "Try deleting again."
  );
  await confirm.click();
  await expect(page.getByText(/The shortlist is empty/)).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Candidate shortlist" })
  ).toBeFocused();
  expect(deletionCount).toBe(2);
});

test("a Manager confirms position deletion and proposal cancellation in the portal", async ({
  page,
}) => {
  const review: Proposal = {
    proposal_id: "draft",
    filename: "draft.docx",
    revision: 1,
    analysis_job_id: "job",
    analysis_state: "failed",
    next_attempt_at: null,
    error_code: "template_analysis_failed",
    review_state: "pending",
    confirmed_version_id: null,
    mapping: null,
    issues: [],
  };
  const writes: string[] = [];
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Manager"));
    if (path === "/positions") return respond(route, { positions: [] });
    if (path === "/positions/pos" && request.method() === "GET")
      return respond(route, position);
    if (path === "/templates")
      return respond(route, {
        active_version_id: null,
        versions: [],
        proposals: [review],
      });
    if (path === "/positions/pos" && request.method() === "DELETE") {
      writes.push("delete position");
      return route.fulfill({ status: 204 });
    }
    if (path === "/templates/draft/cancel" && request.method() === "POST") {
      writes.push("cancel proposal");
      review.review_state = "canceled";
      review.analysis_state = null;
      review.error_code = null;
      return route.fulfill({ status: 204 });
    }
    return route.abort();
  });

  await page.goto("/positions/pos");
  await page.getByRole("button", { name: "Delete position" }).click();
  const deletion = page.getByRole("dialog", { name: "Delete position?" });
  await deletion.getByRole("button", { name: "Keep position" }).click();
  await expect(deletion).toBeHidden();
  expect(writes).toEqual([]);
  await page.getByRole("button", { name: "Delete position" }).click();
  await deletion.getByRole("button", { name: "Delete position" }).click();
  await expect(page).toHaveURL("/");

  await page.getByRole("link", { name: "Templates" }).click();
  await page.getByRole("link", { name: "Drafts" }).click();
  await expect(
    page.getByText(/Upload a new copy to start another analysis/)
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Retry analysis" })
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Cancel proposal" }).click();
  const cancellation = page.getByRole("dialog", { name: "Cancel proposal?" });
  await cancellation.getByRole("button", { name: "Keep proposal" }).click();
  await expect(cancellation).toBeHidden();
  expect(writes).toEqual(["delete position"]);
  await page.getByRole("button", { name: "Cancel proposal" }).click();
  await cancellation.getByRole("button", { name: "Cancel proposal" }).click();
  await expect(page.getByText("Canceled", { exact: true })).toBeVisible();
  expect(writes).toEqual(["delete position", "cancel proposal"]);
});

test("local sign-in and sign-out use the existing session route", async ({
  page,
}) => {
  let signedIn = false;
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/positions")) return respond(route, { positions: [] });
    if (!path.endsWith("/session")) return route.abort();
    if (route.request().method() === "POST") signedIn = true;
    if (route.request().method() === "DELETE") {
      signedIn = false;
      return route.fulfill({ status: 204 });
    }
    return signedIn
      ? respond(route, account("Consultant"))
      : respond(
          route,
          { code: "unauthorized", message: "Sign in to continue." },
          401
        );
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(
    "Enter your username."
  );
  await expect(page.getByLabel("Username")).toBeFocused();
  await page.getByLabel("Username").fill("synthetic.account");
  await page.getByLabel("Password").fill("synthetic-test-input");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText(/No positions yet/)).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
});

test("a Manager recovers the same proposal, corrects its nested fields, and previews before confirming", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });

  const review: Proposal = {
    proposal_id: "saved-proposal",
    filename: "recovery.docx",
    revision: 0,
    analysis_job_id: "original-analysis",
    analysis_state: "failed",
    next_attempt_at: null,
    error_code: "template_schema_extra",
    review_state: "pending",
    confirmed_version_id: null,
    mapping: null,
    issues: [],
    can_retry_analysis: true,
    editable_targets: [],
  };
  const data: TemplateList = {
    proposals: [review],
    active_version_id: "active",
    versions: [
      {
        template_version_id: "active",
        proposal_id: "older",
        filename: "active.docx",
        confirmed_at: created,
        is_active: true,
      },
    ],
  };
  const kept: ReviewField = {
    field_id: "title",
    label: "Role title",
    description: "The candidate's role title.",
    source: { kind: "cv" },
    target_context: "Role title row",
    can_remove_line: false,
  };
  const corrected = {
    ...kept,
    field_id: "scope",
    label: "Role scope",
    description: "The candidate's responsibility.",
  };
  const scopeContext = "Role details table — Responsibilities and scope";
  const longContext = `Other role wording ${"UnbrokenLabel".repeat(12)}`;
  const writes: string[] = [];
  let retryRequests = 0;
  let recoveryAttempts = 0;
  let previewRequests = 0;
  const correctionRequest = "Use the other Word location for Role scope.";
  let releaseResponse: (() => void) | undefined;
  const waitToLoseResponse = new Promise<void>((resolve) => {
    releaseResponse = resolve;
  });
  const resource = "/templates/saved-proposal";

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (path === "/session") return respond(route, account("Manager"));
    if (path === "/templates" && request.method() === "GET")
      return respond(route, data);
    if (path === resource + "/retry-analysis") {
      expect(request.method()).toBe("POST");
      expect(request.postDataJSON()).toEqual({ expected_revision: 0 });
      retryRequests++;
      if (retryRequests === 1) {
        recoveryAttempts++;
        review.analysis_state = "queued";
        review.analysis_job_id = "recovery-analysis";
        review.can_retry_analysis = false;
        review.error_code = null;
        await waitToLoseResponse;
        return route.abort();
      }
      return respond(route, review, 202);
    }
    if (path === resource + "/corrections") {
      expect(request.method()).toBe("POST");
      expect(request.postDataJSON()).toEqual({
        expected_revision: 2,
        instruction: correctionRequest,
      });
      return respond(
        route,
        {
          job_id: "suggestion",
          revision: 2,
          state: "queued",
          suggestion: null,
          error_code: null,
        },
        202
      );
    }
    if (path === resource + "/corrections/suggestion") {
      return respond(route, {
        job_id: "suggestion",
        revision: 2,
        state: "succeeded",
        suggestion: {
          operation: {
            kind: "location",
            field_id: "scope",
            choice_id: "scope-alternative",
          },
          context: longContext,
          paragraph_id: "field-scope",
        },
        error_code: null,
      });
    }
    if (path === resource + "/mapping") {
      expect(request.method()).toBe("PATCH");
      const resolvingBlocker = review.revision === 1;
      expect(request.postDataJSON()).toEqual({
        expected_revision: review.revision,
        field_id: "scope",
        choice_id: resolvingBlocker ? "scope-correct" : "scope-alternative",
      });
      expect(kept.target_context).toBe("Role title row");
      writes.push("mapping");
      corrected.target_context = resolvingBlocker ? scopeContext : longContext;
      review.revision++;
      review.issues = [];
      review.editable_targets = [
        {
          field_id: "scope",
          choices: [{ id: "scope-alternative", context: longContext }],
        },
      ];
      return respond(route, review);
    }
    if (path === resource + "/preview") {
      expect(request.method()).toBe("POST");
      expect(request.postDataJSON()).toEqual({
        expected_revision: review.revision,
      });
      previewRequests++;
      if (previewRequests === 1) {
        review.revision++;
        return respond(
          route,
          {
            code: "template_proposal_changed",
            message: "Reload the current template review.",
            current_revision: review.revision,
          },
          409
        );
      }
      return route.fulfill({
        contentType:
          "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers: {
          "Content-Disposition":
            "attachment; filename=\"Fabrikam_Template_Preview.docx\"; filename*=UTF-8''Fabrikam_%C3%89chantillon.docx",
        },
        body: Buffer.from("synthetic preview bytes"),
      });
    }
    if (path === resource + "/confirm") {
      expect(request.method()).toBe("POST");
      expect(request.postDataJSON()).toEqual({ expected_revision: 4 });
      writes.push("confirm");
      const confirmed = {
        template_version_id: "recovered-version",
        proposal_id: review.proposal_id,
        filename: review.filename,
        confirmed_at: created,
        is_active: false,
      };
      review.confirmed_version_id = confirmed.template_version_id;
      review.review_state = "confirmed";
      data.versions.unshift(confirmed);
      return respond(route, confirmed);
    }
    if (path === "/templates/recovered-version/activate") {
      expect(request.method()).toBe("POST");
      writes.push("activate");
      data.active_version_id = "recovered-version";
      data.versions.forEach((item) => {
        item.is_active = item.template_version_id === data.active_version_id;
      });
      return respond(route, data.versions[0]);
    }
    return route.abort();
  });

  await page.goto("/templates/drafts");
  const card = candidateCard(page, review.filename);
  const title = card.getByRole("heading", { name: review.filename });
  const retry = card.getByRole("button", { name: "Retry analysis" });
  const preview = card.getByRole("button", {
    name: "Preview sample Word report",
  });
  const confirm = card.getByRole("button", { name: "Confirm template" });
  await expect(
    card.getByText(/unexpected property.*template_schema_extra/)
  ).toBeVisible();
  await expect(retry).toBeEnabled();
  await retry.evaluate((button) => {
    if (!(button instanceof HTMLButtonElement))
      throw new Error("Expected a button.");
    button.click();
    button.click();
  });
  await expect(card.getByText("Requesting analysis retry…")).toBeVisible();
  await expect(retry).toBeDisabled();
  await expect(title).toBeFocused();
  await expect.poll(() => retryRequests).toBe(1);
  releaseResponse?.();
  await expect(card.getByRole("alert")).toContainText("Check your connection");
  await retry.click();
  await expect(card.getByText("Queued", { exact: true })).toBeVisible();
  await expect(retry).toHaveCount(0);
  expect(retryRequests).toBe(2);
  expect(recoveryAttempts).toBe(1);

  review.analysis_state = "retry_wait";
  review.next_attempt_at = created;
  await expect(
    card.getByText("Waiting to retry", { exact: true })
  ).toBeVisible();
  await expect(card.getByText(/Next attempt/)).toBeVisible();

  review.analysis_state = "succeeded";
  review.next_attempt_at = null;
  review.review_state = "reviewable";
  review.revision = 1;
  review.mapping = {
    fields: [],
    groups: [
      {
        group_id: "experience",
        context: "Experience sections",
        fields: [],
        groups: [
          {
            group_id: "roles",
            context: "Role details",
            fields: [kept, corrected],
            groups: [],
          },
        ],
      },
    ],
    protected_regions: [
      { kind: "comments", context: "Authored comments stay in the report." },
    ],
    candidate_name_field_id: null,
  };
  review.issues = [
    {
      code: "unmapped_optional",
      message: "An optional line may be removed.",
      field_id: null,
      group_id: null,
      location: null,
      severity: "warning",
      choices: [],
    },
    {
      code: "overlapping_targets",
      message: "Role title and Role scope share the Role title row.",
      field_id: "scope",
      group_id: "roles",
      location: "Role title row",
      severity: "blocking",
      choices: [],
    },
  ];
  review.editable_targets = [
    {
      field_id: "scope",
      choices: [
        { id: "scope-correct", context: scopeContext },
        { id: "scope-alternative", context: longContext },
      ],
    },
  ];

  await expect(
    card.getByText("Experience sections › Role details", { exact: true })
  ).toBeVisible();
  await expect(
    card.getByText("Role title and Role scope share the Role title row.")
  ).toBeVisible();
  await expect(
    card.getByText("Blocks confirmation · Role scope")
  ).toBeVisible();
  await expect(card.locator(".issues .notice").first()).toContainText(
    "Blocks confirmation"
  );
  await expect(card.getByText("An optional line may be removed.")).toHaveCount(
    0
  );
  await expect(card.getByText("Repeats for each entry")).toHaveCount(2);
  await expect(
    card.getByRole("button", { name: "Move Role scope", exact: true })
  ).toHaveCount(0);
  await expect(preview).toBeDisabled();
  await expect(confirm).toBeDisabled();
  await card.getByRole("radio", { name: scopeContext }).check();
  await expect(
    page.locator("html").evaluate((html) => html.scrollWidth)
  ).resolves.toBe(375);
  const save = card.getByRole("button", { name: "Save and check" });
  await page.clock.install();
  await save.focus();
  await page.keyboard.press("Enter");
  await expect(title).toBeFocused();
  const savedToast = page
    .getByRole("region", { name: "Notifications" })
    .getByText("Mapping correction saved and checked.");
  await expect(savedToast).toBeVisible();
  await page.clock.fastForward(5_001);
  await expect(savedToast).toHaveCount(0);
  await expect(preview).toBeEnabled();
  expect(writes).toEqual(["mapping"]);

  await page.reload();
  await expect(card.getByText("Ready for review")).toBeVisible();
  await card.getByText("Experience sections", { exact: true }).click();
  await card.getByText("Role details", { exact: true }).click();
  await expect(card.getByText("Role title row", { exact: true })).toBeVisible();
  await expect(card.getByText(scopeContext, { exact: true })).toBeVisible();
  await card.getByLabel("Describe a correction").fill(correctionRequest);
  await card.getByRole("button", { name: "Suggest correction" }).click();
  await expect(
    card.getByRole("heading", { name: "Suggested change to Role scope" })
  ).toBeVisible();
  expect(writes).toEqual(["mapping"]);
  await card.getByRole("button", { name: "Apply correction" }).click();
  await expect(
    card.locator("dd.word-context").filter({ hasText: longContext })
  ).toBeVisible();
  await expect(card.getByText("Role title row", { exact: true })).toBeVisible();
  await expect(
    card.getByText("Authored comments stay in the report.")
  ).toBeVisible();

  await preview.click();
  await expect(card.getByRole("alert")).toContainText("Another Manager saved");
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    preview.click(),
  ]);
  expect(download.suggestedFilename()).toBe("Fabrikam_Échantillon.docx");
  expect(await readFile(await download.path(), "utf8")).toBe(
    "synthetic preview bytes"
  );
  await expect(card.getByRole("alert")).toHaveCount(0);
  expect(writes).toEqual(["mapping", "mapping"]);

  await confirm.click();
  await expect(card).toHaveCount(0);
  await page.getByRole("link", { name: "View version history" }).click();
  const versions = page.getByRole("region", { name: "Version history" });
  const existing = versions
    .getByRole("listitem")
    .filter({ hasText: "active.docx" });
  const recovered = versions
    .getByRole("listitem")
    .filter({ hasText: review.filename });
  await expect(existing.getByText("Active", { exact: true })).toBeVisible();
  expect(writes).toEqual(["mapping", "mapping", "confirm"]);
  await recovered.getByRole("button", { name: "Activate" }).click();
  await expect(recovered.getByText("Active", { exact: true })).toBeVisible();
  expect(writes).toEqual(["mapping", "mapping", "confirm", "activate"]);
});

test("a Manager can preserve an ambiguous Word sample", async ({ page }) => {
  const mapping: NonNullable<Proposal["mapping"]> = {
    fields: [
      {
        field_id: "sector",
        label: "Sector",
        description: "Industry",
        source: { kind: "cv" },
        target_context: null,
        can_remove_line: false,
      },
    ],
    groups: [],
    protected_regions: [],
    candidate_name_field_id: null,
  };
  const review: Proposal = {
    proposal_id: "sample-review",
    filename: "sample.docx",
    revision: 1,
    analysis_job_id: "analysis",
    analysis_state: "succeeded",
    next_attempt_at: null,
    error_code: null,
    review_state: "reviewable",
    confirmed_version_id: null,
    mapping,
    issues: [
      {
        code: "fixed_or_editable",
        message:
          "Choose whether this sample stays as written in Word or receives a value.",
        severity: "blocking",
        field_id: "sector",
        group_id: null,
        location: "About the company",
        choices: [],
      },
    ],
    editable_targets: [
      {
        field_id: "sector",
        choices: [
          { id: "sector-slot", context: "About the company" },
          { id: "keep-fixed", context: "Keep the original Word text" },
        ],
      },
    ],
  };
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/session") return respond(route, account("Manager"));
    if (path === "/api/v1/templates")
      return respond(route, {
        proposals: [review],
        versions: [],
        active_version_id: null,
      });
    if (path.endsWith("/mapping") && request.method() === "PATCH") {
      expect(request.postDataJSON()).toEqual({
        expected_revision: 1,
        field_id: "sector",
        choice_id: "keep-fixed",
      });
      review.revision++;
      review.issues = [];
      review.editable_targets = [];
      mapping.fields = [];
      mapping.protected_regions = [
        { kind: "fixed_text", context: "Authored wording" },
      ];
      return respond(route, review);
    }
    return route.abort();
  });
  await page.goto("/templates/drafts");
  const decision = page.getByRole("group", {
    name: "How should Word use this text?",
  });
  await expect(
    decision.getByRole("radio", { name: "Fill this value · About the company" })
  ).toBeVisible();
  await decision
    .getByRole("radio", { name: "Keep the original Word text" })
    .check();
  await decision.getByRole("button", { name: "Save and check" }).click();
  await expect(page.getByText("Authored wording")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Confirm template" })
  ).toBeEnabled();
});

test("the Templates route does not expose Manager actions to a Consultant", async ({
  page,
}) => {
  const templateRequests: string[] = [];
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/session")
      return respond(route, account("Consultant"));
    templateRequests.push(path);
    return route.abort();
  });
  for (const path of [
    "/templates",
    "/templates/drafts",
    "/templates/history",
    "/templates/history/older",
  ]) {
    await page.goto(path);
    await expect(
      page.getByText("A Manager account is required to manage templates.")
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Templates" })).toHaveCount(0);
  }
  for (const action of [
    "Retry analysis",
    "Save and check",
    "Preview sample Word report",
    "Confirm template",
    "Activate",
  ]) {
    await expect(
      page.getByRole("button", { name: action, exact: true })
    ).toHaveCount(0);
  }
  expect(templateRequests).toEqual([]);
});
