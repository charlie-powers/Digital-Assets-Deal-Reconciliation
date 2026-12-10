"""Matching: blocking -> scoring (two passes) -> manual overrides -> match_candidates.

Pass 1 "within_source": Block vs Block and PitchBook vs PitchBook (dedup).
Pass 2 "cross_source":  Block vs PitchBook.
Both passes use the same rules; config pass_overrides can tighten either.

Manual decisions in review_log (confirmed / rejected) always override the
algorithm on reruns. They are keyed by the two source_row_ids, so they survive
re-ingesting the same files. A 'reset' decision removes the override.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any, Callable

import duckdb
import numpy as np
import pandas as pd

from dealrecon.blocking import generate_candidates
from dealrecon.config import AppConfig
from dealrecon.db import replace_table
from dealrecon.flags_file import apply_flags, read_flags
from dealrecon.scoring import auto_reject_within_source, enforce_one_to_one, score_pairs, undo_rule_tags

log = logging.getLogger(__name__)

FEATURE_COLS = ["source", "company_name_normalized", "website_domain", "round_type_normalized",
                "round_base", "is_extension", "amount_usd", "match_date", "investors_normalized"]

MATCH_CANDIDATE_COLS = [
    "pair_id", "source_row_id_a", "source_row_id_b", "source_a", "source_b", "match_pass", "block_keys",
    "score_domain", "score_name", "score_round", "score_date", "score_amount", "score_investors",
    "total_score", "date_gap_days", "amount_diff_pct", "round_relation", "same_company",
    "algo_status", "status", "decided_by", "reason", "auto_rule",
    "review_flag", "review_flag_url", "review_flag_note", "scored_at",
]


def pair_id(id_a: str, id_b: str) -> str:
    """Deterministic id for a pair of source rows (same on every rerun)."""
    return "P" + hashlib.sha1(f"{id_a}|{id_b}".encode("utf-8")).hexdigest()[:15]


def latest_manual_decisions(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Latest confirmed/rejected/reset decision per pair (skips are ignored)."""
    return con.execute("""
        SELECT source_row_id_a, source_row_id_b, decision
        FROM review_log
        WHERE decision IN ('confirmed', 'rejected', 'reset')
        QUALIFY row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                   ORDER BY decided_at DESC, review_id DESC) = 1
    """).df()


def load_pair_features(con: duckdb.DuckDBPyConnection, pairs: pd.DataFrame) -> pd.DataFrame:
    """Attach both sides' normalized fields to a frame with id_a / id_b."""
    feats = con.execute(f"""
        SELECT source_row_id, {', '.join(FEATURE_COLS)} FROM normalized_deals WHERE included
    """).df().set_index("source_row_id")
    out = pairs.join(feats.add_suffix("_a"), on="id_a", how="inner")
    out = out.join(feats.add_suffix("_b"), on="id_b", how="inner")
    out["match_pass"] = np.where(out["source_a"] == out["source_b"], "within_source", "cross_source")
    return out


def apply_manual_decisions(con: duckdb.DuckDBPyConnection, scored: pd.DataFrame, cfg: AppConfig) -> tuple[pd.DataFrame, int]:
    """Overwrite status with manual decisions; add decided pairs blocking no longer finds."""
    scored["decided_by"] = "algorithm"
    decisions = latest_manual_decisions(con)
    decisions = decisions[decisions["decision"] != "reset"]
    if decisions.empty:
        return scored, 0

    key = decisions.rename(columns={"source_row_id_a": "id_a", "source_row_id_b": "id_b"})
    merged = scored.merge(key, on=["id_a", "id_b"], how="left")
    has = merged["decision"].notna()
    merged.loc[has, "status"] = merged.loc[has, "decision"]
    merged.loc[has, "decided_by"] = "manual"
    merged = merged.drop(columns=["decision"])

    # Decisions for pairs that blocking didn't produce this time (e.g. config changed):
    # keep them so a confirmed match is never silently lost.
    seen = set(zip(merged["id_a"], merged["id_b"]))
    orphan = key[[(a, b) not in seen for a, b in zip(key["id_a"], key["id_b"])]]
    if not orphan.empty:
        extra = load_pair_features(con, orphan[["id_a", "id_b"]].assign(block_keys="manual"))
        if not extra.empty:
            extra = score_pairs(extra, cfg.matching).merge(orphan, on=["id_a", "id_b"])
            extra["status"] = extra["decision"]
            extra["decided_by"] = "manual"
            merged = pd.concat([merged, extra.drop(columns=["decision"])], ignore_index=True)
    return merged, int(has.sum()) + len(orphan)


