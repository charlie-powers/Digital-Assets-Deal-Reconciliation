"""Score candidate pairs and route them: auto_merged | needs_review | rejected.

Input: one row per pair with each side's fields suffixed _a / _b:
    company_name_normalized, website_domain, round_type_normalized, round_base,
    is_extension, amount_usd (NaN = undisclosed), match_date, investors_normalized

Decision order (first match wins) -- "same company != same deal":
  1. REJECT  different known round types (seed vs series A; extensions compare on
             their base round, so A-1 vs seed is a conflict but A-1 vs series A is not)
  2. REJECT  match dates more than hard_rules.max_date_gap_days apart
  3. AUTO    same company AND identical known round (no extension, nothing blank)
             AND gap <= auto_merge.max_date_gap_days AND amount within
             auto_merge.max_amount_diff_pct (an undisclosed amount blocks auto-merge
             unless auto_merge.require_amount is false) AND total >= min_total_score
             AND websites don't conflict
  3b AUTO    relaxed_auto_merge (if enabled): same domain, within its date gap and
             score, and either unknown/adjacent round with amounts agreeing, or the
             same round with an undisclosed amount
  4. REVIEW  plausibly the same company (domain match or name similarity >=
             review.min_name_similarity) AND total >= review.min_total_score
             -> this is where extensions, tranches and blank round types land
             (pairs beyond review.max_date_gap_days are rejected instead)
  5. REJECT  everything else

All numbers come from config/matching.yaml.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from rapidfuzz import fuzz
from rapidfuzz.process import cpdist

FEATURES = ["domain", "name", "round", "date", "amount", "investors"]
UNKNOWN = "unknown"


def _jaccard(a: Any, b: Any) -> float:
    """Overlap of two '|'-joined investor lists; NaN if either side is empty."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return np.nan
    sa, sb = set(a.split("|")), set(b.split("|"))
    return len(sa & sb) / len(sa | sb)


def round_relation(norm_a: pd.Series, norm_b: pd.Series, base_a: pd.Series, base_b: pd.Series,
                   ext_a: pd.Series, ext_b: pd.Series) -> np.ndarray:
    """Classify round compatibility: same | extension | unknown | conflict."""
    ext = ext_a.astype(bool) | ext_b.astype(bool)
    eff_a = np.where(ext_a.astype(bool), base_a, norm_a)  # compare extensions on their base round
    eff_b = np.where(ext_b.astype(bool), base_b, norm_b)
    both_known = (eff_a != UNKNOWN) & (eff_b != UNKNOWN)
    base_conflict = both_known & (eff_a != eff_b)
    unknown = (norm_a == UNKNOWN) | (norm_b == UNKNOWN)
    return np.select(
        [ext & base_conflict, ext, unknown, norm_a == norm_b],
        ["conflict", "extension", "unknown", "same"],
        default="conflict",
    )


