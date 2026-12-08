"""Pairs flagged for a second look: data/review_flags.csv (committed).

A flag puts an auto-merged (or already queued) pair at the TOP of the review queue
with a label and a source link, e.g. when an amount lookup showed that a merged
deal combines two different rounds. Flags never decide anything by themselves:
the reviewer still presses Match / Not a match, and a manual decision wins.

Columns (ids and public links only, like review_decisions.csv):
    source_row_id_a, source_row_id_b   the pair (either order)
    label                              short tag shown on the card, e.g. "flagged by lookup"
    source_url                         public page supporting the flag
    note                               one line: why
    flagged_at                         ISO timestamp
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

COLUMNS = ["source_row_id_a", "source_row_id_b", "label", "source_url", "note", "flagged_at"]


def read_flags(path: Path | None) -> pd.DataFrame:
    if not path or not Path(path).exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path} is missing columns {missing}; expected {COLUMNS}")
    return df[COLUMNS]


def apply_flags(scored: pd.DataFrame, flags: pd.DataFrame) -> pd.DataFrame:
    """Add review_flag / review_flag_url / review_flag_note; a flagged pair the algorithm
    auto-merged goes back to review (manual decisions are applied afterwards)."""
    scored = scored.copy()
    for c in ("review_flag", "review_flag_url", "review_flag_note"):
        scored[c] = None
    if flags.empty:
        return scored
    lookup = {}
    for r in flags.itertuples(index=False):
        for key in ((r.source_row_id_a, r.source_row_id_b), (r.source_row_id_b, r.source_row_id_a)):
            lookup[key] = r
    ida = "id_a" if "id_a" in scored else "source_row_id_a"
    idb = "id_b" if "id_b" in scored else "source_row_id_b"
    hits = [lookup.get((a, b)) for a, b in zip(scored[ida], scored[idb])]
    mask = pd.Series([h is not None for h in hits], index=scored.index)
    if not mask.any():
        return scored
    scored.loc[mask, "review_flag"] = [h.label or "flagged" for h in hits if h is not None]
    scored.loc[mask, "review_flag_url"] = [h.source_url or None for h in hits if h is not None]
    scored.loc[mask, "review_flag_note"] = [h.note or None for h in hits if h is not None]
    demote = mask & (scored["algo_status"] == "auto_merged")
    if demote.any():
        scored.loc[demote, "reason"] = ("flagged by lookup: " + scored.loc[demote, "review_flag_note"].fillna("")
                                        + " (algorithm said " + scored.loc[demote, "algo_status"] + ")")
        scored.loc[demote, ["algo_status", "status"]] = "needs_review"
        scored.loc[demote, "auto_rule"] = None
    return scored
