"""Real-export ingest behaviour (config/column_map.yaml, data_source: raw), on tiny
synthetic files shaped like the real ones -- no real data is used or committed.

Block CSV:      UTF-8 BOM, one invalid byte, "--" = undisclosed amount, M/D/YYYY dates,
                "Unknown" round, Pre-Series A.
PitchBook XLSX: sheet "Data" with junk rows above the header (row 8), =HYPERLINK
                website formulas, CEO contact columns, a blank spacer row, a copyright
                footer, non-Completed statuses and an "Expected ..." deal date.
"""

from __future__ import annotations

import json
from dataclasses import replace

import duckdb
import openpyxl
import pandas as pd
import pytest

from dealrecon.config import load_config
from dealrecon.db import SCHEMA_VERSION, connection
from dealrecon.normalize import Normalizer
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision

BLOCK_HEADERS = ["Company", "Website", "Round", "Amount ($MM)", "Deal Date", "Investors", "Category",
                 "Subcategory", "Blockchain", "Description", "Deal Link"]
PB_HEADERS = ["Deal ID", "Companies", "Company Website", "View Company Online", "Series", "Deal Type 2",
              "Deal Type", "Deal Size", "Deal Date", "Announced Date", "Lead/Sole Investors", "Investors",
              "Primary PitchBook Industry Code", "Description", "Deal Status",
              "CEO (at time of deal)", "CEO Email", "CEO Phone"]
SECRET = "ceo-contact-must-not-be-stored"


def _block_csv(path):
    rows = [
        ["Foo Labs", "https://foo.xyz", "Seed Round", "--", "3/10/2021", "Halcyon Ventures, Orbit Capital",
         "Infrastructure", "Oracles", "Ethereum", "", "https://example.invalid/a"],
        ["Bar Protocol", "bar.io", "Series A", "0.5", "5/1/2021", "", "DeFi", "", "", "", ""],
        ["Baz Network", "baz.com", "Pre-Series A", "3", "2/1/2020", "", "Gaming", "", "", "", ""],
        ["Qux", "https://web.archive.org/web/20190326111547/http://www.qux.io/", "Unknown", "--",
         "7/4/2022", "", "", "", "", "", ""],
    ]
    lines = [",".join(BLOCK_HEADERS)] + [",".join(f'"{v}"' for v in r) for r in rows]
    data = ("\n".join(lines) + "\n").encode("utf-8")
    # one row with an invalid UTF-8 byte (0xE9 = latin-1 e-acute)
    data += b'"Caf\xe9 Chain","cafe.io","Seed Round","2","6/1/2021","","","","","",""\n'
    path.write_bytes(b"\xef\xbb\xbf" + data)


def _pitchbook_xlsx(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["PitchBook Search Results"])
    ws.append(["Created for: Some Person"])          # junk header rows (skipped)
    for _ in range(5):
        ws.append([])
    ws.append(PB_HEADERS)                            # Excel row 8
    ws.append(["1001-01T", "Foo Labs", '=HYPERLINK("https://www.foo.xyz","www.foo.xyz")',
               '=HYPERLINK("https://pitchbook.invalid/p/1","View Company Online")',
               None, None, "Seed Round", 4.0, pd.Timestamp("2021-03-15").to_pydatetime(), None,
               "Halcyon Ventures", "Halcyon Ventures, Orbit Capital", "Infrastructure", "", "Completed",
               "A Person", SECRET, SECRET])
    ws.append(["1002-02T", "Zed Corp", '=HYPERLINK("https://zed.com","zed.com")', None, "Series B", "Series B",
               "Later Stage VC", 20.0, pd.Timestamp("2022-01-10").to_pydatetime(), None, None, None, None, None,
               "Failed/Cancelled", None, SECRET, None])
    ws.append(["1003-03T", "Next Co", '=HYPERLINK("https://next.co","next.co")', None, None, None,
               "Early Stage VC", 5.0, "Expected 01-Jun-2027", None, None, None, None, None, "Upcoming",
               None, None, None])
    ws.append(["1004-04T", "Ax Labs", '=HYPERLINK("https://ax.dev","ax.dev")', None, "Series A1", "Series A1",
               "Early Stage VC", 7.0, pd.Timestamp("2023-02-02").to_pydatetime(), None, None, None, None, None,
               "Completed", None, None, None])
    ws.append([])                                    # spacer
    ws.append(["© PitchBook Data, Inc. 2026"])  # footer, no Companies
    wb.create_sheet("Disclaimer").append(["ignore me"])
    wb.save(path)


@pytest.fixture
def raw_cfg(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _block_csv(raw / "companies-and-deals (1).csv")
    _pitchbook_xlsx(raw / "PitchBook_Search_Result_Columns_test.xlsx")
    cfg = load_config(data_source="raw")
    cfg.matching["broad_auto_merge"] = {**cfg.matching["broad_auto_merge"], "enabled": False}   # base rules
    return replace(cfg, raw_dir=raw, parquet_dir=tmp_path / "parquet", database=tmp_path / "t.duckdb",
                   review_decisions=tmp_path / "review_decisions.csv")


def q(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.database), read_only=True)
    try:
        return con.execute(sql, params or []).df()
    finally:
        con.close()


