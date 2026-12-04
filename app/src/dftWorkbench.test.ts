// The browser-side helpers for a chat's goldilocks-workbench Workspace. The
// chat's DFT Workbench tools themselves run on the agent server (#142) and
// are tested there (tests/tools/test_dft_workbench.py).

import { HttpCoreClient, createWorkspace } from "goldilocks-workbench";
import { describe, expect, it } from "vitest";
import capabilities from "./__fixtures__/core/capabilities.json";
import structure from "./__fixtures__/core/structure.json";
import {
  chatArchiveSink,
  chatCoreFetch,
  ensureWorkspaceStarted,
  structureInputFor,
  untilAborted,
  waitForWorkspaceIdle,
  workbenchStructureChoices,
} from "./dftWorkbench";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function fakeCore() {
  const paths: string[] = [];
  const fetcher = (async (url: string, init: RequestInit = {}) => {
    const path = new URL(url, "http://core.test").pathname;
    paths.push(`${init.method ?? "GET"} ${path}`);
    return json(200, capabilities);
  }) as typeof fetch;
  return { workspace: createWorkspace(new HttpCoreClient("", fetcher)), paths };
}

describe("structureInputFor", () => {
  it("sends a CIF as CIF and anything else as POSCAR, as the server does", () => {
    expect(structureInputFor({ name: "Si.cif", content: structure.structure_content, ext: ".cif" })).toEqual({
      structure_content: structure.structure_content,
      structure_name: "Si.cif",
      structure_format: "cif",
    });
    expect(structureInputFor({ name: "POSCAR", content: "x", ext: ".poscar" }).structure_format).toBe("poscar");
  });
});

describe("workbenchStructureChoices", () => {
  it("offers the chat's files in the full page's Structure card, opened as the inline picker opens them", () => {
    const choices = workbenchStructureChoices([
      { name: "mp-149.cif", content: structure.structure_content, ext: ".cif" },
      { name: "POSCAR", content: "x", ext: ".poscar" },
    ]);

    expect(choices).toEqual({
      label: "From this chat",
      items: [
        { name: "mp-149.cif", content: structure.structure_content, format: "cif" },
        { name: "POSCAR", content: "x", format: "poscar" },
      ],
    });
  });
});

describe("ensureWorkspaceStarted", () => {
  it("loads core's capabilities once", async () => {
    const { workspace, paths } = fakeCore();
    await ensureWorkspaceStarted(workspace);
    await ensureWorkspaceStarted(workspace);
    expect(workspace.getSnapshot().capabilities).not.toBeNull();
    expect(paths).toEqual(["GET /capabilities"]);
  });
});

describe("waitForWorkspaceIdle", () => {
  it("resolves at once for an idle workspace", async () => {
    const { workspace } = fakeCore();
    await expect(waitForWorkspaceIdle(workspace)).resolves.toBeUndefined();
  });
});

describe("untilAborted", () => {
  it("settles with the promise, or rejects as soon as the signal aborts", async () => {
    await expect(untilAborted(Promise.resolve(1))).resolves.toBe(1);
    const controller = new AbortController();
    const pending = untilAborted(new Promise(() => {}), controller.signal);
    controller.abort(new Error("stopped"));
    await expect(pending).rejects.toThrow("stopped");
  });
});

// #196: what a chat's Workbench tells the agent server, for the chat model's
// note of what the user did in the panel.
describe("chatCoreFetch", () => {
  it("names the chat on each request to core, keeping the request's own headers", async () => {
    const sent: Headers[] = [];
    const fetcher = chatCoreFetch("chat-1", async (_input, init) => {
      sent.push(new Headers(init?.headers));
      return new Response("{}");
    });
    await fetcher("/magnetic-orderings/rank/j1", { headers: { Accept: "application/json" } });
    expect(sent[0].get("X-Goldilocks-Chat")).toBe("chat-1");
    expect(sent[0].get("Accept")).toBe("application/json");
  });
});

describe("chatArchiveSink", () => {
  it("saves the download, then tells the server its file name", async () => {
    const saved: string[] = [];
    const posted: { url: string; body: unknown }[] = [];
    const sink = chatArchiveSink(
      "chat 1",
      (archive) => saved.push(archive.filename),
      async (url, init) => {
        posted.push({ url: String(url), body: JSON.parse(String(init?.body)) });
        return new Response("{}");
      },
    );
    sink({ filename: "Si-scf_single_point.zip", blob: new Blob() } as never);
    await Promise.resolve();
    expect(saved).toEqual(["Si-scf_single_point.zip"]);
    expect(posted).toEqual([
      { url: "/api/chat/chat%201/dft/downloads", body: { filename: "Si-scf_single_point.zip" } },
    ]);
  });
});
