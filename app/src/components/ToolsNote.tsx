// The note of what the user changed in the Tools that the server put ahead
// of a message for the chat model (#196, the server's tools/note.py), shown
// on that message, collapsed, so the user can see what the model was told.

export function ToolsNote({ note }: { note: string }) {
  return (
    <details className="tools-note">
      <summary>Your changes in the Tools, sent with this message</summary>
      <div className="tools-note-text">{note}</div>
    </details>
  );
}
