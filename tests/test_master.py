"""Master list: one row per deal, Consolidation | PitchBook | The Block side by side."""

import duckdb
import pandas as pd

from dealrecon.db import connection
from dealrecon.master import col, export_csv, filter_master, master_list, summary
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision
from dealrecon.verifications_file import record_manual_amount

BAZ_PAIR = """SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b FROM match_candidates m
              JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
              JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
              WHERE x.company_name LIKE 'Baz%' AND y.company_name LIKE 'Baz%'"""


def q1(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute(sql, params or []).fetchone()
    finally:
        con.close()


def build(cfg):
    with connection(cfg) as con:
        return master_list(con, cfg)


def both_sources(df):
    return df[df[col("block", "Company")].notna() & df[col("pitchbook", "Company")].notna()]


def test_layout_one_row_per_deal_with_three_groups(tiny_cfg):
    run_all(tiny_cfg)
    df, groups = build(tiny_cfg)
    assert len(df) == q1(tiny_cfg, "SELECT count(*) FROM deals")[0]
    assert df[col("consolidation", "Deal ID")].is_unique
    for g in ("consolidation", "pitchbook", "block"):
        for field in ("Company", "Amount ($M)", "Round", "Date", "Category"):
            assert col(g, field) in groups["default"]
    assert col("block", "Block rows merged") in groups["default"]
    # single-source deals: the other group is blank
    pb_only = df[df[col("block", "Company")].isna()]
    assert not pb_only.empty and pb_only[col("block", "Round")].isna().all()
    assert pb_only[col("pitchbook", "Company")].notna().all()


def test_source_values_are_originals_and_never_edited(tiny_cfg):
    run_all(tiny_cfg)
    pid, a, b = q1(tiny_cfg, BAZ_PAIR)
    with connection(tiny_cfg) as con:
        record_manual_amount(con, tiny_cfg.amount_verifications, a, 11_000_000, "", "checked")
        record_decision(con, tiny_cfg, pid, "confirmed", round_typed="series A")
    df, _ = build(tiny_cfg)
    r = df[df[col("block", "Row ID")] == a].iloc[0]
    assert r[col("consolidation", "Amount ($M)")] == 11.0
    assert r[col("consolidation", "Round")] == "series A"
    # source groups: originals straight from the exports
    assert r[col("block", "Company")] == "Baz Network" and r[col("block", "Amount ($M)")] == 10.0
    assert r[col("block", "Round")] == "Strategic"
    assert r[col("pitchbook", "Company")] == "Baz" and r[col("pitchbook", "Amount ($M)")] == 13.0
    assert r[col("pitchbook", "Round")] == "Corporate"


def test_unreviewed_pairs_stay_separate_rows(tiny_cfg):
    run_all(tiny_cfg)
    df, _ = build(tiny_cfg)
    baz = filter_master(df, search="baz")      # Strategic vs Corporate pair waits in the queue
    assert len(baz) == 2 and summary(baz)["both"] == 0


def test_consolidation_category_only_on_exact_match(tiny_cfg):
    run_all(tiny_cfg)
    with connection(tiny_cfg) as con:
        con.execute("""UPDATE raw_deals SET source_categories = CASE source
                         WHEN 'block' THEN '{"Category": "defi "}'
                         ELSE '{"Primary Industry Code": "DeFi"}' END""")
        same, _ = master_list(con, tiny_cfg)
        con.execute("""UPDATE raw_deals SET source_categories = '{"Category": "Payments"}'
                       WHERE source = 'block'""")
        differ, _ = master_list(con, tiny_cfg)
    assert not both_sources(same).empty
    assert (both_sources(same)[col("consolidation", "Category")] == "DeFi").all()   # case / spaces ignored
    single = same[same[col("block", "Company")].isna() | same[col("pitchbook", "Company")].isna()]
    assert single[col("consolidation", "Category")].isna().all()
    assert both_sources(differ)[col("consolidation", "Category")].isna().all()


def test_block_duplicates_show_earliest_row_and_count(tiny_cfg):
    run_all(tiny_cfg)
    with connection(tiny_cfg) as con:   # merge two Block rows of one company by a manual match
        ids = sorted(r[0] for r in con.execute("""SELECT source_row_id FROM normalized_deals
                                                  WHERE source = 'block' AND included AND company_name LIKE 'Foo%'
                                                  ORDER BY match_date LIMIT 2""").fetchall())
        con.execute("""INSERT INTO match_candidates (pair_id, source_row_id_a, source_row_id_b, source_a, source_b,
                       match_pass, status, algo_status, decided_by, total_score)
                       VALUES ('Ptest', ?, ?, 'block', 'block', 'within_source', 'needs_review',
                               'needs_review', 'algorithm', 0.5)""", ids)
        record_decision(con, tiny_cfg, "Ptest", "confirmed")
        df, _ = master_list(con, tiny_cfg)
    dup = df[df[col("block", "Block rows merged")] > 1]
    assert len(dup) == 1
    r = dup.iloc[0]
    earliest = q1(tiny_cfg, """SELECT min(coalesce(r.close_date, r.announce_date)) FROM raw_deals r
                               JOIN deal_sources s ON s.source_row_id = r.source_row_id
                               WHERE s.deal_id = ? AND r.source = 'block'""",
                  [r[col("consolidation", "Deal ID")]])[0]
    assert pd.Timestamp(r[col("block", "Date")]) == pd.Timestamp(earliest)


def test_filters_and_export(tiny_cfg):
    run_all(tiny_cfg)
    df, groups = build(tiny_cfg)
    assert len(filter_master(df, coverage="Both")) == summary(df)["both"]
    assert len(filter_master(df, coverage="The Block only")) == summary(df)["block_only"]
    assert len(filter_master(df, search="FOO LABS")) >= 1
    header = export_csv(df, groups["default"]).decode("utf-8").splitlines()[0]
    assert header.startswith("Consolidation: Company,Consolidation: Date,Consolidation: Round,Consolidation: Amount ($M)")


def test_status_column_and_every_raw_column_in_export(tiny_cfg):
    import json
    from dealrecon.master import STATUSES, group_of
    run_all(tiny_cfg)
    df, groups = build(tiny_cfg)
    st = df[col("consolidation", "Status")]
    assert st.notna().all() and set(st) <= set(STATUSES)
    pid, a, b = q1(tiny_cfg, BAZ_PAIR)                       # waits in the queue
    assert set(df[df[col("block", "Row ID")] == a][col("consolidation", "Status")]) == {"unreviewed possible duplicate"}
    with connection(tiny_cfg) as con:
        record_decision(con, tiny_cfg, pid, "confirmed")
        df, groups = master_list(con, tiny_cfg)
    assert set(df[df[col("block", "Row ID")] == a][col("consolidation", "Status")]) == {"reviewed"}
    # every original column of each source is in the export (default field or optional), groups contiguous
    for s in ("pitchbook", "block"):
        raw = json.loads(q1(tiny_cfg, f"SELECT raw_record FROM raw_deals WHERE source = '{s}' LIMIT 1")[0])
        assert len([c for c in groups["optional"] if group_of(c) == s]) >= len(raw) - 5
    order = [group_of(c) for c in groups["export"]]
    assert order == sorted(order, key=["consolidation", "pitchbook", "block"].index)
    for f in ("Amount from", "Date from", "Round from", "Status"):
        assert col("consolidation", f) in groups["export"]


def test_pitchbook_round_labels_shown_once(tiny_cfg):
    run_all(tiny_cfg)
    df, _ = build(tiny_cfg)
    for v in df[col("pitchbook", "Round")].dropna():
        parts = [p.strip() for p in v.split(" / ")]
        assert len(parts) == len(set(parts)), v


def test_floor_after_correction_drops_deal(tiny_cfg):
    from dealrecon.clustering import build_deals_and_companies
    run_all(tiny_cfg)
    _, a, _ = q1(tiny_cfg, BAZ_PAIR)
    n0 = q1(tiny_cfg, "SELECT count(*) FROM deals")[0]
    notable = q1(tiny_cfg, "SELECT notable_investors FROM normalized_deals WHERE source_row_id = ?", [a])[0]
    with connection(tiny_cfg) as con:
        record_manual_amount(con, tiny_cfg.amount_verifications, a, 500_000, "", "checked")
        build_deals_and_companies(con, tiny_cfg)
    gone = q1(tiny_cfg, "SELECT count(*) FROM floor_excluded WHERE source_row_id = ?", [a])[0]
    if notable:      # a notable investor keeps the deal
        assert gone == 0
    else:
        assert gone == 1 and q1(tiny_cfg, "SELECT count(*) FROM deals")[0] == n0 - 1
