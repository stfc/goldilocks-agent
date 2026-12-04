// What the web build's Settings and sidebar offer a visitor: where their chat
// goes and how long it stays, what only the local version has, and nothing
// they can't use -- no API key fields, no AiiDA placeholder toggle, no
// history search. No model involved.
import { expect, test } from "@playwright/test";
import { openApp } from "./helpers";

test("Settings says where a visitor's chat goes and what the local version adds, with no keys, AiiDA toggle or search", async ({ page }) => {
  await openApp(page);
  await expect(page.locator(".sidebar .nav-row", { hasText: "Search" })).toHaveCount(0);

  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Chat model", exact: true })).toBeVisible();
  await expect(page.getByText("running on STFC's server", { exact: false })).toBeVisible();
  await expect(page.getByText("deleted 24 hours after your last message", { exact: false })).toBeVisible();
  await expect(page.locator(".settings-list li")).toHaveText([
    /Claude, OpenAI, Gemini or OpenCode Go with your own API key/,
    /Materials Project search/,
    /stay on your computer/,
  ]);
  await expect(page.getByRole("link", { name: "Get the local version" })).toHaveAttribute(
    "href",
    /github\.com\/stfc\/goldilocks-agent/,
  );
  await expect(page.getByText("Chat model and API keys")).toHaveCount(0);
  await expect(page.locator(".credential-input")).toHaveCount(0);
  await expect(page.getByText("AiiDA / HPC connection")).toHaveCount(0);
});

// The logo at the top left opens the project's homepage in a new tab, and
// the chat stays in this one. The homepage is stubbed: no test reaches it.
test("the logo opens the Goldilocks homepage in a new tab", async ({ page, context }) => {
  await context.route("https://goldilocks.ac.uk/**", (route) => route.fulfill({ body: "Goldilocks" }));
  await openApp(page);
  const [homepage] = await Promise.all([
    page.waitForEvent("popup"),
    page.getByRole("link", { name: "Goldilocks homepage (opens in a new tab)" }).click(),
  ]);
  expect(new URL(homepage.url()).hostname).toBe("goldilocks.ac.uk");
  await expect(page.locator(".composer-text textarea")).toBeVisible();
});
