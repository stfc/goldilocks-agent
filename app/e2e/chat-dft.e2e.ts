// The web build's main path: a structure attached in chat is opened,
// reviewed and turned into input files by the model's DFT Workbench tools.
// Checks what the tools leave behind -- the review card's core values (#74)
// and its button, the bundle under Generated Files (#94) -- not what the
// model says.
import { expect, test } from "@playwright/test";
import { expectStructureOpen, fixture, openApp, openGeneratedFiles, send } from "./helpers";

test("open, review and generate from chat, all kept on reload", async ({ page }) => {
  const inspected: { structure_name: string }[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/inspect") inspected.push(request.postDataJSON());
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench, review it, and generate the input files.", [
    fixture("Si.cif"),
  ]);
  // The model may stop to confirm before generating; asking once more is
  // what a user would do.
  const bundleCard = page.locator(".confirmation-card", { hasText: "is ready" });
  if (!(await bundleCard.count())) await send(page, "Yes, generate the input files now.");

  // dft_open_structure named the attached file, and core read that file (#73).
  expect(inspected.map((body) => body.structure_name)).toContain("Si.cif");

  const card = page.locator(".review-card").first();
  await expect(card).toContainText("PBEsol");
  await expect(card).toContainText("48 / 192 Ry");
  await expect(card).toContainText("6 × 6 × 6");
  await expect(card).toContainText("Goldilocks-ML prediction");
  // Not magnetic: no orderings (#195).
  await expect(card).not.toContainText("Magnetic ordering");
  // Its button opens the full-page Workbench, every card side by side, with
  // the structure the chat opened.
  await card.getByRole("button", { name: "Open in DFT Workbench" }).click();
  await expect(page.locator(".tools-fullpage")).toBeVisible();
  await expect(page.locator(".tools-fullpage #advisors-panel")).toBeVisible();
  await expectStructureOpen(page.locator(".tools-fullpage"));
  await page.getByRole("button", { name: "← Chat" }).click();
  await expect(bundleCard.first()).toBeVisible();

  await openGeneratedFiles(page);
  const row = page.locator(".files-list .files-row").first();
  await expect(row).toContainText("Si-scf_single_point.zip");
  // A link to the bundle the server kept for the chat (#142).
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    row.getByRole("link", { name: "Download" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("Si-scf_single_point.zip");

  // The tab keeps its chat across a reload; cards are rebuilt from history,
  // and the message shows the attached file's name, not its contents.
  await page.reload();
  const firstMessage = page.locator(".user-bubble").first();
  await expect(firstMessage).toContainText("📎 Si.cif");
  await expect(firstMessage).not.toContainText("_cell_length_a");
  await expect(page.locator(".review-card").first()).toContainText("48 / 192 Ry");
  await openGeneratedFiles(page);
  const keptRow = page.locator(".files-list .files-row").first();
  await expect(keptRow).toContainText("Si-scf_single_point.zip");
  // The server kept the bundle, so it still downloads after the reload.
  const [again] = await Promise.all([
    page.waitForEvent("download"),
    keptRow.getByRole("link", { name: "Download" }).click(),
  ]);
  expect(again.suggestedFilename()).toBe("Si-scf_single_point.zip");
});

// 2026-11-12 on the web: after an SCF review the user typed "PHONON" and the
// model, with no tool to switch the task, told them to do it in the panel.
// dft_set switches the panel's own Task, and its review runs the new task.
test("the chat switches the task the user asks for, in the panel too", async ({ page }) => {
  const explained: { task: string }[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/explain") explained.push(request.postDataJSON());
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Si.cif")]);
  await expect(page.locator(".review-card").first()).toContainText("scf_single_point");

  await send(page, "PHONON");

  const phonon = /^(vc-)?(relax-)?phonon$/;
  expect(explained.at(-1)?.task).toMatch(phonon);
  const card = page.locator(".review-card").last();
  await expect(card).toContainText("phonon");
  await card.getByRole("button", { name: "Open in DFT Workbench" }).click();
  await expect(page.locator(".tools-fullpage").getByLabel("Task", { exact: true })).toHaveValue(phonon);
});

// Any panel setting, not just the task: a value the user gives in chat lands
// in the panel's own control, as their override, and in core's next review.
test("the chat sets a value the user gives, in the panel too", async ({ page }) => {
  const explained: { overrides: Record<string, unknown> }[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/explain") explained.push(request.postDataJSON());
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Si.cif")]);

  await send(page, "Set the walltime to 24 hours.");

  expect(explained.at(-1)?.overrides).toMatchObject({ walltime_h: 24 });
  await page.locator(".review-card").last().getByRole("button", { name: "Open in DFT Workbench" }).click();
  const workbench = page.locator(".tools-fullpage");
  await workbench.getByRole("button", { name: /^Job/ }).click();
  await expect(workbench.getByLabel(/walltime/i)).toHaveValue("24");
});

// #196: a setting the user changes in the Workbench itself reaches the
// model with their next message, as a note ahead of it, which the message
// shows collapsed, also after a reload. Checks the note the server stored
// with the message, not what the model replied. Only the task changed: a
// note listing more would be the panel and the chat disagreeing about the
// draft the chat's tools saved.
test("a task the user changes in the Workbench goes to the chat with their next message", async ({ page }) => {
  const threads = new Set<string>();
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/chat") threads.add(request.postDataJSON().thread_id);
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Si.cif")]);
  await page.locator(".review-card").first().getByRole("button", { name: "Open in DFT Workbench" }).click();
  const workbench = page.locator(".tools-fullpage");
  await expectStructureOpen(workbench);
  await workbench.getByLabel("Task", { exact: true }).selectOption("band");
  await page.getByRole("button", { name: "← Chat" }).click();

  await send(page, "Which task is set now?");

  expect(threads.size).toBe(1);
  const [thread] = threads;
  const history = await (await page.request.get(`/api/chat/${thread}`)).json();
  const users = history.messages.filter((m: { role: string }) => m.role === "user");
  expect(users[0].tools_note).toBeUndefined();
  expect(users.at(-1).display).toBe("Which task is set now?");
  expect(users.at(-1).tools_note).toMatch(/\nDFT Workbench:\n- task: scf_single_point → band$/);
  expect(users.at(-1).content).toBe(`${users.at(-1).tools_note}\n\nWhich task is set now?`);

  for (const when of ["live", "after a reload"]) {
    if (when === "after a reload") await page.reload();
    const note = page.locator(".message-row", { hasText: "Which task is set now?" }).locator(".tools-note");
    await expect(note, when).toHaveCount(1);
    await expect(note, when).not.toHaveAttribute("open");
    await note.locator("summary").click();
    await expect(note, when).toContainText("task: scf_single_point → band");
  }
});

// #196: what the user does in the Workbench besides changing settings, a
// download and an mMACE ranking, also reaches the model with their next
// message. bcc Fe: ferromagnetic lowest, with one antiferromagnetic
// candidate. Checks the stored note, not the reply.
test("a download and an mMACE ranking made in the Workbench go to the chat with the next message", async ({ page }) => {
  const threads = new Set<string>();
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/chat") threads.add(request.postDataJSON().thread_id);
  });
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Fe_bcc.cif")]);
  await page.locator(".review-card").last().getByRole("button", { name: "Open in DFT Workbench" }).click();
  const workbench = page.locator(".tools-fullpage");
  await expectStructureOpen(workbench);

  await workbench.getByRole("button", { name: "Run mMACE" }).click();
  await expect(workbench.getByText("RECOMMENDED", { exact: false }).first()).toBeVisible({ timeout: 6 * 60_000 });
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    workbench.getByRole("button", { name: /^Download .*\(\.zip\)$/ }).click(),
  ]);
  await page.getByRole("button", { name: "← Chat" }).click();
  await send(page, "What did I just do in DFT Workbench?");

  expect(threads.size).toBe(1);
  const [thread] = threads;
  const history = await (await page.request.get(`/api/chat/${thread}`)).json();
  const note: string = history.messages.filter((m: { role: string }) => m.role === "user").at(-1).tools_note;
  expect(note).toContain(`\n- downloaded ${download.suggestedFilename()}`);
  expect(note).toMatch(/\n- ranked the magnetic orderings of Fe_bcc\.cif with mMACE: fm lowest, recommended; afm-1 \+[\d.]+ meV\/atom/);
});

