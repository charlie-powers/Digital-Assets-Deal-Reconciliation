"""Final duplicate scan over the built deals (the Master list).

Two deals of the same company -- a shared website domain, or the same normalized company
name (normalize.Normalizer.company_name, so PitchBook's "(Financial Software)" is ignored) --
are a likely leftover duplicate when either

  (a) their consolidated amounts are identical and their dates are <= amount_max_days apart, or
  (b) they carry the same known round, their dates are <= round_max_days apart and the amount
      is missing on at least one side, or
  (c) one is Block-only and the other PitchBook-only and their dates are <= cross_source_max_days
      apart, whatever the rounds and amounts (PitchBook amounts are often cumulative). These
      pairs get review_flag "final review" instead of "final scan", or
  (d) their amounts are within near_amount_pct (2%) of each other, both at least
      near_amount_min_usd ($1M), and their dates are <= near_amount_max_days (730) apart -- the
      same round dated by PitchBook's close date (or a Jan-1 placeholder) on one side and The
      Block's announcement on the other. Cross-source pairs get "final review", others "final scan".

Every such deal pair is represented by one row pair (each deal's primary row, i.e. its
highest-priority source row) and handled like the tranche check (tranches.py):

  * a reviewer decision already exists between any rows of the two deals:
      - Not a match  -> NOT re-queued; returned in `not_a_match` for the reviewer to re-confirm
      - anything else (e.g. a Match that a cannot-link blocked) -> left alone
  * the row pair is already in match_candidates, decided by the algorithm -> switched to
    needs_review with review_flag "final scan" (already in review: keeps its reason and flag,
    gets the label only if it has none)
  * otherwise a new needs_review pair is inserted (auto_rule "final_scan", flag "final scan").

Runs on every pipeline run after clustering (pipeline.run_all), so the pairs stay in the queue
until decided. needs_review pairs never link rows, so clustering is unaffected.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.matching import insert_candidate_pairs
from dealrecon.normalize import Normalizer

RULE = "final_scan"
FLAG = "final scan"
CROSS_FLAG = "final review"
CROSS_RULE = "cross-source, close dates"
UNKNOWN = "unknown"
NEAR_RULE = "same amount within 2%"


def _settings(cfg: AppConfig) -> dict[str, Any]:
    s = cfg.matching.get("final_scan") or {}
    return {"amount_max_days": int(s.get("amount_max_days", 180)),
            "round_max_days": int(s.get("round_max_days", 30)),
            "cross_source_max_days": int(s.get("cross_source_max_days", 7)),
            "near_amount_pct": float(s.get("near_amount_pct", 0.02)),
            "near_amount_min_usd": float(s.get("near_amount_min_usd", 1_000_000)),
            "near_amount_max_days": int(s.get("near_amount_max_days", 730))}


def find_final_scan_pairs(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> pd.DataFrame:
    """Deal pairs meeting (a) or (b), one row per deal pair, with each deal's primary row,
    the rule ('identical amount' | 'same round, amount missing') and the latest reviewer
    decision between the two deals' rows (None if there is none)."""
    st = _settings(cfg)
    norm = Normalizer(cfg.normalization)
    deals = con.execute("""
        SELECT d.deal_id, d.company_name, d.amount_usd, d.close_date, d.round_type, d.source_coverage,
               any_value(s.source_row_id) FILTER (WHERE s.is_primary) AS primary_row
        FROM deals d JOIN deal_sources s USING (deal_id)
        GROUP BY ALL
    """).df()
    rows = con.execute("""
        SELECT s.deal_id, s.source_row_id, n.website_domain, n.company_name
        FROM deal_sources s JOIN normalized_deals n USING (source_row_id)
    """).df()
    keys: dict[str, set[str]] = defaultdict(set)
    for r in rows.itertuples(index=False):
        if isinstance(r.website_domain, str) and r.website_domain:
            keys[r.deal_id].add("d:" + r.website_domain)
        nm = norm.company_name(r.company_name)
        if nm:
            keys[r.deal_id].add("n:" + nm)
    for r in deals.itertuples(index=False):
        nm = norm.company_name(r.company_name)
        if nm:
            keys[r.deal_id].add("n:" + nm)
    by_key: dict[str, list[str]] = defaultdict(list)
    for d, ks in keys.items():
        for k in ks:
            by_key[k].append(d)

    info = deals.set_index("deal_id")
    seen, out = set(), []
    for k, ds in by_key.items():
        if len(ds) < 2 or len(ds) > 60:      # a 60+ deal key is a generic name, not one company
            continue
        for x, y in combinations(sorted(set(ds)), 2):
            if (x, y) in seen:
                continue
            a, b = info.loc[x], info.loc[y]
            if pd.isna(a.close_date) or pd.isna(b.close_date):
                continue
            gap = abs((pd.Timestamp(a.close_date) - pd.Timestamp(b.close_date)).days)
            amt_a, amt_b = a.amount_usd, b.amount_usd
            rule = None
            if ({a.source_coverage, b.source_coverage} == {"block", "pitchbook"}
                    and gap <= st["cross_source_max_days"]):
                rule = CROSS_RULE
            elif pd.notna(amt_a) and pd.notna(amt_b) and round(amt_a) == round(amt_b) and gap <= st["amount_max_days"]:
                rule = "identical amount"
            elif (a.round_type == b.round_type and isinstance(a.round_type, str) and a.round_type != UNKNOWN
                  and gap <= st["round_max_days"] and (pd.isna(amt_a) or pd.isna(amt_b))):
                rule = "same round, amount missing"
            elif (pd.notna(amt_a) and pd.notna(amt_b) and min(amt_a, amt_b) >= st["near_amount_min_usd"]
                  and abs(amt_a - amt_b) <= st["near_amount_pct"] * max(amt_a, amt_b)
                  and gap <= st["near_amount_max_days"]):
                rule = NEAR_RULE
            if rule is None:
                continue
            seen.add((x, y))
            ra, rb = sorted((a.primary_row, b.primary_row))
            out.append({"deal_a": x, "deal_b": y, "id_a": ra, "id_b": rb, "rule": rule, "gap_days": gap,
                        "key": k})
    cols = ["deal_a", "deal_b", "id_a", "id_b", "rule", "gap_days", "key", "flag", "decision", "decision_note"]
    found = pd.DataFrame(out, columns=cols[:-3])
    if found.empty:
        return pd.DataFrame(columns=cols)
    cov = dict(zip(deals["deal_id"], deals["source_coverage"]))
    found["flag"] = [CROSS_FLAG if r == CROSS_RULE
                     or (r == NEAR_RULE and {cov[a], cov[b]} == {"block", "pitchbook"}) else FLAG
                     for r, a, b in zip(found["rule"], found["deal_a"], found["deal_b"])]

    # latest reviewer decision between ANY rows of the two deals
    dec = con.execute("""
        SELECT source_row_id_a, source_row_id_b, decision, note FROM review_log
        WHERE decision IN ('confirmed', 'rejected', 'reset')
        QUALIFY row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                   ORDER BY decided_at DESC, review_id DESC) = 1
    """).df()
    dec = dec[dec["decision"] != "reset"]
    deal_of = dict(zip(rows["source_row_id"], rows["deal_id"]))
    pair_dec: dict[frozenset, tuple[str, str]] = {}
    for r in dec.itertuples(index=False):
        da, db = deal_of.get(r.source_row_id_a), deal_of.get(r.source_row_id_b)
        if da and db and da != db:
            k = frozenset((da, db))
            if k not in pair_dec or r.decision == "rejected":
                pair_dec[k] = (r.decision, r.note if isinstance(r.note, str) else "")
    found["decision"] = [pair_dec.get(frozenset((a, b)), (None, None))[0] for a, b in zip(found.deal_a, found.deal_b)]
    found["decision_note"] = [pair_dec.get(frozenset((a, b)), (None, None))[1] for a, b in zip(found.deal_a, found.deal_b)]
    return found[cols]


