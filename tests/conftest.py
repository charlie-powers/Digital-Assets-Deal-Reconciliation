"""Shared pytest fixtures.

`cfg`        the real config/*.yaml (rules under test are the shipped ones)
`norm`       a Normalizer built from it
`make_pair`  build a one-row pair frame for scoring.score_pairs from two dicts
`tiny_cfg`   an AppConfig pointing at a temp folder with two tiny CSV exports,
             for end-to-end pipeline tests (never touches data/ or the real DB)
"""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from dealrecon.config import load_config
from dealrecon.normalize import Normalizer


@pytest.fixture(scope="session")
def cfg():
    """Base matching rules. The broad auto-merge rule (switched on in matching.yaml) is
    turned off here so each base rule is tested on its own; the broad-rule tests in
    test_scoring.py switch it back on explicitly."""
    c = load_config(data_source="sample")
    c.matching["broad_auto_merge"] = {**(c.matching.get("broad_auto_merge") or {}), "enabled": False}
    return c


@pytest.fixture(scope="session")
def norm(cfg):
    return Normalizer(cfg.normalization)


@pytest.fixture
def make_pair(norm):
    """make_pair(a, b) -> DataFrame ready for score_pairs.

    Each side is a dict with any of: name, domain, round, amount, date, investors.
    """
    def side(d: dict) -> dict:
        r = norm.round_type(d.get("round"))
        return {
            "company_name_normalized": norm.company_name(d.get("name", "Foo Labs")),
            "website_domain": norm.domain(d.get("domain")),
            "round_type_normalized": r.normalized,
            "round_base": r.base,
            "is_extension": r.is_extension,
            "amount_usd": float(d.get("amount", 10_000_000)),
            "match_date": pd.Timestamp(d.get("date", "2022-01-01")),
            "investors_normalized": "|".join(norm.investors(d.get("investors"))) or None,
        }

    def _make(a: dict, b: dict) -> pd.DataFrame:
        row = {f"{k}_a": v for k, v in side(a).items()}
        row.update({f"{k}_b": v for k, v in side(b).items()})
        return pd.DataFrame([row])

    return _make


BLOCK_HEADERS = ["Company", "Date", "Round", "Amount", "Website", "Category", "Lead Investor",
                 "Other Investors", "Description", "Country"]
PB_HEADERS = ["Deal ID", "Companies", "Company ID", "Deal Date", "Announced Date", "Deal Type", "Series",
              "Deal Size", "Deal Status", "Website", "Primary Industry Code", "Lead/Sole Investors",
              "Investors", "HQ Location", "Description"]


def write_csv(path: Path, headers: list[str], rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=headers, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in headers})


@pytest.fixture
def tiny_cfg(cfg, tmp_path):
    """Two tiny exports covering the key scenarios:

    Foo Labs (foo.xyz):  Seed (both sources, 40 days apart)  -> one matched deal
                         Series A 120 days after the seed    -> separate deal, never merged with seed
                         Series A-1 extension (both sources) -> review, not auto-merged
    Bar Protocol:        Series B, Block only, $500K         -> dropped (below $1M)
    Baz Network:         Strategic in both, amounts 30% apart -> review
    """
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "block_sample.csv", BLOCK_HEADERS, [
        {"Company": "Foo Labs", "Date": "2021-03-10", "Round": "Seed", "Amount": "$4M",
         "Website": "https://foo.xyz", "Lead Investor": "Halcyon Ventures"},
        {"Company": "foo.xyz", "Date": "2021-07-08", "Round": "Series A", "Amount": "$15,000,000",
         "Website": ""},
        {"Company": "Foo Protocol", "Date": "2021-11-20", "Round": "Series A-1", "Amount": "$6M",
         "Website": "foo.xyz"},
        {"Company": "Bar Protocol", "Date": "2021-05-01", "Round": "Series B", "Amount": "$500K",
         "Website": "bar.io"},
        {"Company": "Baz Network", "Date": "2020-02-01", "Round": "Strategic", "Amount": "$10M",
         "Website": "baz.com"},
    ])
    write_csv(sample / "pitchbook_sample.csv", PB_HEADERS, [
        {"Deal ID": "1001-01T", "Companies": "Foo Labs, Inc.", "Deal Date": "29-Jan-2021",
         "Deal Type": "Seed Round", "Deal Size": "4.00", "Website": "www.foo.xyz",
         "Lead/Sole Investors": "Halcyon Ventures Management"},
        {"Deal ID": "1002-02T", "Companies": "Foo Labs", "Deal Date": "05-Nov-2021",
         "Deal Type": "Early Stage VC", "Series": "Series A1", "Deal Size": "6.00", "Website": "www.foo.xyz"},
        {"Deal ID": "1003-03T", "Companies": "Baz", "Deal Date": "10-Jan-2020",
         "Deal Type": "Corporate", "Deal Size": "13.00", "Website": "baz.com"},
    ])
    return replace(cfg, sample_dir=sample, parquet_dir=tmp_path / "parquet",
                   database=tmp_path / "test.duckdb", review_decisions=tmp_path / "review_decisions.csv",
                   amount_verifications=tmp_path / "amount_verifications.csv",
                   review_flags=tmp_path / "review_flags.csv", ai_prereview=tmp_path / "ai_prereview.csv",
                   row_overrides=tmp_path / "row_overrides.csv")
