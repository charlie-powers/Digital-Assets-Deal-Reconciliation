"""Committed export of manual review decisions: data/review_decisions.csv.

Purpose: review work survives a fresh clone / deleted database and can be shared
through git, WITHOUT putting any deal data in the repository.

The file holds ONLY these columns:
    source_row_id_a, source_row_id_b, decision, decided_at, note, date_from_row

date_from_row is also just a source_row_id: on a confirm, the row whose date the
reviewer chose to keep for the merged deal (blank = the normal date rule).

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

EXPORT_COLUMNS = ["source_row_id_a", "source_row_id_b", "decision", "decided_at", "note", "date_from_row"]
REQUIRED_COLUMNS = EXPORT_COLUMNS[:5]   # files written before date_from_row existed still import
EXPORTED_DECISIONS = ("confirmed", "rejected", "reset")


def export_review_decisions(con: duckdb.DuckDBPyConnection, path: Path | None) -> int:
    """Rewrite `path` from review_log. Returns the number of rows written."""
    if not path:
        return 0
    path = Path(path)
    df = con.execute(f"""
        SELECT source_row_id_a, source_row_id_b, decision, decided_at, note, date_from_row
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
                        "" if r.note is None or pd.isna(r.note) else r.note,
                        "" if r.date_from_row is None or pd.isna(r.date_from_row) else r.date_from_row])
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
    if "date_from_row" not in df.columns:
        df["date_from_row"] = ""
    df = df[df["decision"].isin(EXPORTED_DECISIONS)].copy()
    if df.empty:
        return 0
    df["decided_at"] = pd.to_datetime(df["decided_at"])
    df["note"] = df["note"].where(df["note"] != "", None)
    df["date_from_row"] = df["date_from_row"].where(df["date_from_row"] != "", None)

    con.register("_decisions_csv", df[EXPORT_COLUMNS])
    try:
        before = con.execute("SELECT count(*) FROM review_log").fetchone()[0]
        con.execute("""
            INSERT INTO review_log (source_row_id_a, source_row_id_b, decision, decided_at, note, reviewer,
                                    date_from_row)
            SELECT c.source_row_id_a, c.source_row_id_b, c.decision, c.decided_at, c.note, 'imported',
                   c.date_from_row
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
