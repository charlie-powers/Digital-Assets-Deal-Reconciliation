"""Normalization rules: names, domains, round types, investors, amounts, dates."""

import pandas as pd
import pytest

from dealrecon.normalize import parse_amount, parse_dates


@pytest.mark.parametrize("raw, expected", [
    ("Foo Labs", "foo"),
    ("Foo Protocol", "foo"),
    ("foo.xyz", "foo"),
    ("Foo Labs, Inc.", "foo"),
    ("FOO NETWORK LLC", "foo"),
    ("The Foo Foundation", "foo"),
    ("Foo DAO", "foo"),
    ("Foo Wallet", "foo wallet"),          # product words are kept
    ("Labs", "labs"),                      # never strip to nothing
    ("Fōo Lābs", "foo"),                   # accents folded
    ("Lombard (Financial Software)", "lombard"),   # PitchBook industry disambiguator dropped
    ("Analog (Financial Software)", "analog"),
    ("(Foo)", "foo"),                      # never strip to nothing
    ("", None),
    (None, None),
])
def test_company_name(norm, raw, expected):
    assert norm.company_name(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("https://www.foo.xyz/about?x=1", "foo.xyz"),
    ("http://app.foo.io", "foo.io"),
    ("www.foo.com", "foo.com"),
    ("foo.com/", "foo.com"),
    ("FOO.CO.UK", "foo.co.uk"),
    ("foo.github.io", "foo.github.io"),
    ("https://www.linkedin.com/company/foo", None),   # ignored host
    ("not a url", None),
    ("", None),
    (None, None),
])
def test_domain(norm, raw, expected):
    assert norm.domain(raw) == expected


def test_domain_from_name(norm):
    assert norm.domain_from_name("foo.xyz") == "foo.xyz"
    assert norm.domain_from_name("Foo Labs") is None


@pytest.mark.parametrize("raw, normalized, base, is_ext", [
    ("Seed", "seed", "seed", False),
    ("Seed Round", "seed", "seed", False),
    ("Pre-Seed", "pre-seed", "pre-seed", False),
    ("Angel (individual)", "pre-seed", "pre-seed", False),
    ("Series A", "series A", "series A", False),
    ("Early Stage VC / Series B", "series B", "series B", False),
    ("Series E", "series E", "series E", False),
    ("Series G", "series G+", "series G+", False),
    ("Series D-1", "extension", "series D", True),
    ("Strategic Round", "strategic", "strategic", False),
    ("Corporate", "strategic", "strategic", False),
    ("ICO", "token sale", "token sale", False),
    ("Initial Coin Offering", "token sale", "token sale", False),
    ("Debt - General", "debt", "debt", False),
    ("Merger/Acquisition", "M&A", "M&A", False),
    # extensions: explicit detection, base round kept
    ("Series A-1", "extension", "series A", True),
    ("Series A1", "extension", "series A", True),
    ("Early Stage VC / Series B2", "extension", "series B", True),
    ("Series A+", "extension", "series A", True),
    ("Series A Extension", "extension", "series A", True),
    ("Seed extension", "extension", "seed", True),
    ("Series C Tranche", "extension", "series C", True),
    ("Bridge", "extension", "unknown", True),
    # blank / generic -> unknown
    ("", "unknown", "unknown", False),
    ("Undisclosed", "unknown", "unknown", False),
    ("Early Stage VC", "unknown", "unknown", False),
    ("Something odd", "other", "other", False),
])
def test_round_type(norm, raw, normalized, base, is_ext):
    r = norm.round_type(raw)
    assert (r.normalized, r.base, r.is_extension) == (normalized, base, is_ext)


def test_investors(norm):
    assert norm.investors("Halcyon Ventures, Northwind Capital") == ["halcyon", "northwind"]
    assert norm.investors("Halcyon Ventures Management") == ["halcyon"]
    assert norm.investors("") == []


@pytest.mark.parametrize("raw, mult, expected", [
    ("$12.5M", 1, 12_500_000),
    ("$1,200,000", 1, 1_200_000),
    ("800K", 1, 800_000),
    ("2.5 billion", 1, 2_500_000_000),
    ("12.50", 1_000_000, 12_500_000),     # PitchBook $M column
    ("12.5M", 1_000_000, 12_500_000),     # explicit unit wins over multiplier
    (7, 1_000_000, 7_000_000),
    ("Undisclosed", 1, None),
    ("", 1, None),
    ("abc", 1, None),
])
def test_parse_amount(raw, mult, expected):
    assert parse_amount(raw, mult) == expected


def test_parse_dates():
    s = pd.Series(["15-Mar-2021", "2021-03-16", "", "n/a", "garbage"])
    out = parse_dates(s, "%d-%b-%Y")
    assert out.iloc[0] == pd.Timestamp("2021-03-15")
    assert out.iloc[1] == pd.Timestamp("2021-03-16")   # falls back to flexible parsing
    assert out.iloc[2:].isna().all()


def test_row_id_key_keeps_the_parenthetical(norm):
    """Row ids predate strip_trailing_parenthetical: the id key must not change with it."""
    from dealrecon.ingest import identity_key
    key = identity_key("Lombard (Financial Software)", None, "Seed", pd.Timestamp("2024-01-01"), norm)
    assert key.startswith("lombard financial software|")
