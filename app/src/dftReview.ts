// What the chat's compact review card shows (#74, components/DftReviewCard):
// goldilocks-core's key values and the tier that decided each, and for a
// spin-polarized calculation its magnetic orderings (#195), read from the
// review the server's dft_review returns to the model (review.py's
// review_for_model), so the user reads core's numbers rather than the
// model's retelling of them.

type Source = "human" | "ml" | "llm" | "heuristic";

interface ReviewRecord {
  readonly status?: string;
  readonly value?: any;
  readonly source?: Source;
}

// A spin-polarized review's magnetic orderings (review.py's
// orderings_for_model, #195): the ordering applied, the tier that chose it,
// and core's unranked candidates, or why they couldn't be listed.
interface MagneticOrderings {
  readonly applied: string | null;
  readonly source: Source | null;
  readonly candidates?: readonly { readonly label: string; readonly natoms: number }[];
  readonly error?: string;
}

export interface DftReview {
  readonly calculation: { readonly code: string; readonly task: string };
  readonly records: Readonly<Record<string, ReviewRecord>>;
  readonly warnings: readonly { readonly level: string }[];
  readonly blocking: readonly { readonly summary: string }[];
  readonly magnetic_orderings?: MagneticOrderings;
}

export interface ReviewRow {
  readonly label: string;
  readonly value: string;
  /** The tier's display name, or null for a record core couldn't resolve. */
  readonly source: string | null;
}

// goldilocks-workbench's own names for the tiers (its src/api/sourceNames.ts,
// SOURCE_NAMES), which the library doesn't export.
const SOURCE_NAMES: Record<Source, string> = {
  human: "Your override",
  ml: "Goldilocks-ML prediction",
  llm: "LLM suggestion",
  heuristic: "Heuristic default",
};

const CODE_NAMES: Record<string, string> = { quantum_espresso: "Quantum ESPRESSO" };
const PROVIDER_NAMES: Record<string, string> = { pseudodojo: "PseudoDojo", sssp: "SSSP" };

// The rows a card shows, in order: a label, the record, and how to read its
// value. A reader returning null leaves the row out (no Hubbard U, no vdW).
const ROWS: readonly (readonly [string, string, (value: any) => string | null])[] = [
  ["Functional", "functional", (v) => String(v)],
  [
    "Pseudopotentials",
    "pseudo_table",
    (v) => [PROVIDER_NAMES[v.provider] ?? v.provider, v.accuracy].filter(Boolean).join(", "),
  ],
  ["Cutoffs (wfc / rho)", "cutoffs", (v) => `${v.ecutwfc_ry} / ${v.ecutrho_ry} Ry`],
  [
    "k-point mesh",
    "k_sampling",
    (v) => (v.mesh ? `${v.mesh.join(" × ")}${v.shift?.some(Boolean) ? ", shifted" : ""}` : null),
  ],
  [
    "Occupations",
    "occupations",
    (v) => (v.smearing_type ? `${v.occupations}, ${v.smearing_type} smearing ${v.degauss} Ry` : v.occupations),
  ],
  ["Spin", "magnetic", (v) => (v.spin_polarized ? "spin-polarized" : "non-magnetic")],
  [
    "Hubbard U",
    "hubbard",
    (v) =>
      v.u_values?.length
        ? v.u_values.map((u: any) => `${u.element} ${u.manifold} ${u.u_ev} eV`).join(", ")
        : null,
  ],
  ["vdW correction", "vdw", (v) => (v.use_vdw ? (v.method ?? "on") : null)],
];

/** Whether a dft_review result is a review (not an `{ error }`). */
export function isDftReview(result: unknown): result is DftReview {
  const review = result as DftReview | null;
  return Boolean(review?.records && review?.calculation && Array.isArray(review?.blocking));
}

// The candidates a card names before "+N more".
const LISTED_ORDERINGS = 4;

// The candidates other than the one applied.
function otherOrderings(orderings: MagneticOrderings) {
  return (orderings.candidates ?? []).filter((candidate) => candidate.label !== orderings.applied);
}

// Rows for the ordering applied and the other candidates, after Spin.
function orderingRows(orderings: MagneticOrderings | undefined): ReviewRow[] {
  if (!orderings) return [];
  const applied = {
    label: "Magnetic ordering",
    value: orderings.applied ?? "not set",
    source: orderings.source ? SOURCE_NAMES[orderings.source] : null,
  };
  if (orderings.error) return [applied, { label: "Other orderings", value: "couldn't be listed", source: null }];
  const others = otherOrderings(orderings);
  const named = others
    .slice(0, LISTED_ORDERINGS)
    .map((candidate) => `${candidate.label} (${candidate.natoms} atoms)`)
    .join(", ");
  const more = others.length > LISTED_ORDERINGS ? `, +${others.length - LISTED_ORDERINGS} more` : "";
  return [applied, { label: "Other orderings", value: others.length ? named + more : "none", source: null }];
}

export function reviewRows(review: DftReview): ReviewRow[] {
  return ROWS.flatMap(([label, name, read]) => {
    const record = review.records[name];
    if (!record) return [];
    // review_for_model gives a resolved record no status, only value and source.
    if (record.status && record.status !== "resolved") {
      const value = record.status === "blocked" ? "needs a decision" : "not available";
      return [{ label, value, source: null }];
    }
    const value = read(record.value);
    if (value === null) return [];
    const row = { label, value, source: record.source ? SOURCE_NAMES[record.source] : null };
    return name === "magnetic" ? [row, ...orderingRows(review.magnetic_orderings)] : [row];
  });
}

/** Whether the review lists orderings other than the one applied: the
 * ones the user can rank with mMACE in DFT Workbench. */
export function hasOtherOrderings(review: DftReview): boolean {
  const orderings = review.magnetic_orderings;
  return Boolean(orderings && !orderings.error && otherOrderings(orderings).length);
}

export function reviewTitle(review: DftReview): string {
  const { code, task } = review.calculation;
  return `goldilocks-core recommendation · ${task} · ${CODE_NAMES[code] ?? code}`;
}
