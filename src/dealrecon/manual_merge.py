"""Manual merge: the reviewer picks 2+ deals of one company and merges them into one deal.

Stored like any other decision (review_log -> data/review_decisions.csv), so it survives reruns and
fresh clones and can be undone:
  * a confirmed pair links the first deal's primary row to each other deal's primary row
    (pairs blocking never produced are added to match_candidates first);
  * queued (needs_review) pairs between rows of the merged deals are confirmed too -- the merge
    answers them;
  * every one of those confirms carries the same merge_id ("M" + hash), and undo_merge() resets
    them all together;
  * optional corrections for the merged deal (amount, date, round, source link) are saved as row
    corrections on the first deal's primary row, on the last confirm (latest manual value wins).

Confirmed links skip the round guard, but a manual "not a match" between rows of two of the deals
still blocks clustering, so it must be undone first (merge_deals refuses otherwise).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

import duckdb
import pandas as pd

from dealrecon.clustering import build_deals_and_companies
from dealrecon.config import AppConfig
from dealrecon.matching import insert_candidate_pairs, latest_manual_decisions, pair_id
from dealrecon.review import clean_corrections, record_decision

RULE = "manual_merge"


def _deal_rows(con: duckdb.DuckDBPyConnection, deal_ids: list[str]) -> pd.DataFrame:
    return con.execute("""
        SELECT s.deal_id, s.source_row_id, s.is_primary, d.company_id
        FROM deal_sources s JOIN deals d USING (deal_id)
        WHERE list_contains(?, s.deal_id)
    """, [deal_ids]).df()


def merge_deals(con: duckdb.DuckDBPyConnection, cfg: AppConfig, deal_ids: list[str],
                corrections: dict[str, Any] | None = None, note: str | None = None,
                reviewer: str | None = None, rebuild: bool = True, same_company: bool = True) -> str:
    """Merge `deal_ids` (2+, same company) into one deal. Returns the merge_id.

    corrections: optional {amount_usd, date, round, source_url} for the merged deal.
    same_company=False skips the same-company check (the review card, where the pair itself says the
    two rows' companies are one)."""
    deal_ids = list(dict.fromkeys(deal_ids))
    if len(deal_ids) < 2:
        raise ValueError("pick at least two deals to merge")
    rows = _deal_rows(con, deal_ids)
    missing = set(deal_ids) - set(rows["deal_id"])
    if missing:
        raise ValueError(f"unknown deal(s): {', '.join(sorted(missing))}")
    if same_company and rows["company_id"].nunique(dropna=False) != 1:
        raise ValueError("all deals must belong to the same company")
    fixes = clean_corrections({"a": corrections or {}})   # validates; side is decided below

    deal_of = dict(zip(rows["source_row_id"], rows["deal_id"]))
    decided = latest_manual_decisions(con)
    rejected = decided[(decided["decision"] == "rejected")
                       & decided["source_row_id_a"].isin(deal_of) & decided["source_row_id_b"].isin(deal_of)]
    blocking = [(a, b) for a, b in zip(rejected["source_row_id_a"], rejected["source_row_id_b"])
                if deal_of[a] != deal_of[b]]
    if blocking:
        raise ValueError("a 'not a match' decision separates rows of these deals; undo it on the Decisions "
                         "tab first: " + "; ".join(f"{a} / {b}" for a, b in blocking))

    primary = (rows.sort_values(["is_primary", "source_row_id"], ascending=[False, True])
               .drop_duplicates("deal_id").set_index("deal_id")["source_row_id"])
    anchor = primary[deal_ids[0]]
    links = [tuple(sorted((anchor, primary[d]))) for d in deal_ids[1:]]

    ids = list(deal_of)
    queued = con.execute("""
        SELECT source_row_id_a, source_row_id_b FROM match_candidates
        WHERE status = 'needs_review' AND list_contains(?, source_row_id_a) AND list_contains(?, source_row_id_b)
    """, [ids, ids]).fetchall()
    links += [(a, b) for a, b in queued if deal_of[a] != deal_of[b]]
    links = list(dict.fromkeys(links))

    have = {tuple(r) for r in con.execute("""
        SELECT source_row_id_a, source_row_id_b FROM match_candidates
        WHERE list_contains(?, source_row_id_a) AND list_contains(?, source_row_id_b)
    """, [ids, ids]).fetchall()}
    new = pd.DataFrame([{"id_a": a, "id_b": b, "reason": "manual merge of deals"}
                        for a, b in links if (a, b) not in have], columns=["id_a", "id_b", "reason"])
    insert_candidate_pairs(con, cfg, new, RULE)

    merge_id = "M" + hashlib.sha1(f"{sorted(deal_ids)}|{datetime.now().isoformat()}".encode()).hexdigest()[:12]
    note = (note or "").strip() or "manual merge of deals"
    for k, (a, b) in enumerate(links):
        fix = None
        if k == len(links) - 1 and any(fixes.values()):
            side = "a" if a == anchor else "b"
            fix = {side: {f.split("_", 1)[1]: v for f, v in fixes.items() if v is not None}}
        record_decision(con, cfg, pair_id(a, b), "confirmed", note=note, reviewer=reviewer,
                        rebuild=False, corrections=fix, merge_id=merge_id)
    if rebuild:
        build_deals_and_companies(con, cfg)
    return merge_id


def merge_pairs(con: duckdb.DuckDBPyConnection, merge_id: str) -> list[tuple[str, str]]:
    """Pairs whose latest decision is a confirm from this merge."""
    return [tuple(r) for r in con.execute("""
        SELECT source_row_id_a, source_row_id_b FROM (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset'))
        WHERE rn = 1 AND decision = 'confirmed' AND merge_id = ?
    """, [merge_id]).fetchall()]


def undo_merge(con: duckdb.DuckDBPyConnection, cfg: AppConfig, merge_id: str,
               reviewer: str | None = None, rebuild: bool = True) -> int:
    """Reset every confirm of one manual merge (back to the algorithm). Returns pairs reset."""
    pairs = merge_pairs(con, merge_id)
    for a, b in pairs:
        record_decision(con, cfg, pair_id(a, b), "reset", note=f"undo manual merge {merge_id}",
                        reviewer=reviewer, rebuild=False)
    if pairs and rebuild:
        build_deals_and_companies(con, cfg)
    return len(pairs)


def list_merges(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Active manual merges: merge_id, decided_at, note, n_pairs, deal_id (current merged deal), company."""
    return con.execute("""
        WITH latest AS (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset'))
        SELECT l.merge_id, max(l.decided_at) AS decided_at, any_value(l.note) AS note, count(*) AS n_pairs,
               any_value(s.deal_id) AS deal_id, any_value(d.company_name) AS company,
               any_value(d.round_type) AS round_type, any_value(d.amount_usd) AS amount_usd,
               any_value(d.n_source_rows) AS n_source_rows
        FROM latest l
        LEFT JOIN deal_sources s ON s.source_row_id = l.source_row_id_a
        LEFT JOIN deals d ON d.deal_id = s.deal_id
        WHERE l.rn = 1 AND l.decision = 'confirmed' AND l.merge_id IS NOT NULL
        GROUP BY l.merge_id ORDER BY decided_at DESC
    """).df()
