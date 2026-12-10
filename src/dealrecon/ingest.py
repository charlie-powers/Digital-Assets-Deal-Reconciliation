"""Ingest: source files -> Parquet -> raw_deals + normalized_deals.

Steps per source (block, pitchbook):
  1. Find files in data/sample or data/raw (config: data_source + column map files.*).
  2. Read every column as text (CSV, or XLSX incl. =HYPERLINK formula URLs).
     `exclude_columns` are dropped immediately and never stored anywhere;
     rows blank in `skip_rows_without` (footers, spacers) are skipped.
  3. Map headers to the common fields, cast amount -> USD float and dates -> DATE.
     Keep every remaining original column in raw_record (JSON) and the raw category
     fields in source_categories (JSON).
  4. Give each row a stable source_row_id: the source's own id column (PitchBook Deal
     ID), else a hash of stable identity fields only (see identity_key()).
  5. Write Parquet (data/parquet/raw_deals_<source>.parquet) and load raw_deals.
  6. Normalize (name, domain, round type, investors) and apply the ingest filter
     (first failing check is the drop_reason):
        missing_name       no company name
        excluded_status    deal_status not in include_statuses (e.g. Failed/Cancelled)
        missing_amount     no amount -- unless keep_undisclosed_amounts (row kept,
                           amount_disclosed = false)
        missing_date       neither a close nor an announcement date
        out_of_scope_company  a company listed in settings ingest.scope.exclude_companies
                           (matched on normalized name or website domain), e.g. a non-crypto
                           conglomerate that matched the export keywords
        before_scope_date  dated before settings ingest.scope.min_date
        below_threshold    disclosed amount < settings ingest.min_amount_usd -- unless an
                           investor matches config/notable_investors.yaml (row kept;
                           normalized_deals.notable_investors names the match)
     Dropped rows stay in normalized_deals with included = false; counts go to ingest_log.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.db import replace_table
from dealrecon.notable import NotableMatcher
from dealrecon.normalize import Normalizer, is_blank, join_columns, parse_amount, parse_dates

log = logging.getLogger(__name__)

# Common fields every source maps onto (keys of `columns` in the column map).
COMMON_FIELDS = ["company_name", "website", "round_type", "amount", "close_date", "announce_date",
                 "lead_investors", "investors", "source_category", "description", "deal_status"]
READABLE_SUFFIXES = (".csv", ".xlsx", ".xls")
REPLACEMENT_CHAR = "�"   # what encoding_errors="replace" puts in place of bad bytes

# =HYPERLINK("url", "label")  (Excel also accepts ';' as the separator)
_HYPERLINK = re.compile(r'^=HYPERLINK\(\s*"((?:[^"]|"")*)"\s*(?:[,;]\s*"((?:[^"]|"")*)")?\s*\)\s*$', re.I)
_EXPECTED = re.compile(r"^\s*expected\s+", re.I)

ProgressFn = Callable[[float, str], None]


def _noop(_frac: float, _msg: str) -> None:
    pass


def required_fields_for(cfg_map: dict[str, Any], source_cfg: dict[str, Any]) -> list[str]:
    """Per-source required_fields, else the column map's global list."""
    return list(source_cfg.get("required_fields") or cfg_map.get("required_fields") or ["company_name"])


# ----------------------------------------------------------------- reading

def find_source_files(cfg: AppConfig, source: str) -> list[Path]:
    """Files for `source` in the active data folder, per column map files.<data_source>."""
    pattern = cfg.sources[source]["files"][cfg.data_source]
    folder = cfg.data_dir
    return sorted(p for p in folder.glob(pattern)
                  if p.is_file() and p.suffix.lower() in READABLE_SUFFIXES and not p.name.startswith("~$"))


def _cell_text(value: Any, want_url: bool) -> str:
    """openpyxl cell value -> text. =HYPERLINK gives its URL (want_url) or its label."""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time(0) else value.isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, str) and value.startswith("="):
        m = _HYPERLINK.match(value)
        if m:
            url, label = m.group(1).replace('""', '"'), (m.group(2) or "").replace('""', '"')
            return url if want_url else (label or url)
    return str(value)


def _read_xlsx_formulas(path: Path, read: dict[str, Any], nrows: int | None) -> pd.DataFrame:
    """Read a sheet with openpyxl keeping formula text, so =HYPERLINK URLs survive."""
    import openpyxl  # imported here: only needed for this reader

    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = read.get("sheet_name", 0)
        ws = wb[sheet] if isinstance(sheet, str) else wb.worksheets[int(sheet)]
        header_row = int(read.get("header_row", 0))
        url_cols = set(read.get("hyperlink_url_columns") or [])
        header: list[str] | None = None
        data: list[tuple] = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i < header_row:
                continue
            if header is None:
                header = [str(h).strip() if h is not None else f"Unnamed: {j}" for j, h in enumerate(row)]
                continue
            data.append(row)
            if nrows and len(data) >= nrows:
                break
    finally:
        wb.close()
    header = header or []
    want = [h in url_cols for h in header]
    width = len(header)
    records = [[_cell_text(r[j] if j < len(r) else None, want[j]) for j in range(width)] for r in data]
    return pd.DataFrame(records, columns=header)


