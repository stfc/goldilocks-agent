// The chat's compact review card (#74): which rows it shows, read from a
// dft_review result shaped as review.py's review_for_model returns it (a
// resolved record is just value and source). dftWorkbench.test.ts checks it
// against a real review.

import { describe, expect, it } from "vitest";
import { type DftReview, hasOtherOrderings, isDftReview, reviewRows, reviewTitle } from "./dftReview";

const review = (records: DftReview["records"], blocking: DftReview["blocking"] = []): DftReview => ({
  calculation: { code: "quantum_espresso", task: "scf_single_point" },
  records,
  warnings: [],
  blocking,
});

describe("reviewRows", () => {
  it("shows smearing, Hubbard U and a vdW correction when core sets them", () => {
    const rows = reviewRows(review({
      occupations: {
        source: "heuristic",
        value: { occupations: "smearing", smearing_type: "mv", degauss: 0.02 },
      },
      hubbard: {
        source: "heuristic",
        value: { u_values: [{ element: "Fe", manifold: "3d", u_ev: 5.3 }] },
      },
      vdw: { source: "human", value: { use_vdw: true, method: "dft-d3" } },
    }));
    expect(rows).toEqual([
      { label: "Occupations", value: "smearing, mv smearing 0.02 Ry", source: "Heuristic default" },
      { label: "Hubbard U", value: "Fe 3d 5.3 eV", source: "Heuristic default" },
      { label: "vdW correction", value: "dft-d3", source: "Your override" },
    ]);
  });

  it("leaves out no Hubbard U and no vdW, and marks what core couldn't resolve", () => {
    const rows = reviewRows(review({
      hubbard: { source: "heuristic", value: { u_values: [] } },
      vdw: { source: "heuristic", value: { use_vdw: false } },
      functional: { status: "blocked" },
      k_sampling: { status: "unavailable" },
    }));
    expect(rows).toEqual([
      { label: "Functional", value: "needs a decision", source: null },
      { label: "k-point mesh", value: "not available", source: null },
    ]);
  });
});

describe("magnetic orderings (#195)", () => {
  const magnetic = { source: "heuristic" as const, value: { spin_polarized: true } };
  const candidates = (...labels: [string, number][]) => labels.map(([label, natoms]) => ({ label, natoms }));

  it("names the ordering applied and the other candidates, after Spin", () => {
    const polarized: DftReview = {
      ...review({ magnetic, hubbard: { source: "heuristic", value: { u_values: [] } } }),
      magnetic_orderings: {
        applied: "fm",
        source: "heuristic",
        candidates: candidates(["fm", 2], ["afm-1", 4], ["afm-2", 4]),
      },
    };
    expect(reviewRows(polarized)).toEqual([
      { label: "Spin", value: "spin-polarized", source: "Heuristic default" },
      { label: "Magnetic ordering", value: "fm", source: "Heuristic default" },
      { label: "Other orderings", value: "afm-1 (4 atoms), afm-2 (4 atoms)", source: null },
    ]);
    expect(hasOtherOrderings(polarized)).toBe(true);
  });

  it("names four candidates, then how many more", () => {
    const many: DftReview = {
      ...review({ magnetic }),
      magnetic_orderings: {
        applied: "afm-2",
        source: "human",
        candidates: candidates(["fm", 2], ["afm-1", 4], ["afm-2", 4], ["afm-3", 4], ["fim-1", 4], ["fim-2", 4]),
      },
    };
    expect(reviewRows(many).slice(1)).toEqual([
      { label: "Magnetic ordering", value: "afm-2", source: "Your override" },
      {
        label: "Other orderings",
        value: "fm (2 atoms), afm-1 (4 atoms), afm-3 (4 atoms), fim-1 (4 atoms), +1 more",
        source: null,
      },
    ]);
  });

  it("says when there is no other candidate, or the listing failed, and offers no ranking", () => {
    const only: DftReview = {
      ...review({ magnetic }),
      magnetic_orderings: { applied: "fm", source: "heuristic", candidates: candidates(["fm", 1]) },
    };
    expect(reviewRows(only).at(-1)).toEqual({ label: "Other orderings", value: "none", source: null });
    expect(hasOtherOrderings(only)).toBe(false);
    const failed: DftReview = {
      ...review({ magnetic }),
      magnetic_orderings: { applied: "fm", source: "heuristic", error: "internal: spinforge" },
    };
    expect(reviewRows(failed).at(-1)).toEqual({ label: "Other orderings", value: "couldn't be listed", source: null });
    expect(hasOtherOrderings(failed)).toBe(false);
  });

  it("shows no ordering rows for a non-magnetic review", () => {
    const plain = review({ magnetic: { source: "heuristic", value: { spin_polarized: false } } });
    expect(reviewRows(plain)).toEqual([{ label: "Spin", value: "non-magnetic", source: "Heuristic default" }]);
    expect(hasOtherOrderings(plain)).toBe(false);
  });
});

describe("isDftReview", () => {
  it("is a review only when the call returned one", () => {
    expect(isDftReview(review({}))).toBe(true);
    expect(isDftReview({ error: "call dft_open_structure first" })).toBe(false);
    expect(isDftReview(null)).toBe(false);
  });
});

it("titles the card with the task and the code", () => {
  expect(reviewTitle(review({}))).toBe("goldilocks-core recommendation · scf_single_point · Quantum ESPRESSO");
});