def insert_candidate_pairs(con: duckdb.DuckDBPyConnection, cfg: AppConfig, pairs: pd.DataFrame,
                           auto_rule: str, review_flag: str | None = None) -> int:
    """Add pairs that blocking did not produce to match_candidates as needs_review.

    pairs: id_a, id_b, reason. They are scored like any pair (so the review card shows the usual
    feature scores); the given reason and auto_rule replace the algorithm's. Returns rows added."""
    if pairs.empty:
        return 0
    feats = load_pair_features(con, pairs[["id_a", "id_b"]].assign(block_keys=auto_rule))
    if feats.empty:
        return 0
    scored = score_pairs(feats, cfg.matching).drop(columns=["reason"], errors="ignore")
    scored = scored.merge(pairs[["id_a", "id_b", "reason"]], on=["id_a", "id_b"])
    scored["status"] = scored["algo_status"] = "needs_review"
    scored["decided_by"] = "algorithm"
    scored["auto_rule"] = auto_rule
    for c in ("review_flag", "review_flag_url", "review_flag_note"):
        scored[c] = None
    scored["review_flag"] = review_flag
    scored = scored.rename(columns={"id_a": "source_row_id_a", "id_b": "source_row_id_b"})
    scored["pair_id"] = [pair_id(a, b) for a, b in zip(scored["source_row_id_a"], scored["source_row_id_b"])]
    scored["scored_at"] = datetime.now()
    con.register("_new_pairs", scored[MATCH_CANDIDATE_COLS])
    try:
        con.execute(f"INSERT INTO match_candidates ({', '.join(MATCH_CANDIDATE_COLS)}) "
                    f"SELECT {', '.join(MATCH_CANDIDATE_COLS)} FROM _new_pairs")
    finally:
        con.unregister("_new_pairs")
    return len(scored)


def run_matching(con: duckdb.DuckDBPyConnection, cfg: AppConfig,
                 progress: Callable[[float, str], None] = lambda f, m: None) -> dict[str, Any]:
    """Rebuild match_candidates. Returns blocking + routing statistics."""
    progress(0.40, "Blocking: generating candidate pairs")
    cands, block_stats = generate_candidates(con, cfg)

    progress(0.50, f"Scoring {len(cands):,} candidate pairs")
    pairs = load_pair_features(con, cands)
    parts = []
    for match_pass in ("within_source", "cross_source"):
        sub = pairs[pairs["match_pass"] == match_pass]
        if len(sub):
            parts.append(score_pairs(sub, cfg.matching_for_pass(match_pass)))
    scored = pd.concat(parts, ignore_index=True) if parts else score_pairs(pairs, cfg.matching)
    scored = apply_flags(enforce_one_to_one(scored), read_flags(getattr(cfg, "review_flags", None)))
    scored = undo_rule_tags(auto_reject_within_source(scored, cfg.matching), cfg.matching)

    progress(0.75, "Applying manual review decisions")
    scored, n_manual = apply_manual_decisions(con, scored, cfg)

    scored = scored.rename(columns={"id_a": "source_row_id_a", "id_b": "source_row_id_b"})
    scored["pair_id"] = [pair_id(a, b) for a, b in zip(scored["source_row_id_a"], scored["source_row_id_b"])]
    scored["scored_at"] = datetime.now()
    replace_table(con, "match_candidates", scored[MATCH_CANDIDATE_COLS])

    routing = (scored.groupby(["match_pass", "status"]).size().unstack(fill_value=0)
               .to_dict(orient="index") if len(scored) else {})
    return {"blocking": block_stats, "manual_overrides_applied": n_manual,
            "routing": {p: {k: int(v) for k, v in d.items()} for p, d in routing.items()}}
