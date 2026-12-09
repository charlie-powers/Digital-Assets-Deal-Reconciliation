"""Possible-tranche check: rows that may be an un-merged tranche of a merged "total" deal.

Tranches of one announced round are one deal at the announced total. When a merged deal carries
that total (e.g. PitchBook's cumulative $130M Series B merged with The Block's $70M extension), an
earlier tranche row of the same company (The Block's $60M Series B) may still sit in its own deal
and be counted twice. This module finds such rows and puts them in the review queue.

A deal counts as a TOTAL when it has 2+ source rows, a disclosed amount, and its amount is more than
`total_margin_pct` above its smallest row amount (some row holds only part of it).

A CANDIDATE row is proposed when there is evidence the total includes tranches -- any of:
  * a row of the deal, or the candidate row, is an extension / tranche (is_extension),
  * the deal's amount is a manual figure (a reviewer's correction, e.g. by the tranche rule),
  * one row's amount is the sum of 2+ other rows of the deal,
  * the candidate's amount plus the deal's partial row(s) adds up to the total
(sums within total_margin_pct) -- and it also passes all of:

  * the same round base, or a blank (unknown) round on either side,
  * a close / announce / match date within `max_days` of any of the deal's row dates,
  * a disclosed amount smaller than the deal's total (it fits inside),
  * no manual decision yet with any row of the deal.

Each candidate becomes a needs_review pair (candidate row, the deal's largest row) with
auto_rule 'tranche_check' and a reason starting "possible tranche of ..."; the queue lists them
first. Matching config: matching.yaml -> tranche_check.
"""

from __future__ import annotations

from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.matching import insert_candidate_pairs, latest_manual_decisions

RULE = "tranche_check"
UNKNOWN = "unknown"


def _fmt_m(v: float) -> str:
    return f"${v / 1e6:,.1f}M".replace(".0M", "M")


def _is_sum(amounts: list[float], tol: float) -> bool:
    """True if one amount equals the sum of 2+ of the others (within tol, a fraction)."""
    amounts = sorted(a for a in amounts if a and a > 0)
    for i, big in enumerate(amounts):
        rest = amounts[:i] + amounts[i + 1:]
        if len(rest) >= 2 and abs(sum(rest) - big) <= tol * big:
            return True
    return False


