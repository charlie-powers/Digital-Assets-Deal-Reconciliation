"""Web-verified amounts: data/amount_verifications.csv -> amount_verifications -> deals."""

import duckdb
import pandas as pd
import pytest

from dealrecon.db import connection
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision
from dealrecon.verifications_file import COLUMNS, append_verifications, read_csv


def q(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute(sql, params or []).df()
    finally:
        con.close()


def row(**kw):
    base = {"source_row_id": "block:hx", "verified_amount_usd": "5000000", "source_url": "https://example.com/a",
            "source_name": "Example", "confidence": "high", "reason": "amount_conflict", "note": ""}
    return pd.DataFrame([{**base, **kw}])


def test_append_validates_and_round_trips(tmp_path):
    path = tmp_path / "v.csv"
    assert append_verifications(path, row()) == 1
    append_verifications(path, row(source_row_id="block:hy", verified_amount_usd="", source_url="",
                                   confidence="not_found", reason="undisclosed"))
    df = read_csv(path)
    assert list(df.columns) == COLUMNS and len(df) == 2
    assert df["verified_at"].ne("").all()
    for bad in (row(confidence="sure"), row(source_url="example.com"), row(verified_amount_usd=""),
                row(verified_amount_usd="five"), row(reason="other")):
        with pytest.raises(ValueError):
            append_verifications(path, bad)
    assert len(read_csv(path)) == 2                      # nothing written on a bad batch


def baz_deal(cfg):
    return q(cfg, """SELECT d.* FROM deals d JOIN deal_sources s USING (deal_id)
                     WHERE s.company_name = 'Baz Network'""").iloc[0]


def test_conflict_flag_and_verified_amount(tiny_cfg):
    run_all(tiny_cfg)
    pair = q(tiny_cfg, """SELECT m.pair_id FROM match_candidates m
                          JOIN normalized_deals a ON a.source_row_id = m.source_row_id_a
                          JOIN normalized_deals b ON b.source_row_id = m.source_row_id_b
                          WHERE a.company_name LIKE 'Baz%' AND b.company_name LIKE 'Baz%'""").iloc[0, 0]
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pair, "confirmed")
    d = baz_deal(tiny_cfg)
    assert d["amount_conflict"] and d["amount_source"] == "pitchbook" and pd.isna(d["verification_confidence"])

    anchor = q(tiny_cfg, "SELECT min(source_row_id) FROM deal_sources WHERE deal_id = ?", [d["deal_id"]]).iloc[0, 0]
    append_verifications(tiny_cfg.amount_verifications, row(source_row_id=anchor, verified_amount_usd="11500000"))
    run_all(tiny_cfg)
    d = baz_deal(tiny_cfg)
    assert d["amount_usd"] == 11_500_000 and d["amount_source"] == "verified"
    assert d["amount_conflict"] and d["verification_url"] == "https://example.com/a"
    # original source amounts untouched
    src = q(tiny_cfg, "SELECT amount_usd FROM deal_sources WHERE deal_id = ? ORDER BY 1", [d["deal_id"]])
    assert list(src["amount_usd"]) == [10_000_000, 13_000_000]

    # a newer low-confidence result is recorded but not used for the displayed amount
    append_verifications(tiny_cfg.amount_verifications,
                         row(source_row_id=anchor, verified_amount_usd="1", confidence="low",
                             verified_at="2099-01-01T00:00:00"))
    run_all(tiny_cfg)
    d = baz_deal(tiny_cfg)
    assert d["verification_confidence"] == "low" and d["amount_source"] == "pitchbook"