def read_source_file(path: Path, source_cfg: dict[str, Any], nrows: int | None = None) -> pd.DataFrame:
    """Read a CSV/XLSX export with every column as text ('' for blanks).

    `exclude_columns` are removed here, before anything else sees them.
    """
    read = source_cfg.get("read", {}) or {}
    header = read.get("header_row", 0)
    if path.suffix.lower() == ".csv":
        encoding = read.get("encoding", "utf-8")
        if encoding.lower().replace("-", "") == "utf8":
            encoding = "utf-8-sig"  # also strips an Excel byte-order mark
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding=encoding,
                         encoding_errors=read.get("encoding_errors", "strict"), header=header, nrows=nrows)
    elif read.get("formulas") or read.get("hyperlink_url_columns"):
        df = _read_xlsx_formulas(path, read, nrows)
    else:
        df = pd.read_excel(path, sheet_name=read.get("sheet_name", 0), dtype=str,
                           header=header, nrows=nrows).fillna("")
    df.columns = [str(c).strip() for c in df.columns]
    excluded = [c for c in (source_cfg.get("exclude_columns") or []) if c in df.columns]
    return df.drop(columns=excluded)


def skip_unwanted_rows(df: pd.DataFrame, source_cfg: dict[str, Any]) -> tuple[pd.DataFrame, int]:
    """Drop rows blank in all `skip_rows_without` columns (footers / spacers)."""
    cols = [c for c in (source_cfg.get("skip_rows_without") or []) if c in df.columns]
    if not cols:
        return df, 0
    keep = ~df[cols].apply(lambda s: s.map(is_blank)).all(axis=1)
    return df[keep].reset_index(drop=True), int((~keep).sum())


def mapped_headers(spec: Any) -> list[str]:
    """Header(s) referenced by one column-map entry (None -> [], str -> [str], list -> list)."""
    if spec is None:
        return []
    return [str(s) for s in spec] if isinstance(spec, list) else [str(spec)]


def _column(df: pd.DataFrame, spec: Any, field: str, required: bool) -> pd.Series:
    """Pull one common field out of the export according to its column-map entry."""
    headers = mapped_headers(spec)
    present = [h for h in headers if h in df.columns]
    missing = [h for h in headers if h not in df.columns]
    if missing:
        msg = f"column(s) {missing} mapped to '{field}' not found in file"
        if required:
            raise ValueError(msg + " -- fix the column map (run scripts/validate_source.py)")
        log.warning(msg + ("; field left blank" if not present else ""))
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

    # "Expected 15-Dec-2026" (PitchBook upcoming deals): parse the date, flag the row.
    close_text = f["close_date"].fillna("")
    expected = close_text.str.match(_EXPECTED)
    close_text = close_text.str.replace(_EXPECTED, "", regex=True)
    close_date = parse_dates(close_text, date_fmt)
    announce_date = parse_dates(f["announce_date"].fillna(""), date_fmt)
    flags = pd.Series(None, index=df.index, dtype="object")
    flags = flags.mask(expected, "expected_close_date")
    if mapped_headers(cols.get("close_date")):
        flags = flags.mask(close_date.isna() & ~expected, "no_close_date")

    amount = f["amount"].map(lambda v: parse_amount(v, multiplier)).astype("float64")
    cat_cols = [c for c in (source_cfg.get("category_columns") or []) if c in df.columns]
    encoding_issue = df.apply(lambda c: c.astype(str).str.contains(REPLACEMENT_CHAR, regex=False)).any(axis=1)

    out = pd.DataFrame({
        "source": source,
        "source_file": source_file,
        "source_row_number": range(1, len(df) + 1),
        "company_name": f["company_name"],
        "website": f["website"],
        "round_type": f["round_type"],
        "amount_usd": amount,
        "amount_disclosed": amount.notna(),
        "close_date": close_date,
        "announce_date": announce_date,
        "date_flag": flags,
        "lead_investors": f["lead_investors"],
        "investors": f["investors"],
        "source_category": f["source_category"],
        "description": f["description"],
        "deal_status": f["deal_status"],
        "encoding_issue": encoding_issue.astype(bool),
    }, index=df.index)
    out["source_categories"] = [json.dumps({c: r[c] for c in cat_cols if not is_blank(r[c])}, ensure_ascii=False)
                                for r in df[cat_cols].to_dict(orient="records")] if cat_cols else None
    out["raw_record"] = [json.dumps(r, ensure_ascii=False) for r in df.to_dict(orient="records")]
    out["_id_value"] = _column(df, source_cfg.get("id_column"), "id_column", False) \
        if source_cfg.get("id_column") else None
    out["_amount_text"] = f["amount"]
    return out.reset_index(drop=True)