def find_tranche_candidates(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> pd.DataFrame:
    """One row per candidate pair: id_a, id_b (sorted), candidate_row, anchor_row, deal_id, reason."""
    tcfg = cfg.matching.get("tranche_check") or {}
    cols = ["id_a", "id_b", "candidate_row", "anchor_row", "deal_id", "reason"]
    if not tcfg.get("enabled", True):
        return pd.DataFrame(columns=cols)
    max_days = int(tcfg.get("max_days", 365))
    tol = float(tcfg.get("total_margin_pct", 5)) / 100

    rows = con.execute("""
        SELECT s.deal_id, d.company_id, d.company_name AS deal_company, d.round_type AS deal_round,
               d.amount_usd AS deal_amount, d.amount_source, d.close_date AS deal_date, d.n_source_rows,
               n.source_row_id, n.round_base, n.is_extension, n.amount_usd,
               n.close_date, n.announce_date, n.match_date
        FROM deal_sources s
        JOIN deals d USING (deal_id)
        JOIN normalized_deals n ON n.source_row_id = s.source_row_id
    """).df()
    if rows.empty:
        return pd.DataFrame(columns=cols)
    for c in ("close_date", "announce_date", "match_date", "deal_date"):
        rows[c] = pd.to_datetime(rows[c])
    rows["round_base"] = rows["round_base"].fillna(UNKNOWN)

    decided = latest_manual_decisions(con)
    decided = decided[decided["decision"] != "reset"]
    manual_pairs = {frozenset(p) for p in zip(decided["source_row_id_a"], decided["source_row_id_b"])}

    by_company = {cid: g for cid, g in rows.groupby("company_id", dropna=True)}
    out = []
    for deal_id, g in rows[rows["n_source_rows"] >= 2].groupby("deal_id"):
        total = g["deal_amount"].iloc[0]
        amounts = g["amount_usd"].dropna().astype(float).tolist()
        if pd.isna(total) or not amounts or total <= (1 + tol) * min(amounts):
            continue
        strong = bool(g["is_extension"].fillna(False).any() or g["amount_source"].iloc[0] in ("manual", "ai_correction")
                      or _is_sum(amounts, tol))
        parts = [a for a in amounts if a < (1 - tol) * total]   # rows that are only part of the total
        company = by_company.get(g["company_id"].iloc[0])
        if company is None:
            continue
        others = company[company["deal_id"] != deal_id]
        others = others[others["amount_usd"].notna() & (others["amount_usd"] < total)]
        if others.empty:
            continue
        bases = set(g["round_base"]) - {UNKNOWN}
        dates = pd.concat([g["close_date"], g["announce_date"], g["match_date"]]).dropna()
        if dates.empty:
            continue
        anchor = g.sort_values(["amount_usd", "source_row_id"], ascending=[False, True],
                               na_position="last")["source_row_id"].iloc[0]
        label = " ".join(str(x) for x in (g["deal_company"].iloc[0], g["deal_round"].iloc[0]) if pd.notna(x))
        when = g["deal_date"].iloc[0]
        label += f" {_fmt_m(total)}" + (f" ({when:%Y-%m})" if pd.notna(when) else "")
        for r in others.itertuples(index=False):
            if not (r.round_base == UNKNOWN or not bases or r.round_base in bases):
                continue
            mine = [d for d in (r.close_date, r.announce_date, r.match_date) if pd.notna(d)]
            gap = min((abs((d - x).days) for d in mine for x in dates), default=None)
            if gap is None or gap > max_days:
                continue
            # weaker evidence: this row plus the deal's partial row(s) add up to the total
            adds_up = any(abs(r.amount_usd + x - total) <= tol * total for x in parts + [sum(parts)])
            if not (strong or r.is_extension or adds_up):
                continue
            if any(frozenset((r.source_row_id, m)) in manual_pairs for m in g["source_row_id"]):
                continue
            a, b = sorted((r.source_row_id, anchor))
            out.append({"id_a": a, "id_b": b, "candidate_row": r.source_row_id, "anchor_row": anchor,
                        "deal_id": deal_id,
                        "reason": f"possible tranche of {label}: this row's {_fmt_m(r.amount_usd)} fits "
                                  f"inside the total ({gap} days from the deal's dates)"})
    return pd.DataFrame(out, columns=cols).drop_duplicates(["id_a", "id_b"])


def add_tranche_candidates(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> dict[str, Any]:
    """Put the possible-tranche pairs into match_candidates as needs_review (top of the queue).

    Existing algorithm-decided pairs are switched to review; manually decided pairs are left alone.
    Clustering is unaffected (needs_review pairs never link rows)."""
    found = find_tranche_candidates(con, cfg)
    if found.empty:
        return {"tranche_candidates": 0, "tranche_new_pairs": 0}
    existing = con.execute("""
        SELECT source_row_id_a AS id_a, source_row_id_b AS id_b, status, decided_by, reason
        FROM match_candidates
    """).df()
    both = found.merge(existing, on=["id_a", "id_b"], how="left")
    upd = both[both["status"].notna() & (both["decided_by"] != "manual")]
    for r in upd.itertuples(index=False):
        reason = r.reason_x if not isinstance(r.reason_y, str) else f"{r.reason_x}; algorithm: {r.reason_y}"
        con.execute("""
            UPDATE match_candidates SET status = 'needs_review', algo_status = 'needs_review',
                   auto_rule = ?, reason = ?
            WHERE source_row_id_a = ? AND source_row_id_b = ?
        """, [RULE, reason, r.id_a, r.id_b])
    new = both[both["status"].isna()][["id_a", "id_b", "reason_x"]].rename(columns={"reason_x": "reason"})
    n_new = insert_candidate_pairs(con, cfg, new, RULE)
    return {"tranche_candidates": int(len(upd) + n_new), "tranche_new_pairs": int(n_new)}
