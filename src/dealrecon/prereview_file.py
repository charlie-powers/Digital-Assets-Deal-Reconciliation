"""AI pre-review of queued pairs: data/ai_prereview.csv (committed).

A web-research recommendation per pair, shown on the review card as a banner with the
suggested row corrections pre-filled in the "Correct row A / B" boxes. NOTHING is applied
until the reviewer presses Match / Not a match, decides a company in the Conflicts tab, or
accepts recommendations in bulk (high / medium confidence, with the exceptions listed in
queue_groups.py).

Columns (opaque row ids + public web source + the researcher's own figures):
    source_row_id_a, source_row_id_b   the pair (as in match_candidates)
    recommendation                     Y | N | unsure
    confidence                         high | medium | low
    a_amount_usd, a_date, a_round      suggested corrections for row A (blank = none)
    b_amount_usd, b_date, b_round      suggested corrections for row B
    source_url                         public page backing the recommendation
    source_name                        e.g. "Company blog", "Reuters", "SEC Form D"
    rationale                          one line, own words
    reviewed_at                        ISO timestamp
The latest row per pair wins.

Credible sources only: company announcements, reputable news, SEC filings. Never the
PitchBook or The Block databases (their own data is what is being checked), nor other
deal databases: a row citing one is stored as recommendation "unsure", confidence "low".
"""

from __future__ import annotations

import csv
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

COLUMNS = ["source_row_id_a", "source_row_id_b", "recommendation", "confidence",
           "a_amount_usd", "a_date", "a_round", "b_amount_usd", "b_date", "b_round",
           "source_url", "source_name", "rationale", "reviewed_at"]
RECOMMENDATIONS = ("Y", "N", "unsure")
CONFIDENCE = ("high", "medium", "low")
# Deal databases: never a source (PitchBook / The Block are the data being checked).
BANNED_SOURCES = ("pitchbook.com", "theblock.co", "crunchbase.com", "dealroom.co", "tracxn.com",
                  "cbinsights.com", "rootdata.com", "cryptorank.io", "messari.io/fundraising")


def banned(url: str | None) -> bool:
    u = (url or "").lower()
    return any(b in u for b in BANNED_SOURCES)


def read_prereview(path: Path | None) -> pd.DataFrame:
    if not path or not Path(path).exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path} is missing columns {missing}; expected {COLUMNS}")
    return df[COLUMNS]


def latest_prereview(path: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    """(row_a, row_b) -> latest pre-review row (values as text, blanks as '')."""
    df = read_prereview(path)
    if df.empty:
        return {}
    df = df.sort_values("reviewed_at", kind="stable")
    return {(r["source_row_id_a"], r["source_row_id_b"]): r for r in df.to_dict("records")}


def clean_row(r: dict[str, Any]) -> dict[str, str]:
    """Validate / normalize one result row (raises ValueError on bad input)."""
    out = {c: ("" if r.get(c) is None or (isinstance(r.get(c), float) and r.get(c) != r.get(c))
               else str(r.get(c)).strip()) for c in COLUMNS}
    if not out["source_row_id_a"] or not out["source_row_id_b"]:
        raise ValueError("both row ids are required")
    rec = {"y": "Y", "n": "N", "unsure": "unsure"}.get(out["recommendation"].lower())
    if rec is None:
        raise ValueError(f"recommendation must be one of {RECOMMENDATIONS}: {out['recommendation']!r}")
    out["recommendation"] = rec
    out["confidence"] = out["confidence"].lower()
    if out["confidence"] not in CONFIDENCE:
        raise ValueError(f"confidence must be one of {CONFIDENCE}: {out['confidence']!r}")
    if out["source_url"] and not out["source_url"].lower().startswith(("http://", "https://")):
        raise ValueError(f"source_url must be http(s): {out['source_url']!r}")
    for side in ("a", "b"):
        if out[f"{side}_amount_usd"]:
            v = float(out[f"{side}_amount_usd"])
            if v < 0:
                raise ValueError("amounts cannot be negative")
            out[f"{side}_amount_usd"] = f"{v:.0f}"
        if out[f"{side}_date"]:
            out[f"{side}_date"] = pd.Timestamp(out[f"{side}_date"]).date().isoformat()
    if banned(out["source_url"]) or (not out["source_url"] and out["confidence"] != "low"):
        # a deal database (or no source at all) cannot back a recommendation
        out["recommendation"], out["confidence"] = "unsure", "low"
        out["rationale"] = ("[downgraded: source is a deal database or missing] " + out["rationale"]).strip()
    out["rationale"] = out["rationale"][:300]
    out["reviewed_at"] = out["reviewed_at"] or datetime.now().isoformat(timespec="seconds")
    return out


def append_prereview(path: Path, rows: list[dict[str, Any]]) -> int:
    """Validate and append rows. Returns the number written."""
    path = Path(path)
    clean = [clean_row(r) for r in rows]
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerows(clean)
    return len(clean)


def corrections_of(r: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """A pre-review row's suggested corrections in record_decision(corrections=...) form."""
    out = {}
    for side in ("a", "b"):
        fix = {"amount_usd": float(r[f"{side}_amount_usd"]) if r.get(f"{side}_amount_usd") else None,
               "date": r.get(f"{side}_date") or None, "round": r.get(f"{side}_round") or None}
        if any(fix.values()):
            fix["source_url"] = r.get("source_url") or None
            out[side] = fix
    return out


def write_atomic(path: Path, df: pd.DataFrame) -> None:
    tmp = Path(path).with_suffix(".tmp")
    df[COLUMNS].to_csv(tmp, index=False, lineterminator="\n")
    os.replace(tmp, path)
