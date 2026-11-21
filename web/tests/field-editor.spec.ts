import { expect, test } from "@playwright/test";

test("a Manager moves, adds, edits and removes fields against saved Word", async ({
  page,
}, testInfo) => {
  test.skip(
    process.env.FIELD_EDITOR_E2E !== "1",
    "Needs the isolated field editor fixture."
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/templates");
  await page.getByLabel("Username").fill("editor-manager");
  await page.getByLabel("Password").fill("synthetic-field-editor-password");
  await page.getByRole("button", { name: "Sign in" }).click();

  const card = page.getByRole("article").filter({
    has: page.getByRole("heading", { name: "Synthetic field editor.docx" }),
  });
  const dialog = page.getByRole("dialog");
  const section = dialog.getByLabel("Belongs to section");
  const location = dialog.getByLabel("Word location");
  const save = dialog.getByRole("button", { name: "Save field" });
  const blocker = card
    .locator(".issues")
    .getByRole("button", { name: "Edit field Job title" });
  const documentPane = card.getByRole("complementary", {
    name: "Saved Word document",
  });
  const documentFrame = documentPane.frameLocator("iframe");
  await expect(documentFrame.getByRole("table")).toContainText("[ROLE]");
  await documentPane.getByRole("button", { name: "Hide" }).click();
  await card
    .getByRole("button", { name: "Show in document: Candidate name" })
    .click();
  await expect(documentFrame.locator("[data-active]")).toHaveText(
    "Candidate: [NAME]"
  );
  await expect(card.getByText(/its label stays in Word/)).toBeVisible();
  await blocker.click();
  await expect(
    dialog.getByRole("heading", { name: "Edit Job title" })
  ).toBeFocused();
  await expect(section).toBeEnabled();
  await expect(
    dialog.frameLocator("iframe").locator("[data-active]")
  ).toHaveText("[ROLE]");
  await section.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(section).toBeFocused();
  await expect(section).toHaveValue("");
  await expect(location).toBeDisabled();
  await expect(
    dialog.getByText("No eligible Word locations in this section.", {
      exact: false,
    })
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("field-editor-1440-wrong-scope.png"),
  });
  await dialog.getByRole("button", { name: "Cancel" }).click();
  const draftSection = card.locator('[data-field-section="career_history"]');
  const grip = card.getByRole("button", {
    name: "Move Job title",
    exact: true,
  });
  await grip.focus();
  await page.keyboard.press("Enter");
  await expect(
    dialog.getByRole("heading", { name: "Move Job title" })
  ).toBeVisible();
  await section.selectOption("career_history");
  await expect(location).toBeEnabled();
  await expect(dialog.getByRole("blockquote")).toHaveText("[ROLE]");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await card.locator(".field-outline").scrollIntoViewIfNeeded();
  await page.screenshot({
    path: testInfo.outputPath("field-outline-desktop.png"),
  });
  const dropHeader = draftSection.locator(":scope > header");
  const protectedGrip = card.getByRole("button", {
    name: "Move Candidate name",
    exact: true,
  });
  await protectedGrip.dragTo(dropHeader);
  await expect(card.getByRole("alert")).toContainText(
    "Candidate name cannot move"
  );
  await expect(protectedGrip).toBeEnabled();

  // Exercise an ambiguous drop without changing the persisted template fixture.
  await page.route(
    "**/templates/legacy-field-draft/field-editor",
    async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      const group = body.sections.find(
        (entry: { group_id: string | null }) =>
          entry.group_id === "career_history"
      );
      group.choices.push({
        ...group.choices[0],
        id: "second-synthetic-location",
        context: "Second Word row",
      });
      await route.fulfill({ response, json: body });
    }
  );
  await grip.dragTo(dropHeader);
  await expect(
    dialog.getByRole("heading", { name: "Move Job title" })
  ).toBeVisible();
  await expect(section).toHaveValue("career_history");
  await expect(location).toHaveValue("");
  await expect(
    dialog.getByRole("button", { name: "Move field" })
  ).toBeDisabled();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(grip).toBeVisible();
  await page.unroute("**/templates/legacy-field-draft/field-editor");
  await grip.dragTo(draftSection.locator(":scope > header"));
  await expect(
    draftSection.getByRole("button", { name: "Move Job title", exact: true })
  ).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await draftSection.scrollIntoViewIfNeeded();
  await page.screenshot({
    path: testInfo.outputPath("field-outline-mobile.png"),
  });
  await draftSection.getByRole("button", { name: /Add field to/ }).click();
  await expect(section).toHaveValue("career_history");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await page.reload();

  const [preview] = await Promise.all([
    page.waitForEvent("download"),
    card.getByRole("button", { name: "Preview sample Word report" }).click(),
  ]);
  await preview.saveAs(testInfo.outputPath("two-job-preview.docx"));
  await card
    .getByRole("button", {
      name: "Add field to Once in the report",
      exact: true,
    })
    .click();
  await location.selectOption({ index: 1 });
  await expect(
    dialog.frameLocator("iframe").locator("[data-active]")
  ).toHaveText("Recruiter note: [NOTE] (verified)");
  await expect(dialog.getByRole("blockquote")).toHaveText(
    "Recruiter note: [NOTE] (verified)"
  );
  await dialog.getByLabel("Field name").fill("Recruiter note");
  await dialog.getByLabel("What to extract").fill("Find the recruiter note");
  await dialog.getByRole("button", { name: "Add field", exact: true }).click();
  await card.getByRole("button", { name: "Edit field Recruiter note" }).click();
  await expect(save).toBeEnabled();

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
    "Another Manager saved this draft. Reload it before choosing a location."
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
  await expect(card.getByText("Hiring diary removed.")).toBeVisible();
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
  const history = page.getByRole("region", { name: "Version history" });
  await history.getByRole("button", { name: "Activate" }).click();
  await expect(history.getByText("Active", { exact: true })).toBeVisible();
  await history.getByRole("button", { name: "Create draft" }).click();
  await expect(
    page.getByText("Draft created from the saved Word template.")
  ).toBeVisible();
  await expect(history.getByText("Active", { exact: true })).toBeVisible();
  await expect(
    card.getByRole("button", {
      name: "Add field to Once in the report",
      exact: true,
    })
  ).toHaveCount(1);
});
