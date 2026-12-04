// The composer's own controls on a new chat, which doesn't exist until its
// first message or upload (#193). No model involved.
import { expect, test } from "@playwright/test";
import { openApp } from "./helpers";

test("Periodic Table → Search on a new chat searches and shows the result in Find in Databases", async ({ page }) => {
  // A canned reply: this checks the page, not the databases.
  const searched: { formula: string }[] = [];
  await page.route("**/api/structure-match", async (route) => {
    searched.push(route.request().postDataJSON());
    await route.fulfill({
      json: {
        query_formula: "Si",
        groups: [{ formula: "Si", spacegroup: "Fd-3m", sources: ["Materials Cloud"], entries: [] }],
        ungrouped: [],
        truncated_group_count: 0,
        unavailable_properties: [],
        errors: {},
      },
    });
  });
  await openApp(page);

  await page.locator("button.inline-widget-btn", { hasText: "Periodic Table" }).click();
  await page.locator(".element-picker .element-cell", { hasText: /^Si$/ }).click();
  await page.locator(".element-formula-search").click();

  await expect(page.locator(".element-picker")).toHaveCount(0);
  await expect(page.locator(".db-formula-input")).toHaveValue("Si");
  await expect(page.locator(".db-group-name")).toHaveText("Si · Fd-3m");
  expect(searched.map((body) => body.formula)).toEqual(["Si"]);
});

test("the website's composer has no actions button: its Add to Project needs projects", async ({ page }) => {
  await openApp(page);
  await expect(page.locator(".composer-text textarea")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open actions" })).toHaveCount(0);
  await expect(page.getByText("Add to Project")).toHaveCount(0);
  await expect(page.locator(".composer-hint")).toHaveText(/pick a tool on the right/);
  await expect(page.locator(".composer-hint")).not.toContainText("for actions");
});
