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
  await blocker.click();
  await expect(
    dialog.getByRole("heading", { name: "Edit Job title" })
  ).toBeFocused();
  await expect(section).toBeEnabled();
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
  await section.selectOption({ label: "Career history" });
  await expect(location).toBeEnabled();
  await location.selectOption({ index: 1 });
  await expect(dialog.getByRole("blockquote")).toHaveText("[ROLE]");
  await page.setViewportSize({ width: 390, height: 844 });
  await location.focus();
  await page.keyboard.press("Shift+Tab");
  await expect(section).toBeFocused();
  await page.screenshot({
    path: testInfo.outputPath("field-editor-390-destination.png"),
  });
  await save.click();
  await expect(card.getByText(/Job title saved at .*Job title/)).toBeVisible();
  await page.reload();

  const [preview] = await Promise.all([
    page.waitForEvent("download"),
    card.getByRole("button", { name: "Preview sample Word report" }).click(),
  ]);
  await preview.saveAs(testInfo.outputPath("two-job-preview.docx"));
  await card.getByRole("button", { name: "Add field", exact: true }).click();
  await location.selectOption({ index: 1 });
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

  await card.getByRole("button", { name: "Edit field Hiring diary" }).click();
  await dialog.getByRole("button", { name: "Remove field…" }).click();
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
  await expect(
    dialog.getByRole("button", { name: "Remove field…" })
  ).toBeFocused();
  await dialog.getByRole("button", { name: "Remove field…" }).click();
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
    card.getByRole("button", { name: "Add field", exact: true })
  ).toHaveCount(1);
});