// #194: the chat opened a structure while its Workbench wasn't on screen,
// here because the Tools overview replaced the chat. The page dropped the
// change, and Open in DFT Workbench showed an empty Workbench until a reload.
test("a structure the chat opens while the Tools overview shows is open in the Workbench", async ({ page }) => {
  await openApp(page);
  await page.locator(".composer-input-row input[type=file]").setInputFiles(fixture("Si.cif"));
  await page.locator(".composer-text textarea").fill("Open this structure in DFT Workbench and review it.");
  const turn = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/chat", {
    timeout: 9 * 60_000,
  });
  await page.locator("button.send-btn:not(.stop-btn)").click();
  // The overview replaces the chat and its Stop button, so this waits for
  // the reply's stream to end instead of using `send`.
  await page.getByTitle("Expand all tools").click();
  await (await turn).finished();

  await page.getByRole("button", { name: "← Chat" }).click();
  await page.locator(".review-card").first().getByRole("button", { name: "Open in DFT Workbench" }).click();
  await expectStructureOpen(page.locator(".tools-fullpage"));
});

// #195: a spin-polarized review lists the magnetic orderings core finds for
// the structure, in the card. #201: its button asks the chat to rank them,
// which waits for the user's approval in a confirmation card, then shows
// core's mMACE ranking in a card. bcc Fe: ferromagnetic by default and
// lowest, with one antiferromagnetic candidate.
test("a magnetic structure's orderings are listed, then ranked in the chat once the user approves", async ({ page }) => {
  await openApp(page);
  await send(page, "Open this structure in DFT Workbench and review it.", [fixture("Fe_bcc.cif")]);

  const card = page.locator(".review-card").last();
  await expect(card).toContainText("spin-polarized");
  await expect(card.locator("tr", { hasText: "Magnetic ordering" })).toContainText("fm");
  await expect(card.locator("tr", { hasText: "Other orderings" })).toContainText("afm-1 (2 atoms)");

  await card.getByRole("button", { name: "Rank orderings" }).click();
  const confirmation = page.locator(".confirmation-card", { hasText: "mMACE" });
  await expect(confirmation).toBeVisible({ timeout: 9 * 60_000 });
  await expect(page.locator(".review-card", { hasText: "mMACE ranking" })).toHaveCount(0);
  await confirmation.getByRole("button", { name: "Run it" }).click();
  await page.locator("button.stop-btn").waitFor({ state: "visible", timeout: 30_000 }).catch(() => {});
  await page.locator("button.stop-btn").waitFor({ state: "detached", timeout: 9 * 60_000 });

  const ranking = page.locator(".review-card", { hasText: "mMACE ranking" });
  // A row by its ordering's exact label: "afm-1" contains "fm".
  const row = (label: string) =>
    ranking.locator("tr").filter({ has: page.getByRole("rowheader", { name: label, exact: true }) });
  await expect(row("fm")).toContainText("lowest");
  await expect(row("fm")).toContainText("Recommended");
  await expect(row("afm-1")).toContainText("meV/atom");
});
