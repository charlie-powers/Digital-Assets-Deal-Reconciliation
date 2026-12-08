"""data/review_flags.csv: flagged pairs go back to review, first in the queue."""

import duckdb
import pandas as pd

from dealrecon.flags_file import COLUMNS
from dealrecon.pipeline import run_all
from dealrecon.queries import DealFilters, review_queue


def test_flagged_auto_merge_returns_to_top_of_queue(tiny_cfg):
    run_all(tiny_cfg)
    con = duckdb.connect(str(tiny_cfg.database), read_only=True)
    pair = con.execute("SELECT source_row_id_a, source_row_id_b FROM match_candidates "
                       "WHERE status = 'auto_merged' LIMIT 1").fetchone()
    con.close()
    pd.DataFrame([[pair[1], pair[0], "flagged by lookup", "https://example.com/x", "two rounds", "2026-12-08"]],
                 columns=COLUMNS).to_csv(tiny_cfg.review_flags, index=False)
    run_all(tiny_cfg)
    con = duckdb.connect(str(tiny_cfg.database), read_only=True)
    try:
        row = con.execute("SELECT status, reason, review_flag, review_flag_url FROM match_candidates "
                          "WHERE source_row_id_a = ? AND source_row_id_b = ?", list(pair)).fetchone()
        q = review_queue(con, DealFilters())
    finally:
        con.close()
    assert row[0] == "needs_review" and row[1].startswith("flagged by lookup") and row[3] == "https://example.com/x"
    assert q.iloc[0]["review_flag"] == "flagged by lookup"
