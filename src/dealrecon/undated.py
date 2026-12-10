"""Undated PitchBook rows: attach them to an existing deal by company + amount.

PitchBook rows with neither a close nor an announcement date are dropped at ingest
(drop_reason missing_date). After the deals are built, each such row that would otherwise be in
scope (amount >= the minimum, or a notable investor; not an out-of-scope company) is compared
with the built deals:

  * same company -- a shared website domain or the same normalized company name -- AND
  * the same amount: the deal's amount or one of its source rows' amounts within
    undated_match.max_amount_diff_pct (default 1%)

Exactly one such deal -> the row is included again and linked to that deal's primary row by an
auto_merged pair (auto_rule "undated_match"; the clustering round guard does not apply to it, since
the row's round label is unreliable without a date); its matching date (match_date) becomes the
deal's date and the deal keeps its own date. No deal, or several
-> the row stays excluded (listed on the master export's Excluded sheet).

Runs on every pipeline run after the first clustering (pipeline.run_all), followed by a rebuild.
"""

from __future__ import annotations

from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.matching import insert_candidate_pairs

RULE = "undated_match"


def find_undated_matches(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> pd.DataFrame:
    """One row per undated in-scope PitchBook row: source_row_id, n_matches, deal_id and
    primary_row of the single matching deal (None unless exactly one)."""
    pct = float((cfg.matching.get("undated_match") or {}).get("max_amount_diff_pct", 1))
    undated = con.execute("""
        SELECT source_row_id, company_name_normalized AS name, website_domain AS domain, amount_usd
        FROM normalized_deals
        WHERE source = 'pitchbook' AND NOT included AND drop_reason = 'missing_date'
          AND (amount_usd >= ? OR notable_investors IS NOT NULL)
    """, [cfg.min_amount_usd]).df()
    cols = ["source_row_id", "n_matches", "deal_id", "primary_row"]
    if undated.empty:
        return pd.DataFrame(columns=cols)
    # deal -> company keys and amounts (consolidated + every source row's)
    rows = con.execute("""
        SELECT s.deal_id, n.company_name_normalized AS name, n.website_domain AS domain,
               s.amount_usd AS row_amount, d.amount_usd AS deal_amount,
               any_value(s.source_row_id) FILTER (WHERE s.is_primary) OVER (PARTITION BY s.deal_id) AS primary_row
        FROM deal_sources s JOIN normalized_deals n USING (source_row_id) JOIN deals d USING (deal_id)
    """).df()
    by_name: dict[str, set[str]] = {}
    by_domain: dict[str, set[str]] = {}
    amounts: dict[str, set[float]] = {}
    primary: dict[str, str] = {}
    for r in rows.itertuples(index=False):
        if isinstance(r.name, str) and r.name:
            by_name.setdefault(r.name, set()).add(r.deal_id)
        if isinstance(r.domain, str) and r.domain:
            by_domain.setdefault(r.domain, set()).add(r.deal_id)
        for a in (r.row_amount, r.deal_amount):
            if pd.notna(a) and a > 0:
                amounts.setdefault(r.deal_id, set()).add(float(a))
        primary[r.deal_id] = r.primary_row

    out = []
    for u in undated.itertuples(index=False):
        cands = set()
        if isinstance(u.name, str) and u.name:
            cands |= by_name.get(u.name, set())
        if isinstance(u.domain, str) and u.domain:
            cands |= by_domain.get(u.domain, set())
        hits = sorted(d for d in cands if pd.notna(u.amount_usd) and any(
            abs(a - u.amount_usd) / max(a, u.amount_usd) * 100 <= pct for a in amounts.get(d, ())))
        one = hits[0] if len(hits) == 1 else None
        out.append({"source_row_id": u.source_row_id, "n_matches": len(hits), "deal_id": one,
                    "primary_row": primary.get(one) if one else None})
    return pd.DataFrame(out, columns=cols)


def attach_undated(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> dict[str, Any]:
    """Include and link the undated rows that match exactly one deal. Returns counts."""
    found = find_undated_matches(con, cfg)
    hit = found[found["deal_id"].notna()]
    stats = {"undated_rows": int(len(found)), "undated_attached": int(len(hit)),
             "undated_ambiguous": int((found["n_matches"] > 1).sum()),
             "undated_unmatched": int((found["n_matches"] == 0).sum())}
    if hit.empty:
        return stats
    pairs = pd.DataFrame({"id_a": hit["primary_row"], "id_b": hit["source_row_id"]})
    pairs[["id_a", "id_b"]] = [sorted(p) for p in zip(pairs["id_a"], pairs["id_b"])]
    pairs["reason"] = "undated PitchBook row: same company and amount as this deal (dated from the deal)"
    # Included again; its matching date is the deal's date (close / announce dates stay blank).
    dates = dict(con.execute("SELECT deal_id, close_date FROM deals WHERE list_contains(?, deal_id)",
                             [hit["deal_id"].tolist()]).fetchall())
    for rid, did in zip(hit["source_row_id"], hit["deal_id"]):
        d = dates.get(did)
        con.execute("""UPDATE normalized_deals SET included = true, drop_reason = NULL,
                              match_date = ?, match_year = ? WHERE source_row_id = ?""",
                    [d, d.year if d is not None else None, rid])
    existing = con.execute("SELECT source_row_id_a AS id_a, source_row_id_b AS id_b FROM match_candidates").df()
    new = pairs.merge(existing, on=["id_a", "id_b"], how="left", indicator=True)
    insert_candidate_pairs(con, cfg, new[new["_merge"] == "left_only"][["id_a", "id_b", "reason"]], RULE)
    for p in pairs.itertuples(index=False):
        con.execute("""
            UPDATE match_candidates SET status = 'auto_merged', algo_status = 'auto_merged', auto_rule = ?,
                   reason = ?, decided_by = 'algorithm'
            WHERE source_row_id_a = ? AND source_row_id_b = ? AND coalesce(decided_by, '') <> 'manual'
        """, [RULE, p.reason, p.id_a, p.id_b])
    return stats
