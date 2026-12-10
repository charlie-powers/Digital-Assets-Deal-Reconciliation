"""Scope exclusions, master-list round labels, deal type and canonical company names."""

import pandas as pd

from dealrecon.clustering import canonical_names, deal_type, display_round
from dealrecon.ingest import _out_of_scope_company

STAGES = {"pre-seed", "seed", "series A", "series B", "series C"}


def test_display_round_extensions_pre_series_growth(norm):
    ext = [{"round_type": "Seed Round Extension"}]
    assert display_round("extension", ext, ext, norm) == "seed extension"
    pb = [{"round_type": "Series A1 / Series A1 / Early Stage VC"}]
    assert display_round("extension", pb, pb, norm) == "series A extension"
    assert display_round("unknown", [], [{"round_type": "Pre-Series A"}], norm) == "pre-series A"
    assert display_round("unknown", [], [{"round_type": "Pre-Series B"}], norm) == "pre-series B"
    assert display_round("unknown", [], [{"round_type": "Growth Equity"}], norm) == "growth equity"
    assert display_round("unknown", [], [{"round_type": "Early Stage VC"}], norm) == "unknown"
    assert display_round("seed", [], [{"round_type": "Pre-Series A"}], norm) == "seed"     # a known round stays


def test_deal_type():
    assert deal_type([{"round_type": "Commitment"}], "other", STAGES) == "commitment"
    assert deal_type([{"round_type": "Grant"}], "other", STAGES) == "grant"
    assert deal_type([{"round_type": "Equity Crowdfunding"}], "other", STAGES) == "crowdfunding"
    assert deal_type([{"round_type": "Token Sale"}], "token sale", STAGES) == "token sale"
    assert deal_type([{"round_type": "Seed Round"}], "seed", STAGES) == "VC round"
    # a VC stage beats a crowdfunding label on another row; a commitment beats everything
    assert deal_type([{"round_type": "Crowdfunding"}, {"round_type": "Seed"}], "seed", STAGES) == "VC round"
    assert deal_type([{"round_type": "Commitment"}, {"round_type": "Seed"}], "seed", STAGES) == "commitment"


def test_canonical_name_strips_pitchbook_suffix_and_prefers_pitchbook():
    ds = pd.DataFrame([
        {"company_id": "C1", "source": "block", "company_name": "Odos"},
        {"company_id": "C1", "source": "pitchbook", "company_name": "ODOS (Other Financial Services)"},
        {"company_id": "C1", "source": "pitchbook", "company_name": "ODOS (Other Financial Services)"},
        {"company_id": "C2", "source": "block", "company_name": "Foo"},
        {"company_id": "C2", "source": "block", "company_name": "Foo Protocol"},
        {"company_id": "C3", "source": "pitchbook", "company_name": "Quantum Blockchain Technologies (LON: QBT)"},
    ])
    assert canonical_names(ds) == {"C1": "ODOS", "C2": "Foo Protocol", "C3": "Quantum Blockchain Technologies"}


def test_out_of_scope_company(cfg, norm):
    cfg2 = type(cfg)(**{**cfg.__dict__, "scope": {"exclude_companies": [{"name": "Ant Group", "domain": "antgroup.com"}]}})
    nd = pd.DataFrame({"company_name_normalized": [norm.company_name("Ant Group"), "foo", "bar"],
                       "website_domain": [None, "antgroup.com", "bar.io"]})
    assert _out_of_scope_company(nd, cfg2, norm).tolist() == [True, True, False]


def test_strip_trailing_paren_nested_and_unclosed(norm):
    from dealrecon.normalize import strip_trailing_paren
    assert strip_trailing_paren("Starpower (Electronics (B2C))") == "Starpower"
    assert strip_trailing_paren("Acre (Financial Software))") == "Acre"
    assert strip_trailing_paren("Every (Media and Information Services") == "Every"
    assert strip_trailing_paren("Foo (Bar) Labs") == "Foo (Bar) Labs"      # not trailing: kept
    assert strip_trailing_paren("(Foo)") == "(Foo)"                        # never strip to nothing
    assert norm.company_name("Starpower (Electronics (B2C))") == norm.company_name("Starpower")


