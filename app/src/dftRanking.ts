// What the chat's card for an mMACE ranking shows (#201,
// components/DftRankingCard): goldilocks-core's ranking of the open
// structure's magnetic orderings, read from the result the server's
// dft_rank_magnetic_orderings returns to the model (ranking.py's
// ranking_for_model), lowest energy first, so the user reads core's numbers
// rather than the model's retelling of them.

interface RankedOrdering {
  readonly label: string;
  readonly natoms: number | null;
  readonly energy_per_atom_ev: number | null;
  readonly relative_mev_per_atom: number | null;
  readonly status: string | null;
  readonly is_recommended: boolean;
}

export interface DftRanking {
  readonly applied: string | null;
  readonly candidates: readonly RankedOrdering[];
  readonly warnings?: readonly string[];
}

export interface RankingRow {
  readonly label: string;
  readonly atoms: string;
  /** Energy above the lowest candidate, or why there is none. */
  readonly energy: string;
  readonly recommended: boolean;
  /** The ordering the calculation applies now. */
  readonly applied: boolean;
}

/** Whether a dft_rank_magnetic_orderings result is a ranking (not an
 * `{ error }`, such as a declined confirmation). */
export function isDftRanking(result: unknown): result is DftRanking {
  const ranking = result as DftRanking | null;
  return Boolean(ranking && Array.isArray(ranking.candidates) && "applied" in ranking);
}

export function rankingRows(ranking: DftRanking): RankingRow[] {
  return ranking.candidates.map((candidate) => {
    const relative = candidate.relative_mev_per_atom;
    let energy: string;
    if (relative === null) energy = candidate.status && candidate.status !== "ok" ? candidate.status : "no energy";
    else if (relative === 0) energy = "lowest";
    else energy = `+${relative.toFixed(1)} meV/atom`;
    return {
      label: candidate.label,
      atoms: candidate.natoms === null ? "" : `${candidate.natoms} atoms`,
      energy,
      recommended: candidate.is_recommended,
      applied: candidate.label === ranking.applied,
    };
  });
}
