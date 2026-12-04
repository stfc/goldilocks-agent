// The website's list of the chats this tab created (#197), kept in the tab's
// sessionStorage: the web build has no chat history on the server it could
// list (design doc §19.2), since `/api/conversations` would list every
// visitor's chats. Each chat itself stays on the server until the retention
// period deletes it (chat_retention.py).

export interface TabChat {
  readonly id: string;
  readonly title: string;
}

interface SessionLike {
  readonly id: string;
  readonly title: string;
  readonly projectId: string | null;
  readonly messages: readonly unknown[];
}

/** The chats stored under the tab's key; none for a missing or unreadable
 * value. */
export function readTabChats(stored: string): TabChat[] {
  try {
    const value: unknown = JSON.parse(stored);
    if (!Array.isArray(value)) return [];
    return value.filter(
      (chat): chat is TabChat => typeof chat?.id === "string" && chat.id !== "" && typeof chat?.title === "string",
    );
  } catch {
    return [];
  }
}

/** The tab's chats to store: each open chat that has sent a message, in the
 * sidebar's order, and each stored chat whose history hasn't loaded yet
 * (`unverified`), which leaves the list if the server no longer has it. A
 * chat that only used a Tool has no history to come back to, so it isn't
 * listed. */
export function tabChatsToKeep(sessions: readonly SessionLike[], unverified: readonly TabChat[]): TabChat[] {
  const waiting = new Set(unverified.map((chat) => chat.id));
  const open = new Set(sessions.map((session) => session.id));
  return [
    ...sessions
      .filter((session) => session.projectId === null && (session.messages.length > 0 || waiting.has(session.id)))
      .map(({ id, title }) => ({ id, title })),
    ...unverified.filter((chat) => !open.has(chat.id)),
  ];
}
