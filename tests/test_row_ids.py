"""Hashed source_row_ids (Block rows) depend only on stable identity fields:
normalized company name, website domain, normalized round type, close date.

This matters because review decisions are keyed by source_row_id: if a cosmetic
edit in a new export changed the id, past decisions would silently stop applying.
"""

import duckdb
import pandas as pd

from conftest import BLOCK_HEADERS, write_csv
from dealrecon.ingest import assign_source_row_ids
from dealrecon.pipeline import run_all

BASE = {"company_name": "Foo Labs", "website": "https://foo.xyz", "round_type": "Series A",
        "close_date": pd.Timestamp("2021-06-01"), "_amount_text": "$15,000,000",
        "source_category": "DeFi", "lead_investors": "Halcyon Ventures", "description": "Foo builds DeFi."}


def row_id(norm, **changes) -> str:
    df = pd.DataFrame([{**BASE, **changes, "_id_value": None}])
    return assign_source_row_ids(df, "block", norm).iloc[0]


def test_category_change_keeps_row_id(norm):
    assert row_id(norm, source_category="Infrastructure") == row_id(norm)


def test_non_identity_edits_keep_row_id(norm):
    same = row_id(norm)
    assert row_id(norm, _amount_text="$16.2M") == same                  # amount corrected
    assert row_id(norm, lead_investors="Northwind Capital") == same
    assert row_id(norm, description="Updated text") == same
    assert row_id(norm, company_name="Foo Protocol") == same             # same normalized name
    assert row_id(norm, website="www.foo.xyz/about") == same             # same domain
    assert row_id(norm, round_type="Early Stage VC / Series A") == same  # same normalized round


def test_identity_edits_change_row_id(norm):
    same = row_id(norm)
    assert row_id(norm, company_name="Bar Labs") != same
    assert row_id(norm, website="foo.io") != same
    assert row_id(norm, round_type="Series B") != same
    assert row_id(norm, close_date=pd.Timestamp("2021-06-02")) != same


def test_extension_ids_keep_their_base_round(norm):
    assert row_id(norm, round_type="Series A-1") == row_id(norm, round_type="Series A+")
    assert row_id(norm, round_type="Series A-1") != row_id(norm, round_type="Series B-1")


def test_duplicate_suffixes_ignore_file_order(norm):
    rows = [{**BASE, "_amount_text": "$15M", "_id_value": None, "source_row_number": 1},
            {**BASE, "_amount_text": "$9M", "_id_value": None, "source_row_number": 2}]
    fwd = assign_source_row_ids(pd.DataFrame(rows), "block", norm).tolist()
    rev = assign_source_row_ids(pd.DataFrame(rows[::-1]), "block", norm).tolist()
    assert sum(i.endswith("-dup2") for i in fwd) == 1
    assert fwd == rev[::-1]          # each row keeps its id whichever order the export uses


def test_category_change_in_export_keeps_ids_end_to_end(tiny_cfg):
    """Re-export the Block file with every category changed: ids and decisions-keys stay put."""
    def block_ids():
        con = duckdb.connect(str(tiny_cfg.database), read_only=True)
        try:
            return con.execute("""SELECT source_row_number, source_row_id FROM raw_deals
                                  WHERE source = 'block' ORDER BY 1""").df()
        finally:
            con.close()

    run_all(tiny_cfg)
    before = block_ids()
    path = tiny_cfg.sample_dir / "block_sample.csv"
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    df["Category"] = "Recategorized"
    write_csv(path, BLOCK_HEADERS, df.to_dict("records"))
    run_all(tiny_cfg)
    pd.testing.assert_frame_equal(before, block_ids())