def test_companies_join_on_any_shared_domain_and_aliases():
    from dealrecon.clustering import _build_companies
    deals = pd.DataFrame([
        # D1 has two domains; D2 shares the second one -> one company
        {"deal_id": "D1", "company_name": "Algorand", "tmp_domain": "algorand.com",
         "tmp_domains": {"algorand.com", "algorand.foundation"}, "tmp_names": {"algorand"}},
        {"deal_id": "D2", "company_name": "Algorand Technologies", "tmp_domain": "algorand.foundation",
         "tmp_domains": {"algorand.foundation"}, "tmp_names": {"algorand technologies"}},
        # old domain aliased to the new one
        {"deal_id": "D3", "company_name": "DeFi Alliance", "tmp_domain": "defialliance.co",
         "tmp_domains": {"defialliance.co"}, "tmp_names": {"defi alliance"}},
        {"deal_id": "D4", "company_name": "Alliance", "tmp_domain": "alliance.xyz",
         "tmp_domains": {"alliance.xyz"}, "tmp_names": {"alliance"}},
        # same name, different domains -> separate companies
        {"deal_id": "D5", "company_name": "Acre", "tmp_domain": "acre.fi",
         "tmp_domains": {"acre.fi"}, "tmp_names": {"acre"}},
        {"deal_id": "D6", "company_name": "Acre", "tmp_domain": "acresoftware.com",
         "tmp_domains": {"acresoftware.com"}, "tmp_names": {"acre"}},
    ]).assign(close_date=pd.Timestamp("2024-01-01"), amount_usd=1.0)
    ds = deals[["deal_id", "company_name"]].assign(source="block")
    _, out = _build_companies(deals, ds, {}, {"defialliance.co": "alliance.xyz"})
    cid = dict(zip(out["deal_id"], out["company_id"]))
    assert cid["D1"] == cid["D2"]
    assert cid["D3"] == cid["D4"]
    assert cid["D5"] != cid["D6"]
    assert out.loc[out["deal_id"] == "D1", "company_name"].item() == out.loc[out["deal_id"] == "D2", "company_name"].item()


def test_round_guard_skips_undated_attach_pairs():
    from dealrecon.clustering import cluster_rows
    rows = pd.DataFrame([
        {"source_row_id": "a", "is_extension": False, "round_type_normalized": "seed"},
        {"source_row_id": "b", "is_extension": False, "round_type_normalized": "series A"},
        {"source_row_id": "c", "is_extension": False, "round_type_normalized": "pre-seed"},
    ])
    pairs = pd.DataFrame([
        {"pair_id": "P1", "source_row_id_a": "a", "source_row_id_b": "b", "status": "auto_merged",
         "decided_by": "algorithm", "total_score": 1.0, "auto_rule": "same_amount"},
        {"pair_id": "P2", "source_row_id_a": "a", "source_row_id_b": "c", "status": "auto_merged",
         "decided_by": "algorithm", "total_score": 1.0, "auto_rule": "undated_match"},
    ])
    m, stats = cluster_rows(rows, pairs)
    assert m["a"] != m["b"] and stats["skipped_round_guard"] == 1   # different rounds: kept apart
    assert m["a"] == m["c"]                                          # undated attach: joined


def test_disambiguate_shared_names():
    from dealrecon.clustering import disambiguate_names
    canonical = {"C1": "Beam", "C2": "Beam", "C3": "Beam", "C4": "Solo"}
    ds = pd.DataFrame([
        {"company_id": "C1", "source": "pitchbook", "company_name": "Beam (Financial Software)", "source_row_id": "p1"},
        {"company_id": "C2", "source": "block", "company_name": "Beam", "source_row_id": "b2"},
        {"company_id": "C3", "source": "block", "company_name": "Beam", "source_row_id": "b3"},
        {"company_id": "C4", "source": "block", "company_name": "Solo", "source_row_id": "b4"},
    ])
    cities = {"p1": "Tel Aviv", "b2": "Tel Aviv", "b3": None, "b4": "Paris"}
    out = disambiguate_names(canonical, ds, cities, {"C1": "beam.xyz", "C2": "onbeam.com", "C3": None, "C4": "solo.io"})
    # C1/C2 share a city -> C1 uses PitchBook's parenthetical, C2 its domain; C3 (no label) stays bare
    assert out == {"C1": "Beam (Financial Software)", "C2": "Beam (onbeam.com)", "C3": "Beam", "C4": "Solo"}
    out = disambiguate_names({"C2": "Beam", "C3": "Beam"}, ds, {}, {"C2": None, "C3": None})
    assert out == {"C2": "Beam (C2)", "C3": "Beam (C3)"}       # nothing else tells them apart
