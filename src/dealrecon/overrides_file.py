"""Manual row overrides: data/row_overrides.csv (committed)  <->  row_overrides table.

Data fixes for single source rows that no pair decision can express, for example a row whose
amount is in the wrong currency, a row filed under the wrong company, or a row that is not a
funding round at all. The original source values are never changed; the override is applied
when deals are built (clustering.build_deals_and_companies), every time.

Columns (opaque row id + the reviewer's own public values):
    source_row_id   the row ("pitchbook:<Deal ID>" or "block:h<hash>")
    field           amount_usd    value = the row's correct amount in USD; BLANK = the row has no
                                  usable amount (e.g. the source figure is a valuation)
                    company_name  value = the company the row really belongs to
                    exclude       value = "true": not a funding round, left out of the deals and
                                  the master list (its queued pairs leave the review queue)
    value           see field
    source_url      public page backing the fix (optional)
    note            one line: why (e.g. "GBP 1.5M at 1.31 USD/GBP")
    set_at          ISO timestamp
The latest row per (source_row_id, field) wins. An amount override is a manual amount for that
row: it beats web-verified and source amounts, like a correction typed on the review card.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

COLUMNS = ["source_row_id", "field", "value", "source_url", "note", "set_at"]
FIELDS = ("amount_usd", "company_name", "exclude")


def read_overrides(path: Path | None) -> pd.DataFrame:
    if not path or not Path(path).exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path} is missing columns {missing}; expected {COLUMNS}")
    return validate(df[COLUMNS])


def validate(df: pd.DataFrame) -> pd.DataFrame:
    """Check rows; raises ValueError on anything malformed."""
    df = df.copy().fillna("").astype(str)
    if (df["source_row_id"].str.strip() == "").any():
        raise ValueError("every override needs a source_row_id")
    bad = ~df["field"].isin(FIELDS)
    if bad.any():
        raise ValueError(f"field must be one of {FIELDS}: {df.loc[bad, 'field'].unique().tolist()}")
    amt = df["field"] == "amount_usd"
    vals = pd.to_numeric(df.loc[amt, "value"].replace("", None), errors="coerce")
    if ((df.loc[amt, "value"].str.strip() != "") & vals.isna()).any() or (vals < 0).any():
        raise ValueError("an amount_usd override must be a non-negative number (USD) or blank")
    if ((df["field"] == "company_name") & (df["value"].str.strip() == "")).any():
        raise ValueError("a company_name override needs a name")
    if ((df["field"] == "exclude") & ~df["value"].str.lower().isin(["true", "false"])).any():
        raise ValueError("an exclude override must be true or false")
    url = df["source_url"].str.strip()
    if ((url != "") & ~url.str.match(r"^https?://")).any():
        raise ValueError("source_url must start with http:// or https://")
    if (df["set_at"].str.strip() == "").any():
        raise ValueError("every override needs set_at")
    pd.to_datetime(df["set_at"])
    return df


def load_row_overrides(con: duckdb.DuckDBPyConnection, path: Path | None) -> int:
    """Replace the row_overrides table with the CSV's rows. Returns row count."""
    con.execute("DELETE FROM row_overrides")
    df = read_overrides(path)
    if df.empty:
        return 0
    df = df.assign(set_at=pd.to_datetime(df["set_at"]))
    con.register("_ovr_csv", df)
    try:
        con.execute("INSERT INTO row_overrides BY NAME SELECT * FROM _ovr_csv")
    finally:
        con.unregister("_ovr_csv")
    return len(df)


def latest_overrides(df: pd.DataFrame) -> dict[str, dict[str, dict[str, Any]]]:
    """source_row_id -> field -> {"value", "at", "url", "note"} (latest per row and field).
    Values are typed: amount float or None (blank), company_name str, exclude bool."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    if df is None or df.empty:
        return out
    df = df.assign(_at=pd.to_datetime(df["set_at"])).sort_values("_at", kind="stable")
    for r in df.to_dict("records"):
        v = str(r["value"]).strip()
        if r["field"] == "amount_usd":
            value: Any = float(v) if v else None
        elif r["field"] == "exclude":
            value = v.lower() == "true"
        else:
            value = v
        out.setdefault(r["source_row_id"], {})[r["field"]] = {
            "value": value, "at": r["_at"], "url": (r.get("source_url") or None), "note": r.get("note") or None}
    return out


def overrides_from_db(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, dict[str, Any]]]:
    try:
        df = con.execute("SELECT * FROM row_overrides").df()
    except duckdb.CatalogException:
        return {}
    if df.empty:
        return {}
    return latest_overrides(df.assign(set_at=df["set_at"].astype(str)).fillna(""))


def excluded_rows(ovr: dict[str, dict[str, dict[str, Any]]]) -> set[str]:
    return {rid for rid, f in ovr.items() if f.get("exclude", {}).get("value")}


def append_overrides(path: Path, rows: list[dict[str, Any]]) -> int:
    """Validate and append rows (set_at defaults to now). Returns the number written."""
    new = pd.DataFrame(rows)
    for c in COLUMNS:
        if c not in new.columns:
            new[c] = ""
    new = new[COLUMNS].fillna("").astype(str)
    now = pd.Timestamp.now().isoformat(timespec="seconds")
    new.loc[new["set_at"] == "", "set_at"] = now
    validate(new)
    path = Path(path)
    exists = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    old = pd.read_csv(path, dtype=str, keep_default_na=False) if exists else pd.DataFrame(columns=COLUMNS)
    allrows = pd.concat([old[COLUMNS], new], ignore_index=True)
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(allrows.itertuples(index=False, name=None))
    os.replace(tmp, path)
    return len(new)
