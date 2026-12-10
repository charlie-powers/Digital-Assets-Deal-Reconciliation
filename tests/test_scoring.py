"""Matching rules. Most important: same company != same deal."""

import pandas as pd

from dealrecon.config import deep_merge
from dealrecon.scoring import enforce_one_to_one, score_pairs, undo_rule_tags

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
    # Identical company, dates 30 days apart, different amounts -- different deals.
    st, row = status(cfg, make_pair,
                     {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 5_000_000},
                     {**FOO, "round": "Series A", "date": "2021-03-31", "amount": 6_000_000})
    assert st == "rejected"
    assert "different rounds" in row["reason"]


def test_different_rounds_same_amount_close_dates_go_to_review(cfg, make_pair):
    # hard_rules.round_conflict_review: amounts within 5% and <= 30 days -> review, never auto
    a = {**FOO, "round": "Series A", "date": "2021-03-01", "amount": 8_000_000}
    for b in ({**FOO, "round": "Series B", "date": "2021-03-01", "amount": 8_000_000},
              {**FOO, "round": "Series B", "date": "2021-03-31", "amount": 8_300_000}):
        st, row = status(cfg, make_pair, a, b)
        assert st == "needs_review" and "possibly one deal" in row["reason"], row["reason"]
    st, _ = status(cfg, make_pair, a, {**FOO, "round": "Series B", "date": "2021-04-05", "amount": 8_000_000})
    assert st == "rejected"                                   # 35 days apart
    st, _ = status(cfg, make_pair, a, {**FOO, "round": "Series B", "date": "2021-03-01", "amount": 9_000_000})
    assert st == "rejected"                                   # 11% apart
    st, _ = status(cfg, make_pair, a, {**FOO, "round": "Series B", "date": "2021-03-01", "amount": float("nan")})
    assert st == "rejected"                                   # amount missing: not "identical"



def test_cross_source_round_conflict_within_7_days_goes_to_review(cfg, make_pair):
    # Block vs PitchBook, same company, different rounds and amounts (PitchBook cumulative): review.
    a = {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 5_000_000}
    b = {**FOO, "round": "Series A", "date": "2021-03-06", "amount": 13_000_000}
    pair = make_pair(a, b).assign(source_a="block", source_b="pitchbook")
    row = score_pairs(pair, cfg.matching).iloc[0]
    assert row["status"] == "needs_review" and "two sources" in row["reason"], row["reason"]
    far = make_pair(a, {**b, "date": "2021-03-12"}).assign(source_a="block", source_b="pitchbook")
    assert score_pairs(far, cfg.matching).iloc[0]["status"] == "rejected"          # 11 days apart
    same_src = make_pair(a, b).assign(source_a="block", source_b="block")
    assert score_pairs(same_src, cfg.matching).iloc[0]["status"] == "rejected"     # within one source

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
                   {**FOO, "round": "Series A-1", "date": "2021-06-01", "amount": 6_000_000},
                   {**FOO, "round": "Seed", "date": "2021-06-10", "amount": 2_000_000})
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


# ---- per-pass rules (config/matching.yaml -> pass_overrides) -----------------

def pass_status(cfg, make_pair, match_pass, a, b):
    out = score_pairs(make_pair(a, b), cfg.matching_for_pass(match_pass))
    return out.iloc[0]["status"], out.iloc[0]


def test_cross_source_unknown_round_same_site_close_amounts_auto_merges(cfg, make_pair):
    a = {**FOO, "round": "Seed Round", "date": "2022-09-12", "amount": 20_000_000}
    b = {**FOO, "round": "Early Stage VC", "date": "2022-09-13", "amount": 20_000_000}
    st, row = pass_status(cfg, make_pair, "cross_source", a, b)
    assert st == "auto_merged" and "relaxed" in row["reason"], row["reason"]
    assert pass_status(cfg, make_pair, "within_source", a, b)[0] == "needs_review"   # cross-source only


