"""Manual row overrides (overrides_file.py) and queue grouping (queue_groups.py)."""

import duckdb
import pandas as pd
import pytest

from dealrecon.db import connection
from dealrecon.overrides_file import append_overrides, read_overrides
from dealrecon.pipeline import run_all
from dealrecon.queries import queued_pairs, review_queue, DealFilters
from dealrecon.queue_groups import (bulk_status, conflict_groups, duplicate_risk, intransitive_pairs, n_guard,
                                    norm_label, row_suggestion_conflicts)

BAZ_PAIR = """SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b FROM match_candidates m
              JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
              JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
              WHERE x.company_name LIKE 'Baz%' AND y.company_name LIKE 'Baz%'"""
DEAL_OF = """SELECT d.deal_id, d.amount_usd, d.amount_source, d.company_name
             FROM deals d JOIN deal_sources s USING (deal_id) WHERE s.source_row_id = ?"""


def q(cfg, sql, params=None, one=True):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        cur = con.execute(sql, params or [])
        return cur.fetchone() if one else cur.fetchall()
    finally:
        con.close()


# --------------------------------------------------------------------------- overrides file
def test_override_validation(tmp_path):
    p = tmp_path / "o.csv"
    assert append_overrides(p, [{"source_row_id": "block:h1", "field": "amount_usd", "value": ""}]) == 1
    for bad in ({"field": "colour", "value": "x"}, {"field": "amount_usd", "value": "-5"},
                {"field": "company_name", "value": ""}, {"field": "exclude", "value": "maybe"},
                {"field": "amount_usd", "value": "1", "source_url": "ftp://x"}):
        with pytest.raises(ValueError):
            append_overrides(p, [{"source_row_id": "block:h1", **bad}])
    assert len(read_overrides(p)) == 1          # nothing written on a bad row


