// The website's list of this tab's chats (#197): which chats it keeps, and
// what it reads back after a reload.

import { describe, expect, it } from "vitest";
import { readTabChats, tabChatsToKeep } from "./tabChats";

const chat = (id: string, messages: unknown[] = [], projectId: string | null = null) => ({
  id,
  title: `Chat ${id}`,
  projectId,
  messages,
});

describe("tabChatsToKeep", () => {
  it("keeps the chats that sent a message, in the sidebar's order", () => {
    const sessions = [chat("b", [{ role: "user" }]), chat("tools-only"), chat("a", [{ role: "user" }])];
    expect(tabChatsToKeep(sessions, [])).toEqual([
      { id: "b", title: "Chat b" },
      { id: "a", title: "Chat a" },
    ]);
  });

  it("keeps a stored chat until its history has loaded", () => {
    const stored = [{ id: "old", title: "Si review" }];
    // Before the page has restored it, and while its history loads.
    expect(tabChatsToKeep([], stored)).toEqual(stored);
    expect(tabChatsToKeep([{ ...chat("old"), title: "Si review" }], stored)).toEqual(stored);
    // Loaded with no messages: the server deleted it, so it isn't kept.
    expect(tabChatsToKeep([chat("old")], [])).toEqual([]);
  });
});

describe("readTabChats", () => {
  it("reads back what was stored, and nothing from a value it can't read", () => {
    expect(readTabChats('[{"id":"a","title":"Si"}]')).toEqual([{ id: "a", title: "Si" }]);
    expect(readTabChats("")).toEqual([]);
    expect(readTabChats("{}")).toEqual([]);
    expect(readTabChats('[{"id":"","title":"x"},{"title":"y"},null]')).toEqual([]);
  });
});
