// The chat's card for an mMACE ranking of magnetic orderings (#201): what
// dftRanking.ts reads out of the result. The chat sets the ordering the user
// picks; the card itself changes nothing.

import { type DftRanking, rankingRows } from "../dftRanking";

export function DftRankingCard({ ranking }: { ranking: DftRanking }) {
  return (
    <div className="review-card">
      <div className="review-card-title">mMACE ranking · magnetic orderings</div>
      <table className="review-card-rows">
        <tbody>
          {rankingRows(ranking).map((row) => (
            <tr key={row.label}>
              <th scope="row">{row.label}</th>
              <td>{row.energy}</td>
              <td className="review-card-source">{row.atoms}</td>
              <td className="review-card-source">
                {[row.recommended && "Recommended", row.applied && "In use"].filter(Boolean).join(" · ")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {ranking.warnings?.map((warning) => (
        <div key={warning} className="review-card-blocked">
          {warning}
        </div>
      ))}
      <div className="review-card-footer">
        <span>A quick machine-learned estimate, not DFT</span>
      </div>
    </div>
  );
}
