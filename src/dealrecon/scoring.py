"""Score candidate pairs and route them: auto_merged | needs_review | rejected.

Input: one row per pair with each side's fields suffixed _a / _b:
    company_name_normalized, website_domain, round_type_normalized, round_base,
    is_extension, amount_usd (NaN = undisclosed), match_date, investors_normalized

Decision order (first match wins) -- "same company != same deal":
  1. REJECT  different known round types (seed vs series A; extensions compare on
             their base round, so A-1 vs seed is a conflict but A-1 vs series A is not)
             -- EXCEPT (hard_rules.round_conflict_review) when the amounts are within 5%
             and the dates within 30 days for a plausible same company: REVIEW
             -- and for a cross-source (Block vs PitchBook) pair of the same company
             within cross_source_max_date_gap_days (7): REVIEW, whatever the amounts
  2. REJECT  match dates more than hard_rules.max_date_gap_days apart
  3. AUTO    same company AND identical known round (no extension, nothing blank)
             AND gap <= auto_merge.max_date_gap_days AND amount within
             auto_merge.max_amount_diff_pct (an undisclosed amount blocks auto-merge
             unless auto_merge.require_amount is false) AND total >= min_total_score
             AND websites don't conflict
  3b AUTO    relaxed_auto_merge (if enabled): same domain, within its date gap and
             score, and either unknown/adjacent round with amounts agreeing, or the
             same round with an undisclosed amount
  3c AUTO    exact_duplicate_auto_merge (if enabled): normalized name, website domain,
             round (incl. base / extension), date and amount all identical (both
             undisclosed counts as identical; both websites missing too)
  3d AUTO    broad_auto_merge (if enabled; both passes): same company (same website
             domain, or name similarity >= name_similarity_min_without_domain when a
             domain is missing) + compatible round (same, unknown, pre-seed ~ seed,
             strategic / token sale vs a stage round; never two different known
             stages, never an extension) + dates within max_date_gap_days. The amount
             is ignored (a big difference is flagged later as deals.amount_conflict).
             one_to_one: a row with several such candidates goes to review instead.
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
AMBIGUOUS_REASON = ("several possible matches for one of these rows (same company, close dates) - "
                    "pick the right one")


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


def adjacent_groups(mcfg: dict[str, Any]) -> list[dict[str, Any]]:
    """matching.yaml round_adjacent -> [{labels, review_only, max_date_gap_days, max_amount_diff_pct}].

    An entry is either a plain list of labels (adjacent; may relaxed-auto-merge) or a
    mapping {labels: [...], review_only: true, max_date_gap_days: N, max_amount_diff_pct: M}
    (adjacent only within those limits, otherwise still a round conflict; never auto-merged).
    """
    out = []
    for g in mcfg.get("round_adjacent") or []:
        if isinstance(g, dict):
            out.append({"labels": set(g["labels"]), "review_only": bool(g.get("review_only", False)),
                        "max_date_gap_days": g.get("max_date_gap_days"),
                        "max_amount_diff_pct": g.get("max_amount_diff_pct")})
        else:
            out.append({"labels": set(g), "review_only": False,
                        "max_date_gap_days": None, "max_amount_diff_pct": None})
    return out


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

    # --- date gap
    gap = (pd.to_datetime(out["match_date_a"]) - pd.to_datetime(out["match_date_b"])).dt.days.abs()
    out["date_gap_days"] = gap.astype("Int64")
    out["score_date"] = (1.0 - gap / max_gap).clip(lower=0.0, upper=1.0)

    # --- amount ratio
    amt_a, amt_b = out["amount_usd_a"].astype(float), out["amount_usd_b"].astype(float)
    ratio = np.minimum(amt_a, amt_b) / np.maximum(amt_a, amt_b)
    out["score_amount"] = ratio
    out["amount_diff_pct"] = (1.0 - ratio) * 100.0

    # --- round exceptions to the "different rounds" hard rule (per pass, matching.yaml)
    rel_base = rel.copy()
    rel, review_only, adj_fail = _round_exceptions(out, rel, gap, mcfg)
    out["round_relation"] = rel
    out["score_round"] = pd.Series(rel, index=out.index).map(lambda r: rs.get(r, 0.5)).astype(float)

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
    amount_ok = ((out["amount_diff_pct"] <= float(auto["max_amount_diff_pct"]))
                 | (amount_missing & (not bool(auto.get("require_amount", True)))))
    auto_ok = (same_company & (rel == "same") & ~dom_conflict
               & (gap <= float(auto["max_date_gap_days"]))
               & amount_ok
               & (out["total_score"] >= float(auto["min_total_score"])))
    relaxed = np.zeros(len(out), dtype=bool)
    ra = mcfg.get("relaxed_auto_merge") or {}
    if ra.get("enabled"):
        base = (dom_eq & (gap <= float(ra["max_date_gap_days"]))
                & (out["total_score"] >= float(ra["min_total_score"]))).to_numpy()
        loose_round = np.isin(rel, ["unknown", "adjacent"]) & ~review_only
        amounts_agree = (out["amount_diff_pct"] <= float(ra["max_amount_diff_pct"])).to_numpy()
        p_round = base & loose_round & amounts_agree
        p_amount = base & (rel == "same") & amount_missing.to_numpy() & bool(ra.get("allow_undisclosed_amount"))
        relaxed = (p_round | p_amount) & ~auto_ok.to_numpy()
        auto_ok = auto_ok | relaxed
    auto_ok = auto_ok & ~review_only
    exact = np.zeros(len(out), dtype=bool)
    if mcfg.get("exact_duplicate_auto_merge"):
        exact = _exact_duplicates(out, gap)
        auto_ok = auto_ok | exact
    review_gap = review.get("max_date_gap_days")
    review_far = (gap > float(review_gap)).to_numpy() if review_gap is not None else np.zeros(len(out), bool)
    review_ok = plausible & (out["total_score"] >= float(review["min_total_score"])) & ~review_far

    broad = np.zeros(len(out), dtype=bool)
    ambiguous = np.zeros(len(out), dtype=bool)
    bcfg = mcfg.get("broad_auto_merge") or {}
    if bcfg.get("enabled"):
        eligible, compat_rel, wc_review = _broad_eligible(out, rel_base, gap, dom_eq.to_numpy(),
                                                          has_dom.to_numpy(), name_sim, bcfg)
        if bcfg.get("one_to_one", True):
            ambiguous = eligible & ~auto_ok.to_numpy() & _has_rival(out, eligible | auto_ok.to_numpy())
        broad = eligible & ~ambiguous & ~auto_ok.to_numpy()
        out["broad_eligible"] = eligible
        out["broad_rule"] = broad
        # compatible under this rule -> not a round conflict any more
        rel = np.where((eligible | wc_review) & (rel == "conflict"), compat_rel, rel)
        out["round_relation"] = rel
        is_conflict = rel == "conflict"
        auto_ok = auto_ok | broad
        # ambiguous, or strategic/token sale without close disclosed amounts -> review, never rejected
        review_ok = review_ok | ((ambiguous | wc_review) & ~auto_ok.to_numpy())

    # Guardrails over EVERY auto-merge rule (matching.yaml -> auto_merge_guards):
    #  * both amounts disclosed and the larger > N x the smaller -> review
    #  * Strategic vs Strategic more than M days apart -> review
    guards = mcfg.get("auto_merge_guards") or {}
    auto_np = np.asarray(auto_ok, dtype=bool)
    amt_a = out["amount_usd_a"].to_numpy(dtype=float, na_value=np.nan)
    amt_b = out["amount_usd_b"].to_numpy(dtype=float, na_value=np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.fmax(amt_a, amt_b) / np.fmin(amt_a, amt_b)
    cap = guards.get("max_amount_ratio")
    too_big = auto_np & (ratio > float(cap)) if cap is not None else np.zeros(len(out), dtype=bool)
    strat_days = guards.get("strategic_vs_strategic_max_days")
    both_strat = ((out["round_type_normalized_a"] == "strategic") & (out["round_type_normalized_b"] == "strategic")).to_numpy()
    gap_v = gap.to_numpy(dtype=float, na_value=np.inf)
    strat_far = (auto_np & both_strat & (gap_v > float(strat_days)) if strat_days is not None
                 else np.zeros(len(out), dtype=bool))
    guarded = too_big | strat_far
    if guarded.any():
        auto_ok = auto_np & ~guarded
        review_ok = np.asarray(review_ok, dtype=bool) | (guarded & ~np.asarray(review_far, dtype=bool))
        broad = broad & ~guarded
        exact = exact & ~guarded
        relaxed = np.asarray(relaxed, dtype=bool) & ~guarded
        if "broad_rule" in out:
            out["broad_rule"] = broad

    # Tag each auto-merge with the rule (and rule version) that made it, so one rule's
    # merges can be undone later (matching.yaml -> undo_rule_tags).
    versions = mcfg.get("rule_versions") or {}
    auto_np = np.asarray(auto_ok, dtype=bool)
    rule = np.select([exact, broad, relaxed, auto_np], ["exact_duplicate", "broad", "relaxed", "strict"], default="")
    out["auto_rule"] = [f"{r}-{versions.get(r, 'v1')}" if r and a else None for r, a in zip(rule, auto_np)]

    # Different known rounds but the same amount, close dates -> review, not a hard reject.
    crr = (mcfg.get("hard_rules") or {}).get("round_conflict_review") or {}
    conflict_review = np.zeros(len(out), dtype=bool)
    cross_review = np.zeros(len(out), dtype=bool)
    if crr:
        diff_v = out["amount_diff_pct"].to_numpy(dtype=float, na_value=np.nan)
        gap_c = gap.to_numpy(dtype=float, na_value=np.inf)
        conflict_review = (np.asarray(is_conflict, dtype=bool) & np.asarray(plausible, dtype=bool)
                           & (diff_v <= float(crr.get("max_amount_diff_pct", 5)))
                           & (gap_c <= float(crr.get("max_date_gap_days", 30))))
        # Cross-source pairs of the same company (same_company: domain, or name >= 90 with no
        # conflicting domain) this close together are never
        # rejected on the round labels alone (the sources label the same round differently).
        xdays = crr.get("cross_source_max_date_gap_days")
        cross_review = np.zeros(len(out), dtype=bool)
        if xdays is not None and "source_a" in out and "source_b" in out:
            cross_review = (np.asarray(is_conflict, dtype=bool) & np.asarray(same_company, dtype=bool)
                            & (out["source_a"] != out["source_b"]).to_numpy() & (gap_c <= float(xdays))
                            & ~conflict_review)
        conflict_review = conflict_review | cross_review
        is_conflict = np.asarray(is_conflict, dtype=bool) & ~conflict_review
        review_ok = np.asarray(review_ok, dtype=bool) | conflict_review
        auto_ok = np.asarray(auto_ok, dtype=bool) & ~conflict_review

    status = np.select([is_conflict, too_far, auto_ok, review_ok],
                       ["rejected", "rejected", "auto_merged", "needs_review"], default="rejected")
    out["algo_status"] = status
    out["status"] = status
    reasons = _reasons(out, status, rel, too_far, dom_conflict.to_numpy(), same_company.to_numpy(),
                             plausible.to_numpy(), mcfg, relaxed, review_far, adj_fail, exact, broad, ambiguous)
    for k in np.flatnonzero(guarded & (status == "needs_review")):
        if too_big[k]:
            reasons[k] = (f"amounts differ more than {cap:g}x (${amt_a[k] / 1e6:,.2f}M vs ${amt_b[k] / 1e6:,.2f}M) "
                          "- would have auto-merged; review")
        else:
            reasons[k] = (f"strategic vs strategic {int(gap_v[k])} days apart (> {strat_days}) "
                          "- would have auto-merged; review")
    na_, nb_ = out["round_type_normalized_a"].to_numpy(), out["round_type_normalized_b"].to_numpy()
    for k in np.flatnonzero(conflict_review & (status == "needs_review")):
        if cross_review[k]:
            reasons[k] = (f"different rounds ({na_[k]} vs {nb_[k]}) but the two sources {int(gap_v[k])} days "
                          "apart - possibly one deal labelled differently (PitchBook amounts may be cumulative); review")
            continue
        reasons[k] = (f"different rounds ({na_[k]} vs {nb_[k]}) but amounts within "
                      f"{float(crr.get('max_amount_diff_pct', 5)):g}% and {int(gap_v[k])} days apart "
                      "- possibly one deal labelled differently; review")
    out["reason"] = reasons
    return out


def _broad_eligible(out: pd.DataFrame, rel_base: np.ndarray, gap: pd.Series, dom_eq: np.ndarray,
                    has_dom: np.ndarray, name_sim: np.ndarray, bcfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Pairs the broad rule would merge before the one-to-one check, and the relation
    label to show for pairs that were a plain round conflict (adjacent / wildcard)."""
    na, nb = out["round_type_normalized_a"].to_numpy(), out["round_type_normalized_b"].to_numpy()
    ext = (out["is_extension_a"].astype(bool) | out["is_extension_b"].astype(bool)).to_numpy()
    same_company = dom_eq | (~has_dom & (name_sim >= float(bcfg.get("name_similarity_min_without_domain", 95))))
    unknown = rel_base == "unknown"
    if not bcfg.get("allow_both_unknown", True):
        unknown &= ~((na == UNKNOWN) & (nb == UNKNOWN))
    groups = [set(g) for g in bcfg.get("adjacent") or []]
    adj = ~ext & np.array([x != y and any({x, y} <= g for g in groups) for x, y in zip(na, nb)], dtype=bool)
    wild = bcfg.get("wildcards") or {}
    wl, stages = set(wild.get("labels") or []), set(wild.get("compatible_with") or [])
    wc = ~ext & np.array([(x in wl and y in stages) or (y in wl and x in stages) for x, y in zip(na, nb)], dtype=bool)
    same = rel_base == "same"
    compatible = same | unknown | adj | wc
    gap_v = gap.to_numpy(dtype=float, na_value=np.inf)
    loose_gap = float(bcfg.get("loose_round_max_date_gap_days", bcfg.get("max_date_gap_days", 120)))
    within = np.where(same, gap_v <= float(bcfg.get("max_date_gap_days", 120)), gap_v <= loose_gap)
    compat_rel = np.where(adj, "adjacent", np.where(wc, "wildcard", "same"))
    ok = same_company & compatible & within
    diff = out["amount_diff_pct"].to_numpy(dtype=float, na_value=np.nan)
    limit = bcfg.get("max_amount_diff_pct_both_disclosed")
    if limit is not None:   # optional: two different disclosed amounts -> not this rule
        ok &= ~(diff > float(limit))
    # Strategic / Token Sale vs a stage: only with BOTH amounts disclosed and close; else review.
    wc_limit = wild.get("max_amount_diff_pct")
    wc_review = np.zeros(len(out), dtype=bool)
    if wc_limit is not None:
        wc_amount_ok = diff <= float(wc_limit)          # NaN (undisclosed) -> False
        wc_review = ok & wc & ~same & ~wc_amount_ok
        ok &= ~wc_review
    return ok, compat_rel, wc_review


