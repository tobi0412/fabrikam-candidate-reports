import { expect, test } from "@playwright/test";

test("a Manager adds, edits and removes fields against saved Word", async ({
  page,
}, testInfo) => {
  test.skip(
    process.env.FIELD_EDITOR_E2E !== "1",
    "Needs the isolated field editor fixture."
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/templates/drafts");
  await page.getByLabel("Username").fill("editor-manager");
  await page.getByLabel("Password").fill("synthetic-field-editor-password");
  await page.getByRole("button", { name: "Sign in" }).click();

  const card = page.getByRole("article").filter({
    has: page.getByRole("heading", { name: "Synthetic field editor.docx" }),
  });
  const notifications = page.getByRole("region", { name: "Notifications" });
  const dialog = page.getByRole("dialog");
  const section = dialog.getByLabel("Belongs to section");
  const location = dialog.getByLabel("Word location");
  const save = dialog.getByRole("button", { name: "Save field" });
  const documentPane = card.getByRole("complementary", {
    name: "Word document",
  });
  const wordPage = documentPane.getByRole("region", { name: "Word page" });
  const editorPage = dialog.getByRole("region", { name: "Word page" });
  const candidateDetails = card.getByRole("region", {
    name: "Candidate Details",
  });
  await expect(
    candidateDetails.getByRole("button", {
      name: "Move Candidate name",
      exact: true,
    })
  ).toHaveCount(0);
  await expect(wordPage).toContainText("Sample Job title");
  await expect(wordPage).toContainText("Candidate: Sample Candidate name");
  await expect(wordPage.locator("img")).toHaveAttribute("width", "540");
  await expect(wordPage.locator("img")).toHaveAttribute("height", "756");
  const pageImage = wordPage.locator("img");
  await expect
    .poll(() =>
      pageImage.evaluate(
        (element) =>
          element instanceof HTMLImageElement &&
          element.complete &&
          element.naturalWidth > 0
      )
    )
    .toBeTruthy();
  await documentPane
    .getByRole("button", { name: "Original", exact: true })
    .click();
  await expect(wordPage).toContainText("Candidate: [NAME]");
  await expect(wordPage).toContainText("SYNTHETIC TALENT STUDIO");
  await expect(wordPage).toContainText("Fabrikam template layout fixture");
  await documentPane.screenshot({
    path: testInfo.outputPath("word-original-page-one.png"),
  });
  await documentPane.getByRole("button", { name: "Next", exact: true }).click();
  await expect(wordPage).toContainText("Keep the authored assessment.");
  await expect(wordPage).toContainText("SYNTHETIC TALENT STUDIO");
  await documentPane.screenshot({
    path: testInfo.outputPath("word-original-page-two.png"),
  });
  await documentPane.getByRole("button", { name: "Saved draft" }).click();
  await documentPane.getByRole("button", { name: "Hide" }).click();
  await card
    .getByRole("button", { name: "Show in document: Candidate name" })
    .click();
  await expect(
    candidateDetails.getByRole("button", {
      name: "Show in document: Candidate name",
    })
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    documentPane.getByText("Candidate name on page 1")
  ).toBeVisible();
  await documentPane
    .getByRole("button", { name: "Original", exact: true })
    .click();
  await expect(wordPage).toContainText("Candidate: [NAME]");
  await expect(
    documentPane.getByText("Candidate name on page 1")
  ).toBeVisible();
  await documentPane.getByRole("button", { name: "Saved draft" }).click();
  await expect(card.getByText(/its label stays in Word/)).toHaveCount(0);
  const career = card.getByRole("region", { name: /Career history/ });
  await expect(career.getByText("Repeats for each entry")).toBeVisible();
  await career.getByRole("button", { name: "Edit field Job title" }).click();
  await expect(
    dialog.getByRole("heading", { name: "Edit Job title" })
  ).toBeFocused();
  await expect(section).toHaveCount(0);
  await expect(location).toHaveCount(0);
  await expect(save).toBeInViewport();
  await expect(editorPage).toContainText("Sample Job title");
  await dialog.getByRole("button", { name: "Close dialog" }).click();

  await page.setViewportSize({ width: 390, height: 844 });
  await career.scrollIntoViewIfNeeded();
  await page.screenshot({
    path: testInfo.outputPath("field-outline-mobile.png"),
  });
  await career.getByRole("button", { name: /Add field to/ }).click();
  await expect(section).toHaveCount(0);
  await expect(location).toBeEnabled();
  await dialog.getByRole("button", { name: "Cancel" }).click();

  const [preview] = await Promise.all([
    page.waitForEvent("download"),
    card.getByRole("button", { name: "Preview sample Word report" }).click(),
  ]);
  await preview.saveAs(testInfo.outputPath("two-job-preview.docx"));
  await card
    .getByRole("button", {
      name: "Add field to Candidate Details",
      exact: true,
    })
    .click();
  await location.selectOption({ index: 1 });
  await expect(
    dialog.getByText("Candidate Details / Recruiter note on page 1")
  ).toBeVisible();
  await expect(editorPage).toContainText(
    "Recruiter note: Sample New field (verified)"
  );
  await expect(dialog.getByRole("blockquote")).toHaveText(
    "Recruiter note: [NOTE] (verified)"
  );
  const fieldName = dialog.getByLabel("Field name");
  let finishStale = () => {};
  const staleFinished = new Promise<void>((resolve) => {
    finishStale = resolve;
  });
  await page.route("**/document-view", async (route) => {
    const body: unknown = route.request().postDataJSON();
    if (JSON.stringify(body).includes("Superseded value")) {
      try {
        const response = await route.fetch();
        await new Promise((resolve) => setTimeout(resolve, 1400));
        await route.fulfill({ response });
      } catch {
        // A canceled browser request can close the intercepted route.
      } finally {
        finishStale();
      }
    } else {
      await route.continue();
    }
  });
  const started = page.waitForRequest(
    (request) =>
      request.url().endsWith("/document-view") &&
      (request.postData()?.includes("Superseded value") ?? false)
  );
  await fieldName.fill("Superseded value");
  await started;
  const previewStart = Date.now();
  await fieldName.fill("Latest value");
  await expect(editorPage).toContainText(
    "Recruiter note: Sample Latest value (verified)"
  );
  const previewMs = Date.now() - previewStart;
  testInfo.annotations.push({
    type: "edit-to-render-ms",
    description: String(previewMs),
  });
  await staleFinished;
  await expect(editorPage).toContainText(
    "Recruiter note: Sample Latest value (verified)"
  );
  await dialog.screenshot({
    path: testInfo.outputPath("word-unsaved-mobile.png"),
  });
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(wordPage).toContainText("Recruiter note: [NOTE] (verified)");
  await page.unroute("**/document-view");

  await card
    .getByRole("button", {
      name: "Add field to Candidate Details",
      exact: true,
    })
    .click();
  await location.selectOption({ index: 1 });
  await fieldName.fill("Recruiter note");
  await dialog.getByLabel("What to extract").fill("Find the recruiter note");
  await dialog.getByRole("button", { name: "Add field", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(wordPage).toContainText(
    "Recruiter note: Sample Recruiter note (verified)"
  );
  await candidateDetails
    .getByRole("button", { name: "Edit field Recruiter note" })
    .click();
  await expect(section).toHaveCount(0);
  await expect(save).toBeEnabled();
  await expect(save).toBeInViewport();
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeInViewport();

  const resource = "/api/v1/templates/legacy-field-draft";
  const current = await page.request.get(resource);
  expect(current.ok()).toBeTruthy();
  const saved = await current.json();
  const added = saved.mapping.fields.find(
    (field: { label: string }) => field.label === "Recruiter note"
  );
  const origin = { origin: new URL(page.url()).origin };
  const choices = await page.request.post(resource + "/field-editor", {
    headers: origin,
    data: { expected_revision: saved.revision, field_id: added.field_id },
  });
  expect(choices.ok()).toBeTruthy();
  const currentChoice = (await choices.json()).current_choice_id;
  const concurrent = await page.request.patch(resource + "/fields", {
    headers: origin,
    data: {
      expected_revision: saved.revision,
      change: {
        kind: "edit",
        field_id: added.field_id,
        label: "Recruiter note",
        description: "Find the note verbatim",
        source: { kind: "cv" },
        group_id: null,
        choice_id: currentChoice,
      },
    },
  });
  expect(concurrent.ok()).toBeTruthy();
  await dialog.getByLabel("Field name").fill("Hiring diary");
  await dialog
    .getByLabel("Source")
    .selectOption({ label: "Position hiring company" });
  await save.click();
  await expect(dialog.getByRole("alert")).toHaveText(
    "Another Manager saved this draft. Reload it before continuing."
  );
  await page.screenshot({
    path: testInfo.outputPath("field-editor-390-conflict.png"),
  });
  await dialog.getByRole("button", { name: "Reload draft" }).click();
  await expect(dialog.getByLabel("What to extract")).toHaveValue(
    "Find the note verbatim"
  );
  await dialog.getByLabel("Field name").fill("Hiring diary");
  await dialog
    .getByLabel("Source")
    .selectOption({ label: "Position hiring company" });
  await save.click();
  await expect(card.getByText("From Position hiring company")).toBeVisible();

  const remove = card.getByRole("button", {
    name: "Remove Hiring diary",
    exact: true,
  });
  await remove.click();
  await expect(
    dialog.getByRole("heading", { name: "Remove Hiring diary?" })
  ).toBeFocused();
  await expect(dialog.getByRole("blockquote")).toHaveText(
    "Recruiter note:  (verified)"
  );
  await expect(editorPage).toContainText(/Recruiter note:\s+\(verified\)/);
  await expect(dialog.getByText("Hiring diary on page 1")).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("field-editor-390-removal.png"),
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.screenshot({
    path: testInfo.outputPath("field-editor-1440-removal.png"),
  });
  await dialog.getByRole("button", { name: "Keep field" }).click();
  await expect(remove).toBeFocused();
  await remove.click();
  await dialog
    .getByRole("button", { name: "Remove field", exact: true })
    .click();
  await expect(notifications.getByText("Hiring diary removed.")).toBeVisible();
  await page.reload();
  await expect(
    card.getByRole("button", { name: "Edit field Hiring diary" })
  ).toHaveCount(0);
  const [removedPreview] = await Promise.all([
    page.waitForEvent("download"),
    card.getByRole("button", { name: "Preview sample Word report" }).click(),
  ]);
  await removedPreview.saveAs(
    testInfo.outputPath("removed-field-preview.docx")
  );

  await card.getByRole("button", { name: "Confirm template" }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("link", { name: "View version history" }).click();
  const history = page.getByRole("region", { name: "Version history" });
  await history.getByRole("button", { name: "Activate" }).click();
  await expect(history.getByText("Active", { exact: true })).toBeVisible();
  await history.getByRole("link", { name: "Review", exact: true }).click();
  await expect(wordPage).toContainText("Fabrikam template layout fixture");
  await expect(
    card.getByRole("button", { name: "Confirmed mapping" })
  ).toBeVisible();
  await expect(
    card.getByRole("button", { name: "Delete proposal" })
  ).toHaveCount(0);
  await expect(card.getByRole("button", { name: /^Edit field/ })).toHaveCount(
    0
  );
  await page.getByRole("link", { name: "Drafts", exact: true }).click();
  const confirmedVersion = page.getByRole("combobox", {
    name: "Confirmed version",
  });
  await confirmedVersion.selectOption({ index: 1 });
  await page.getByRole("button", { name: "Create draft" }).click();
  await expect(
    notifications.getByText("Draft created from the saved Word template.")
  ).toBeVisible();
  await expect(
    card.getByRole("button", {
      name: "Add field to Once in the report",
      exact: true,
    })
  ).toBeVisible();
  await page
    .getByRole("link", { name: "Version history", exact: true })
    .click();
  await expect(history.getByText("Active", { exact: true })).toBeVisible();
  await expect(history.getByRole("listitem")).toHaveCount(1);
});
