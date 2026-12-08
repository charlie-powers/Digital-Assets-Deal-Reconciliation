"""Web-verified deal amounts: data/amount_verifications.csv  <->  amount_verifications table.

When the sources disagree on a deal's amount (deals.amount_conflict) or a Block deal
has no amount and matched nothing, the amount is looked up on the web (company
announcement, SEC Form D, reputable outlet) and recorded here. The original
source amounts are never changed: they stay in deal_sources.

The CSV is the COMMITTED record (it travels with the repo) and is the source of
truth: every time the database is opened for writing, the table is reloaded from
it. Columns:

    source_row_id        any source row of the deal (the deal's lowest id when verified);
                         an opaque key, like in review_decisions.csv
    verified_amount_usd  blank when nothing credible was found
    source_url, source_name
    confidence           high   = company announcement / blog, or an SEC Form D
                         medium = a reputable outlet (TechCrunch, The Block, CoinDesk...)
                         low    = conflicting or unclear reports
                         not_found = searched, no credible amount
                         manual = the reviewer's own correct amount (Match on the review
                                  card); beats every other amount
    reason               amount_conflict | undisclosed | manual
    verified_at          ISO timestamp
    note                 short free text (what the source says)

No company names or other licensed-source fields are stored. Only public web
information plus the opaque row id.

How it is used (clustering.build_deals_and_companies): a deal's displayed
amount_usd becomes the verified amount when confidence is high or medium
(amount_source = 'verified'); otherwise the normal rule applies and the deal
stays flagged. The latest verification per deal wins.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

import duckdb
import pandas as pd

COLUMNS = ["source_row_id", "verified_amount_usd", "source_url", "source_name", "confidence",
           "reason", "verified_at", "note"]
MANUAL = "manual"                     # reviewer typed the correct amount on the review card
CONFIDENCE = ("high", "medium", "low", "not_found", MANUAL)
TRUSTED = ("high", "medium")          # web confidence levels that replace the displayed amount
REASONS = ("amount_conflict", "undisclosed", MANUAL)


def read_csv(path: Path | None) -> pd.DataFrame:
    if not path or not Path(path).exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path} is missing columns {missing}; expected {COLUMNS}")
    return df[COLUMNS]


def validate(df: pd.DataFrame) -> pd.DataFrame:
    """Type and check rows; raises ValueError on anything malformed."""
    df = df.copy()
    bad = ~df["confidence"].isin(CONFIDENCE)
    if bad.any():
        raise ValueError(f"confidence must be one of {CONFIDENCE}: {df.loc[bad, 'confidence'].unique().tolist()}")
    bad = ~df["reason"].isin(REASONS)
    if bad.any():
        raise ValueError(f"reason must be one of {REASONS}: {df.loc[bad, 'reason'].unique().tolist()}")
    amt = pd.to_numeric(df["verified_amount_usd"].replace("", None), errors="coerce")
    if (df["verified_amount_usd"].astype(str).str.strip().ne("") & amt.isna()).any():
        raise ValueError("verified_amount_usd must be a number (USD) or blank")
    df["verified_amount_usd"] = amt
    needs_url = amt.notna() & (df["confidence"] != MANUAL)      # a manual entry's link is optional
    url = df["source_url"].astype(str)
    if (needs_url & ~url.str.match(r"^https?://")).any():
        raise ValueError("every verified amount needs an http(s) source_url")
    if (df["confidence"].isin(TRUSTED + (MANUAL,)) & amt.isna()).any():
        raise ValueError("high / medium / manual confidence needs a verified_amount_usd")
    if (url.str.strip().ne("") & ~url.str.match(r"^https?://")).any():
        raise ValueError("source_url must start with http:// or https://")
    df["verified_at"] = pd.to_datetime(df["verified_at"])
    for c in ("source_url", "source_name", "note"):
        df[c] = df[c].where(df[c].astype(str) != "", None)
    return df


def load_amount_verifications(con: duckdb.DuckDBPyConnection, path: Path | None) -> int:
    """Replace the amount_verifications table with the CSV's rows. Returns row count."""
    if not path or not Path(path).exists():
        return 0
    df = validate(read_csv(path))
    con.execute("DELETE FROM amount_verifications")
    if df.empty:
        return 0
    con.register("_verif_csv", df)
    try:
        con.execute("INSERT INTO amount_verifications BY NAME SELECT * FROM _verif_csv")
    finally:
        con.unregister("_verif_csv")
    return len(df)


def append_verifications(path: Path, new: pd.DataFrame) -> int:
    """Validate `new` rows and append them to the CSV (sorted by time, LF line ends)."""
    new = new.copy()
    for c in COLUMNS:
        if c not in new.columns:
            new[c] = ""
    new = new[COLUMNS].fillna("").astype(str)
    if (new["verified_at"] == "").any():
        new.loc[new["verified_at"] == "", "verified_at"] = pd.Timestamp.now().isoformat(timespec="seconds")
    validate(new)                                 # raises before anything is written
    old = read_csv(path).astype(str)
    allrows = pd.concat([old, new], ignore_index=True)
    allrows = allrows.iloc[pd.to_datetime(allrows["verified_at"]).argsort(kind="stable")]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(allrows[COLUMNS].itertuples(index=False, name=None))
    os.replace(tmp, path)
    return len(new)


def latest_verifications(con: duckdb.DuckDBPyConnection) -> dict[str, dict]:
    """source_row_id -> latest verification row (as a dict)."""
    try:
        df = con.execute("""
            SELECT * FROM amount_verifications
            QUALIFY row_number() OVER (PARTITION BY source_row_id ORDER BY verified_at DESC) = 1
        """).df()
    except duckdb.CatalogException:
        return {}
    return {r["source_row_id"]: r for r in df.to_dict("records")}


def record_manual_amount(con: duckdb.DuckDBPyConnection, path: Path | None, source_row_id: str,
                         amount_usd: float, source_url: str = "", note: str | None = None) -> None:
    """The reviewer's correct amount from the review card: appended to the committed CSV
    (confidence 'manual', which beats every other amount) and reloaded into the table."""
    if not path:
        raise ValueError("settings.yaml -> paths.amount_verifications is not set")
    append_verifications(path, pd.DataFrame([{
        "source_row_id": source_row_id, "verified_amount_usd": f"{float(amount_usd):.0f}",
        "source_url": source_url or "", "source_name": "Reviewer", "confidence": MANUAL,
        "reason": MANUAL, "note": (note or "")[:200]}]))
    load_amount_verifications(con, path)
