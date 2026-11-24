import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";

test("a Manager can keep or delete a proposal from the library", async ({
  page,
}) => {
  const source = process.env.SYNTHETIC_TEMPLATE_DOCX;
  test.skip(!source, "Needs the isolated Docker stack and synthetic DOCX.");
  if (!source) return;

  await page.goto("/templates/drafts");
  await page.getByLabel("Username").fill("review-manager");
  await page.getByLabel("Password").fill("synthetic-review-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const filename = "Synthetic discardable proposal.docx";
  const headers = {
    "idempotency-key": randomUUID(),
    origin: "http://127.0.0.1:3107",
  };
  const multipart = {
    file: {
      name: filename,
      mimeType:
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      buffer: await readFile(source),
    },
  };
  const uploaded = await page.request.post("/api/v1/templates", {
    headers,
    multipart,
  });
  expect(uploaded.status()).toBe(202);
  await page.reload();

  const card = page.getByRole("article").filter({
    has: page.getByRole("heading", { name: filename, exact: true }),
  });
  const remove = card.getByRole("button", { name: "Delete proposal" });
  const dialog = page.getByRole("dialog", { name: "Delete proposal?" });
  await remove.click();
  await expect(dialog).toContainText(filename);
  await expect(
    dialog.getByRole("button", { name: "Keep proposal" })
  ).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(remove).toBeFocused();

  await remove.click();
  await dialog.getByRole("button", { name: "Delete proposal" }).click();
  await expect(card).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Template drafts" })
  ).toBeFocused();
  await expect(page.getByText("Proposal deleted.")).toBeVisible();
  expect(
    (
      await page.request.post("/api/v1/templates", { headers, multipart })
    ).status()
  ).toBe(404);
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Template drafts" })
  ).toBeVisible();
  await expect(card).toHaveCount(0);

  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByLabel("Username").fill("review-consultant");
  await page.getByLabel("Password").fill("synthetic-review-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await page.goto("/templates");
  await expect(
    page.getByText("A Manager account is required to manage templates.")
  ).toBeVisible();
  expect(
    (
      await page.request.delete("/api/v1/templates/synthetic-missing", {
        headers,
        data: { expected_revision: 0 },
      })
    ).status()
  ).toBe(403);
});