def test_relaxed_rule_needs_same_site_and_30_days(cfg, make_pair):
    a = {**FOO, "round": "Seed Round", "date": "2022-09-01", "amount": 20_000_000}
    b = {**FOO, "round": "Early Stage VC", "date": "2022-10-15", "amount": 20_000_000}   # 44 days
    assert pass_status(cfg, make_pair, "cross_source", a, b)[0] == "needs_review"
    b2 = {**b, "domain": None, "date": "2022-09-02"}                                    # no website
    assert pass_status(cfg, make_pair, "cross_source", a, b2)[0] == "needs_review"
    b3 = {**b, "date": "2022-09-02", "amount": 30_000_000}                              # amounts disagree
    assert pass_status(cfg, make_pair, "cross_source", a, b3)[0] == "needs_review"


def test_cross_source_same_round_undisclosed_amount_auto_merges(cfg, make_pair):
    a = {**FOO, "round": "Seed Round", "date": "2019-10-17", "amount": float("nan")}
    b = {**FOO, "round": "Seed Round / Seed Round", "date": "2019-10-17", "amount": 11_000_000}
    st, row = pass_status(cfg, make_pair, "cross_source", a, b)
    assert st == "auto_merged" and "amount undisclosed" in row["reason"]
    # but an undisclosed amount with a blank round still needs a reviewer
    b2 = {**b, "round": "Early Stage VC"}
    assert pass_status(cfg, make_pair, "cross_source", a, b2)[0] == "needs_review"


def test_preseed_vs_seed_is_adjacent_cross_source_only(cfg, make_pair):
    a = {**FOO, "round": "Pre-Seed", "date": "2022-08-23", "amount": 2_000_000}
    b = {**FOO, "round": "Seed Round / Seed Round", "date": "2022-08-23", "amount": 2_000_000}
    st, row = pass_status(cfg, make_pair, "cross_source", a, b)
    assert st == "auto_merged" and row["round_relation"] == "adjacent", row["reason"]
    assert pass_status(cfg, make_pair, "within_source", a, {**b, "amount": 3_000_000})[0] == "rejected"
    # seed vs series A is a hard conflict within one source
    c = {**b, "round": "Series A", "amount": 3_000_000}
    assert pass_status(cfg, make_pair, "within_source", a | {"round": "Seed"}, c)[0] == "rejected"


def test_seed_vs_series_a_reviewed_only_when_close(cfg, make_pair):
    seed = {**FOO, "round": "Seed Round", "date": "2022-05-01", "amount": 8_000_000}
    a_close = {**FOO, "round": "Series A / Series A / Early Stage VC", "date": "2022-05-20", "amount": 8_500_000}
    st, row = pass_status(cfg, make_pair, "cross_source", seed, a_close)
    assert st == "needs_review" and row["round_relation"] == "adjacent", row["reason"]   # never auto
    st, row = pass_status(cfg, make_pair, "cross_source", seed, {**a_close, "date": "2022-06-15"})   # 45 days
    assert st == "rejected" and "adjacent rounds are reviewed only within 30 days" in row["reason"]
    st, _ = pass_status(cfg, make_pair, "cross_source", seed, {**a_close, "amount": 12_000_000})     # 33% apart
    assert st == "rejected"
    st, _ = pass_status(cfg, make_pair, "cross_source", seed, {**a_close, "amount": float("nan")})   # undisclosed
    assert st == "rejected"


def test_strategic_and_token_sale_vs_any_stage_go_to_review(cfg, make_pair):
    for wild in ("Strategic", "Token Sale"):
        for stage in ("Pre-Seed", "Seed Round", "Series A", "Series C", "Series B Extension"):
            a = {**FOO, "round": wild, "date": "2022-05-01", "amount": 8_000_000}
            b = {**FOO, "round": stage, "date": "2022-05-01", "amount": 8_000_000}
            st, row = pass_status(cfg, make_pair, "cross_source", a, b)
            assert st == "needs_review" and row["round_relation"] == "wildcard", (wild, stage, row["reason"])
            # same company, 100 days apart: still reviewable (not rejected on round alone)
            assert pass_status(cfg, make_pair, "cross_source", a, {**b, "date": "2022-08-09"})[0] == "needs_review"
    # not a stage round: still a conflict
    a = {**FOO, "round": "Strategic", "date": "2022-05-01", "amount": 8_000_000}
    b = {**a, "amount": 3_000_000}
    assert pass_status(cfg, make_pair, "cross_source", a, {**b, "round": "Token Sale"})[0] == "rejected"
    # within one source the label difference stays a conflict
    assert pass_status(cfg, make_pair, "within_source", a, {**b, "round": "Seed"})[0] == "rejected"


