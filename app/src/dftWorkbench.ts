// Helpers for driving a chat's goldilocks-workbench `Workspace` in the
// browser. The chat's DFT Workbench tools run on the agent server (#142);
// dftDraftSync.ts keeps each chat's Workspace in step with its draft there,
// and the panel opens a chat's structure file with `structureInputFor` --
// the inline tab from its own picker, the full page from core's Structure
// card (`workbenchStructureChoices`).

import type { StructureChoices, Workspace } from "goldilocks-workbench";
import type { ChatStructure } from "./utils/structureFiles";

// Settles with `promise`, or rejects with the abort reason as soon as
// `signal` aborts -- for awaits that can't take a signal themselves
// (goldilocks-workbench's `Workspace.dispatch`). The abandoned work keeps
// running in the background; only the await is cut short.
export function untilAborted<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(signal.reason);
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(signal.reason);
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", onAbort));
  });
}

// Resolves once `workspace` has no operation in flight. Its actions
// silently return while one is (the panel's own auto-compute, or a request
// a Stop click abandoned).
export function waitForWorkspaceIdle(workspace: Workspace, signal?: AbortSignal): Promise<void> {
  if (workspace.getSnapshot().operation === null) return Promise.resolve();
  return untilAborted(new Promise<void>((resolve) => {
    const unsubscribe = workspace.subscribe(() => {
      if (workspace.getSnapshot().operation !== null) return;
      unsubscribe();
      resolve();
    });
  }), signal);
}

// `source.open` (and everything downstream) silently no-ops if
// `workspace.start` hasn't completed yet (`capabilities === null`) --
// normally dispatched by goldilocks-workbench's own `WorkspaceProvider`
// mount effect, which a replay before the panel shows may not have had.
export async function ensureWorkspaceStarted(workspace: Workspace): Promise<void> {
  if (workspace.getSnapshot().capabilities !== null) return;
  await workspace.dispatch({ type: "workspace.start" });
}

// The structure input core's /inspect takes for one of the chat's structure
// files, as the server's dft_open_structure builds it (structures.py).
export function structureInputFor(file: Pick<ChatStructure, "name" | "content" | "ext">) {
  return {
    structure_content: file.content,
    structure_name: file.name,
    structure_format: file.ext === ".cif" ? ("cif" as const) : ("poscar" as const),
  };
}

// The chat's structure files as the full page's Structure card lists them,
// above Browse files (core#306, #158): the inline picker's list, opened as
// that picker opens them.
export function workbenchStructureChoices(
  files: readonly Pick<ChatStructure, "name" | "content" | "ext">[],
): StructureChoices {
  return {
    label: "From this chat",
    items: files.map((file) => {
      const input = structureInputFor(file);
      return { name: input.structure_name, content: input.structure_content, format: input.structure_format };
    }),
  };
}

// Scrolls the full-page Workbench's card `id` into view once it is there:
// the Magnetic Orderings card ("magnetic-orderings-panel") shows only after
// the Workbench has reviewed a spin-polarized draft (#195). Looks inside
// the full page only, never at a card the side panel had open. Gives up
// after `timeoutMs`; the returned function stops it sooner.
export function revealFullPageCard(id: string, timeoutMs = 30_000): () => void {
  const reveal = () => {
    const card = document.querySelector(`.tools-fullpage #${CSS.escape(id)}`);
    card?.scrollIntoView({ block: "start" });
    return card !== null;
  };
  if (reveal()) return () => {};
  const observer = new MutationObserver(() => {
    if (reveal()) stop();
  });
  const timer = window.setTimeout(stop, timeoutMs);
  function stop() {
    observer.disconnect();
    window.clearTimeout(timer);
  }
  observer.observe(document.body, { childList: true, subtree: true });
  return stop;
}
