"""Load the YAML files in config/ into one AppConfig object.

Everything that could reasonably need tuning lives in config/*.yaml, not in code:
    settings.yaml       data_source (sample|raw), paths, $ threshold, source priority
    column_map.yaml     how each export's headers map to the common deal schema
    normalization.yaml  name suffixes, domain rules, round-type mapping, investor rules
    matching.yaml       blocking, weights, hard rules, thresholds

Pipeline functions take an AppConfig argument so tests can build one pointing at
temporary folders (see tests/conftest.py).
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from dealrecon.notable import load_notable

# src/dealrecon/config.py -> project root is two levels above src/
PROJECT_ROOT = Path(os.environ.get("DEALRECON_ROOT", Path(__file__).resolve().parents[2]))
CONFIG_DIR = PROJECT_ROOT / "config"

VALID_DATA_SOURCES = ("sample", "raw")


def load_yaml(path: Path) -> dict[str, Any]:
    """Read a YAML file into a dict (empty file -> {})."""
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _resolve(root: Path, p: str | None) -> Path | None:
    """Resolve a config path: '~' expanded, relative paths taken from the project root."""
    if p is None:
        return None
    path = Path(os.path.expanduser(str(p)))
    return path if path.is_absolute() else root / path


def deep_merge(base: dict, override: dict) -> dict:
    """Return a copy of `base` with `override` merged in recursively."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


@dataclass
class AppConfig:
    """All settings needed by the pipeline. Build with load_config()."""

    root: Path
    data_source: str
    sample_dir: Path
    raw_dir: Path
    parquet_dir: Path
    database: Path
    review_decisions: Path | None   # committed CSV export of review decisions
    min_amount_usd: float
    source_priority: list[str]
    column_map: dict[str, Any]
    normalization: dict[str, Any]
    matching: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)
    amount_verifications: Path | None = None   # committed CSV of web-verified amounts
    review_flags: Path | None = None           # committed CSV of pairs flagged for review
    notable_investors: list[dict[str, Any]] = field(default_factory=list)   # keep sub-minimum deals
    ai_prereview: Path | None = None           # committed CSV of AI pre-review recommendations
    row_overrides: Path | None = None          # committed CSV of manual row fixes (overrides_file.py)
    scope: dict[str, Any] = field(default_factory=dict)   # settings ingest.scope (out-of-scope rows)

    @property
    def data_dir(self) -> Path:
        """Folder ingested for the current data_source."""
        return self.sample_dir if self.data_source == "sample" else self.raw_dir

    @property
    def sources(self) -> dict[str, dict[str, Any]]:
        """Per-source column-map blocks, keyed by source name (block, pitchbook)."""
        return self.column_map["sources"]

    def matching_for_pass(self, match_pass: str) -> dict[str, Any]:
        """Matching config with pass_overrides[match_pass] merged in."""
        overrides = (self.matching.get("pass_overrides") or {}).get(match_pass) or {}
        return deep_merge(self.matching, overrides)


def load_config(config_dir: Path | None = None, root: Path | None = None,
                data_source: str | None = None) -> AppConfig:
    """Load config/*.yaml. Environment variables DEALRECON_DATA_SOURCE and
    DEALRECON_DB override data_source and the database path."""
    config_dir = Path(config_dir) if config_dir else CONFIG_DIR
    root = Path(root) if root else PROJECT_ROOT

    settings = load_yaml(config_dir / "settings.yaml")
    paths = settings.get("paths", {})

    ds = data_source or os.environ.get("DEALRECON_DATA_SOURCE") or settings.get("data_source", "sample")
    if ds not in VALID_DATA_SOURCES:
        raise ValueError(f"data_source must be one of {VALID_DATA_SOURCES}, got {ds!r}")

    db = os.environ.get("DEALRECON_DB") or paths.get("database", "data/reconciliation.duckdb")

    return AppConfig(
        root=root,
        data_source=ds,
        sample_dir=_resolve(root, paths.get("sample_dir", "data/sample")),
        raw_dir=_resolve(root, paths.get("raw_dir", "data/raw")),
        parquet_dir=_resolve(root, paths.get("parquet_dir", "data/parquet")),
        database=_resolve(root, db),
        review_decisions=_resolve(root, paths.get("review_decisions")),
        min_amount_usd=float(settings.get("ingest", {}).get("min_amount_usd", 1_000_000)),
        source_priority=list(settings.get("merge", {}).get("source_priority", ["pitchbook", "block"])),
        # Real exports and the synthetic sample have different headers, so each
        # data_source has its own column map (settings.yaml -> column_map_files).
        column_map=load_yaml(config_dir / (settings.get("column_map_files") or {}).get(
            ds, "column_map.yaml" if ds == "raw" else "column_map.sample.yaml")),
        normalization=load_yaml(config_dir / "normalization.yaml"),
        matching=load_yaml(config_dir / "matching.yaml"),
        amount_verifications=_resolve(root, paths.get("amount_verifications")),
        review_flags=_resolve(root, paths.get("review_flags")),
        ai_prereview=_resolve(root, paths.get("ai_prereview")),
        row_overrides=_resolve(root, paths.get("row_overrides")),
        scope=dict(settings.get("ingest", {}).get("scope") or {}),
        notable_investors=load_notable(_resolve(root, settings.get("ingest", {}).get("notable_investors"))),
    )
