"""Manual review decisions.

record_decision() is what the review-queue buttons call:
  1. append to review_log
  2. rewrite the committed export data/review_decisions.csv (ids + decision only;
     see decisions_file.py)
  3. update match_candidates.status for that pair
  4. rebuild deals / deal_sources / companies so the change is visible immediately

Decisions: confirmed | rejected | skipped | reset (reset = undo, back to the algorithm).
"""

from __future__ import annotations

import getpass
from datetime import datetime

from typing import Any

import duckdb
import pandas as pd

from dealrecon.clustering import build_deals_and_companies
from dealrecon.config import AppConfig
from dealrecon.decisions_file import CORRECTION_COLUMNS, CORRECTION_FIELDS, export_review_decisions

DECISIONS = ("confirmed", "rejected", "skipped", "reset")
LOG_COLUMNS = ["source_row_id_a", "source_row_id_b", "decision", "note", "reviewer",
               "algo_status", "total_score", "decided_at", "date_from_row", "round_from_row", "round_typed",
               *CORRECTION_COLUMNS, "merge_id"]


def clean_corrections(corrections: dict[str, dict[str, Any]] | None) -> dict[str, str | None]:
    """{"a": {amount_usd, date, round, source_url}, "b": {...}} -> CORRECTION_COLUMNS values as text.

    amount_usd: number >= 0 (USD); date: date / ISO string; round: text; source_url: http(s) link."""
    out: dict[str, str | None] = {c: None for c in CORRECTION_COLUMNS}
    for side, fix in (corrections or {}).items():
        if side not in ("a", "b"):
            raise ValueError(f"corrections side must be 'a' or 'b', got {side!r}")
        for field, v in (fix or {}).items():
            if field not in CORRECTION_FIELDS:
                raise ValueError(f"unknown correction field {field!r}")
            if v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, float) and v != v):
                continue
            if field == "amount_usd":
                v = float(v)
                if v < 0:
                    raise ValueError("a corrected amount cannot be negative")
                v = f"{v:.0f}"
            elif field == "date":
                v = pd.Timestamp(v).date().isoformat()
            elif field == "source_url":
                v = str(v).strip()
                if not v.lower().startswith(("http://", "https://")):
                    raise ValueError(f"source URL must start with http:// or https://: {v!r}")
            else:
                v = str(v).strip()
            out[f"{side}_{field}"] = v
    return out


def _default_reviewer() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def record_decision(con: duckdb.DuckDBPyConnection, cfg: AppConfig, pair_id: str, decision: str,
                    note: str | None = None, reviewer: str | None = None, rebuild: bool = True,
                    date_from_row: str | None = None, round_from_row: str | None = None,
                    round_typed: str | None = None,
                    corrections: dict[str, dict[str, Any]] | None = None,
                    merge_id: str | None = None) -> None:
    """Log a manual decision for one candidate pair and apply it.

    Confirm-only overrides of the normal merge rules for the merged deal:
      date_from_row   source_row_id of the side whose date to keep
      round_from_row  source_row_id of the side whose round to keep
      round_typed     a round label the reviewer typed (wins over round_from_row)
    corrections (confirm OR reject): {"a": {...}, "b": {...}} with any of amount_usd, date,
      round, source_url -- the reviewer's own values for that row, applied as manual
      overrides (on a match to the merged deal, on a reject to each row's own deal).
    merge_id: groups the confirms of one manual merge of deals (see manual_merge.py)."""
    round_typed = (round_typed or "").strip() or None
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}")
    pair = con.execute("""
        SELECT source_row_id_a, source_row_id_b, algo_status, total_score
        FROM match_candidates WHERE pair_id = ?
    """, [pair_id]).fetchone()
    if pair is None:
        raise KeyError(f"unknown pair_id {pair_id}")
    if date_from_row is not None and (decision != "confirmed" or date_from_row not in (pair[0], pair[1])):
        raise ValueError("date_from_row must be one of the pair's two rows, on a confirm")
    if round_from_row is not None and (decision != "confirmed" or round_from_row not in (pair[0], pair[1])):
        raise ValueError("round_from_row must be one of the pair's two rows, on a confirm")
    if round_typed is not None and decision != "confirmed":
        raise ValueError("round_typed is only allowed on a confirm")
    if round_typed is not None:
        round_from_row = None
    fixes = clean_corrections(corrections)
    if any(fixes.values()) and decision not in ("confirmed", "rejected"):
        raise ValueError("row corrections are saved only with a match or a not-a-match")

    # reviewer / algo_status / total_score stay in the local database only;
    # they are NOT written to the committed CSV.
    row = {
        "source_row_id_a": pair[0], "source_row_id_b": pair[1], "decision": decision,
        "note": (note or "").strip() or None, "reviewer": reviewer or _default_reviewer(),
        "algo_status": pair[2], "total_score": pair[3], "decided_at": datetime.now(),
        "date_from_row": date_from_row, "round_from_row": round_from_row, "round_typed": round_typed,
        **fixes, "merge_id": merge_id,
    }
    con.execute(f"INSERT INTO review_log ({', '.join(LOG_COLUMNS)}) VALUES ({', '.join('?' * len(LOG_COLUMNS))})",
                [row[c] for c in LOG_COLUMNS])
    if decision != "skipped":
        export_review_decisions(con, cfg.review_decisions)

    if decision in ("confirmed", "rejected"):
        con.execute("UPDATE match_candidates SET status = ?, decided_by = 'manual' WHERE pair_id = ?",
                    [decision, pair_id])
    elif decision == "reset":
        con.execute("UPDATE match_candidates SET status = algo_status, decided_by = 'algorithm' WHERE pair_id = ?",
                    [pair_id])
    if rebuild and decision != "skipped":
        build_deals_and_companies(con, cfg)
