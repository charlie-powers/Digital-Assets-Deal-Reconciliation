"""Within-source auto-reject rule and the AI pre-review file."""

import pandas as pd
import pytest

from dealrecon.prereview_file import append_prereview, clean_row, corrections_of, latest_prereview
from dealrecon.scoring import auto_reject_within_source

ON = {"within_source_auto_reject": {"enabled": True, "min_days_apart": 60, "min_amount_diff_pct": 15},
      "rule_versions": {"within_reject": "v1"}}


def pair(**kw):
    base = {"id_a": "block:h1", "id_b": "block:h2", "source_a": "block", "source_b": "block",
            "status": "needs_review", "algo_status": "needs_review", "reason": "x", "auto_rule": None,
            "review_flag": None, "amount_usd_a": 2e6, "amount_usd_b": 5e6,
            "match_date_a": pd.Timestamp("2022-01-01"), "match_date_b": pd.Timestamp("2022-04-01")}
    return {**base, **kw}


def run(rows, cfg=ON):
    return auto_reject_within_source(pd.DataFrame(rows), cfg)


def test_rejects_only_when_every_condition_holds():
    out = run([
        pair(),                                                       # 90 days, 60% -> separate
        pair(match_date_b=pd.Timestamp("2022-02-15")),                # 45 days -> stays
        pair(amount_usd_b=2.2e6),                                     # 9% -> stays
        pair(amount_usd_b=None),                                      # undisclosed -> stays
        pair(id_b="block:h1-dup2"),                                   # same source row -> stays
        pair(source_b="pitchbook", id_b="pitchbook:1"),               # cross-source -> stays
        pair(review_flag="flagged by lookup"),                        # flagged -> reviewer decides
        pair(status="auto_merged", algo_status="auto_merged"),        # merged: never split -> review
        pair(status="auto_merged", algo_status="auto_merged", amount_usd_b=2.1e6),   # merged, not separate
    ])
    assert out["status"].tolist() == ["rejected"] + ["needs_review"] * 7 + ["auto_merged"]
    assert out.loc[7, "auto_rule"] is None and "review instead of splitting" in out.loc[7, "reason"]
    assert out.loc[0, "auto_rule"] == "within_reject-v1"
    assert out.loc[0, "reason"].startswith("auto-reject (within source): 90 days apart, amounts differ 60%")


def test_disabled_by_default_changes_nothing():
    rows = [pair()]
    assert run(rows, {})["status"].tolist() == ["needs_review"]
    assert run(rows, {"within_source_auto_reject": {"enabled": False}})["status"].tolist() == ["needs_review"]


def test_prereview_rows_are_validated_and_databases_downgraded(tmp_path):
    ok = {"source_row_id_a": "block:h1", "source_row_id_b": "pitchbook:9", "recommendation": "y",
          "confidence": "HIGH", "b_amount_usd": "3500000.0", "b_date": "2024-03-05", "b_round": "seed",
          "source_url": "https://example.com/news", "source_name": "Example News", "rationale": "one round"}
    r = clean_row(ok)
    assert (r["recommendation"], r["confidence"], r["b_amount_usd"]) == ("Y", "high", "3500000")
    db = clean_row({**ok, "source_url": "https://pitchbook.com/profiles/company/1"})
    assert (db["recommendation"], db["confidence"]) == ("unsure", "low")
    nosrc = clean_row({**ok, "source_url": ""})
    assert (nosrc["recommendation"], nosrc["confidence"]) == ("unsure", "low")
    with pytest.raises(ValueError):
        clean_row({**ok, "recommendation": "maybe"})
    with pytest.raises(ValueError):
        clean_row({**ok, "source_url": "javascript:alert(1)"})
    path = tmp_path / "pre.csv"
    append_prereview(path, [ok])
    append_prereview(path, [{**ok, "recommendation": "N", "confidence": "medium", "reviewed_at": "2099-01-01"}])
    latest = latest_prereview(path)[("block:h1", "pitchbook:9")]
    assert latest["recommendation"] == "N"                       # latest row wins
    fixes = corrections_of(latest)
    assert set(fixes) == {"b"} and fixes["b"]["amount_usd"] == 3_500_000 and fixes["b"]["round"] == "seed"
    assert fixes["b"]["source_url"] == "https://example.com/news"


def test_same_round_pairs_stay_in_review_up_to_180_days():
    cfg = {**ON, "within_source_auto_reject": {**ON["within_source_auto_reject"], "same_round_min_days": 180}}
    rows = [
        pair(round_type_normalized_a="seed", round_type_normalized_b="seed"),             # same round, 90d
        pair(round_type_normalized_a="seed", round_type_normalized_b="seed",
             match_date_b=pd.Timestamp("2022-08-01")),                                     # same round, 212d
        pair(round_type_normalized_a="seed", round_type_normalized_b="series A"),         # different rounds
        pair(round_type_normalized_a=None, round_type_normalized_b=None),                 # both unknown = same
    ]
    assert run(rows, cfg)["status"].tolist() == ["needs_review", "rejected", "rejected", "needs_review"]
    assert run(rows)["status"].tolist() == ["rejected"] * 4                               # without the option
