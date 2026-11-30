"""Ingest: source files -> Parquet -> raw_deals + normalized_deals.

Steps per source (block, pitchbook):
  1. Find files in data/sample or data/raw (config: data_source + column_map files.*).
  2. Read every column as text (CSV or XLSX).
  3. Map headers to the common fields (column_map.yaml), cast amount -> USD float and
     dates -> DATE. Keep every original column in raw_record (JSON).
  4. Give each row a stable source_row_id: the source's own id column (PitchBook Deal
     ID), else a hash of stable identity fields only (see identity_key()).
  5. Write Parquet (data/parquet/raw_deals_<source>.parquet) and load raw_deals.
  6. Normalize (name, domain, round type, investors) and apply the ingest filter:
     amount_usd >= min_amount_usd, plus company name / amount / date must be present.
     Dropped rows stay in normalized_deals with included = false and a drop_reason;
     counts go to ingest_log.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.db import replace_table
from dealrecon.normalize import Normalizer, is_blank, join_columns, parse_amount, parse_dates

log = logging.getLogger(__name__)

# Common fields every source maps onto (keys of `columns` in column_map.yaml).
COMMON_FIELDS = ["company_name", "website", "round_type", "amount", "close_date",
                 "announce_date", "lead_investors", "source_category", "description"]
READABLE_SUFFIXES = (".csv", ".xlsx", ".xls")

ProgressFn = Callable[[float, str], None]


def _noop(_frac: float, _msg: str) -> None:
    pass


# ----------------------------------------------------------------- reading

def find_source_files(cfg: AppConfig, source: str) -> list[Path]:
    """Files for `source` in the active data folder, per column_map files.<data_source>."""
    pattern = cfg.sources[source]["files"][cfg.data_source]
    folder = cfg.data_dir
    return sorted(p for p in folder.glob(pattern)
                  if p.is_file() and p.suffix.lower() in READABLE_SUFFIXES and not p.name.startswith("~$"))


def read_source_file(path: Path, source_cfg: dict[str, Any], nrows: int | None = None) -> pd.DataFrame:
    """Read a CSV/XLSX export with every column as text ('' for blanks)."""
    read = source_cfg.get("read", {}) or {}
    header = read.get("header_row", 0)
    if path.suffix.lower() == ".csv":
        encoding = read.get("encoding", "utf-8")
        if encoding.lower().replace("-", "") == "utf8":
            encoding = "utf-8-sig"  # also strips an Excel byte-order mark
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding=encoding,
                         header=header, nrows=nrows)
    else:
        df = pd.read_excel(path, sheet_name=read.get("sheet_name", 0), dtype=str,
                           header=header, nrows=nrows).fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def mapped_headers(spec: Any) -> list[str]:
    """Header(s) referenced by one column_map entry (None -> [], str -> [str], list -> list)."""
    if spec is None:
        return []
    return [str(s) for s in spec] if isinstance(spec, list) else [str(spec)]


def _column(df: pd.DataFrame, spec: Any, field: str, required: bool) -> pd.Series:
    """Pull one common field out of the export according to its column_map entry."""
    headers = mapped_headers(spec)
    present = [h for h in headers if h in df.columns]
    missing = [h for h in headers if h not in df.columns]
    if missing:
        msg = f"column(s) {missing} mapped to '{field}' not found in file"
        if required or not present:
            if required:
                raise ValueError(msg + " -- fix config/column_map.yaml (run scripts/validate_source.py)")
            log.warning(msg + "; field left blank")
            return pd.Series([None] * len(df), index=df.index, dtype="object")
        log.warning(msg)
    if not present:
        return pd.Series([None] * len(df), index=df.index, dtype="object")
    if len(present) == 1:
        s = df[present[0]].astype(str).str.strip()
    else:
        s = join_columns(df, present)
    return s.where(~s.map(is_blank), None)


# ----------------------------------------------------------- map + cast

def map_and_cast(df: pd.DataFrame, source: str, source_cfg: dict[str, Any],
                 required_fields: list[str], source_file: str) -> pd.DataFrame:
    """Map one export onto the raw_deals columns with types cast (no normalization)."""
    cols = source_cfg["columns"]
    f = {field: _column(df, cols.get(field), field, field in required_fields) for field in COMMON_FIELDS}

    multiplier = float(source_cfg.get("amount_multiplier", 1) or 1)
    date_fmt = source_cfg.get("date_format")

    out = pd.DataFrame({
        "source": source,
        "source_file": source_file,
        "source_row_number": range(1, len(df) + 1),
        "company_name": f["company_name"],
        "website": f["website"],
        "round_type": f["round_type"],
        "amount_usd": f["amount"].map(lambda v: parse_amount(v, multiplier)).astype("float64"),
        "close_date": parse_dates(f["close_date"].fillna(""), date_fmt),
        "announce_date": parse_dates(f["announce_date"].fillna(""), date_fmt),
        "lead_investors": f["lead_investors"],
        "source_category": f["source_category"],
        "description": f["description"],
    }, index=df.index)
    out["raw_record"] = [json.dumps(r, ensure_ascii=False) for r in df.to_dict(orient="records")]
    out["_id_value"] = _column(df, source_cfg.get("id_column"), "id_column", False) \
        if source_cfg.get("id_column") else None
    out["_amount_text"] = f["amount"]
    return out.reset_index(drop=True)


def identity_key(company_name, website, round_type, close_date, norm: Normalizer) -> str:
    """The fields a row's hashed id is built from -- ONLY stable identity fields:

        normalized company name | website domain | normalized round type | close date

    Deliberately excluded: amount, category, investors, description, raw spelling
    ("Foo Labs" vs "Foo Protocol"), website formatting and date formatting. A source
    correcting any of those keeps the same row id, so review decisions keyed by
    that id keep applying. (Changing the name, domain, round or date gives a new id.)
    """
    rnd = norm.round_type(round_type)
    round_key = f"{rnd.normalized}:{rnd.base}" if rnd.is_extension else rnd.normalized  # A-1 vs B-1
    domain = norm.domain(website) or norm.domain_from_name(company_name)
    date = pd.Timestamp(close_date).date().isoformat() if pd.notna(close_date) else ""
    return "|".join([norm.company_name(company_name) or "", domain or "", round_key, date])


def assign_source_row_ids(df: pd.DataFrame, source: str, norm: Normalizer) -> pd.Series:
    """Stable per-row id: the source's own id column if present (PitchBook Deal ID),
    else "h" + a hash of identity_key().

    Rows sharing an id get "-dup2", "-dup3"... Within such a group the order is by
    amount, then raw name / website / round, then file position, so the suffixes don't
    depend on how the export happens to be sorted.
    """
    hashed = pd.Series([
        "h" + hashlib.sha1(identity_key(n, w, r, d, norm).encode("utf-8")).hexdigest()[:16]
        for n, w, r, d in zip(df["company_name"], df["website"], df["round_type"], df["close_date"])
    ], index=df.index)
    ids = df["_id_value"] if "_id_value" in df and df["_id_value"].notna().any() else pd.Series(None, index=df.index)
    base = ids.where(ids.notna() & (ids.astype(str).str.len() > 0), hashed).astype(str)

    tiebreak = pd.DataFrame({
        "base": base,
        **{c: df[c].fillna("").astype(str) for c in ("_amount_text", "company_name", "website", "round_type")
           if c in df},
        "_file": df.get("source_file", pd.Series("", index=df.index)).astype(str),
        "_row": df.get("source_row_number", pd.Series(range(len(df)), index=df.index)),
    })
    ordered = tiebreak.sort_values(list(tiebreak.columns), kind="mergesort")
    occurrence = (ordered.groupby("base").cumcount() + 1).reindex(df.index)
    suffix = occurrence.map(lambda n: "" if n == 1 else f"-dup{n}")
    return source + ":" + base + suffix


# ------------------------------------------------------------- normalize

def normalize_rows(raw: pd.DataFrame, norm: Normalizer, cfg: AppConfig) -> pd.DataFrame:
    """Build normalized_deals rows (common deal schema + matching keys + filter)."""
    prefix_len = int(cfg.matching.get("blocking", {}).get("name_prefix_length", 3))

    name_norm = raw["company_name"].map(norm.company_name)
    domain = raw["website"].map(norm.domain)
    domain = domain.where(domain.notna(), raw["company_name"].map(norm.domain_from_name))
    rounds = raw["round_type"].map(norm.round_type)
    match_date = raw["close_date"].where(raw["close_date"].notna(), raw["announce_date"])

    nd = pd.DataFrame({
        "source": raw["source"],
        "source_row_id": raw["source_row_id"],
        "company_name": raw["company_name"],
        "company_name_normalized": name_norm,
        "website_domain": domain,
        "round_type": raw["round_type"],
        "round_type_normalized": rounds.map(lambda r: r.normalized),
        "round_base": rounds.map(lambda r: r.base),
        "is_extension": rounds.map(lambda r: r.is_extension).astype(bool),
        "amount_usd": raw["amount_usd"],
        "close_date": raw["close_date"],
        "announce_date": raw["announce_date"],
        "match_date": match_date,
        "match_year": match_date.dt.year.astype("Int64"),
        "lead_investors": raw["lead_investors"],
        "lead_investors_normalized": raw["lead_investors"].map(lambda v: "|".join(norm.investors(v)) or None),
        "source_category": raw["source_category"],
        "description": raw["description"],
        "name_prefix": name_norm.map(lambda n: Normalizer.name_prefix(n, prefix_len)),
    })

    # Ingest filter: first failing check is the recorded reason.
    reason = pd.Series(None, index=nd.index, dtype="object")
    checks = [
        ("missing_name", nd["company_name_normalized"].isna()),
        ("missing_amount", nd["amount_usd"].isna()),
        ("missing_date", nd["match_date"].isna()),
        ("below_threshold", nd["amount_usd"] < cfg.min_amount_usd),
    ]
    for label, mask in checks:
        reason = reason.where(reason.notna() | ~mask, label)
    nd["drop_reason"] = reason
    nd["included"] = reason.isna()
    return nd


# ------------------------------------------------------------------ main

def ingest(con: duckdb.DuckDBPyConnection, cfg: AppConfig, progress: ProgressFn = _noop) -> dict[str, Any]:
    """Ingest all sources for cfg.data_source. Rebuilds raw_deals, normalized_deals, ingest_log."""
    run_id = uuid.uuid4().hex[:8]
    run_at = datetime.now()
    norm = Normalizer(cfg.normalization)
    required = list(cfg.column_map.get("required_fields", ["company_name", "amount", "close_date"]))
    cfg.parquet_dir.mkdir(parents=True, exist_ok=True)

    raw_parts, norm_parts, log_rows = [], [], []
    sources = list(cfg.sources)
    for i, source in enumerate(sources):
        scfg = cfg.sources[source]
        files = find_source_files(cfg, source)
        if not files:
            raise FileNotFoundError(
                f"No input files for '{source}' matching '{scfg['files'][cfg.data_source]}' in {cfg.data_dir}")
        progress(0.05 + 0.25 * i / len(sources), f"Reading {source} ({len(files)} file(s))")

        mapped = [map_and_cast(read_source_file(p, scfg), source, scfg, required, p.name) for p in files]
        raw = pd.concat(mapped, ignore_index=True)
        raw["source_row_id"] = assign_source_row_ids(raw, source, norm)
        raw["ingested_at"] = run_at
        raw = raw.drop(columns=["_id_value", "_amount_text"])

        # Parquet copy of the typed raw rows (fast reloads / ad-hoc analysis).
        raw.to_parquet(cfg.parquet_dir / f"raw_deals_{source}.parquet", index=False)

        nd = normalize_rows(raw, norm, cfg)
        for fname, grp in nd.assign(source_file=raw["source_file"]).groupby("source_file"):
            counts = grp["drop_reason"].value_counts()
            log_rows.append({
                "run_id": run_id, "run_at": run_at, "source": source, "source_file": fname,
                "rows_read": len(grp), "rows_included": int(grp["included"].sum()),
                "dropped_below_threshold": int(counts.get("below_threshold", 0)),
                "dropped_missing_amount": int(counts.get("missing_amount", 0)),
                "dropped_missing_date": int(counts.get("missing_date", 0)),
                "dropped_missing_name": int(counts.get("missing_name", 0)),
            })
        raw_parts.append(raw)
        norm_parts.append(nd)

    progress(0.30, "Loading raw_deals and normalized_deals")
    raw_all = pd.concat(raw_parts, ignore_index=True)
    nd_all = pd.concat(norm_parts, ignore_index=True)
    replace_table(con, "raw_deals", raw_all)
    replace_table(con, "normalized_deals", nd_all)
    log_df = pd.DataFrame(log_rows)
    replace_table(con, "ingest_log", log_df)

    for row in log_rows:
        log.info("ingest %s/%s: read=%d included=%d below=%d no_amount=%d no_date=%d no_name=%d",
                 row["source"], row["source_file"], row["rows_read"], row["rows_included"],
                 row["dropped_below_threshold"], row["dropped_missing_amount"],
                 row["dropped_missing_date"], row["dropped_missing_name"])
    return {"run_id": run_id, "files": log_rows,
            "rows_read": int(log_df["rows_read"].sum()), "rows_included": int(log_df["rows_included"].sum())}
