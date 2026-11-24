import { expect, test } from "@playwright/test";
import type { Position, Session, TemplateList } from "../lib/contract";

const manager: Session = {
  role: "Manager",
  username: "demo",
  account_id: "account",
  expires_at: null,
};

const position: Position = {
  position_id: "pos",
  job_title: "Platform Lead",
  hiring_company: "Example Hiring",
  created_by: manager.account_id,
  created_at: "2026-11-20T12:00:00Z",
  active_template_version_id: null,
  candidates: [],
};

const library: TemplateList = {
  active_version_id: null,
  versions: [],
  proposals: [],
};

test("page skeletons keep the workspace available during navigation", async ({
  page,
}) => {
  const sessionResponse = Promise.withResolvers<void>();
  const directoryResponse = Promise.withResolvers<void>();
  const positionResponse = Promise.withResolvers<void>();
  const templatesResponse = Promise.withResolvers<void>();
  let sessionReads = 0;

  await page.route("**/api/v1/session", async (route) => {
    sessionReads++;
    await sessionResponse.promise;
    await route.fulfill({ json: manager });
  });
  await page.route("**/api/v1/positions", async (route) => {
    await directoryResponse.promise;
    await route.fulfill({ json: { positions: [position] } });
  });
  await page.route("**/api/v1/positions/pos", async (route) => {
    await positionResponse.promise;
    await route.fulfill({ json: position });
  });
  await page.route("**/api/v1/templates", async (route) => {
    await templatesResponse.promise;
    await route.fulfill({ json: library });
  });

  const navigation = page.getByRole("navigation", { name: "Workspace" });
  const loading = (text: string) =>
    page.getByRole("status").filter({ hasText: text });

  await page.goto("/");
  await expect(loading("Loading positions…")).toBeVisible();
  await expect(navigation).toHaveCount(0);
  sessionResponse.resolve();
  await expect(navigation).toBeVisible();
  await expect(loading("Loading positions…")).toBeVisible();
  directoryResponse.resolve();

  await page.getByRole("link", { name: position.job_title }).click();
  await expect(loading("Loading position…")).toBeVisible();
  await expect(
    navigation.getByRole("link", { name: "Positions" })
  ).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("link", { name: "All positions" })).toBeVisible();
  positionResponse.resolve();
  await expect(
    page.getByRole("heading", { name: position.job_title })
  ).toBeVisible();
  await expect(loading("Loading position…")).toHaveCount(0);

  const templates = navigation.getByRole("link", { name: "Templates" });
  await templates.click();
  await expect(loading("Loading templates…")).toBeVisible();
  await expect(templates).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  templatesResponse.resolve();
  await expect(
    page.getByRole("heading", { name: "Templates", exact: true })
  ).toBeVisible();
  await expect(loading("Loading templates…")).toHaveCount(0);
  expect(sessionReads).toBe(1);
});

test("an expired session on navigation returns to sign-in", async ({
  page,
}) => {
  await page.route("**/api/v1/session", (route) =>
    route.fulfill({ json: manager })
  );
  await page.route("**/api/v1/positions", (route) =>
    route.fulfill({ json: { positions: [] } })
  );
  await page.route("**/api/v1/templates", (route) =>
    route.fulfill({
      status: 401,
      json: { code: "unauthorized", message: "Sign in to continue." },
    })
  );

  await page.goto("/");
  await page.getByRole("link", { name: "Templates" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Workspace" })).toHaveCount(
    0
  );
});
