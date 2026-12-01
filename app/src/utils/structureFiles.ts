export const WEAS_SUPPORTED_EXTS = new Set([".cif", ".cube", ".poscar", ".vasp", ".xsf", ".xyz", ".weas-json"]);

// A 3D vector (or lattice vector) as plain numbers -- mirrors the loose
// array shape WEAS/ASE-style structure payloads use throughout this file.
type Vec3 = [number, number, number];
type Cell = [Vec3, Vec3, Vec3];

// The structure payload shape consumed by WeasStructureViewport's
// `applyStructurePayload` helper (from the `weas` package).
export interface StructurePayload {
  symbols: string[];
  positions: number[][];
  cell: Cell;
  pbc: [boolean, boolean, boolean];
}

function parseVector(line: string): Vec3 {
  const values = line.trim().split(/\s+/).slice(0, 3).map(Number);
  if (values.length !== 3 || values.some((value) => !Number.isFinite(value))) {
    throw new Error("Invalid POSCAR lattice vector.");
  }
  return values as Vec3;
}

function fracToCartesian(frac: number[], cell: Cell): Vec3 {
  return [
    frac[0] * cell[0][0] + frac[1] * cell[1][0] + frac[2] * cell[2][0],
    frac[0] * cell[0][1] + frac[1] * cell[1][1] + frac[2] * cell[2][1],
    frac[0] * cell[0][2] + frac[1] * cell[1][2] + frac[2] * cell[2][2],
  ];
}

export function normalizeStructureExtension(ext: string = ""): string {
  return ext.toLowerCase();
}

export function getRawFileExtension(fileName: string = ""): string {
  const trimmed = fileName.trim();
  const lastDot = trimmed.lastIndexOf(".");
  if (lastDot <= 0 || lastDot === trimmed.length - 1) return "";
  return trimmed.slice(lastDot).toLowerCase();
}

export function formatStructureLabel(ext: string = ""): string {
  const normalized = normalizeStructureExtension(ext);
  if (!normalized) return "FILE";
  if (normalized === ".weas-json") return "MLIP";
  return normalized.replace(".", "").toUpperCase();
}

export function getStructureFenceLanguage(ext: string = ""): string {
  const normalized = normalizeStructureExtension(ext);
  return normalized ? normalized.replace(".", "") : "text";
}

export function parsePoscarToPayload(content: string): StructurePayload {
  const lines = content
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);

  if (lines.length < 8) {
    throw new Error("POSCAR/VASP file is too short.");
  }

  const rawScale = Number(lines[1]);
  const scale = Number.isFinite(rawScale) && rawScale !== 0 ? rawScale : 1;
  const cell = [lines[2], lines[3], lines[4]]
    .map(parseVector)
    .map((vector) => vector.map((value) => value * scale)) as Cell;

  let cursor = 5;
  const maybeSymbols = lines[cursor].split(/\s+/);
  const hasSymbols = maybeSymbols.some((token) => Number.isNaN(Number(token)));

  const symbols = hasSymbols ? maybeSymbols : maybeSymbols.map((_, index) => `X${index + 1}`);
  const countsLine = hasSymbols ? lines[cursor + 1] : lines[cursor];
  const counts = countsLine.split(/\s+/).map(Number);

  if (!counts.length || counts.some((count) => !Number.isFinite(count) || count < 0)) {
    throw new Error("Invalid POSCAR species counts.");
  }

  cursor += hasSymbols ? 2 : 1;

  if (lines[cursor]?.toLowerCase().startsWith("s")) {
    cursor += 1;
  }

  const coordinateMode = lines[cursor]?.toLowerCase() ?? "";
  const isDirect = coordinateMode.startsWith("d");
  const isCartesian = coordinateMode.startsWith("c") || coordinateMode.startsWith("k");

  if (!isDirect && !isCartesian) {
    throw new Error("POSCAR coordinate mode must be Direct or Cartesian.");
  }

  cursor += 1;

  const outSymbols: string[] = [];
  const positions: number[][] = [];

  for (let speciesIndex = 0; speciesIndex < counts.length; speciesIndex += 1) {
    const symbol = symbols[speciesIndex] ?? `X${speciesIndex + 1}`;
    const atomCount = counts[speciesIndex];

    for (let atomIndex = 0; atomIndex < atomCount; atomIndex += 1) {
      const line = lines[cursor];
      if (!line) {
        throw new Error("POSCAR atom list ended earlier than expected.");
      }

      const coords = line.split(/\s+/).slice(0, 3).map(Number);
      if (coords.length !== 3 || coords.some((value) => !Number.isFinite(value))) {
        throw new Error("Invalid POSCAR atomic coordinates.");
      }

      outSymbols.push(symbol);
      positions.push(isDirect ? fracToCartesian(coords, cell) : coords.map((value) => value * scale));
      cursor += 1;
    }
  }

  return {
    symbols: outSymbols,
    positions,
    cell,
    pbc: [true, true, true],
  };
}

