"""End-to-end: ingest filter, two-pass matching, clustering, stable ids, and manual
decisions that persist across reruns. Uses the tiny exports from conftest.tiny_cfg."""

import getpass

import duckdb
import pandas as pd

from dealrecon.db import connection
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision


def q(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute(sql, params or []).df()
    finally:
        con.close()


def deal_of(cfg, company_like, round_like, source="block"):
    """deal_id of the source row whose company/round match the LIKE patterns."""
    df = q(cfg, """
        SELECT s.deal_id FROM deal_sources s
        WHERE s.source = ? AND s.company_name ILIKE ? AND coalesce(s.round_type, '') ILIKE ?
    """, [source, company_like, round_like])
    assert len(df) == 1, df
    return df.iloc[0, 0]


def pair_status(cfg, round_a, round_b):
    df = q(cfg, """
        SELECT m.pair_id, m.status FROM match_candidates m
        JOIN normalized_deals a ON a.source_row_id = m.source_row_id_a
        JOIN normalized_deals b ON b.source_row_id = m.source_row_id_b
        WHERE a.round_type = ? AND b.round_type = ?
    """, [round_a, round_b])
    assert len(df) == 1, df
    return df.iloc[0]["pair_id"], df.iloc[0]["status"]


def test_ingest_filter_logs_drops(tiny_cfg):
    run_all(tiny_cfg)
    log = q(tiny_cfg, "SELECT * FROM ingest_log WHERE source = 'block'").iloc[0]
    assert log["rows_read"] == 5
    assert log["dropped_below_threshold"] == 1       # Bar Protocol $500K
    dropped = q(tiny_cfg, "SELECT company_name, drop_reason FROM normalized_deals WHERE NOT included")
    assert dropped.to_dict("records") == [{"company_name": "Bar Protocol", "drop_reason": "below_threshold"}]
    # raw_deals keeps every row
    assert q(tiny_cfg, "SELECT count(*) n FROM raw_deals").iloc[0]["n"] == 8


def test_cross_source_match_and_rounds_kept_apart(tiny_cfg):
    run_all(tiny_cfg)
    # Seed: Block + PitchBook 40 days apart -> one deal, both dates kept.
    seed = deal_of(tiny_cfg, "Foo Labs", "Seed")
    assert seed == deal_of(tiny_cfg, "Foo Labs%", "Seed Round", source="pitchbook")
    d = q(tiny_cfg, "SELECT * FROM deals WHERE deal_id = ?", [seed]).iloc[0]
    assert d["source_coverage"] == "block+pitchbook"
    assert d["date_source"] == "pitchbook"                     # source_priority
    assert d["date_diff_days"] == 40
    assert str(d["close_date"].date()) == "2021-01-29"
    # Series A (same company, 120 days later) is a separate deal.
    series_a = deal_of(tiny_cfg, "foo.xyz", "Series A")
    assert series_a != seed
    # ...but the same company (no website on that row; attached via name).
    companies = q(tiny_cfg, "SELECT DISTINCT company_id FROM deals WHERE deal_id IN (?, ?)", [seed, series_a])
    assert len(companies) == 1


def test_extension_waits_for_review(tiny_cfg):
    run_all(tiny_cfg)
    _, st = pair_status(tiny_cfg, "Series A-1", "Early Stage VC / Series A1")
    assert st == "needs_review"
    assert deal_of(tiny_cfg, "Foo Protocol", "Series A-1") != deal_of(tiny_cfg, "Foo Labs", "%Series A1", "pitchbook")


def test_confirm_merges_immediately_and_persists_on_rerun(tiny_cfg):
    run_all(tiny_cfg)
    pid, _ = pair_status(tiny_cfg, "Series A-1", "Early Stage VC / Series A1")
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed", note="same extension")
    merged = deal_of(tiny_cfg, "Foo Protocol", "Series A-1")
    assert merged == deal_of(tiny_cfg, "Foo Labs", "%Series A1", "pitchbook")   # immediate

    run_all(tiny_cfg)                                                           # rerun
    assert pair_status(tiny_cfg, "Series A-1", "Early Stage VC / Series A1")[1] == "confirmed"
    assert deal_of(tiny_cfg, "Foo Protocol", "Series A-1") == merged            # same stable deal_id
    log = q(tiny_cfg, "SELECT decision, note FROM review_log")
    assert log.to_dict("records") == [{"decision": "confirmed", "note": "same extension"}]


def test_reject_overrides_auto_merge_on_rerun(tiny_cfg):
    run_all(tiny_cfg)
    pid, st = pair_status(tiny_cfg, "Seed", "Seed Round")
    assert st == "auto_merged"
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "rejected")
    assert deal_of(tiny_cfg, "Foo Labs", "Seed") != deal_of(tiny_cfg, "Foo Labs%", "Seed Round", "pitchbook")
    run_all(tiny_cfg)
    assert pair_status(tiny_cfg, "Seed", "Seed Round")[1] == "rejected"
    assert deal_of(tiny_cfg, "Foo Labs", "Seed") != deal_of(tiny_cfg, "Foo Labs%", "Seed Round", "pitchbook")

    # reset = undo -> back to the algorithm's auto-merge
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "reset")
    run_all(tiny_cfg)
    assert pair_status(tiny_cfg, "Seed", "Seed Round")[1] == "auto_merged"