def test_overrides_fix_amount_name_and_exclude(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = q(tiny_cfg, BAZ_PAIR)
    append_overrides(tiny_cfg.row_overrides, [
        {"source_row_id": a, "field": "amount_usd", "value": "1234000", "note": "GBP converted"},
        {"source_row_id": a, "field": "company_name", "value": "Baz Renamed"},
    ])
    run_all(tiny_cfg)
    deal = q(tiny_cfg, DEAL_OF, [a])
    assert deal[1:3] == (1_234_000, "manual")
    names = {r[0] for r in q(tiny_cfg, "SELECT company_name FROM deals", one=False)}
    assert "Baz Renamed" in names
    # source values untouched
    assert q(tiny_cfg, "SELECT amount_usd FROM deal_sources WHERE source_row_id = ?", [a])[0] != 1_234_000

    # a blank amount drops the row's amount; exclude removes the row and its queued pairs
    append_overrides(tiny_cfg.row_overrides, [{"source_row_id": a, "field": "amount_usd", "value": ""},
                                              {"source_row_id": b, "field": "exclude", "value": "true"}])
    run_all(tiny_cfg)
    assert q(tiny_cfg, "SELECT count(*) FROM deal_sources WHERE source_row_id = ?", [b])[0] == 0
    with connection(tiny_cfg) as con:
        assert pid not in set(review_queue(con, DealFilters())["pair_id"])
        assert pid not in set(queued_pairs(con)["pair_id"])


def test_renamed_row_leaves_its_website_company(tiny_cfg):
    """A row a reviewer moved to another company by name no longer joins its website's company."""
    run_all(tiny_cfg)
    rows = q(tiny_cfg, """
        SELECT d.company_id, d.deal_id, any_value(s.source_row_id) FROM deals d JOIN deal_sources s USING (deal_id)
        WHERE d.company_id IN (SELECT company_id FROM companies WHERE website_domain IS NOT NULL AND n_deals >= 2)
          AND d.n_source_rows = 1
        GROUP BY ALL ORDER BY 1, 2 LIMIT 1""", one=False)
    cid, did, rid = rows[0]
    append_overrides(tiny_cfg.row_overrides, [{"source_row_id": rid, "field": "company_name",
                                               "value": "Qux Split Protocol"}])
    run_all(tiny_cfg)
    new_cid, name = q(tiny_cfg, "SELECT company_id, company_name FROM deals WHERE deal_id = ?", [did])
    assert new_cid != cid and name == "Qux Split Protocol"
    assert q(tiny_cfg, "SELECT canonical_name FROM companies WHERE company_id = ?", [new_cid])[0] == "Qux Split Protocol"


# --------------------------------------------------------------------------- queue groups
def _pairs(rows):
    cols = ["pair_id", "source_row_id_a", "source_row_id_b", "round_norm_a", "round_norm_b",
            "date_a", "date_b", "amount_a", "amount_b"]
    df = pd.DataFrame(rows, columns=cols)
    df["company_a"], df["company_b"], df["review_flag"] = "X", "X", None
    return df


def _pre(rec, conf="medium", **fix):
    base = {k: "" for k in ("a_amount_usd", "a_date", "a_round", "b_amount_usd", "b_date", "b_round")}
    return {"recommendation": rec, "confidence": conf, "rationale": "", "source_url": "https://x.com", **base, **fix}


D1, D2 = pd.Timestamp("2024-01-01"), pd.Timestamp("2024-02-15")


def test_norm_label():
    assert norm_label("Seed Round") == norm_label("seed") == norm_label("seed-round")


def test_clashing_suggestions_and_intransitive_calls_make_one_group():
    pairs = _pairs([("p1", "r1", "r2", "seed", "seed", D1, D1, 1e6, 1e6),
                    ("p2", "r1", "r3", "seed", "seed", D1, D1, 1e6, 2e6),
                    ("p3", "r3", "r4", "seed", "seed", D1, D1, 2e6, 2e6),    # connected through r3
                    ("p4", "r8", "r9", "seed", "seed", D1, D1, 1e6, 1e6)])   # unrelated
    pre = {("r1", "r2"): _pre("Y", a_amount_usd="2500000"), ("r1", "r3"): _pre("Y", a_amount_usd="4000000"),
           ("r3", "r4"): _pre("N"), ("r8", "r9"): _pre("Y")}
    assert set(row_suggestion_conflicts(pairs, pre)) == {"r1"}
    groups = conflict_groups(pairs, pre, {})
    assert set(groups) == {"p1", "p2", "p3"} and len(set(groups.values())) == 1
    tri = _pairs([("t1", "a", "b", "seed", "seed", D1, D1, 1, 1), ("t2", "b", "c", "seed", "seed", D1, D1, 1, 1),
                  ("t3", "a", "c", "seed", "seed", D1, D1, 1, 1)])
    assert intransitive_pairs(tri, {("a", "b"): _pre("Y"), ("b", "c"): _pre("Y"), ("a", "c"): _pre("N")}) == \
        {"t1", "t2", "t3"}
    # equal suggestions in different spellings are not a clash
    same = {("r1", "r2"): _pre("Y", a_round="Seed Round"), ("r1", "r3"): _pre("Y", a_round="seed"),
            ("r3", "r4"): _pre("Y"), ("r8", "r9"): _pre("Y")}
    assert conflict_groups(pairs, same, {}) == {}


def test_flags_put_pairs_in_conflicts_or_duplicate_risk():
    pairs = _pairs([("p1", "r1", "r2", "seed", "seed", D1, D1, 1e6, 1e6),
                    ("p2", "r5", "r6", "seed", "seed", D1, D1, 1e6, 1e6)])
    flags = {frozenset(("r1", "r2")): "conflict", frozenset(("r6", "r5")): "duplicate risk"}
    assert set(conflict_groups(pairs, {}, flags)) == {"p1"}
    assert duplicate_risk(pairs, flags) == {"p2"}


def test_n_guard_and_bulk_status():
    pairs = _pairs([
        ("y_med", "a1", "b1", "seed", "series_a", D1, D2, 1e6, 5e6),
        ("n_far", "a2", "b2", "seed", "seed", D1, pd.Timestamp("2024-06-01"), 1e6, 1e6),   # > 60 days
        ("n_close", "a3", "b3", "seed", "seed", D1, D2, 1.0e6, 1.1e6),                    # guard
        ("n_missing", "a4", "b4", "seed", "seed", D1, D2, 1.0e6, None),                   # guard (missing)
        ("n_diffamt", "a5", "b5", "seed", "seed", D1, D2, 1.0e6, 3e6),                    # amounts differ
        ("n_unknown", "a6", "b6", "unknown", "unknown", D1, D1, 1e6, 1e6),                # no known round
        ("unsure", "a7", "b7", "seed", "seed", D1, D1, 1e6, 1e6),
        ("y_low", "a8", "b8", "seed", "seed", D1, D1, 1e6, 1e6),
        ("dup", "a9", "b9", "seed", "series_a", D1, D1, 1e6, 1e6),
    ])
    pre = {("a1", "b1"): _pre("Y"), ("a2", "b2"): _pre("N", "high"), ("a3", "b3"): _pre("N"),
           ("a4", "b4"): _pre("N"), ("a5", "b5"): _pre("N"), ("a6", "b6"): _pre("N"),
           ("a7", "b7"): _pre("unsure", "low"), ("a8", "b8"): _pre("Y", "low"), ("a9", "b9"): _pre("Y", "high")}
    flags = {frozenset(("a9", "b9")): "duplicate risk"}
    bs = bulk_status(pairs, pre, flags).set_index("pair_id")
    assert set(bs.index[bs["bulk"]]) == {"y_med", "n_far", "n_diffamt", "n_unknown"}
    assert bs.loc["dup", "why_manual"] == "duplicate risk"
    assert bs.loc["unsure", "why_manual"] == bs.loc["y_low", "why_manual"] == "unsure / low confidence"
    assert n_guard(pairs.set_index("pair_id").loc[["n_close"]].reset_index().iloc[0])
