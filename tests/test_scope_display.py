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