def score_pairs(pairs: pd.DataFrame, mcfg: dict[str, Any]) -> pd.DataFrame:
    """Add feature scores, total_score, status/algo_status and reason to `pairs`."""
    out = pairs.copy()
    if out.empty:
        for c in ["score_" + f for f in FEATURES] + ["total_score", "date_gap_days", "amount_diff_pct",
                                                     "round_relation", "same_company", "algo_status",
                                                     "status", "reason"]:
            out[c] = pd.Series(dtype="object")
        return out

    w = mcfg["weights"]
    rs = mcfg["round_scores"]
    max_gap = float(mcfg["hard_rules"]["max_date_gap_days"])
    same_name_min = float(mcfg["same_company"]["name_similarity_min"])
    auto = mcfg["auto_merge"]
    review = mcfg["review"]

    # --- domain: 1 same, 0 conflicting, NaN if missing on either side
    dom_a, dom_b = out["website_domain_a"], out["website_domain_b"]
    has_dom = dom_a.notna() & dom_b.notna()
    dom_eq = has_dom & (dom_a == dom_b)
    dom_conflict = has_dom & ~dom_eq
    out["score_domain"] = np.where(has_dom, dom_eq.astype(float), np.nan)

    # --- name similarity (vectorized rapidfuzz, 0..100)
    name_sim = cpdist(out["company_name_normalized_a"].fillna("").tolist(),
                      out["company_name_normalized_b"].fillna("").tolist(),
                      scorer=fuzz.token_set_ratio, workers=-1).astype(float)
    out["score_name"] = name_sim / 100.0

    # --- round compatibility
    rel = round_relation(out["round_type_normalized_a"], out["round_type_normalized_b"],
                         out["round_base_a"], out["round_base_b"],
                         out["is_extension_a"], out["is_extension_b"])
    adjacent = [set(g) for g in (mcfg.get("round_adjacent") or [])]
    if adjacent:
        na, nb = out["round_type_normalized_a"].to_numpy(), out["round_type_normalized_b"].to_numpy()
        no_ext = ~(out["is_extension_a"].astype(bool) | out["is_extension_b"].astype(bool)).to_numpy()
        is_adj = np.array([x != y and any({x, y} <= g for g in adjacent) for x, y in zip(na, nb)], dtype=bool)
        rel = np.where((rel == "conflict") & no_ext & is_adj, "adjacent", rel)
    out["round_relation"] = rel
    out["score_round"] = pd.Series(rel, index=out.index).map(lambda r: rs.get(r, 0.5)).astype(float)

    # --- date gap
    gap = (pd.to_datetime(out["match_date_a"]) - pd.to_datetime(out["match_date_b"])).dt.days.abs()
    out["date_gap_days"] = gap.astype("Int64")
    out["score_date"] = (1.0 - gap / max_gap).clip(lower=0.0, upper=1.0)

    # --- amount ratio
    amt_a, amt_b = out["amount_usd_a"].astype(float), out["amount_usd_b"].astype(float)
    ratio = np.minimum(amt_a, amt_b) / np.maximum(amt_a, amt_b)
    out["score_amount"] = ratio
    out["amount_diff_pct"] = (1.0 - ratio) * 100.0

    # --- investor overlap (full investor list where a source has one, else lead investors)
    out["score_investors"] = [
        _jaccard(a, b) for a, b in zip(out["investors_normalized_a"], out["investors_normalized_b"])
    ]

    # --- weighted average over the features that could be computed
    num = np.zeros(len(out))
    den = np.zeros(len(out))
    for f in FEATURES:
        s = out["score_" + f].astype(float).to_numpy()
        ok = ~np.isnan(s)
        num += np.where(ok, s * float(w[f]), 0.0)
        den += np.where(ok, float(w[f]), 0.0)
    out["total_score"] = np.round(np.where(den > 0, num / den, 0.0), 4)

    # --- routing
    same_company = dom_eq | ((name_sim >= same_name_min) & ~dom_conflict)
    plausible = dom_eq | (name_sim >= float(review["min_name_similarity"]))
    out["same_company"] = same_company

    is_conflict = rel == "conflict"
    too_far = (gap > max_gap).to_numpy()
    amount_missing = out["amount_diff_pct"].isna()
    amount_ok = (out["amount_diff_pct"] <= float(auto["max_amount_diff_pct"])) |         (amount_missing & (not bool(auto.get("require_amount", True))))
    auto_ok = (same_company & (rel == "same") & ~dom_conflict
               & (gap <= float(auto["max_date_gap_days"]))
               & amount_ok
               & (out["total_score"] >= float(auto["min_total_score"])))
    relaxed = np.zeros(len(out), dtype=bool)
    ra = mcfg.get("relaxed_auto_merge") or {}
    if ra.get("enabled"):
        base = (dom_eq & (gap <= float(ra["max_date_gap_days"]))
                & (out["total_score"] >= float(ra["min_total_score"]))).to_numpy()
        loose_round = np.isin(rel, ["unknown", "adjacent"])
        amounts_agree = (out["amount_diff_pct"] <= float(ra["max_amount_diff_pct"])).to_numpy()
        p_round = base & loose_round & amounts_agree
        p_amount = base & (rel == "same") & amount_missing.to_numpy() & bool(ra.get("allow_undisclosed_amount"))
        relaxed = (p_round | p_amount) & ~auto_ok.to_numpy()
        auto_ok = auto_ok | relaxed
    review_gap = review.get("max_date_gap_days")
    review_far = (gap > float(review_gap)).to_numpy() if review_gap is not None else np.zeros(len(out), bool)
    review_ok = plausible & (out["total_score"] >= float(review["min_total_score"])) & ~review_far

    status = np.select([is_conflict, too_far, auto_ok, review_ok],
                       ["rejected", "rejected", "auto_merged", "needs_review"], default="rejected")
    out["algo_status"] = status
    out["status"] = status
    out["reason"] = _reasons(out, status, rel, too_far, dom_conflict.to_numpy(), same_company.to_numpy(),
                             plausible.to_numpy(), mcfg, relaxed, review_far)
    return out


