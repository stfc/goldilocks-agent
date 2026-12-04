// #197: on the website, New chat used to take the chat it left off the page
// for good. The sidebar lists the chats this tab created, kept in the tab's
// sessionStorage; the website still never asks the server for its chat list
// (/api/conversations would list every visitor's chats, design doc §19.2).
import { expect, test } from "@playwright/test";
import { expectStructureOpen, fixture, openApp, send } from "./helpers";

test("a chat this tab created stays in the sidebar and opens again, also after a reload", async ({ page, context }) => {
  const conversations: string[] = [];
  context.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/conversations")) conversations.push(request.url());
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Si.cif")]);
  await expect(page.locator(".review-card").first()).toBeVisible();

  const newChat = page.getByRole("button", { name: "New chat", exact: true });
  const listed = page.locator(".sidebar .session-item", { hasText: "Open this structure in DFT Workbench" });
  for (const when of ["after New chat", "after a reload"]) {
    await newChat.click();
    await expect(page.locator(".review-card"), when).toHaveCount(0);
    if (when === "after a reload") await page.reload();
    await listed.click();
    // Its messages, its review card, and its DFT Workbench draft.
    await expect(page.locator(".user-bubble").first(), when).toContainText("📎 Si.cif");
    await expect(page.locator(".review-card").first(), when).toContainText("48 / 192 Ry");
    await page.locator(".review-card").first().getByRole("button", { name: "Open in DFT Workbench" }).click();
    await expectStructureOpen(page.locator(".tools-fullpage"));
    await page.getByRole("button", { name: "← Chat" }).click();
  }

  // Another tab has its own list.
  const otherTab = await context.newPage();
  await openApp(otherTab);
  await expect(otherTab.locator(".sidebar .session-item")).toHaveCount(0);
  expect(conversations).toEqual([]);
});

// The server deletes a chat at the end of its retention period
// (chat_retention.py); the tab's list may still name it.
test("a chat the server has deleted leaves the list instead of opening empty", async ({ page }) => {
  await page.addInitScript(() => {
    if (sessionStorage.getItem("goldilocks-tab-chats") === null) {
      sessionStorage.setItem("goldilocks-tab-chats", JSON.stringify([{ id: "deleted-chat", title: "An old Si review" }]));
    }
  });
  await openApp(page);
  const listed = page.locator(".sidebar .session-item", { hasText: "An old Si review" });
  await expect(listed).toHaveCount(1);

  await listed.click();

  await expect(listed).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".composer-text textarea")).toBeVisible();
  await expect(listed).toHaveCount(0);
});