def test_within_source_over_90_days_rejected_31_to_90_reviewed(cfg, make_pair):
    a = {**FOO, "round": "Pre-Seed", "date": "2020-03-03", "amount": float("nan")}
    st45, _ = pass_status(cfg, make_pair, "within_source", a, {**a, "date": "2020-04-17"})
    st120, row = pass_status(cfg, make_pair, "within_source", a, {**a, "date": "2020-07-01"})
    assert st45 == "needs_review"
    assert st120 == "rejected" and "different deals" in row["reason"]


def test_series_d_e_f_are_different_rounds(cfg, make_pair):
    a = {**FOO, "round": "Series D", "date": "2026-03-27", "amount": 1_600_000_000}
    b = {**FOO, "round": "Series E", "date": "2026-04-01", "amount": 1_000_000_000}
    st, row = status(cfg, make_pair, a, b)
    assert st == "rejected" and row["round_relation"] == "conflict"


def test_within_source_exact_duplicates_auto_merge(cfg, make_pair):
    row = {**FOO, "round": "Pre-Seed", "date": "2024-04-15", "amount": float("nan")}
    st, r = pass_status(cfg, make_pair, "within_source", row, dict(row))
    assert st == "auto_merged" and r["reason"].startswith("exact duplicate"), r["reason"]
    # identical extension / unknown rounds too: nothing differs between the rows
    for rnd in ("Series A Extension", "Unknown"):
        assert pass_status(cfg, make_pair, "within_source", {**row, "round": rnd}, {**row, "round": rnd})[0] \
            == "auto_merged"
    # any single difference -> back to the normal rules (review here)
    for change in ({"date": "2024-04-16"}, {"amount": 2_000_000}, {"round": "Seed"},
                   {"domain": "foo-labs.io"}, {"name": "Foo Labs Two"}):
        st, r = pass_status(cfg, make_pair, "within_source", row, {**row, **change})
        assert st != "auto_merged" or not r["reason"].startswith("exact duplicate"), change
    # cross-source pairs are not covered by this rule
    st, r = pass_status(cfg, make_pair, "cross_source", row, dict(row))
    assert not r["reason"].startswith("exact duplicate")


# ---- broad auto-merge (matching.yaml -> broad_auto_merge) ---------------------

def broad_cfg(cfg, match_pass):
    return deep_merge(cfg.matching_for_pass(match_pass), {"broad_auto_merge": {"enabled": True}})


def broad_status(cfg, make_pair, match_pass, a, b):
    out = score_pairs(make_pair(a, b), broad_cfg(cfg, match_pass))
    return out.iloc[0]["status"], out.iloc[0]


def test_broad_rule_is_switched_on():
    from dealrecon.config import load_config
    assert (load_config().matching.get("broad_auto_merge") or {}).get("enabled")


def test_broad_same_round_within_120_days_merges_despite_amounts(cfg, make_pair):
    a = {**FOO, "round": "Series B", "date": "2021-03-01", "amount": 20_000_000}
    b = {**FOO, "round": "Series B", "date": "2021-06-20", "amount": 30_000_000}   # 111 days, 33% apart
    st, row = broad_status(cfg, make_pair, "cross_source", a, b)
    assert st == "auto_merged", row["reason"]
    assert "broad auto-merge" in row["reason"] and "amount conflict" in row["reason"]
    off = deep_merge(cfg.matching_for_pass("cross_source"), {"broad_auto_merge": {"enabled": False}})
    assert score_pairs(make_pair(a, b), off).iloc[0]["status"] != "auto_merged"    # rule off -> no


def test_broad_never_merges_two_different_known_stages(cfg, make_pair):
    for ra, rb in [("Seed", "Series A"), ("Series A", "Series B")]:
        st, _ = broad_status(cfg, make_pair, "cross_source",
                             {**FOO, "round": ra, "date": "2021-03-01"}, {**FOO, "round": rb, "date": "2021-03-05"})
        assert st != "auto_merged", (ra, rb)


