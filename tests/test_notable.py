"""Notable-investor exception to the minimum deal size."""

from dataclasses import replace

import duckdb
import pytest

from conftest import BLOCK_HEADERS, write_csv
from dealrecon.config import load_config
from dealrecon.notable import NotableMatcher, load_notable, match_key
from dealrecon.pipeline import run_all

LIST = [{"name": "Y Combinator", "variants": ["YC"]},
        {"name": "Alliance", "variants": ["Alliance DAO"]},
        {"name": "Andreessen Horowitz", "variants": ["a16z"]},
        {"name": "a16z crypto CSX", "variants": ["a16z Crypto Startup School"]}]


def test_match_is_exact_after_light_cleanup():
    m = NotableMatcher(LIST)
    assert m.match(["Y Combinator(Jared Friedman), Foo Capital"]) == ["Y Combinator"]   # partner suffix
    assert m.match(["alliance dao; YC LLC"]) == ["Alliance", "Y Combinator"]           # case, legal suffix
    assert m.match(["Alliance Capital", "Enterprise Ethereum Alliance"]) == []          # no loose matches
    assert m.match(["a16z crypto"]) == []                                               # not a listed spelling
    assert m.match(["a16z Crypto Startup School"]) == ["a16z crypto CSX"]
    assert m.match([None, float("nan")]) == []
    assert match_key("Pantera Capital(Dan Morehead)") == "pantera capital"


def test_same_spelling_under_two_names_is_an_error():
    with pytest.raises(ValueError):
        NotableMatcher([{"name": "A", "variants": ["X"]}, {"name": "B", "variants": ["x"]}])


def test_shipped_list_loads_without_conflicts():
    cfg = load_config()
    names = {e["name"] for e in cfg.notable_investors}
    assert {"Y Combinator", "Paradigm", "Andreessen Horowitz", "a16z crypto CSX"} <= names
    m = NotableMatcher(cfg.notable_investors)
    assert m.match(["Binance"]) == []                     # the exchange is deliberately not listed
    assert m.match(["Binance Labs MVB Accelerator Program"]) == ["YZi Labs"]
    assert load_notable(None) == []


def test_sub_minimum_deal_kept_only_with_notable_investor(tiny_cfg):
    sample = tiny_cfg.sample_dir
    write_csv(sample / "block_sample.csv", BLOCK_HEADERS, [
        {"Company": "Small One", "Date": "2022-01-01", "Round": "Pre-Seed", "Amount": "$500K",
         "Website": "small1.xyz", "Lead Investor": "Y Combinator(Jared Friedman)"},
        {"Company": "Small Two", "Date": "2022-01-01", "Round": "Pre-Seed", "Amount": "$500K",
         "Website": "small2.xyz", "Lead Investor": "Alliance Capital"},
        {"Company": "Big One", "Date": "2022-01-01", "Round": "Seed", "Amount": "$5M", "Website": "big.xyz"},
    ])
    cfg = replace(tiny_cfg, notable_investors=LIST)
    run_all(cfg)
    con = duckdb.connect(str(cfg.database), read_only=True)
    rows = dict(con.execute("""SELECT company_name, coalesce(drop_reason, 'kept:' || coalesce(notable_investors, ''))
                               FROM normalized_deals WHERE source = 'block'""").fetchall())
    kept = con.execute("SELECT sum(kept_notable_investor) FROM ingest_log WHERE source = 'block'").fetchone()[0]
    in_deals = con.execute("SELECT count(*) FROM deal_sources WHERE company_name = 'Small One'").fetchone()[0]
    con.close()
    assert rows == {"Small One": "kept:Y Combinator", "Small Two": "below_threshold", "Big One": "kept:"}
    assert kept == 1 and in_deals == 1
    # without the list, the minimum applies as before
    run_all(replace(tiny_cfg, notable_investors=[]))
    con = duckdb.connect(str(cfg.database), read_only=True)
    assert con.execute("""SELECT drop_reason FROM normalized_deals
                          WHERE company_name = 'Small One'""").fetchone()[0] == "below_threshold"
    con.close()