def test_pitchbook_xlsx_read(raw_cfg):
    run_all(raw_cfg)
    log = q(raw_cfg, "SELECT * FROM ingest_log WHERE source = 'pitchbook'").iloc[0]
    assert log["rows_skipped"] == 2                   # spacer + footer
    assert log["rows_read"] == 4
    assert log["dropped_excluded_status"] == 2        # Failed/Cancelled + Upcoming
    raw = q(raw_cfg, "SELECT * FROM raw_deals WHERE source = 'pitchbook' ORDER BY source_row_id")
    assert raw["source_row_id"].tolist() == ["pitchbook:1001-01T", "pitchbook:1002-02T",
                                             "pitchbook:1003-03T", "pitchbook:1004-04T"]
    foo = raw.iloc[0]
    assert foo["website"] == "https://www.foo.xyz"    # URL from =HYPERLINK, not the label
    rec = json.loads(foo["raw_record"])
    assert rec["View Company Online"] == "https://pitchbook.invalid/p/1"
    assert not any(k.startswith("CEO") for k in rec)
    assert foo["deal_status"] == "Completed"
    # Excluded-status rows stay in raw_deals with their status, out of deals.
    assert set(raw["deal_status"]) == {"Completed", "Failed/Cancelled", "Upcoming"}
    nxt = raw[raw["company_name"] == "Next Co"].iloc[0]
    assert nxt["date_flag"] == "expected_close_date"
    assert pd.Timestamp(nxt["close_date"]) == pd.Timestamp("2027-06-01")
    ext = q(raw_cfg, "SELECT round_type_normalized, round_base FROM normalized_deals "
                     "WHERE source_row_id = 'pitchbook:1004-04T'").iloc[0]
    assert (ext["round_type_normalized"], ext["round_base"]) == ("extension", "series A")
    in_deals = q(raw_cfg, "SELECT source_row_id FROM deal_sources WHERE source = 'pitchbook'")
    assert set(in_deals["source_row_id"]) == {"pitchbook:1001-01T", "pitchbook:1004-04T"}


def test_ceo_fields_never_stored(raw_cfg):
    run_all(raw_cfg)
    con = duckdb.connect(str(raw_cfg.database), read_only=True)
    try:
        for table in ["raw_deals", "normalized_deals", "deal_sources", "deals"]:
            dump = con.execute(f"SELECT * FROM {table}").df().to_csv()
            assert SECRET not in dump and "A Person" not in dump, table
    finally:
        con.close()
    for pq in raw_cfg.parquet_dir.glob("*.parquet"):
        assert SECRET not in pd.read_parquet(pq).to_csv()


def test_block_undisclosed_encoding_and_rounds(raw_cfg):
    run_all(raw_cfg)
    log = q(raw_cfg, "SELECT * FROM ingest_log WHERE source = 'block'").iloc[0]
    assert log["rows_read"] == 5
    assert log["rows_with_encoding_issues"] == 1
    assert log["included_undisclosed_amount"] == 2     # Foo Labs, Qux
    assert log["dropped_below_threshold"] == 1         # Bar $0.5M (disclosed)
    nd = q(raw_cfg, "SELECT * FROM normalized_deals WHERE source = 'block'").set_index("company_name")
    assert bool(nd.loc["Foo Labs", "included"]) and not bool(nd.loc["Foo Labs", "amount_disclosed"])
    assert nd.loc["Baz Network", "round_type_normalized"] == "unknown"   # Pre-Series A is ambiguous
    assert nd.loc["Qux", "round_type_normalized"] == "unknown"           # "Unknown" = blank
    assert nd.loc["Qux", "website_domain"] == "qux.io"                   # archive.org link unwrapped
    assert pd.Timestamp(nd.loc["Foo Labs", "announce_date"]) == pd.Timestamp("2021-03-10")
    assert pd.isna(nd.loc["Foo Labs", "close_date"])
    assert nd.loc["Foo Labs", "investors_normalized"] == "halcyon|orbit"
    bad = q(raw_cfg, "SELECT company_name, encoding_issue FROM raw_deals WHERE encoding_issue")
    assert bad["company_name"].tolist() == ["Caf� Chain"]
    cats = json.loads(q(raw_cfg, "SELECT source_categories FROM raw_deals WHERE company_name = 'Foo Labs'").iloc[0, 0])
    assert cats == {"Category": "Infrastructure", "Subcategory": "Oracles", "Blockchain": "Ethereum"}