def _reasons(out: pd.DataFrame, status: np.ndarray, rel: np.ndarray, too_far: np.ndarray,
             dom_conflict: np.ndarray, same_company: np.ndarray, plausible: np.ndarray,
             mcfg: dict[str, Any], relaxed: np.ndarray | None = None,
             review_far: np.ndarray | None = None) -> list[str]:
    """Human-readable explanation for each pair's routing (shown in the review queue)."""
    auto = mcfg["auto_merge"]
    max_gap = mcfg["hard_rules"]["max_date_gap_days"]
    reasons = []
    for i, row in enumerate(out.itertuples(index=False)):
        st = status[i]
        if rel[i] == "conflict":
            a = row.round_base_a if row.is_extension_a else row.round_type_normalized_a
            b = row.round_base_b if row.is_extension_b else row.round_type_normalized_b
            reasons.append(f"different rounds ({a} vs {b}) - never the same deal")
            continue
        if too_far[i]:
            reasons.append(f"dates {row.date_gap_days} days apart (> {max_gap})")
            continue
        if st == "auto_merged" and relaxed is not None and relaxed[i]:
            what = ("amount undisclosed" if pd.isna(row.amount_diff_pct)
                    else "round types adjacent" if rel[i] == "adjacent" else "round type blank on one side")
            reasons.append(f"relaxed auto-merge: same website, {row.date_gap_days} days apart, {what}")
            continue
        if st == "auto_merged":
            reasons.append("high confidence: same company, same round, close dates and amounts agree")
            continue
        if review_far is not None and review_far[i]:
            reasons.append(f"dates {row.date_gap_days} days apart (> {mcfg['review']['max_date_gap_days']} "
                           "for this pass) - treated as different deals")
            continue
        why = []
        if rel[i] == "extension":
            why.append("extension/tranche involved")
        if rel[i] == "unknown":
            why.append("round type blank on one side")
        if rel[i] == "adjacent":
            why.append(f"adjacent round types ({row.round_type_normalized_a} vs {row.round_type_normalized_b})")
        if dom_conflict[i]:
            why.append("websites differ")
        if not same_company[i]:
            why.append("company match not certain")
        if row.date_gap_days > auto["max_date_gap_days"]:
            why.append(f"dates {row.date_gap_days} days apart")
        if pd.isna(row.amount_diff_pct):
            why.append("amount undisclosed")
        elif row.amount_diff_pct > auto["max_amount_diff_pct"]:
            why.append(f"amounts differ {row.amount_diff_pct:.0f}%")
        if st == "rejected":
            why.insert(0, "not plausibly the same company" if not plausible[i] else "score too low")
        if not why:
            why.append(f"score {row.total_score:.2f} below auto-merge threshold")
        reasons.append("; ".join(why))
    return reasons