def identity_key(company_name, website, round_type, deal_date, norm: Normalizer) -> str:
    """The fields a row's hashed id is built from -- ONLY stable identity fields:

        normalized company name | website domain | normalized round type | deal date

    deal_date is the close date, or the announcement date when the source has no
    close date (The Block). Deliberately excluded: amount, category, investors,
    description, raw spelling ("Foo Labs" vs "Foo Protocol"), website formatting and
    date formatting. A source correcting any of those keeps the same row id, so
    review decisions keyed by that id keep applying.
    """
    rnd = norm.round_type(round_type)
    round_key = f"{rnd.normalized}:{rnd.base}" if rnd.is_extension else rnd.normalized  # A-1 vs B-1
    domain = norm.domain(website) or norm.domain_from_name(company_name)
    date = pd.Timestamp(deal_date).date().isoformat() if pd.notna(deal_date) else ""
    # strip_parenthetical=False: the ids predate that name option and must never move
    return "|".join([norm.company_name(company_name, strip_parenthetical=False) or "", domain or "",
                     round_key, date])


def assign_source_row_ids(df: pd.DataFrame, source: str, norm: Normalizer) -> pd.Series:
    """Stable per-row id: the source's own id column if present (PitchBook Deal ID),
    else "h" + a hash of identity_key().

    Rows sharing an id get "-dup2", "-dup3"... Within such a group the order is by
    amount, then raw name / website / round, then file position, so the suffixes don't
    depend on how the export happens to be sorted.
    """
    deal_date = df["close_date"]
    if "announce_date" in df:
        deal_date = deal_date.where(deal_date.notna(), df["announce_date"])
    hashed = pd.Series([
        "h" + hashlib.sha1(identity_key(n, w, r, d, norm).encode("utf-8")).hexdigest()[:16]
        for n, w, r, d in zip(df["company_name"], df["website"], df["round_type"], deal_date)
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

def _out_of_scope_company(nd: pd.DataFrame, cfg: AppConfig, norm: Normalizer) -> pd.Series:
    """Rows of a company in settings ingest.scope.exclude_companies ({name, domain} entries):
    normalized company name equal to the entry's normalized name, or the same website domain."""
    entries = cfg.scope.get("exclude_companies") or []
    names = {norm.company_name(e.get("name")) for e in entries if e.get("name")} - {None, ""}
    domains = {norm.domain(e.get("domain")) for e in entries if e.get("domain")} - {None, ""}
    return nd["company_name_normalized"].isin(names) | nd["website_domain"].isin(domains)


def normalize_rows(raw: pd.DataFrame, norm: Normalizer, cfg: AppConfig,
                   source_cfg: dict[str, Any] | None = None) -> pd.DataFrame:
    """Build normalized_deals rows (common deal schema + matching keys + filter)."""
    source_cfg = source_cfg or {}
    prefix_len = int(cfg.matching.get("blocking", {}).get("name_prefix_length", 3))
    col = lambda c: raw[c] if c in raw else pd.Series(None, index=raw.index, dtype="object")  # noqa: E731

    name_norm = raw["company_name"].map(norm.company_name)
    domain = raw["website"].map(norm.domain)
    domain = domain.where(domain.notna(), raw["company_name"].map(norm.domain_from_name))
    rounds = raw["round_type"].map(norm.round_type)
    match_date = raw["close_date"].where(raw["close_date"].notna(), raw["announce_date"])
    lead_norm = col("lead_investors").map(lambda v: "|".join(norm.investors(v)) or None)
    # Overlap uses the full investor list where the source has one (Block has no lead).
    all_norm = col("investors").map(lambda v: "|".join(norm.investors(v)) or None)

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
        "amount_disclosed": raw["amount_usd"].notna(),
        "close_date": raw["close_date"],
        "announce_date": raw["announce_date"],
        "match_date": match_date,
        "match_year": match_date.dt.year.astype("Int64"),
        "date_flag": col("date_flag"),
        "deal_status": col("deal_status"),
        "lead_investors": col("lead_investors"),
        "lead_investors_normalized": lead_norm,
        "investors": col("investors"),
        "investors_normalized": all_norm.where(all_norm.notna(), lead_norm),
        "source_category": raw["source_category"],
        "description": raw["description"],
        "name_prefix": name_norm.map(lambda n: Normalizer.name_prefix(n, prefix_len)),
    })
    matcher = NotableMatcher(cfg.notable_investors)
    nd["notable_investors"] = [("; ".join(matcher.match([i, li])) or None) if matcher else None
                               for i, li in zip(nd["investors"], nd["lead_investors"])]

    statuses = source_cfg.get("include_statuses")
    keep_undisclosed = bool(source_cfg.get("keep_undisclosed_amounts", False))
    excluded_status = (~nd["deal_status"].isin(statuses)) if statuses else pd.Series(False, index=nd.index)

    # Ingest filter: first failing check is the recorded reason.
    reason = pd.Series(None, index=nd.index, dtype="object")
    checks = [
        ("missing_name", nd["company_name_normalized"].isna()),
        ("excluded_status", excluded_status),
        ("missing_amount", nd["amount_usd"].isna() & (not keep_undisclosed)),
        ("missing_date", nd["match_date"].isna()),
        ("out_of_scope_company", _out_of_scope_company(nd, cfg, norm)),
        ("before_scope_date", nd["match_date"] < pd.Timestamp(cfg.scope["min_date"]) if cfg.scope.get("min_date")
         else pd.Series(False, index=nd.index)),
        ("below_threshold", nd["amount_usd"].notna() & (nd["amount_usd"] < cfg.min_amount_usd)
                            & nd["notable_investors"].isna()),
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
    cfg.parquet_dir.mkdir(parents=True, exist_ok=True)

    raw_parts, norm_parts, log_rows = [], [], []
    sources = list(cfg.sources)
    for i, source in enumerate(sources):
        scfg = cfg.sources[source]
        required = required_fields_for(cfg.column_map, scfg)
        files = find_source_files(cfg, source)
        if not files:
            raise FileNotFoundError(
                f"No input files for '{source}' matching '{scfg['files'][cfg.data_source]}' in {cfg.data_dir}")
        progress(0.05 + 0.25 * i / len(sources), f"Reading {source} ({len(files)} file(s))")

        mapped, skipped = [], {}
        for p in files:
            df, n_skipped = skip_unwanted_rows(read_source_file(p, scfg), scfg)
            skipped[p.name] = n_skipped
            mapped.append(map_and_cast(df, source, scfg, required, p.name))
        raw = pd.concat(mapped, ignore_index=True)
        raw["source_row_id"] = assign_source_row_ids(raw, source, norm)
        raw["ingested_at"] = run_at
        raw = raw.drop(columns=["_id_value", "_amount_text"])

        bad = raw[raw["encoding_issue"]]
        if len(bad):
            log.warning("%s: %d row(s) had undecodable bytes (replaced with U+FFFD), file rows: %s%s",
                        source, len(bad), bad["source_row_number"].head(25).tolist(),
                        " ..." if len(bad) > 25 else "")

        # Parquet copy of the typed raw rows (fast reloads / ad-hoc analysis).
        raw.to_parquet(cfg.parquet_dir / f"raw_deals_{source}.parquet", index=False)

        nd = normalize_rows(raw, norm, cfg, scfg)
        work = nd.assign(source_file=raw["source_file"], encoding_issue=raw["encoding_issue"])
        for fname, grp in work.groupby("source_file"):
            counts = grp["drop_reason"].value_counts()
            log_rows.append({
                "run_id": run_id, "run_at": run_at, "source": source, "source_file": fname,
                "rows_skipped": skipped.get(fname, 0),
                "rows_read": len(grp), "rows_included": int(grp["included"].sum()),
                "dropped_below_threshold": int(counts.get("below_threshold", 0)),
                "kept_notable_investor": int((grp["included"] & grp["notable_investors"].notna()
                                              & (grp["amount_usd"] < cfg.min_amount_usd)).sum()),
                "dropped_missing_amount": int(counts.get("missing_amount", 0)),
                "dropped_missing_date": int(counts.get("missing_date", 0)),
                "dropped_missing_name": int(counts.get("missing_name", 0)),
                "dropped_excluded_status": int(counts.get("excluded_status", 0)),
                "included_undisclosed_amount": int((grp["included"] & ~grp["amount_disclosed"]).sum()),
                "rows_with_encoding_issues": int(grp["encoding_issue"].sum()),
                "rows_with_date_flag": int(grp["date_flag"].notna().sum()),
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
        log.info("ingest %s/%s: skipped=%d read=%d included=%d below=%d notable_kept=%d no_amount=%d "
                 "no_date=%d no_name=%d status=%d undisclosed_kept=%d", row["source"], row["source_file"],
                 row["rows_skipped"], row["rows_read"], row["rows_included"], row["dropped_below_threshold"],
                 row["kept_notable_investor"],
                 row["dropped_missing_amount"], row["dropped_missing_date"], row["dropped_missing_name"],
                 row["dropped_excluded_status"], row["included_undisclosed_amount"])
    return {"run_id": run_id, "files": log_rows,
            "rows_read": int(log_df["rows_read"].sum()), "rows_included": int(log_df["rows_included"].sum())}
