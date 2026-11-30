"""Blocking: generate candidate pairs without comparing every row to every row.

Two included rows become a candidate pair only if
    (same website_domain  OR  same first-N chars of normalized name)
    AND their match years are at most `max_year_gap` apart.

(The year condition is applied to both keys. It loses nothing: deals more than
180 days apart are rejected by a hard rule anyway.)

Implemented as two equi-joins in DuckDB (UNION), which scales to millions of rows;
an OR inside one join would force a nested-loop comparison.
"""

from __future__ import annotations

import logging
from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig

log = logging.getLogger(__name__)

# Canonical pair order: (source, source_row_id) of a < b. Cross-source pairs are
# therefore always a = block, b = pitchbook (alphabetical).
_ORDER = "(a.source < b.source OR (a.source = b.source AND a.source_row_id < b.source_row_id))"


def generate_candidates(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return (pairs with columns id_a, id_b, block_keys) and blocking statistics."""
    b = cfg.matching.get("blocking", {})
    gap = int(b.get("max_year_gap", 1))
    warn_size = int(b.get("warn_block_size", 5000))

    sql = f"""
        WITH d AS (
            SELECT source, source_row_id, website_domain, name_prefix, match_year
            FROM normalized_deals WHERE included
        ),
        pairs AS (
            SELECT a.source_row_id AS id_a, b.source_row_id AS id_b, 'domain' AS block_key
            FROM d a JOIN d b ON a.website_domain = b.website_domain
            WHERE {_ORDER} AND abs(a.match_year - b.match_year) <= {gap}
            UNION ALL
            SELECT a.source_row_id, b.source_row_id, 'name_prefix'
            FROM d a JOIN d b ON a.name_prefix = b.name_prefix
            WHERE {_ORDER} AND abs(a.match_year - b.match_year) <= {gap}
        )
        SELECT id_a, id_b,
               array_to_string(list_sort(list_distinct(list(block_key))), '+') AS block_keys
        FROM pairs
        GROUP BY id_a, id_b
        ORDER BY id_a, id_b
    """
    pairs = con.execute(sql).df()

    n_rows = con.execute("SELECT count(*) FROM normalized_deals WHERE included").fetchone()[0]
    biggest = con.execute("""
        SELECT name_prefix, count(*) AS n FROM normalized_deals
        WHERE included AND name_prefix IS NOT NULL
        GROUP BY 1 ORDER BY n DESC LIMIT 1
    """).fetchone()
    if biggest and biggest[1] > warn_size:
        log.warning("Name-prefix block '%s' has %d rows; consider a longer name_prefix_length",
                    biggest[0], biggest[1])

    by_key = pairs["block_keys"].value_counts().to_dict() if len(pairs) else {}
    stats = {
        "rows_compared": int(n_rows),
        "all_vs_all_pairs": int(n_rows * (n_rows - 1) // 2),
        "candidate_pairs": int(len(pairs)),
        "pairs_by_block_key": {k: int(v) for k, v in by_key.items()},
        "largest_name_block": {"prefix": biggest[0], "rows": int(biggest[1])} if biggest else None,
    }
    if stats["all_vs_all_pairs"]:
        stats["reduction_pct"] = round(100 * (1 - stats["candidate_pairs"] / stats["all_vs_all_pairs"]), 3)
    log.info("blocking: %d rows -> %d candidate pairs (all-vs-all would be %d)",
             n_rows, len(pairs), stats["all_vs_all_pairs"])
    return pairs, stats
