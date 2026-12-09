"""Read-only query helpers used by the Streamlit pages.

Keeping SQL here (not in the page files) means pages 2-3 can reuse it and the
UI code stays about layout only.
"""

from __future__ import annotations

import json

from dataclasses import dataclass
from typing import Any

import duckdb
import pandas as pd


@dataclass
class DealFilters:
    """Sidebar filters. None = no filter."""
    year_min: int | None = None
    year_max: int | None = None
    round_types: list[str] | None = None
    amount_min_usd: float | None = None
    amount_max_usd: float | None = None


def has_data(con: duckdb.DuckDBPyConnection) -> bool:
    try:
        return con.execute("SELECT count(*) FROM deals").fetchone()[0] > 0
    except duckdb.Error:
        return False


def summary_stats(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Headline numbers for the top of the Reconciliation page."""
    q = lambda sql: con.execute(sql).fetchone()[0] or 0  # noqa: E731
    by_source = con.execute("""
        SELECT source, count(*) AS rows_read, count(*) FILTER (WHERE included) AS included,
               count(*) FILTER (WHERE NOT included) AS dropped
        FROM normalized_deals GROUP BY source
    """).df().set_index("source").to_dict(orient="index")
    drops = con.execute("""
        SELECT source, drop_reason, count(*) AS n FROM normalized_deals
        WHERE NOT included GROUP BY ALL ORDER BY source, n DESC
    """).df()
    pair_status = dict(con.execute(
        "SELECT status, count(*) FROM match_candidates GROUP BY status").fetchall())
    coverage = dict(con.execute(
        "SELECT source_coverage, count(*) FROM deals GROUP BY source_coverage").fetchall())
    return {
        "by_source": by_source,
        "drops": drops,
        "candidate_pairs": q("SELECT count(*) FROM match_candidates"),
        "pair_status": pair_status,
        "auto_merged": pair_status.get("auto_merged", 0),
        "needs_review": pair_status.get("needs_review", 0),
        "confirmed": pair_status.get("confirmed", 0),
        "deals": q("SELECT count(*) FROM deals"),
        "companies": q("SELECT count(*) FROM companies"),
        "block_only": coverage.get("block", 0),
        "pitchbook_only": coverage.get("pitchbook", 0),
        "matched": coverage.get("block+pitchbook", 0),
        "date_discrepancies": q("SELECT count(*) FROM deals WHERE source_coverage = 'block+pitchbook' AND date_diff_days > 0"),
    }


def filter_options(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    row = con.execute("SELECT min(year(close_date)), max(year(close_date)), max(amount_usd) FROM deals").fetchone()
    rounds = [r[0] for r in con.execute(
        "SELECT DISTINCT round_type FROM deals WHERE round_type IS NOT NULL ORDER BY 1").fetchall()]
    return {"year_min": row[0], "year_max": row[1], "amount_max": row[2] or 0, "round_types": rounds}


def _deal_where(f: DealFilters, alias: str = "d") -> tuple[str, list[Any]]:
    clauses, params = [], []
    if f.year_min is not None:
        clauses.append(f"year({alias}.close_date) >= ?"); params.append(f.year_min)
    if f.year_max is not None:
        clauses.append(f"year({alias}.close_date) <= ?"); params.append(f.year_max)
    if f.round_types:
        clauses.append(f"list_contains(?, {alias}.round_type)"); params.append(list(f.round_types))
    if f.amount_min_usd is not None:
        clauses.append(f"{alias}.amount_usd >= ?"); params.append(f.amount_min_usd)
    if f.amount_max_usd is not None:
        clauses.append(f"{alias}.amount_usd <= ?"); params.append(f.amount_max_usd)
    return (" AND ".join(clauses) or "TRUE"), params


def deals_table(con: duckdb.DuckDBPyConnection, coverage: str, f: DealFilters) -> pd.DataFrame:
    """Deals by coverage ('block+pitchbook', 'block', 'pitchbook'), with each source's values."""
    where, params = _deal_where(f)
    return con.execute(f"""
        SELECT d.deal_id, d.company_name, c.website_domain, d.round_type, d.amount_usd, d.close_date,
               d.date_source, d.date_diff_days, round(d.amount_diff_pct, 1) AS amount_diff_pct,
               d.amount_conflict, d.amount_source,
               max(coalesce(s.close_date, s.announce_date)) FILTER (WHERE s.source = 'block') AS block_date,
               max(s.close_date)      FILTER (WHERE s.source = 'pitchbook') AS pitchbook_date,
               max(s.amount_usd)      FILTER (WHERE s.source = 'block')     AS block_amount,
               max(s.amount_usd)      FILTER (WHERE s.source = 'pitchbook') AS pitchbook_amount,
               max(s.round_type)      FILTER (WHERE s.source = 'block')     AS block_round,
               max(s.round_type)      FILTER (WHERE s.source = 'pitchbook') AS pitchbook_round,
               max(s.source_category) FILTER (WHERE s.source = 'block')     AS block_category,
               max(s.source_category) FILTER (WHERE s.source = 'pitchbook') AS pitchbook_category,
               d.lead_investors, d.n_source_rows, d.company_id
        FROM deals d
        LEFT JOIN companies c USING (company_id)
        JOIN deal_sources s USING (deal_id)
        WHERE d.source_coverage = ? AND {where}
        GROUP BY ALL
        ORDER BY d.close_date DESC, d.company_name
    """, [coverage, *params]).df()


AMOUNT_CHECK_SQL = """
    SELECT d.deal_id, min(s.source_row_id) AS anchor_row_id, d.company_name, c.website_domain,
           d.round_type, d.close_date, year(d.close_date) AS year, d.source_coverage,
           string_agg(printf('%.2f', s.amount_usd / 1e6), ' / ' ORDER BY s.source_row_id)
               FILTER (WHERE s.source = 'block' AND s.amount_usd IS NOT NULL) AS block_amounts_m,
           string_agg(printf('%.2f', s.amount_usd / 1e6), ' / ' ORDER BY s.source_row_id)
               FILTER (WHERE s.source = 'pitchbook' AND s.amount_usd IS NOT NULL) AS pitchbook_amounts_m,
           max(s.amount_usd) AS max_source_amount,
           d.amount_usd, d.amount_source, d.amount_conflict, round(d.amount_diff_pct, 1) AS amount_diff_pct,
           CASE WHEN d.amount_conflict THEN 'amount_conflict' ELSE 'undisclosed' END AS reason,
           d.verified_amount_usd, d.verification_confidence, d.verification_source, d.verification_url
    FROM deals d
    LEFT JOIN companies c USING (company_id)
    JOIN deal_sources s USING (deal_id)
    GROUP BY ALL
    HAVING d.amount_conflict OR (d.source_coverage = 'block' AND max(s.amount_usd) IS NULL)
"""


def amount_checks(con: duckdb.DuckDBPyConnection, pending_only: bool = False) -> pd.DataFrame:
    """Deals whose amount needs a web check: source amounts conflict, or a Block-only
    deal with no amount. pending_only = not verified yet. Conflicts first (largest
    first), then undisclosed deals newest first."""
    where = "WHERE verification_confidence IS NULL" if pending_only else ""
    return con.execute(f"""
        SELECT * FROM ({AMOUNT_CHECK_SQL}) {where}
        ORDER BY amount_conflict DESC, max_source_amount DESC NULLS LAST, close_date DESC, deal_id
    """).df()


def date_discrepancies(con: duckdb.DuckDBPyConnection, f: DealFilters) -> pd.DataFrame:
    df = deals_table(con, "block+pitchbook", f)
    return df[df["date_diff_days"] > 0].sort_values("date_diff_days", ascending=False)


# Rows excluded by the latest manual row override (overrides_file.py).
EXCLUDED_ROWS_SQL = """
    SELECT source_row_id FROM (
        SELECT source_row_id, value, row_number() OVER (PARTITION BY source_row_id ORDER BY set_at DESC) AS rn
        FROM row_overrides WHERE field = 'exclude')
    WHERE rn = 1 AND lower(value) = 'true'"""


def review_queue(con: duckdb.DuckDBPyConnection, f: DealFilters) -> pd.DataFrame:
    """Pairs waiting for review: possible tranches first, then flagged pairs, then highest score. Filters match if either side matches.
    Pairs with a row excluded by a manual row override (not a funding round) are left out."""
    clauses, params = ["m.status = 'needs_review'", f"m.source_row_id_a NOT IN ({EXCLUDED_ROWS_SQL})",
                       f"m.source_row_id_b NOT IN ({EXCLUDED_ROWS_SQL})"], []
    if f.year_min is not None:
        clauses.append("greatest(a.match_year, b.match_year) >= ?"); params.append(f.year_min)
    if f.year_max is not None:
        clauses.append("least(a.match_year, b.match_year) <= ?"); params.append(f.year_max)
    if f.round_types:
        clauses.append("(list_contains(?, a.round_type_normalized) OR list_contains(?, b.round_type_normalized))")
        params += [list(f.round_types), list(f.round_types)]
    if f.amount_min_usd is not None:
        clauses.append("greatest(a.amount_usd, b.amount_usd) >= ?"); params.append(f.amount_min_usd)
    if f.amount_max_usd is not None:
        clauses.append("least(a.amount_usd, b.amount_usd) <= ?"); params.append(f.amount_max_usd)
    return con.execute(f"""
        SELECT m.pair_id, m.match_pass, m.total_score, m.reason, m.review_flag, m.review_flag_url,
               a.company_name AS company_a, a.source AS source_a, a.round_type AS round_a,
               b.company_name AS company_b, b.source AS source_b, b.round_type AS round_b,
               m.date_gap_days, round(m.amount_diff_pct, 1) AS amount_diff_pct
        FROM match_candidates m
        JOIN normalized_deals a ON a.source_row_id = m.source_row_id_a
        JOIN normalized_deals b ON b.source_row_id = m.source_row_id_b
        WHERE {' AND '.join(clauses)}
        ORDER BY coalesce(m.auto_rule = 'tranche_check', false) DESC, (m.review_flag IS NOT NULL) DESC,
                 m.total_score DESC, m.pair_id
    """, params).df()


def queued_pairs(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every queued pair (no filters) with both rows' values, for queue_groups (conflicts, duplicate
    risk, bulk approval). Pairs with a row excluded by a manual row override are left out."""
    return con.execute(f"""
        SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b, m.review_flag, m.total_score,
               a.company_name AS company_a, b.company_name AS company_b,
               a.source AS source_a, b.source AS source_b, a.round_type AS round_a, b.round_type AS round_b,
               a.round_type_normalized AS round_norm_a, b.round_type_normalized AS round_norm_b,
               a.match_date AS date_a, b.match_date AS date_b, a.amount_usd AS amount_a, b.amount_usd AS amount_b
        FROM match_candidates m
        JOIN normalized_deals a ON a.source_row_id = m.source_row_id_a
        JOIN normalized_deals b ON b.source_row_id = m.source_row_id_b
        WHERE m.status = 'needs_review'
          AND m.source_row_id_a NOT IN ({EXCLUDED_ROWS_SQL}) AND m.source_row_id_b NOT IN ({EXCLUDED_ROWS_SQL})
        ORDER BY m.total_score DESC, m.pair_id
    """).df()


def pair_detail(con: duckdb.DuckDBPyConnection, pair_id: str,
                link_columns: dict[str, str] | None = None) -> tuple[dict, dict, dict] | None:
    """(pair row, side A row, side B row) for the review card.

    link_columns: source -> original column holding a link to the deal (from the
    column map's link_column); its value is added to each side as "source_link"."""
    pair = con.execute("SELECT * FROM match_candidates WHERE pair_id = ?", [pair_id]).df()
    if pair.empty:
        return None
    p = pair.iloc[0].to_dict()
    rows = con.execute("SELECT * FROM normalized_deals WHERE source_row_id IN (?, ?)",
                       [p["source_row_id_a"], p["source_row_id_b"]]).df().set_index("source_row_id")
    links = {}
    for rid, source, rec in con.execute("SELECT source_row_id, source, raw_record FROM raw_deals "
                                        "WHERE source_row_id IN (?, ?)",
                                        [p["source_row_id_a"], p["source_row_id_b"]]).fetchall():
        col = (link_columns or {}).get(source)
        links[rid] = (json.loads(rec).get(col) or None) if col and rec else None
    side = lambda rid: {**rows.loc[rid].to_dict(), "source_row_id": rid, "source_link": links.get(rid)}  # noqa: E731
    return p, side(p["source_row_id_a"]), side(p["source_row_id_b"])


def recent_decisions(con: duckdb.DuckDBPyConnection, limit: int = 200) -> pd.DataFrame:
    return con.execute("""
        SELECT r.decided_at, r.decision, r.note, r.reviewer, r.algo_status, r.total_score,
               a.company_name AS company_a, b.company_name AS company_b, m.pair_id,
               r.source_row_id_a, r.source_row_id_b
        FROM review_log r
        LEFT JOIN normalized_deals a ON a.source_row_id = r.source_row_id_a
        LEFT JOIN normalized_deals b ON b.source_row_id = r.source_row_id_b
        LEFT JOIN match_candidates m
               ON m.source_row_id_a = r.source_row_id_a AND m.source_row_id_b = r.source_row_id_b
        ORDER BY r.decided_at DESC, r.review_id DESC
        LIMIT ?
    """, [limit]).df()


def ingest_log(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    return con.execute("SELECT * FROM ingest_log ORDER BY source, source_file").df()
