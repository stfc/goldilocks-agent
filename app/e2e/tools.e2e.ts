// The web build's All Tools page: what it offers, and what only the local
// version has (#83; MLIP Playground joined the website in #160). No model
// involved.
import { expect, test } from "@playwright/test";
import { openApp } from "./helpers";

test("All Tools separates the local version's tools from the ones coming everywhere", async ({ page }) => {
  await openApp(page);
  await page.getByTitle("Expand all tools").click();
  await expect(page.locator(".tools-overview-card:not(.coming-soon) strong")).toHaveText([
    "Find in Databases",
    "MLIP Playground",
    "DFT Workbench",
    "Post Analysis",
  ]);
  // The website doesn't search Materials Project, and says where it is.
  await expect(page.locator(".tools-overview-card", { hasText: "Find in Databases" })).toContainText(
    "Search Materials Cloud, NOMAD and JARVIS; Materials Project in the local version",
  );
  await expect(page.locator(".tools-overview-section-label")).toHaveText([
    "Coming soon to the web · in the local version now",
    "Coming soon",
  ]);
  await expect(page.locator(".tools-overview-card.coming-soon strong")).toHaveText([
    "AiiDAlab-QE",
    "Beyond DFT",
  ]);
});