def test_broad_extension_stays_in_review(cfg, make_pair):
    st, _ = broad_status(cfg, make_pair, "cross_source",
                         {**FOO, "round": "Series A", "date": "2021-06-01"},
                         {**FOO, "round": "Series A-1", "date": "2021-06-03"})
    assert st == "needs_review"


def test_broad_loose_rounds_only_within_30_days(cfg, make_pair):
    a = {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000}
    near = {**FOO, "round": "", "date": "2021-03-20", "amount": 7_000_000}
    far = {**FOO, "round": "", "date": "2021-05-10", "amount": 4_000_000}     # 70 days
    assert broad_status(cfg, make_pair, "cross_source", a, near)[0] == "auto_merged"
    assert broad_status(cfg, make_pair, "cross_source", a, far)[0] != "auto_merged"
    for ra, rb in [("Pre-Seed", "Seed"), ("Strategic", "Series A")]:
        st, row = broad_status(cfg, make_pair, "cross_source", {**FOO, "round": ra, "date": "2021-03-01"},
                               {**FOO, "round": rb, "date": "2021-03-15"})
        assert st == "auto_merged", (ra, rb, row["reason"])


def test_broad_needs_same_site_or_95_name_without_site(cfg, make_pair):
    a = {**FOO, "round": "Seed", "date": "2021-03-01"}
    other_site = {**FOO, "domain": "foo-labs.io", "round": "Seed", "date": "2021-03-02"}
    assert broad_status(cfg, make_pair, "cross_source", a, other_site)[0] != "auto_merged"
    no_site = {"name": "Foo Labs", "round": "Seed", "date": "2021-04-01"}
    st, row = broad_status(cfg, make_pair, "cross_source", {**no_site, "date": "2021-03-01"}, no_site)
    assert st == "auto_merged", row["reason"]


def test_broad_within_source_keeps_90_day_cap(cfg, make_pair):
    a = {**FOO, "round": "Seed", "date": "2021-03-01"}
    assert broad_status(cfg, make_pair, "within_source", a, {**a, "date": "2021-05-20"})[0] == "auto_merged"
    assert broad_status(cfg, make_pair, "within_source", a, {**a, "date": "2021-06-20"})[0] == "rejected"


def test_broad_one_to_one_sends_ambiguous_rows_to_review(cfg, make_pair):
    a = {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000}   # amounts differ: broad rule only
    b = {**a, "amount": 7_000_000}
    df = pd.concat([make_pair(a, {**b, "date": "2021-03-10"}), make_pair(a, {**b, "date": "2021-04-01"})],
                   ignore_index=True)
    df["id_a"], df["id_b"] = ["pb:1", "pb:1"], ["block:1", "block:2"]
    out = score_pairs(df, broad_cfg(cfg, "cross_source"))
    assert list(out["status"]) == ["needs_review", "needs_review"], list(out["reason"])
    assert "several possible matches" in out.iloc[0]["reason"]


def test_one_to_one_also_checks_across_passes(cfg, make_pair):
    # Two Block rows near one PitchBook row: one within-source pair + one cross-source pair.
    a = {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000}
    within = make_pair(a, {**a, "date": "2021-03-20", "amount": 7_000_000}).assign(id_a="block:1", id_b="block:2")
    cross = make_pair(a, {**a, "date": "2021-03-05", "amount": 7_000_000}).assign(id_a="block:1", id_b="pb:1")
    scored = pd.concat([score_pairs(within, broad_cfg(cfg, "within_source")),
                        score_pairs(cross, broad_cfg(cfg, "cross_source"))], ignore_index=True)
    assert set(scored["status"]) == {"auto_merged"}            # each pass alone sees no rival
    assert set(enforce_one_to_one(scored)["status"]) == {"needs_review"}


