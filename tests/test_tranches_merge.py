"""Possible-tranche check (tranches.py) and manual merge of deals (manual_merge.py)."""

import duckdb
import pandas as pd
import pytest

from conftest import BLOCK_HEADERS, PB_HEADERS, write_csv
from dealrecon.db import connection
from dealrecon.manual_merge import list_merges, merge_deals, undo_merge
from dealrecon.pipeline import run_all
from dealrecon.tranches import _is_sum

QUX_B60, QUX_EXT, QUX_PB = "Series B", "Series B Extension", "qux-pb"


@pytest.fixture
def qux_cfg(tiny_cfg):
    """Adds Qux Labs: Block Series B $60M (Dec 2021), Block Series B extension $70M (Nov 2022) and
    PitchBook's cumulative Series B $130M (Nov 2022) -- TRM-style tranches of one round."""
    sample = tiny_cfg.sample_dir
    b = pd.read_csv(sample / "block_sample.csv", dtype=str, keep_default_na=False).to_dict("records")
    p = pd.read_csv(sample / "pitchbook_sample.csv", dtype=str, keep_default_na=False).to_dict("records")
    b += [{"Company": "Qux Labs", "Date": "2021-12-07", "Round": "Series B", "Amount": "$60M", "Website": "qux.io"},
          {"Company": "Qux Labs", "Date": "2022-11-09", "Round": "Series B Extension", "Amount": "$70M",
           "Website": "qux.io"}]
    p += [{"Deal ID": "2001-01T", "Companies": "Qux Labs", "Deal Date": "10-Nov-2022",
           "Announced Date": "17-Sep-2021", "Deal Type": "Early Stage VC", "Series": "Series B",
           "Deal Size": "130.00", "Website": "qux.io"}]
    write_csv(sample / "block_sample.csv", BLOCK_HEADERS, b)
    write_csv(sample / "pitchbook_sample.csv", PB_HEADERS, p)
    return tiny_cfg


def qux_deals(cfg):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute("""
            SELECT d.deal_id, d.amount_usd, d.amount_source, d.n_source_rows, n.round_type, n.amount_usd AS row_amt,
                   n.source_row_id
            FROM deals d JOIN deal_sources s USING (deal_id) JOIN normalized_deals n USING (source_row_id)
            WHERE n.company_name = 'Qux Labs' ORDER BY n.amount_usd""").df()
    finally:
        con.close()


def queue(cfg):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute("""SELECT source_row_id_a, source_row_id_b, auto_rule, reason FROM match_candidates
                              WHERE status = 'needs_review'""").df()
    finally:
        con.close()


def test_is_sum():
    assert _is_sum([400e6, 350e6, 750e6], 0.05)
    assert not _is_sum([400e6, 750e6], 0.05)          # two rows: one is never the sum of "others"
    assert not _is_sum([10e6, 20e6, 50e6], 0.05)


def test_partial_tranche_is_queued_then_manual_merge_absorbs_it_and_undo_restores(qux_cfg):
    run_all(qux_cfg)
    d = qux_deals(qux_cfg)
    assert d["deal_id"].nunique() == 3                  # nothing merged yet (extension -> review)
    ext, pb, b60 = (d.loc[d["row_amt"] == v, "deal_id"].iloc[0] for v in (70e6, 130e6, 60e6))

    with connection(qux_cfg) as con:                    # reviewer merges extension + cumulative total
        m1 = merge_deals(con, qux_cfg, [pb, ext], corrections={"amount_usd": 130e6})
    run_all(qux_cfg)                                    # rerun: tranche check runs after clustering
    q = queue(qux_cfg)
    hit = q[q["auto_rule"] == "tranche_check"]
    b60_row = d.loc[d["row_amt"] == 60e6, "source_row_id"].iloc[0]
    assert len(hit) == 1 and b60_row in (hit.iloc[0]["source_row_id_a"], hit.iloc[0]["source_row_id_b"])
    assert hit.iloc[0]["reason"].startswith("possible tranche of Qux Labs")

    d = qux_deals(qux_cfg)
    merged = d.loc[d["row_amt"] == 130e6, "deal_id"].iloc[0]
    b60 = d.loc[d["row_amt"] == 60e6, "deal_id"].iloc[0]
    with connection(qux_cfg) as con:
        m2 = merge_deals(con, qux_cfg, [merged, b60], corrections={"amount_usd": 130e6, "round": "Series B"},
                         note="tranches absorbed")
    run_all(qux_cfg)
    d = qux_deals(qux_cfg)
    assert d["deal_id"].nunique() == 1 and d["n_source_rows"].iloc[0] == 3
    assert d["amount_usd"].iloc[0] == 130e6 and d["amount_source"].iloc[0] == "manual"
    assert not (queue(qux_cfg)["auto_rule"] == "tranche_check").any()   # answered by the merge

    f = pd.read_csv(qux_cfg.review_decisions, dtype=str, keep_default_na=False)
    assert set(f.loc[f["merge_id"] != "", "merge_id"]) == {m1, m2}
    with connection(qux_cfg) as con:
        assert set(list_merges(con)["merge_id"]) == {m1, m2}
        assert undo_merge(con, qux_cfg, m2) >= 1
    run_all(qux_cfg)
    d = qux_deals(qux_cfg)
    assert d["deal_id"].nunique() == 2                  # back to: merged ext + total, and the $60M row


def test_merge_refuses_other_companies_and_single_deals(qux_cfg):
    run_all(qux_cfg)
    con = duckdb.connect(str(qux_cfg.database), read_only=True)
    qux = con.execute("SELECT deal_id FROM deals WHERE company_name = 'Qux Labs' LIMIT 1").fetchone()[0]
    baz = con.execute("SELECT deal_id FROM deals WHERE company_name LIKE 'Baz%' LIMIT 1").fetchone()[0]
    con.close()
    with connection(qux_cfg) as con:
        with pytest.raises(ValueError, match="same company"):
            merge_deals(con, qux_cfg, [qux, baz])
        with pytest.raises(ValueError, match="at least two"):
            merge_deals(con, qux_cfg, [qux, qux])
        with pytest.raises(ValueError):
            merge_deals(con, qux_cfg, [qux, "Dnope"])
