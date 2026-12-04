// The chat's mMACE ranking card (#201): which rows it shows, read from a
// dft_rank_magnetic_orderings result shaped as ranking.py's
// ranking_for_model returns it (lowest energy first).

import { describe, expect, it } from "vitest";
import { type DftRanking, isDftRanking, rankingRows } from "./dftRanking";

// NiO as core 0.4.0 ranks it: afm-1 lowest, the calculation still on fm.
const nio: DftRanking = {
  applied: "fm",
  candidates: [
    { label: "afm-1", natoms: 4, energy_per_atom_ev: -5.9549, relative_mev_per_atom: 0, status: "ok", is_recommended: true },
    { label: "afm-2", natoms: 4, energy_per_atom_ev: -5.9541, relative_mev_per_atom: 0.7, status: "ok", is_recommended: false },
    { label: "fm", natoms: 2, energy_per_atom_ev: -5.9448, relative_mev_per_atom: 10.1, status: "ok", is_recommended: false },
  ],
};

describe("rankingRows", () => {
  it("shows each candidate's energy above the lowest, core's recommendation and the one in use", () => {
    expect(rankingRows(nio)).toEqual([
      { label: "afm-1", atoms: "4 atoms", energy: "lowest", recommended: true, applied: false },
      { label: "afm-2", atoms: "4 atoms", energy: "+0.7 meV/atom", recommended: false, applied: false },
      { label: "fm", atoms: "2 atoms", energy: "+10.1 meV/atom", recommended: false, applied: true },
    ]);
  });

  it("says why a candidate has no energy", () => {
    const failed: DftRanking = {
      applied: "fm",
      candidates: [
        { label: "fm", natoms: 2, energy_per_atom_ev: -5.9, relative_mev_per_atom: 0, status: "ok", is_recommended: true },
        { label: "afm-1", natoms: 4, energy_per_atom_ev: null, relative_mev_per_atom: null, status: "failed", is_recommended: false },
      ],
    };
    expect(rankingRows(failed)[1]).toMatchObject({ label: "afm-1", energy: "failed" });
  });
});

describe("isDftRanking", () => {
  it("is a ranking only when the call returned one", () => {
    expect(isDftRanking(nio)).toBe(true);
    expect(isDftRanking({ error: "User declined to run this calculation." })).toBe(false);
    expect(isDftRanking(null)).toBe(false);
  });
});