function looksLikeCif(content: string = ""): boolean {
  const trimmed = content.trim();
  return /^data_/im.test(trimmed) || /_cell_length_a|_atom_site_/im.test(trimmed);
}

function looksLikeXsf(content: string = ""): boolean {
  return /PRIMVEC|PRIMCOORD|BEGIN_BLOCK_DATAGRID_3D/i.test(content);
}

function looksLikeXyz(content: string = ""): boolean {
  const lines = content.trim().split(/\r?\n/);
  if (lines.length < 3) return false;
  const count = Number.parseInt(lines[0], 10);
  if (!Number.isFinite(count) || count <= 0 || lines.length < count + 2) return false;
  const firstAtom = lines[2]?.trim().split(/\s+/) ?? [];
  return firstAtom.length >= 4 && firstAtom.slice(1, 4).every((value) => Number.isFinite(Number(value)));
}

// Cube lines 3-6 are "natoms ox oy oz" and "nvoxels ax ay az" -- the first
// four fields must be *numbers*, not merely present: counting fields alone
// classified almost any text log (e.g. a pw.out) as a cube structure.
function looksLikeCube(content: string = ""): boolean {
  const lines = content.trim().split(/\r?\n/);
  if (lines.length < 6) return false;
  return lines.slice(2, 6).every((line) => {
    const fields = line.trim().split(/\s+/).slice(0, 4).map(Number);
    return fields.length === 4 && fields.every(Number.isFinite);
  });
}

export function inferStructureExtension(fileName: string = "", content: string = ""): string {
  const lowerName = fileName.trim().toLowerCase();
  if (lowerName === "poscar" || lowerName === "contcar") return ".poscar";

  const rawExt = getRawFileExtension(fileName);
  if (WEAS_SUPPORTED_EXTS.has(rawExt)) return rawExt;

  if (looksLikeCif(content)) return ".cif";
  if (looksLikeXsf(content)) return ".xsf";
  if (looksLikeXyz(content)) return ".xyz";
  if (looksLikeCube(content)) return ".cube";

  try {
    parsePoscarToPayload(content);
    return ".poscar";
  } catch {
    return rawExt;
  }
}

// --- Structure files in a chat -------------------------------------------
// App.tsx's send() embeds each attached file as
//   [Attached file: NAME]\n```LANG\nCONTENT\n```
// followed, when the content was cut to its budget, by a line starting with
// this marker. A cut structure is a broken one, not a smaller one.
export const TRUNCATED_ATTACHMENT_MARKER = "[Truncated attachment:";

const ATTACHMENT_FENCE = /\[Attached file: ([^\]]+)\]\n```([^\n]*)\n([\s\S]+?)```/g;

// A structure file a chat holds: attached by the user or fetched by the
// chat's get_structure tool. `ext` is the inferred structure extension.
export interface ChatStructure {
  name: string;
  content: string;
  rawExt: string;
  ext: string;
}