def add_final_scan_candidates(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> dict[str, Any]:
    """Queue the undecided final-scan pairs (flag "final scan"); returns counts and, under
    'not_a_match', the pairs a reviewer already called Not a match (not re-queued)."""
    found = find_final_scan_pairs(con, cfg)
    empty = {"final_scan_pairs": 0, "final_scan_new_pairs": 0, "final_scan_requeued": 0,
             "final_scan_not_a_match": 0, "not_a_match": found.iloc[0:0]}
    if found.empty:
        return empty
    not_a_match = found[found["decision"] == "rejected"]
    todo = found[found["decision"].isna()].copy()
    todo["reason"] = [f"{fl}: {r} ({g} days apart) - possible leftover duplicate"
                      for fl, r, g in zip(todo["flag"], todo["rule"], todo["gap_days"])]
    existing = con.execute("""
        SELECT source_row_id_a AS id_a, source_row_id_b AS id_b, status, decided_by
        FROM match_candidates
    """).df()
    both = todo.merge(existing, on=["id_a", "id_b"], how="left")
    upd = both[both["status"].notna() & (both["decided_by"] != "manual")]
    for r in upd.itertuples(index=False):
        if r.status == "needs_review":   # already queued: keep its reason / flag, add the label if none
            con.execute("""
                UPDATE match_candidates SET review_flag = coalesce(review_flag, ?)
                WHERE source_row_id_a = ? AND source_row_id_b = ?
            """, [r.flag, r.id_a, r.id_b])
            continue
        con.execute("""
            UPDATE match_candidates SET status = 'needs_review', algo_status = 'needs_review',
                   auto_rule = ?, reason = ?, review_flag = ?
            WHERE source_row_id_a = ? AND source_row_id_b = ?
        """, [RULE, f"{r.reason} (algorithm said {r.status})", r.flag, r.id_a, r.id_b])
    # Cross-source round conflicts the scorer sent to review (scoring: round_conflict_review
    # cross_source_max_date_gap_days) belong to the same "final review" batch.
    con.execute("""
        UPDATE match_candidates SET review_flag = ?
        WHERE status = 'needs_review' AND review_flag IS NULL AND reason LIKE '%but the two sources%'
    """, [CROSS_FLAG])
    new = both[both["status"].isna()]
    n_new = sum(insert_candidate_pairs(con, cfg, g[["id_a", "id_b", "reason"]], RULE, review_flag=flag)
                for flag, g in new.groupby("flag"))
    return {"final_scan_pairs": int(len(found)), "final_scan_new_pairs": int(n_new),
            "final_scan_requeued": int(len(upd)), "final_scan_not_a_match": int(len(not_a_match)),
            "not_a_match": not_a_match}
