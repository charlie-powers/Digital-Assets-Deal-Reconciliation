"""Per-row corrections on the review card: saved with Match OR Not a match, re-applied on reruns."""

import datetime as dt

import duckdb
import pandas as pd
import pytest

from dealrecon.clustering import pick_close_date
from dealrecon.db import connection
from dealrecon.master import col, master_list
from dealrecon.pipeline import run_all
from dealrecon.review import clean_corrections, record_decision

BAZ_PAIR = """SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b FROM match_candidates m
              JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
              JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
              WHERE x.company_name LIKE 'Baz%' AND y.company_name LIKE 'Baz%'"""
DEAL_OF = """SELECT d.deal_id, d.amount_usd, d.amount_source, d.round_type, d.close_date, d.date_source
             FROM deals d JOIN deal_sources s USING (deal_id) WHERE s.source_row_id = ?"""


def q1(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute(sql, params or []).fetchone()
    finally:
        con.close()


def test_not_a_match_corrections_apply_to_each_rows_own_deal(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = q1(tiny_cfg, BAZ_PAIR)
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "rejected", note="different rounds", corrections={
            "a": {"amount_usd": 9_000_000, "round": "series A", "date": dt.date(2020, 3, 1),
                  "source_url": "https://example.com/a"},
            "b": {"amount_usd": 14_000_000}})
    run_all(tiny_cfg)                                       # re-applied from the CSV on every rerun
    da, db_ = q1(tiny_cfg, DEAL_OF, [a]), q1(tiny_cfg, DEAL_OF, [b])
    assert da[0] != db_[0]                                  # still two deals
    assert da[1:5] == (9_000_000, "manual", "series A", dt.date(2020, 3, 1)) and da[5] == "manual_block"
    assert db_[1:3] == (14_000_000, "manual")
    # committed decisions file holds the corrections
    df = pd.read_csv(tiny_cfg.review_decisions, dtype=str, keep_default_na=False)
    r = df.iloc[-1]
    assert (r["a_amount_usd"], r["a_date"], r["a_round"], r["a_source_url"], r["b_amount_usd"]) == \
        ("9000000", "2020-03-01", "series A", "https://example.com/a", "14000000")
    # original source values untouched
    with connection(tiny_cfg) as con:
        m, _ = master_list(con, tiny_cfg)
    row = m[m[col("block", "Row ID")] == a].iloc[0]
    assert row[col("block", "Amount ($M)")] == 10.0 and row[col("block", "Round")] == "Strategic"
    assert row[col("consolidation", "Amount ($M)")] == 9.0


def test_match_corrections_feed_the_merged_deal_and_undo_drops_them(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = q1(tiny_cfg, BAZ_PAIR)
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed", corrections={
            "b": {"amount_usd": 12_500_000, "date": "2020-01-20", "round": "strategic"}})
    d = q1(tiny_cfg, DEAL_OF, [a])
    assert d == q1(tiny_cfg, DEAL_OF, [b])                  # merged
    assert d[1:5] == (12_500_000, "manual", "strategic", dt.date(2020, 1, 20))
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "reset")
    assert q1(tiny_cfg, DEAL_OF, [b])[2] != "manual"        # undo drops the pair's corrections


def test_corrections_need_y_or_n_and_valid_values(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = q1(tiny_cfg, BAZ_PAIR)
    with connection(tiny_cfg) as con:
        with pytest.raises(ValueError):
            record_decision(con, tiny_cfg, pid, "skipped", corrections={"a": {"amount_usd": 1e6}})
        with pytest.raises(ValueError):
            record_decision(con, tiny_cfg, pid, "rejected", corrections={"a": {"source_url": "javascript:x"}})
    with pytest.raises(ValueError):
        clean_corrections({"a": {"amount_usd": -1}})
    with pytest.raises(ValueError):
        clean_corrections({"c": {"amount_usd": 1}})
    assert clean_corrections({"a": {"amount_usd": None, "round": "  "}}) == {k: None for k in clean_corrections({})}


def test_latest_manual_date_wins_between_override_and_correction():
    rows = [{"source": "block", "source_row_id": "b1", "close_date": None, "announce_date": dt.date(2021, 1, 5)},
            {"source": "pitchbook", "source_row_id": "p1", "close_date": dt.date(2021, 2, 1), "announce_date": None}]
    prio = {"pitchbook": 0, "block": 1}
    assert pick_close_date(rows, prio)[0] == dt.date(2021, 2, 1)
    keep_b = {"b1": pd.Timestamp("2026-01-01")}
    fix_p = {"p1": {"at": pd.Timestamp("2026-02-01"), "value": dt.date(2021, 3, 3)}}
    assert pick_close_date(rows, prio, keep_b)[0] == dt.date(2021, 1, 5)
    date, source, _ = pick_close_date(rows, prio, keep_b, fix_p)
    assert (date, source) == (dt.date(2021, 3, 3), "manual_pitchbook")