def test_deal_ids_stable_across_reruns(tiny_cfg):
    run_all(tiny_cfg)
    first = q(tiny_cfg, "SELECT deal_id, company_id FROM deals ORDER BY deal_id")
    run_all(tiny_cfg)
    second = q(tiny_cfg, "SELECT deal_id, company_id FROM deals ORDER BY deal_id")
    pd.testing.assert_frame_equal(first, second)


def test_decisions_file_contains_only_ids_decision_time_note(tiny_cfg):
    run_all(tiny_cfg)
    pid, _ = pair_status(tiny_cfg, "Strategic", "Corporate")
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed", note="checked press release")
        record_decision(con, tiny_cfg, pid, "skipped")            # skips are not exported
    text = tiny_cfg.review_decisions.read_text(encoding="utf-8")
    df = pd.read_csv(tiny_cfg.review_decisions, dtype=str)
    assert list(df.columns) == ["source_row_id_a", "source_row_id_b", "decision", "decided_at", "note"]
    assert df["decision"].tolist() == ["confirmed"]
    assert df["note"].tolist() == ["checked press release"]
    # No deal data leaks: no company names, amounts, round labels, websites, reviewer.
    for leak in ("Baz", "baz.com", "10000000", "13000000", "Strategic", "Corporate", "needs_review",
                 getpass.getuser()):
        assert leak not in text.replace("checked press release", ""), leak


def test_fresh_setup_reapplies_decisions_from_file(tiny_cfg):
    run_all(tiny_cfg)
    pid, _ = pair_status(tiny_cfg, "Strategic", "Corporate")
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed")
    tiny_cfg.database.unlink()                       # fresh clone: no database at all
    run_all(tiny_cfg)
    assert pair_status(tiny_cfg, "Strategic", "Corporate")[1] == "confirmed"
    # Re-opening does not duplicate imported rows.
    run_all(tiny_cfg)
    assert q(tiny_cfg, "SELECT count(*) n FROM review_log").iloc[0]["n"] == 1


def test_pulled_decisions_merge_into_existing_db(tiny_cfg):
    """A teammate's decision arrives via git pull while this DB already exists."""
    run_all(tiny_cfg)
    pid, _ = pair_status(tiny_cfg, "Seed", "Seed Round")
    ids = q(tiny_cfg, "SELECT source_row_id_a a, source_row_id_b b FROM match_candidates WHERE pair_id = ?", [pid]).iloc[0]
    tiny_cfg.review_decisions.write_text(
        "source_row_id_a,source_row_id_b,decision,decided_at,note\n"
        f"{ids['a']},{ids['b']},rejected,2026-01-02T03:04:05.000001,from teammate\n", encoding="utf-8")
    run_all(tiny_cfg)
    assert pair_status(tiny_cfg, "Seed", "Seed Round")[1] == "rejected"
    # Export keeps the teammate's row (exact timestamp round-trip, no duplicate).
    df = pd.read_csv(tiny_cfg.review_decisions, dtype=str)
    assert df.to_dict("records") == [{"source_row_id_a": ids["a"], "source_row_id_b": ids["b"],
                                      "decision": "rejected", "decided_at": "2026-01-02T03:04:05.000001",
                                      "note": "from teammate"}]
