"""Matching rules. Most important: same company != same deal."""

from dealrecon.scoring import score_pairs

FOO = {"name": "Foo Labs", "domain": "foo.xyz", "investors": "Halcyon Ventures"}


def status(cfg, make_pair, a, b):
    out = score_pairs(make_pair(a, b), cfg.matching)
    return out.iloc[0]["status"], out.iloc[0]


def test_same_deal_high_confidence_auto_merges(cfg, make_pair):
    st, row = status(cfg, make_pair,
                     {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000},
                     {**FOO, "name": "Foo Protocol", "round": "Seed Round", "date": "2021-04-10", "amount": 4_200_000})
    assert st == "auto_merged", row["reason"]


def test_two_different_rounds_same_company_never_merge(cfg, make_pair):
    # Identical company, dates 30 days apart, identical amounts -- still different deals.
    st, row = status(cfg, make_pair,
                     {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 5_000_000},
                     {**FOO, "round": "Series A", "date": "2021-03-31", "amount": 5_000_000})
    assert st == "rejected"
    assert "different rounds" in row["reason"]


def test_same_round_far_apart_are_different_deals(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {**FOO, "round": "Strategic", "date": "2021-01-01"},
                   {**FOO, "round": "Strategic", "date": "2021-08-01"})   # 212 days
    assert st == "rejected"


def test_extension_goes_to_review_not_auto(cfg, make_pair):
    # Same company, same amount, same date: would be a perfect match, but A-1 is an extension.
    st, row = status(cfg, make_pair,
                     {**FOO, "round": "Series A-1", "date": "2021-06-01", "amount": 6_000_000},
                     {**FOO, "round": "Early Stage VC / Series A1", "date": "2021-06-05", "amount": 6_000_000})
    assert st == "needs_review"
    assert "extension" in row["reason"]


def test_extension_vs_its_base_round_goes_to_review(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {**FOO, "round": "Series A", "date": "2021-06-01"},
                   {**FOO, "round": "Series A Extension", "date": "2021-08-01"})
    assert st == "needs_review"


def test_extension_vs_unrelated_round_rejected(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {**FOO, "round": "Series A-1", "date": "2021-06-01"},
                   {**FOO, "round": "Seed", "date": "2021-06-10"})
    assert st == "rejected"


def test_blank_round_on_one_side_goes_to_review(cfg, make_pair):
    st, row = status(cfg, make_pair,
                     {**FOO, "round": "Seed", "date": "2021-03-01"},
                     {**FOO, "round": "", "date": "2021-03-20"})
    assert st == "needs_review"
    assert "blank" in row["reason"]


def test_amount_mismatch_goes_to_review(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {**FOO, "round": "Series B", "date": "2021-03-01", "amount": 20_000_000},
                   {**FOO, "round": "Series B", "date": "2021-03-15", "amount": 28_000_000})   # 29% apart
    assert st == "needs_review"


def test_date_gap_over_90_goes_to_review(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {**FOO, "round": "Series B", "date": "2021-01-01"},
                   {**FOO, "round": "Series B", "date": "2021-05-01"})   # 120 days
    assert st == "needs_review"


def test_name_only_match_without_domain_can_auto_merge(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {"name": "Foo Labs", "round": "Seed", "date": "2021-03-01"},
                   {"name": "foo.xyz", "round": "Seed", "date": "2021-03-25"})
    assert st == "auto_merged"


def test_conflicting_websites_never_auto_merge(cfg, make_pair):
    # Two different companies whose names normalize the same ("Aurora Labs" / "Aurora Finance").
    st, row = status(cfg, make_pair,
                     {"name": "Aurora Labs", "domain": "aurora.io", "round": "Seed", "date": "2021-03-01"},
                     {"name": "Aurora Finance", "domain": "aurorafinance.com", "round": "Seed", "date": "2021-03-05"})
    assert st != "auto_merged"
    assert "websites differ" in row["reason"]


def test_different_companies_rejected(cfg, make_pair):
    st, _ = status(cfg, make_pair,
                   {"name": "Lumora", "domain": "lumora.xyz", "round": "Seed", "date": "2021-03-01"},
                   {"name": "Lumex", "domain": "lumex.io", "round": "Seed", "date": "2021-03-01"})
    assert st == "rejected"


def test_thresholds_come_from_config(cfg, make_pair):
    # Tightening auto_merge.max_date_gap_days turns an auto-merge into review.
    pair = make_pair({**FOO, "round": "Seed", "date": "2021-03-01"},
                     {**FOO, "round": "Seed", "date": "2021-04-10"})   # 40 days
    assert score_pairs(pair, cfg.matching).iloc[0]["status"] == "auto_merged"
    strict = {**cfg.matching, "auto_merge": {**cfg.matching["auto_merge"], "max_date_gap_days": 30}}
    assert score_pairs(pair, strict).iloc[0]["status"] == "needs_review"
