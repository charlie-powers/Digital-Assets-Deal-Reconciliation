"""Committed export of manual review decisions: data/review_decisions.csv.

Purpose: review work survives a fresh clone / deleted database and can be shared
through git, WITHOUT putting any deal data in the repository.

The file holds ONLY these columns:
    source_row_id_a, source_row_id_b, decision, decided_at, note, date_from_row,
    round_from_row, round_typed

date_from_row / round_from_row are also just source_row_ids: on a confirm, the row
whose date / round the reviewer chose to keep for the merged deal (blank = the
normal rule). round_typed is a round label the reviewer typed (like the note, the
reviewer's own words -- e.g. "Series A").

Per-row corrections (Match OR Not a match), the reviewer's own figures for row A / B:
    a_amount_usd, a_date, a_round, a_source_url, b_amount_usd, b_date, b_round, b_source_url
They are manual overrides for that row (see clustering.row_corrections): on a match they feed
the merged deal, on a "not a match" each row's own deal.

merge_id: set on the confirmed pairs written by a manual merge of deals (manual_merge.py), so the
whole merge can be undone together. An opaque id ("M" + hash), blank for ordinary decisions.

No company names, amounts, dates of deals, investors or categories. A
source_row_id is an opaque key: "pitchbook:<Deal ID>" or "block:h<hash>".
The free-text `note` is whatever the reviewer typed -- keep deal details out of it.

Only decisions that change results are exported: confirmed, rejected, reset
(undo). Skips are session-only and stay in the database.

Lifecycle:
  * import_review_decisions()  runs whenever the database is opened for writing
    (db.init_schema). Rows from the CSV that aren't already in review_log are
    inserted, so a fresh setup -- or a teammate's newly pulled decisions -- are
    re-applied on the next "Run ingest + matching".
  * export_review_decisions()  rewrites the CSV from review_log after every
    manual decision and at the end of every pipeline run. Rows are sorted by
    time, so git diffs show only new decisions.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

import duckdb
import pandas as pd

CORRECTION_FIELDS = ["amount_usd", "date", "round", "source_url"]
CORRECTION_COLUMNS = [f"{side}_{f}" for side in ("a", "b") for f in CORRECTION_FIELDS]
OVERRIDE_COLUMNS = ["date_from_row", "round_from_row", "round_typed", *CORRECTION_COLUMNS, "merge_id"]
EXPORT_COLUMNS = ["source_row_id_a", "source_row_id_b", "decision", "decided_at", "note", *OVERRIDE_COLUMNS]
REQUIRED_COLUMNS = EXPORT_COLUMNS[:5]   # files written before the override columns existed still import
EXPORTED_DECISIONS = ("confirmed", "rejected", "reset")


def export_review_decisions(con: duckdb.DuckDBPyConnection, path: Path | None) -> int:
    """Rewrite `path` from review_log. Returns the number of rows written."""
    if not path:
        return 0
    path = Path(path)
    df = con.execute(f"""
        SELECT source_row_id_a, source_row_id_b, decision, decided_at, note, {", ".join(OVERRIDE_COLUMNS)}
        FROM review_log
        WHERE decision IN {EXPORTED_DECISIONS}
        ORDER BY decided_at, review_id
    """).df()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")  # LF, matching .gitattributes
        w.writerow(EXPORT_COLUMNS)
        for r in df.itertuples(index=False):
            w.writerow([r.source_row_id_a, r.source_row_id_b, r.decision,
                        pd.Timestamp(r.decided_at).isoformat(),  # microseconds kept: exact round-trip
                        *["" if v is None or pd.isna(v) else v
                          for v in (r.note, *(getattr(r, c) for c in OVERRIDE_COLUMNS))]])
    os.replace(tmp, path)  # atomic: never leaves a half-written file
    return len(df)


def import_review_decisions(con: duckdb.DuckDBPyConnection, path: Path | None) -> int:
    """Insert decisions from `path` that review_log doesn't have yet. Returns rows added."""
    if not path or not Path(path).exists():
        return 0
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path} is missing columns {missing}; expected {EXPORT_COLUMNS}")
    for c in OVERRIDE_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    df = df[df["decision"].isin(EXPORTED_DECISIONS)].copy()
    if df.empty:
        return 0
    df["decided_at"] = pd.to_datetime(df["decided_at"])
    df["note"] = df["note"].where(df["note"] != "", None)
    for c in OVERRIDE_COLUMNS:
        df[c] = df[c].where(df[c] != "", None)

    con.register("_decisions_csv", df[EXPORT_COLUMNS])
    try:
        before = con.execute("SELECT count(*) FROM review_log").fetchone()[0]
        con.execute(f"""
            INSERT INTO review_log (source_row_id_a, source_row_id_b, decision, decided_at, note, reviewer,
                                    {", ".join(OVERRIDE_COLUMNS)})
            SELECT c.source_row_id_a, c.source_row_id_b, c.decision, c.decided_at, c.note, 'imported',
                   {", ".join("c." + col for col in OVERRIDE_COLUMNS)}
            FROM _decisions_csv c
            WHERE NOT EXISTS (
                SELECT 1 FROM review_log r
                WHERE r.source_row_id_a = c.source_row_id_a AND r.source_row_id_b = c.source_row_id_b
                  AND r.decision = c.decision AND r.decided_at = c.decided_at
            )
        """)
        return con.execute("SELECT count(*) FROM review_log").fetchone()[0] - before
    finally:
        con.unregister("_decisions_csv")