def _row_ids(out: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    for ca, cb in (("id_a", "id_b"), ("source_row_id_a", "source_row_id_b")):
        if ca in out and cb in out:
            return out[ca].astype(str).to_numpy(), out[cb].astype(str).to_numpy()
    n = len(out)                                    # no ids (unit tests): every row is unique
    return np.arange(n).astype(str), (np.arange(n) + n).astype(str)


def _has_rival(out: pd.DataFrame, eligible: np.ndarray) -> np.ndarray:
    """True where either row of a pair has more than one eligible partner."""
    a, b = _row_ids(out)
    ea, eb = a[eligible], b[eligible]
    counts = pd.Series(np.concatenate([ea, eb])).value_counts()
    return np.array([counts.get(x, 0) > 1 or counts.get(y, 0) > 1 for x, y in zip(a, b)], dtype=bool)


def enforce_one_to_one(scored: pd.DataFrame) -> pd.DataFrame:
    """Run after both passes are scored: a broad auto-merge whose row also has another
    possible match in the OTHER pass (e.g. two Block rows near one PitchBook row: one
    within-source pair, one cross-source pair) goes to review instead of guessing."""
    if "broad_rule" not in scored or not scored["broad_rule"].fillna(False).any():
        return scored
    broad = scored["broad_rule"].fillna(False).to_numpy(dtype=bool)
    candidates = scored["broad_eligible"].fillna(False).to_numpy(dtype=bool) | (scored["algo_status"] == "auto_merged").to_numpy()
    demote = broad & _has_rival(scored, candidates)
    if demote.any():
        scored = scored.copy()
        scored.loc[demote, ["algo_status", "status"]] = "needs_review"
        scored.loc[demote, "broad_rule"] = False
        scored.loc[demote, "auto_rule"] = None
        scored.loc[demote, "reason"] = AMBIGUOUS_REASON
    return scored


def auto_reject_within_source(scored: pd.DataFrame, mcfg: dict[str, Any]) -> pd.DataFrame:
    """matching.yaml -> within_source_auto_reject: a within-source pair still in review is
    called two separate deals (status rejected) only if ALL hold:
      * different source ids (ignoring "-dupN" copies of one row),
      * match dates more than min_days_apart apart,
      * both amounts disclosed and differing by more than min_amount_diff_pct
        ((larger - smaller) / larger),
      * the pair is not flagged (data/review_flags.csv),
      * the two rows do NOT carry the same normalized round -- unless they are more than
        same_round_min_days apart (a round re-reported with a new amount stays in review).
    An already auto-merged pair meeting the same conditions is never split: it goes to
    needs_review for the reviewer to decide.
    Conservative by design (a wrong "not a match" creates a duplicate). Tagged
    auto_rule "within_reject-<version>", so undo_rule_tags can send them back.

    The rule never splits a merge: an AUTO-MERGED within-source pair that meets the
    first three conditions goes back to review instead (e.g. one seed re-reported 78
    days later with a different amount)."""
    rcfg = mcfg.get("within_source_auto_reject") or {}
    if not rcfg.get("enabled") or scored.empty:
        return scored
    days = float(rcfg.get("min_days_apart", 60))
    pct = float(rcfg.get("min_amount_diff_pct", 15))
    ida = "id_a" if "id_a" in scored else "source_row_id_a"
    idb = "id_b" if "id_b" in scored else "source_row_id_b"
    base_a = scored[ida].astype(str).str.replace(r"-dup\d+$", "", regex=True)
    base_b = scored[idb].astype(str).str.replace(r"-dup\d+$", "", regex=True)
    amt_a, amt_b = scored["amount_usd_a"].astype(float), scored["amount_usd_b"].astype(float)
    hi, lo = np.fmax(amt_a, amt_b), np.fmin(amt_a, amt_b)
    with np.errstate(divide="ignore", invalid="ignore"):
        diff = (hi - lo) / hi * 100
    gap = (pd.to_datetime(scored["match_date_a"]) - pd.to_datetime(scored["match_date_b"])).abs().dt.days
    flagged = scored["review_flag"].notna() if "review_flag" in scored else pd.Series(False, index=scored.index)
    same_round_days = rcfg.get("same_round_min_days")
    rn_a = scored["round_type_normalized_a"].fillna("unknown") if "round_type_normalized_a" in scored else None
    rn_b = scored["round_type_normalized_b"].fillna("unknown") if "round_type_normalized_b" in scored else None
    same_round = ((rn_a == rn_b) if rn_a is not None else pd.Series(False, index=scored.index))
    exempt = same_round & (gap <= float(same_round_days)) if same_round_days is not None else pd.Series(False, index=scored.index)
    separate = ((scored["source_a"] == scored["source_b"]) & (base_a != base_b) & (gap > days)
                & amt_a.notna() & amt_b.notna() & (diff > pct))
    hit = (scored["status"] == "needs_review") & separate & ~flagged & ~exempt
    merged = (scored["status"] == "auto_merged") & separate
    if merged.any():   # never split an existing merge automatically: let the reviewer decide
        scored = scored.copy()
        scored.loc[merged, "reason"] = [f"auto-merged, but {int(g)} days apart with amounts {d:.0f}% apart "
                                        f"(auto-reject conditions) - review instead of splitting"
                                        for g, d in zip(gap[merged], diff[merged])]
        scored.loc[merged, ["algo_status", "status"]] = "needs_review"
        scored.loc[merged, "auto_rule"] = None
    if hit.any():
        scored = scored.copy()
        version = (mcfg.get("rule_versions") or {}).get("within_reject", "v1")
        scored.loc[hit, "reason"] = [f"auto-reject (within source): {int(g)} days apart, amounts differ {d:.0f}% "
                                     f"- separate deals" for g, d in zip(gap[hit], diff[hit])]
        scored.loc[hit, ["algo_status", "status"]] = "rejected"
        scored.loc[hit, "auto_rule"] = f"within_reject-{version}"
    return scored


def undo_rule_tags(scored: pd.DataFrame, mcfg: dict[str, Any]) -> pd.DataFrame:
    """matching.yaml -> undo_rule_tags: [broad-v1, within_reject-v1, ...] sends every pair
    decided by those rule versions (auto-merge or auto-reject) back to review (manual
    decisions still apply afterwards)."""
    tags = set(mcfg.get("undo_rule_tags") or [])
    if not tags or "auto_rule" not in scored:
        return scored
    hit = scored["auto_rule"].isin(tags).to_numpy()
    if hit.any():
        scored = scored.copy()
        scored.loc[hit, "reason"] = "auto decision undone (" + scored.loc[hit, "auto_rule"] + " is in undo_rule_tags)"
        scored.loc[hit, ["algo_status", "status"]] = "needs_review"
        scored.loc[hit, "auto_rule"] = None
    return scored


def _exact_duplicates(out: pd.DataFrame, gap: pd.Series) -> np.ndarray:
    """Pairs whose matching fields are all identical (missing == missing, name required)."""
    def same(col: str) -> np.ndarray:
        a, b = out[f"{col}_a"], out[f"{col}_b"]
        return ((a == b) | (a.isna() & b.isna())).to_numpy(dtype=bool)
    name_ok = (out["company_name_normalized_a"].notna()
               & (out["company_name_normalized_a"] == out["company_name_normalized_b"])).to_numpy(dtype=bool)
    amt_a, amt_b = out["amount_usd_a"].astype(float), out["amount_usd_b"].astype(float)
    amount_ok = ((amt_a == amt_b) | (amt_a.isna() & amt_b.isna())).to_numpy(dtype=bool)
    date_ok = (gap == 0).fillna(False).to_numpy(dtype=bool)
    return (name_ok & same("website_domain") & same("round_type_normalized") & same("round_base")
            & same("is_extension") & date_ok & amount_ok)


def _round_exceptions(out: pd.DataFrame, rel: np.ndarray, gap: pd.Series,
                      mcfg: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Turn some round conflicts into 'adjacent' or 'wildcard' relations.

    Returns (relation, review_only mask, adjacent-but-outside-limits mask).
      round_adjacent   label groups the sources use for the same round (see adjacent_groups)
      round_wildcards  {labels, compatible_with}: e.g. Strategic / Token Sale vs any stage
                       round -> 'wildcard': reviewable, never auto-merged, never rejected on
                       round alone
    """
    n = len(out)
    review_only = np.zeros(n, dtype=bool)
    adj_fail = np.zeros(n, dtype=bool)
    groups = adjacent_groups(mcfg)
    wild = mcfg.get("round_wildcards") or {}
    if not groups and not wild:
        return rel, review_only, adj_fail
    ext_a, ext_b = out["is_extension_a"].astype(bool).to_numpy(), out["is_extension_b"].astype(bool).to_numpy()
    na, nb = out["round_type_normalized_a"].to_numpy(), out["round_type_normalized_b"].to_numpy()
    no_ext = ~(ext_a | ext_b)
    gap_v = gap.to_numpy(dtype=float, na_value=np.nan)
    amt_v = out["amount_diff_pct"].to_numpy(dtype=float)
    rel = rel.copy()
    for g in groups:
        in_group = np.array([x != y and x in g["labels"] and y in g["labels"] for x, y in zip(na, nb)], dtype=bool)
        mask = (rel == "conflict") & no_ext & in_group
        if not mask.any():
            continue
        ok = mask.copy()
        if g["max_date_gap_days"] is not None:
            ok &= gap_v <= float(g["max_date_gap_days"])
        if g["max_amount_diff_pct"] is not None:
            ok &= amt_v <= float(g["max_amount_diff_pct"])     # NaN (undisclosed) fails
        rel[ok] = "adjacent"
        if g["review_only"]:
            review_only |= ok
        adj_fail |= mask & ~ok
    if wild:
        wl, stages = set(wild.get("labels") or []), set(wild.get("compatible_with") or [])
        eff_a = np.where(ext_a, out["round_base_a"].to_numpy(), na)   # extensions compare on their base
        eff_b = np.where(ext_b, out["round_base_b"].to_numpy(), nb)
        is_w = np.array([(x in wl and y in stages) or (y in wl and x in stages) for x, y in zip(eff_a, eff_b)],
                        dtype=bool)
        mask = (rel == "conflict") & is_w
        rel[mask] = "wildcard"
        review_only |= mask
        adj_fail &= ~mask
    return rel, review_only, adj_fail


def _reasons(out: pd.DataFrame, status: np.ndarray, rel: np.ndarray, too_far: np.ndarray,
             dom_conflict: np.ndarray, same_company: np.ndarray, plausible: np.ndarray,
             mcfg: dict[str, Any], relaxed: np.ndarray | None = None,
             review_far: np.ndarray | None = None, adj_fail: np.ndarray | None = None,
             exact: np.ndarray | None = None, broad: np.ndarray | None = None,
             ambiguous: np.ndarray | None = None) -> list[str]:
    """Human-readable explanation for each pair's routing (shown in the review queue)."""
    auto = mcfg["auto_merge"]
    max_gap = mcfg["hard_rules"]["max_date_gap_days"]
    reasons = []
    for i, row in enumerate(out.itertuples(index=False)):
        st = status[i]
        if rel[i] == "conflict":
            a = row.round_base_a if row.is_extension_a else row.round_type_normalized_a
            b = row.round_base_b if row.is_extension_b else row.round_type_normalized_b
            if adj_fail is not None and adj_fail[i]:
                g = next(g for g in adjacent_groups(mcfg) if {a, b} <= g["labels"])
                reasons.append(f"different rounds ({a} vs {b}) - adjacent rounds are reviewed only within "
                               f"{g['max_date_gap_days']} days and {g['max_amount_diff_pct']}% amount difference")
            else:
                reasons.append(f"different rounds ({a} vs {b}) - never the same deal")
            continue
        if too_far[i]:
            reasons.append(f"dates {row.date_gap_days} days apart (> {max_gap})")
            continue
        if st == "auto_merged" and exact is not None and exact[i]:
            reasons.append("exact duplicate: name, website, round, date and amount identical")
            continue
        if st == "auto_merged" and broad is not None and broad[i]:
            how = "same website" if row.score_domain == 1 else f"name {100 * row.score_name:.0f}/100, no website"
            amt = ("" if pd.isna(row.amount_diff_pct) or row.amount_diff_pct <= mcfg.get("amount_conflict_pct", 15)
                   else f"; amounts differ {row.amount_diff_pct:.0f}% (amount conflict)")
            reasons.append(f"broad auto-merge: {how}, {rel[i]} rounds, {row.date_gap_days} days apart{amt}")
            continue
        if ambiguous is not None and ambiguous[i] and st == "needs_review":
            reasons.append(AMBIGUOUS_REASON)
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
        if rel[i] == "wildcard":
            why.append(f"{row.round_type_normalized_a} vs {row.round_type_normalized_b}: "
                       "strategic / token sale can be any stage - review only")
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
