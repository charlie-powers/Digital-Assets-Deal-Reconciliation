"""Field rules for merged deals: one function (clustering.merge_fields) for every merge."""

import duckdb
import pandas as pd
import pytest

from dealrecon.clustering import merge_fields
from dealrecon.db import connection
from dealrecon.normalize import Normalizer
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision
from dealrecon.verifications_file import record_manual_amount

PRIO = {"pitchbook": 0, "block": 1}


def row(source, rid, **kw):
    base = {"source": source, "source_row_id": rid, "company_name": "Foo", "round_type_normalized": "seed",
            "is_extension": False, "amount_usd": None, "close_date": None, "announce_date": None,
            "lead_investors": None, "investors": None, "source_category": None}
    return {**base, **kw}


def ver(conf, amount, at):
    return {"confidence": conf, "verified_amount_usd": amount, "verified_at": pd.Timestamp(at),
            "source_url": "https://example.com", "source_name": "x"}


def test_amount_priority_manual_verified_pitchbook_block():
    rows = [row("block", "b1", amount_usd=2e6), row("pitchbook", "p1", amount_usd=3e6)]
    assert merge_fields(rows, PRIO)["amount_usd"] == 3e6                         # PitchBook > Block
    assert merge_fields([rows[0]], PRIO)["amount_source"] == "block"
    v = {"b1": ver("high", 4e6, "2026-12-01")}
    assert merge_fields(rows, PRIO, v)["amount_source"] == "verified"
    v["p1"] = ver("manual", 5e6, "2026-01-01")                                    # older, still wins
    m = merge_fields(rows, PRIO, v)
    assert m["amount_usd"] == 5e6 and m["amount_source"] == "manual"
    low = {"b1": ver("low", 9e6, "2026-12-01")}
    assert merge_fields(rows, PRIO, low)["amount_usd"] == 3e6                    # low never displayed


def test_name_pitchbook_else_longest_untruncated():
    rows = [row("block", "b1", company_name="Foo Labs International"), row("pitchbook", "p1", company_name="Foo")]
    assert merge_fields(rows, PRIO)["company_name"] == "Foo"
    blocks = [row("block", "b1", company_name="Foo Labs Interna..."), row("block", "b2", company_name="Foo Labs")]
    assert merge_fields(blocks, PRIO)["company_name"] == "Foo Labs"


def test_round_most_specific_wins():
    rows = [row("pitchbook", "p1", round_type_normalized="strategic"),
            row("block", "b1", round_type_normalized="series A")]
    assert merge_fields(rows, PRIO)["round_type"] == "series A"
    rows = [row("pitchbook", "p1", round_type_normalized="unknown"),
            row("block", "b1", round_type_normalized="strategic")]
    assert merge_fields(rows, PRIO)["round_type"] == "strategic"


def test_investors_union_and_categories_unmerged(cfg):
    norm = Normalizer(cfg.normalization)
    rows = [row("pitchbook", "p1", lead_investors="Halcyon Ventures, Polychain Capital", source_category="Fintech"),
            row("block", "b1", lead_investors="Polychain Capital; Paradigm", source_category="DeFi")]
    m = merge_fields(rows, PRIO, norm=norm)
    assert [x.strip() for x in m["lead_investors"].split(";")] == ["Halcyon Ventures", "Polychain Capital", "Paradigm"]
    assert m["source_categories"] == "pitchbook: Fintech | block: DeFi"


def test_manual_amount_on_match_overrides_everything(tiny_cfg):
    run_all(tiny_cfg)
    con = duckdb.connect(str(tiny_cfg.database), read_only=True)
    pid, a = con.execute("""SELECT m.pair_id, m.source_row_id_a FROM match_candidates m
                            JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
                            JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
                            WHERE x.company_name LIKE 'Baz%' AND y.company_name LIKE 'Baz%'""").fetchone()
    con.close()
    with connection(tiny_cfg) as con:
        record_manual_amount(con, tiny_cfg.amount_verifications, a, 12_340_000, "", "checked")
        record_decision(con, tiny_cfg, pid, "confirmed")
    run_all(tiny_cfg)                                   # survives a full rerun
    con = duckdb.connect(str(tiny_cfg.database), read_only=True)
    d = con.execute("""SELECT d.amount_usd, d.amount_source FROM deals d JOIN deal_sources s USING (deal_id)
                       WHERE s.source_row_id = ?""", [a]).fetchone()
    src = con.execute("SELECT amount_usd FROM deal_sources WHERE source_row_id = ?", [a]).fetchone()[0]
    con.close()
    assert d == (12_340_000, "manual") and src != 12_340_000     # source amounts untouched


def test_round_override_beats_most_specific():
    rows = [row("block", "b1", round_type_normalized="strategic"),
            row("pitchbook", "p1", round_type_normalized="series A")]
    assert merge_fields(rows, PRIO)["round_type"] == "series A"
    assert merge_fields(rows, PRIO)["round_source"] == "rule"
    pick_b = {"b1": {"at": pd.Timestamp("2026-01-01"), "from_row": "b1", "typed": None}}
    m = merge_fields(rows, PRIO, round_ovr=pick_b)
    assert m["round_type"] == "strategic" and m["round_source"] == "manual"
    newer_typed = {**pick_b, "p1": {"at": pd.Timestamp("2026-02-01"), "from_row": None, "typed": "seed"}}
    assert merge_fields(rows, PRIO, round_ovr=newer_typed)["round_type"] == "seed"     # latest wins


def _baz_pair(cfg):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute("""SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b FROM match_candidates m
                              JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
                              JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
                              WHERE x.company_name LIKE 'Baz%' AND y.company_name LIKE 'Baz%'""").fetchone()
    finally:
        con.close()


def _deal_round(cfg, rid):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute("""SELECT d.round_type FROM deals d JOIN deal_sources s USING (deal_id)
                              WHERE s.source_row_id = ?""", [rid]).fetchone()[0]
    finally:
        con.close()


def test_round_override_on_match_persists_and_undo_drops_it(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = _baz_pair(tiny_cfg)
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed", round_typed="Series A")
    run_all(tiny_cfg)                                   # survives a full rerun (CSV round-trip)
    assert _deal_round(tiny_cfg, a) == "series A"           # typed round normalized like source labels
    df = pd.read_csv(tiny_cfg.review_decisions, dtype=str, keep_default_na=False)
    assert df["round_typed"].tolist() == ["Series A"] and df["round_from_row"].tolist() == [""]
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed", round_from_row=a)
    assert _deal_round(tiny_cfg, a) == "strategic"      # newer decision: A's (Block) round
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "reset")
    assert _deal_round(tiny_cfg, a) == "strategic"      # undo: back to separate deals
    assert _deal_round(tiny_cfg, a) is not None


def test_round_override_only_on_confirm_with_pair_rows(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = _baz_pair(tiny_cfg)
    with connection(tiny_cfg) as con:
        with pytest.raises(ValueError):
            record_decision(con, tiny_cfg, pid, "rejected", round_typed="seed")
        with pytest.raises(ValueError):
            record_decision(con, tiny_cfg, pid, "confirmed", round_from_row="block:not-in-pair")
