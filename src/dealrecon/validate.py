"""Check an export file against config/column_map.yaml BEFORE ingesting it.

Reports:
  * mapped columns missing from the file (required -> error, optional -> warning)
  * columns in the file that are neither mapped nor listed in ignore_columns
  * parse rates on a sample of rows: amounts, dates, websites -> domain
  * raw round labels that fall through to "other" (add rules in normalization.yaml)

Command line: python scripts/validate_source.py [--data-source raw] [--source block] [--file PATH]
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.ingest import COMMON_FIELDS, find_source_files, mapped_headers, read_source_file
from dealrecon.normalize import Normalizer, is_blank, join_columns, parse_amount, parse_dates


@dataclass
class ValidationReport:
    source: str
    file: str
    rows_checked: int = 0
    headers: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)   # "field -> 'Header'"
    missing_optional: list[str] = field(default_factory=list)
    unmapped_columns: list[str] = field(default_factory=list)
    parse_stats: dict[str, str] = field(default_factory=dict)
    unmatched_round_labels: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing_required and not self.errors

    def to_text(self) -> str:
        lines = [f"== {self.source}: {self.file}  ({'OK' if self.ok else 'PROBLEMS FOUND'})",
                 f"   rows checked: {self.rows_checked}, columns in file: {len(self.headers)}"]
        for e in self.errors:
            lines.append(f"   ERROR   {e}")
        for m in self.missing_required:
            lines.append(f"   ERROR   required column missing: {m}")
        for m in self.missing_optional:
            lines.append(f"   WARNING optional column missing (field will be blank): {m}")
        if self.unmapped_columns:
            lines.append("   INFO    unmapped columns (map them or add to ignore_columns):")
            lines.extend(f"             - {c}" for c in self.unmapped_columns)
        for k, v in self.parse_stats.items():
            lines.append(f"   PARSE   {k}: {v}")
        if self.unmatched_round_labels:
            lines.append("   INFO    round labels mapped to 'other' (consider rules in normalization.yaml):")
            lines.extend(f"             - {c}" for c in self.unmatched_round_labels[:25])
        return "\n".join(lines)


def _rate(ok: int, total: int) -> str:
    return f"{ok}/{total} ({(100 * ok / total) if total else 0:.0f}%)"


def validate_file(path: Path, source: str, cfg: AppConfig, sample_rows: int = 5000) -> ValidationReport:
    scfg = cfg.sources[source]
    report = ValidationReport(source=source, file=str(path))
    try:
        df = read_source_file(path, scfg, nrows=sample_rows)
    except Exception as exc:  # unreadable file, bad encoding, wrong sheet...
        report.errors.append(f"could not read file: {exc}")
        return report

    report.rows_checked = len(df)
    report.headers = list(df.columns)
    required = set(cfg.column_map.get("required_fields", []))
    used: set[str] = set()

    for fld in COMMON_FIELDS:
        headers = mapped_headers(scfg["columns"].get(fld))
        if not headers and fld in required:
            report.missing_required.append(f"{fld} -> (not mapped)")
        for h in headers:
            used.add(h)
            if h not in df.columns:
                (report.missing_required if fld in required else report.missing_optional).append(f"{fld} -> '{h}'")
    if scfg.get("id_column"):
        used.add(scfg["id_column"])
        if scfg["id_column"] not in df.columns:
            report.missing_optional.append(f"id_column -> '{scfg['id_column']}' (hash ids will be used)")

    ignored = set(scfg.get("ignore_columns") or [])
    report.unmapped_columns = [c for c in df.columns if c not in used and c not in ignored]

    # Parse checks on whatever is present.
    def col(fld: str) -> pd.Series | None:
        hs = [h for h in mapped_headers(scfg["columns"].get(fld)) if h in df.columns]
        if not hs:
            return None
        return df[hs[0]] if len(hs) == 1 else join_columns(df, hs)

    norm = Normalizer(cfg.normalization)
    amt = col("amount")
    if amt is not None:
        present = amt[~amt.map(is_blank)]
        parsed = present.map(lambda v: parse_amount(v, float(scfg.get("amount_multiplier", 1) or 1)))
        report.parse_stats["amount parsed"] = _rate(int(parsed.notna().sum()), len(present))
        if parsed.notna().any():
            report.parse_stats["amount median (USD)"] = f"{parsed.median():,.0f}  <- sanity-check amount_multiplier"
    for fld in ("close_date", "announce_date"):
        s = col(fld)
        if s is not None:
            present = s[~s.map(is_blank)]
            parsed = parse_dates(present, scfg.get("date_format"))
            report.parse_stats[f"{fld} parsed"] = _rate(int(parsed.notna().sum()), len(present))
            if parsed.notna().any():
                report.parse_stats[f"{fld} range"] = f"{parsed.min().date()} .. {parsed.max().date()}"
    web = col("website")
    if web is not None:
        present = web[~web.map(is_blank)]
        report.parse_stats["website -> domain"] = _rate(int(present.map(norm.domain).notna().sum()), len(present))
    rnd = col("round_type")
    if rnd is not None:
        labels = rnd[~rnd.map(is_blank)].astype(str)
        other = labels[labels.map(lambda v: norm.round_type(v).normalized == norm.default_label)]
        report.unmatched_round_labels = list(other.value_counts().index)
    return report


def validate_all(cfg: AppConfig, source: str | None = None) -> list[ValidationReport]:
    """Validate every file for the active data_source (optionally one source only)."""
    reports = []
    for src in ([source] if source else list(cfg.sources)):
        files = find_source_files(cfg, src)
        if not files:
            r = ValidationReport(source=src, file=f"{cfg.data_dir / cfg.sources[src]['files'][cfg.data_source]}")
            r.errors.append("no file found matching the pattern in column_map.yaml")
            reports.append(r)
        for path in files:
            reports.append(validate_file(path, src, cfg))
    return reports