// The transcript entry App.tsx keeps for a structure a chat tool put in the
// chat -- get_structure's fetched file, or a MACE geometry optimisation's
// relaxed structure (#160): appended when its tool_result arrives, rebuilt
// from the tool message on reload. Never sent to the model, which already
// has the tool result.
export interface FetchedStructureMessage {
  role: "fetched-structure";
  name: string;
  content: string;
}

function chatStructureOf(name: string, content: string, fenceLang = ""): ChatStructure | null {
  const rawExt = getRawFileExtension(name);
  const inferredExt = inferStructureExtension(name, content);
  if (!WEAS_SUPPORTED_EXTS.has(inferredExt)) return null; // e.g. a DFT output log
  const fencedExt = fenceLang && fenceLang !== "text" ? `.${fenceLang.toLowerCase()}` : "";
  return { name, rawExt, ext: inferredExt || fencedExt || rawExt, content };
}

/** The text of a message's content: the string itself, or the text part of a
 * multimodal parts array (which carries the attachments); empty otherwise. */
export function contentText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) return content.find((part) => part?.type === "text")?.text ?? "";
  return "";
}

/** The structure attachments of one user message's content (a string or a
 * multimodal parts array, whose text part carries the attachments), in
 * order. Recognized structure formats only; truncated attachments are left
 * out. */
export function extractStructuresFromMessageContent(content: unknown): ChatStructure[] {
  const text = contentText(content);
  const found: ChatStructure[] = [];
  for (const match of text.matchAll(ATTACHMENT_FENCE)) {
    const end = (match.index ?? 0) + match[0].length;
    if (text.slice(end).startsWith(`\n${TRUNCATED_ATTACHMENT_MARKER}`)) continue;
    const structure = chatStructureOf(match[1], match[3], match[2]);
    if (structure) found.push(structure);
  }
  return found;
}

/** The transcript entry for a file a chat tool returned (`{filename,
 * content}`: a get_structure result, or a tool_result's `file`), or null
 * when there is none (a failed fetch's result is `{error}`). */
export function fetchedStructureMessage(result: unknown): FetchedStructureMessage | null {
  const fetched = result as { filename?: unknown; content?: unknown } | null;
  if (typeof fetched?.filename !== "string" || typeof fetched?.content !== "string") return null;
  return { role: "fetched-structure", name: fetched.filename, content: fetched.content };
}

/** The structure files a transcript holds -- user messages' attachments and
 * get_structure's fetched structures -- in the order each name first
 * appears. A name seen again (a file attached twice) keeps its first
 * position and takes the latest content. */
export function structuresInTranscript(
  messages: readonly { role: string; content?: unknown; name?: string }[],
): ChatStructure[] {
  const byName = new Map<string, ChatStructure>();
  for (const message of messages) {
    if (message.role === "user") {
      for (const structure of extractStructuresFromMessageContent(message.content)) {
        byName.set(structure.name, structure);
      }
    } else if (message.role === "fetched-structure" && typeof message.name === "string") {
      const structure = chatStructureOf(message.name, String(message.content ?? ""));
      if (structure) byName.set(structure.name, structure);
    }
  }
  return [...byName.values()];
}

/** Every structure file a chat holds: its session files recognized as
 * structures, then the transcript's (`structuresInTranscript`) under names
 * not already listed. A session file wins over the transcript, since it is
 * replaced on every re-upload. Extra fields on session files are kept. */
export function collectChatStructures<F extends ChatStructure & { isStructure?: boolean }>(
  sessionFiles: readonly F[],
  messages: readonly { role: string; content?: unknown; name?: string }[],
): (F | ChatStructure)[] {
  const byName = new Map<string, F | ChatStructure>();
  for (const file of sessionFiles) if (file.isStructure) byName.set(file.name, file);
  for (const structure of structuresInTranscript(messages)) {
    if (!byName.has(structure.name)) byName.set(structure.name, structure);
  }
  return [...byName.values()];
}