def test_broad_strategic_vs_stage_needs_close_disclosed_amounts(cfg, make_pair):
    a = {**FOO, "round": "Strategic", "date": "2021-03-01", "amount": 5_000_000}
    for match_pass in ("cross_source", "within_source"):
        close = {**FOO, "round": "Series A", "date": "2021-03-10", "amount": 5_500_000}       # 9% apart
        assert broad_status(cfg, make_pair, match_pass, a, close)[0] == "auto_merged", match_pass
        for b in ({**close, "amount": 7_000_000}, {**close, "amount": float("nan")}):       # 44% / undisclosed
            st, row = broad_status(cfg, make_pair, match_pass, a, b)
            assert st == "needs_review", (match_pass, b["amount"], row["reason"])
            assert "strategic / token sale" in row["reason"]


def test_every_auto_merge_is_tagged_with_its_rule_version(cfg, make_pair):
    m = broad_cfg(cfg, "cross_source")
    strict = score_pairs(make_pair({**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000},
                                   {**FOO, "round": "Seed", "date": "2021-03-05", "amount": 4_000_000}), m)
    assert strict.iloc[0]["auto_rule"] == "strict-v2"
    broad = score_pairs(make_pair({**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000},
                                  {**FOO, "round": "Seed", "date": "2021-05-01", "amount": 7_000_000}), m)
    assert broad.iloc[0]["status"] == "auto_merged" and broad.iloc[0]["auto_rule"] == "broad-v2"
    m2 = deep_merge(m, {"rule_versions": {"broad": "v3"}})
    assert score_pairs(make_pair({**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000},
                                 {**FOO, "round": "Seed", "date": "2021-05-01", "amount": 7_000_000}),
                       m2).iloc[0]["auto_rule"] == "broad-v3"
    rejected = score_pairs(make_pair({**FOO, "round": "Seed"}, {**FOO, "round": "Series A"}), m)
    assert rejected.iloc[0]["auto_rule"] is None


def test_undo_rule_tags_sends_that_batch_back_to_review(cfg, make_pair):
    m = broad_cfg(cfg, "cross_source")
    df = pd.concat([make_pair({**FOO, "round": "Seed", "date": "2021-03-01", "amount": 4_000_000},
                              {**FOO, "round": "Seed", "date": "2021-03-05", "amount": 4_000_000}),
                    make_pair({**FOO, "round": "Series B", "date": "2021-03-01", "amount": 4_000_000},
                              {**FOO, "round": "Series B", "date": "2021-05-01", "amount": 7_000_000})],
                   ignore_index=True)
    df["id_a"], df["id_b"] = ["a1", "a2"], ["b1", "b2"]
    out = undo_rule_tags(score_pairs(df, m), {"undo_rule_tags": ["broad-v2"]})
    assert list(out["status"]) == ["auto_merged", "needs_review"]
    assert "undone" in out.iloc[1]["reason"]


def test_guard_amounts_more_than_2x_go_to_review_for_every_rule(cfg, make_pair):
    m = broad_cfg(cfg, "cross_source")
    a = {**FOO, "round": "Seed", "date": "2021-03-01", "amount": 2_000_000}
    for b in ({**a, "date": "2021-03-05", "amount": 4_500_000},          # broad
              {**a, "round": "", "date": "2021-03-05", "amount": 4_500_000}):   # loose round
        out = score_pairs(make_pair(a, b), m).iloc[0]
        assert out["status"] == "needs_review" and "more than 2x" in out["reason"], out["reason"]
    ok = score_pairs(make_pair(a, {**a, "date": "2021-03-05", "amount": 3_900_000}), m).iloc[0]
    assert ok["status"] == "auto_merged"                                   # 1.95x: allowed


def test_guard_strategic_vs_strategic_only_within_14_days(cfg, make_pair):
    m = broad_cfg(cfg, "cross_source")
    a = {**FOO, "round": "Strategic", "date": "2021-03-01", "amount": 5_000_000}
    assert score_pairs(make_pair(a, {**a, "date": "2021-03-12"}), m).iloc[0]["status"] == "auto_merged"
    out = score_pairs(make_pair(a, {**a, "date": "2021-03-25"}), m).iloc[0]                 # 24 days
    assert out["status"] == "needs_review" and "strategic vs strategic" in out["reason"]
