"""Grouping of queued pairs for the review page: conflicts, duplicate risk, bulk approval.

Inputs are plain data so this is testable without Streamlit:
    pairs  DataFrame of queued pairs: pair_id, source_row_id_a, source_row_id_b, company_a, company_b,
           round_norm_a, round_norm_b, date_a, date_b, amount_a, amount_b (USD; NaN = undisclosed)
    pre    {(row_a, row_b): latest AI pre-review row} (prereview_file.latest_prereview)
    flags  {frozenset({row_a, row_b}): label} from data/review_flags.csv

CONFLICTS -- pairs that must be decided together, one decision per company, instead of separate
cards with contradictory pre-fills. A queued pair seeds a conflict group when
  * a row gets two different suggested corrections for the same field (amount, date, round) from
    the pre-reviews of two of its queued pairs, or
  * the pre-reviews are intransitive: A=B (Y) and B=C (Y) but A!=C (N), or
  * the pair is flagged "conflict" in data/review_flags.csv.
Every queued pair connected to a seed through shared rows joins its group.

DUPLICATE RISK -- pairs flagged "duplicate risk" in data/review_flags.csv: top of the queue.

BULK APPROVAL -- a high- or medium-confidence Y or N recommendation can be accepted in bulk, except
  * unsure / low confidence, conflict-group and duplicate-risk pairs, pairs with any other flag;
  * an N where the rows have the same normalized round, dates within 60 days, and amounts within 15%
    -- or an amount missing on either side, since a missing amount cannot rule a duplicate out.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

import pandas as pd

CONFLICT, DUP_RISK = "conflict", "duplicate risk"
BULK_CONFIDENCE = ("high", "medium")
N_GUARD_DAYS, N_GUARD_PCT = 60, 15.0
UNKNOWN_ROUNDS = {None, "", "unknown"}


def norm_label(v: Any) -> str:
    """Round label for comparing suggestions: "Seed Round" == "seed" == "seed-round"."""
    s = re.sub(r"[^a-z0-9]+", " ", str(v or "").lower()).strip()
    return re.sub(r"\s*\bround$", "", s).strip()


def _same_value(field: str, x: str, y: str) -> bool:
    if field == "amount_usd":
        fx, fy = float(x), float(y)
        return abs(fx - fy) <= 0.005 * max(fx, fy, 1.0)
    if field == "round":
        return norm_label(x) == norm_label(y)
    return pd.Timestamp(x).date() == pd.Timestamp(y).date()


def _key(a: str, b: str) -> frozenset:
    return frozenset((a, b))


def row_suggestion_conflicts(pairs: pd.DataFrame, pre: dict) -> dict[str, dict[str, list[str]]]:
    """row -> field -> the distinct values suggested for it, for rows with clashing suggestions."""
    seen: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for r in pairs.itertuples(index=False):
        p = pre.get((r.source_row_id_a, r.source_row_id_b))
        if p is None:
            continue
        for side, rid in (("a", r.source_row_id_a), ("b", r.source_row_id_b)):
            for field in ("amount_usd", "date", "round"):
                v = str(p.get(f"{side}_{field}") or "").strip()
                if v and not any(_same_value(field, v, w) for w in seen[rid][field]):
                    seen[rid][field].append(v)
    return {rid: {f: vs for f, vs in fields.items() if len(vs) > 1}
            for rid, fields in seen.items() if any(len(vs) > 1 for vs in fields.values())}


def intransitive_pairs(pairs: pd.DataFrame, pre: dict) -> set[str]:
    """pair_ids in an A=B, B=C, A!=C triangle of pre-review recommendations."""
    rec, pid = {}, {}
    adj: dict[str, set[str]] = defaultdict(set)
    for r in pairs.itertuples(index=False):
        p = pre.get((r.source_row_id_a, r.source_row_id_b))
        if p is None or p["recommendation"] not in ("Y", "N"):
            continue
        k = _key(r.source_row_id_a, r.source_row_id_b)
        rec[k], pid[k] = p["recommendation"], r.pair_id
        adj[r.source_row_id_a].add(r.source_row_id_b)
        adj[r.source_row_id_b].add(r.source_row_id_a)
    out = set()
    for k, v in rec.items():
        if v != "N":
            continue
        a, c = tuple(k)
        for b in adj[a] & adj[c]:
            if rec.get(_key(a, b)) == "Y" and rec.get(_key(b, c)) == "Y":
                out |= {pid[k], pid[_key(a, b)], pid[_key(b, c)]}
    return out


def conflict_groups(pairs: pd.DataFrame, pre: dict, flags: dict[frozenset, str]) -> dict[str, str]:
    """pair_id -> conflict group id (the group's smallest row id) for queued pairs in a conflict."""
    if pairs.empty:
        return {}
    clash_rows = set(row_suggestion_conflicts(pairs, pre))
    seeds = intransitive_pairs(pairs, pre)
    for r in pairs.itertuples(index=False):
        if (r.source_row_id_a in clash_rows or r.source_row_id_b in clash_rows
                or flags.get(_key(r.source_row_id_a, r.source_row_id_b)) == CONFLICT):
            seeds.add(r.pair_id)
    if not seeds:
        return {}
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in pairs.itertuples(index=False):
        ra, rb = find(r.source_row_id_a), find(r.source_row_id_b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    seed_roots = {find(r.source_row_id_a) for r in pairs.itertuples(index=False) if r.pair_id in seeds}
    return {r.pair_id: find(r.source_row_id_a) for r in pairs.itertuples(index=False)
            if find(r.source_row_id_a) in seed_roots}


def duplicate_risk(pairs: pd.DataFrame, flags: dict[frozenset, str]) -> set[str]:
    return {r.pair_id for r in pairs.itertuples(index=False)
            if flags.get(_key(r.source_row_id_a, r.source_row_id_b)) == DUP_RISK}


def n_guard(r: Any) -> bool:
    """True if an N on this pair must stay for manual review: same normalized round, dates within
    60 days, and amounts within 15% (or an amount missing)."""
    ra, rb = r.round_norm_a, r.round_norm_b
    if ra in UNKNOWN_ROUNDS or rb in UNKNOWN_ROUNDS or (isinstance(ra, float) and ra != ra) or ra != rb:
        return False
    if pd.isna(r.date_a) or pd.isna(r.date_b):
        return False
    if abs((pd.Timestamp(r.date_a) - pd.Timestamp(r.date_b)).days) > N_GUARD_DAYS:
        return False
    if pd.isna(r.amount_a) or pd.isna(r.amount_b):
        return True
    hi = max(float(r.amount_a), float(r.amount_b))
    return hi == 0 or abs(float(r.amount_a) - float(r.amount_b)) / hi * 100 <= N_GUARD_PCT


def bulk_status(pairs: pd.DataFrame, pre: dict, flags: dict[frozenset, str],
                conflicts: dict[str, str] | None = None) -> pd.DataFrame:
    """pairs + recommendation, confidence, bulk (bool) and why_manual (reason when not bulk)."""
    conflicts = conflict_groups(pairs, pre, flags) if conflicts is None else conflicts
    out = []
    for r in pairs.itertuples(index=False):
        p = pre.get((r.source_row_id_a, r.source_row_id_b))
        flag = flags.get(_key(r.source_row_id_a, r.source_row_id_b))
        rec, conf = (p["recommendation"], p["confidence"]) if p is not None else (None, None)
        if p is None:
            why = "not pre-reviewed"
        elif rec == "unsure" or conf not in BULK_CONFIDENCE:
            why = "unsure / low confidence"
        elif r.pair_id in conflicts:
            why = "conflict"
        elif flag == DUP_RISK:
            why = "duplicate risk"
        elif flag or (getattr(r, "review_flag", None) and isinstance(r.review_flag, str)):
            why = "flagged"
        elif rec == "N" and n_guard(r):
            why = "N on same round, dates within 60 days, amounts within 15% or missing"
        else:
            why = None
        out.append({"pair_id": r.pair_id, "recommendation": rec, "confidence": conf,
                    "bulk": why is None, "why_manual": why})
    return pairs.merge(pd.DataFrame(out, columns=["pair_id", "recommendation", "confidence", "bulk", "why_manual"]),
                       on="pair_id", how="left")