def test_matched_deal_backfills_amount_and_uses_pitchbook_date(raw_cfg):
    run_all(raw_cfg)
    pair = q(raw_cfg, "SELECT pair_id, status, reason FROM match_candidates "
                      "WHERE source_row_id_b = 'pitchbook:1001-01T'").iloc[0]
    # same round + same website + 5 days apart: relaxed auto-merge despite the undisclosed amount
    assert pair["status"] == "auto_merged"
    assert "relaxed auto-merge" in pair["reason"] and "amount undisclosed" in pair["reason"]
    d = q(raw_cfg, "SELECT * FROM deals WHERE source_coverage = 'block+pitchbook'").iloc[0]
    assert d["amount_usd"] == 4_000_000 and bool(d["amount_disclosed"]) and d["amount_source"] == "pitchbook"
    assert d["date_source"] == "pitchbook"
    assert pd.Timestamp(d["close_date"]) == pd.Timestamp("2021-03-15")
    assert d["date_diff_days"] == 5
    single = q(raw_cfg, "SELECT * FROM deals d JOIN deal_sources s USING (deal_id) WHERE s.company_name = 'Qux'").iloc[0]
    assert single["date_source"] == "block_announced"
    assert pd.isna(single["amount_usd"]) and not bool(single["amount_disclosed"])


def test_undisclosed_amount_goes_to_review_without_relaxed_rule(raw_cfg):
    matching = dict(raw_cfg.matching)
    matching["pass_overrides"] = {**matching["pass_overrides"], "cross_source": {}}
    cfg = replace(raw_cfg, matching=matching)
    run_all(cfg)
    pair = q(cfg, "SELECT pair_id, status, reason FROM match_candidates "
                  "WHERE source_row_id_b = 'pitchbook:1001-01T'").iloc[0]
    assert pair["status"] == "needs_review" and "amount undisclosed" in pair["reason"]
    with connection(cfg) as con:      # a reviewer's confirm backfills the amount the same way
        record_decision(con, cfg, pair["pair_id"], "confirmed")
    d = q(cfg, "SELECT * FROM deals WHERE source_coverage = 'block+pitchbook'").iloc[0]
    assert d["amount_usd"] == 4_000_000 and d["amount_source"] == "pitchbook"


def test_require_amount_flag_allows_auto_merge(raw_cfg):
    matching = dict(raw_cfg.matching)
    matching["auto_merge"] = {**matching["auto_merge"], "require_amount": False}
    matching["pass_overrides"] = {**matching["pass_overrides"], "cross_source": {}}
    cfg = replace(raw_cfg, matching=matching)
    run_all(cfg)
    status = q(cfg, "SELECT status FROM match_candidates WHERE source_row_id_b = 'pitchbook:1001-01T'").iloc[0, 0]
    assert status == "auto_merged"


def test_old_schema_is_rebuilt(raw_cfg):
    con = duckdb.connect(str(raw_cfg.database))
    con.execute("CREATE TABLE raw_deals (source VARCHAR, source_row_id VARCHAR)")   # pre-v2 shape
    con.close()
    run_all(raw_cfg)
    cols = q(raw_cfg, "SELECT column_name FROM information_schema.columns WHERE table_name = 'raw_deals'")
    assert {"amount_disclosed", "deal_status", "source_categories"} <= set(cols["column_name"])
    assert q(raw_cfg, "SELECT value FROM schema_meta WHERE key = 'version'").iloc[0, 0] == str(SCHEMA_VERSION)


@pytest.mark.parametrize("label,expected", [
    ("Pre-Series A", "unknown"), ("Growth Equity", "unknown"), ("STO", "token sale"),
    ("Commitment", "other"), ("Series 1 / Series 1 / Early Stage VC", "unknown"),
    ("Series AA / Series AA / Later Stage VC", "unknown"), ("Restart - Early VC", "unknown"),
    ("Series A / Series A / Early Stage VC", "series A"), ("Seed Round / Seed Round", "seed"),
    ("Series D", "series D"), ("Series E / Series E / Later Stage VC", "series E"), ("Series F", "series F"),
    ("Series H / Series H / Later Stage VC", "series G+"),
])
def test_real_round_labels(label, expected):
    norm = Normalizer(load_config(data_source="raw").normalization)
    assert norm.round_type(label).normalized == expected


def test_shared_host_domains():
    norm = Normalizer(load_config(data_source="raw").normalization)
    assert norm.domain("https://t.co/AbCd") is None
    assert norm.domain("http://www.foo.com.cn/") == "foo.com.cn"
    assert norm.domain("https://foo-site.webflow.io/") == "foo-site.webflow.io"
    assert norm.domain("https://web.archive.org/web/2019/https://www.bar.io/x") == "bar.io"
    assert norm.domain("https://web.archive.org/") is None


def test_review_card_links(raw_cfg):
    from dealrecon.queries import pair_detail
    run_all(raw_cfg)
    pid = q(raw_cfg, "SELECT pair_id FROM match_candidates WHERE source_row_id_b = 'pitchbook:1001-01T'").iloc[0, 0]
    links = {s: c["link_column"] for s, c in raw_cfg.sources.items()}
    con = duckdb.connect(str(raw_cfg.database), read_only=True)
    try:
        _, a, b = pair_detail(con, pid, links)
    finally:
        con.close()
    assert a["source_link"] == "https://example.invalid/a"            # Block "Deal Link"
    assert b["source_link"] == "https://pitchbook.invalid/p/1"        # PitchBook =HYPERLINK URL
