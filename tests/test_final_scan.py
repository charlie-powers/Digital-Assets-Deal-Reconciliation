"""Final duplicate scan over the built deals (final_scan.py)."""

import duckdb

from dealrecon.db import connection
from dealrecon.final_scan import FLAG, NEAR_RULE, add_final_scan_candidates, find_final_scan_pairs
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision


def _two_single_deals(con):
    """Two single-row deals of different companies, made into one company's lookalikes."""
    rows = con.execute("""
        SELECT d.deal_id, s.source_row_id FROM deals d JOIN deal_sources s USING (deal_id)
        WHERE d.n_source_rows = 1 ORDER BY d.deal_id LIMIT 2""").fetchall()
    (da, ra), (db, rb) = rows
    con.execute("UPDATE deals SET company_name = 'Zeta Scan Co', amount_usd = 7000000, round_type = 'seed', "
                "close_date = DATE '2023-01-10' WHERE deal_id = ?", [da])
    con.execute("UPDATE deals SET company_name = 'Zeta Scan Co (Financial Software)', amount_usd = 7000000, "
                "round_type = 'series A', close_date = DATE '2023-05-01' WHERE deal_id = ?", [db])
    con.execute("UPDATE normalized_deals SET company_name = 'Zeta Scan Co', website_domain = NULL "
                "WHERE source_row_id IN (?, ?)", [ra, rb])
    con.execute("DELETE FROM match_candidates WHERE source_row_id_a IN (?, ?) OR source_row_id_b IN (?, ?)",
                [ra, rb, ra, rb])
    return da, db, tuple(sorted((ra, rb)))


def test_identical_amount_pair_is_queued_flagged_and_not_a_match_is_listed(tiny_cfg):
    run_all(tiny_cfg)
    with connection(tiny_cfg) as con:
        da, db, (ra, rb) = _two_single_deals(con)
        found = find_final_scan_pairs(con, tiny_cfg)
        hit = found[(found.id_a == ra) & (found.id_b == rb)]
        assert len(hit) == 1 and hit.iloc[0]["rule"] == "identical amount" and hit.iloc[0]["decision"] is None
        stats = add_final_scan_candidates(con, tiny_cfg)
        assert stats["final_scan_new_pairs"] >= 1
        st, flag = con.execute("SELECT status, review_flag FROM match_candidates "
                               "WHERE source_row_id_a = ? AND source_row_id_b = ?", [ra, rb]).fetchone()
        assert (st, flag) == ("needs_review", FLAG)
        pid = con.execute("SELECT pair_id FROM match_candidates WHERE source_row_id_a = ? AND source_row_id_b = ?",
                          [ra, rb]).fetchone()[0]
        record_decision(con, tiny_cfg, pid, "rejected", rebuild=False)
        found = find_final_scan_pairs(con, tiny_cfg)
        hit = found[(found.id_a == ra) & (found.id_b == rb)]
        assert hit.iloc[0]["decision"] == "rejected"
        listed = add_final_scan_candidates(con, tiny_cfg)["not_a_match"]
        assert ((listed.id_a == ra) & (listed.id_b == rb)).any()


def test_far_apart_or_different_amounts_are_not_scanned(tiny_cfg):
    run_all(tiny_cfg)
    with connection(tiny_cfg) as con:
        da, db, (ra, rb) = _two_single_deals(con)
        con.execute("UPDATE deals SET close_date = DATE '2023-09-01' WHERE deal_id = ?", [db])   # 234 days
        found = find_final_scan_pairs(con, tiny_cfg)
        hit = found[(found.id_a == ra) & (found.id_b == rb)]
        assert len(hit) == 1 and hit.iloc[0]["rule"] == NEAR_RULE                             # rule (d)
        con.execute("UPDATE deals SET amount_usd = 7100000 WHERE deal_id = ?", [db])           # 1.4% apart
        found = find_final_scan_pairs(con, tiny_cfg)
        assert len(found[(found.id_a == ra) & (found.id_b == rb)]) == 1
        con.execute("UPDATE deals SET amount_usd = 7300000 WHERE deal_id = ?", [db])           # 4% apart
        found = find_final_scan_pairs(con, tiny_cfg)
        assert found[(found.id_a == ra) & (found.id_b == rb)].empty
        con.execute("UPDATE deals SET amount_usd = 7000000, close_date = DATE '2025-03-01' WHERE deal_id = ?",
                    [db])                                                                     # 781 days
        found = find_final_scan_pairs(con, tiny_cfg)
        assert found[(found.id_a == ra) & (found.id_b == rb)].empty
        con.execute("UPDATE deals SET amount_usd = 700000 WHERE deal_id = ?", [da])
        con.execute("UPDATE deals SET amount_usd = 700000, close_date = DATE '2023-09-01' WHERE deal_id = ?",
                    [db])                                                                 # below $1M
        found = find_final_scan_pairs(con, tiny_cfg)
        assert found[(found.id_a == ra) & (found.id_b == rb)].empty
        con.execute("UPDATE deals SET close_date = DATE '2023-01-20', amount_usd = NULL, round_type = 'seed' "
                    "WHERE deal_id = ?", [db])                                                    # rule (b)
        found = find_final_scan_pairs(con, tiny_cfg)
        hit = found[(found.id_a == ra) & (found.id_b == rb)]
        assert len(hit) == 1 and hit.iloc[0]["rule"] == "same round, amount missing"
