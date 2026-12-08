"""Master list: one row per deal, three column groups side by side.

    Consolidation   the reconciled deal (deals table): company, amount, round, date, category
    PitchBook       the PitchBook row's ORIGINAL values (raw_deals, never edited)
    The Block       the Block row's ORIGINAL values (raw_deals, never edited)

* A deal found in only one source has the other source's group blank.
* Several rows of one source merged into the deal (within-source duplicates): that
  source's group shows its EARLIEST row (by date, then row id), and
  "<source> rows merged" gives the count.
* Pairs still waiting for review are not merged, so they stay separate rows until decided.
* Source category per group = the column map's master_category for that source
  (real data: PitchBook "Primary PitchBook Industry Code", Block "Subcategory");
  master_extra_categories are offered as optional columns.
* Consolidation category = the two source categories when they match exactly
  (ignoring case and surrounding spaces), else blank -- the taxonomy fills it later.

Only the Consolidation group ever changes (merge rules, verified / manual amounts,
review decisions and their date / round overrides). Source values come straight
from raw_deals.
"""

from __future__ import annotations

from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig

GROUPS = {"consolidation": "Consolidation", "pitchbook": "PitchBook", "block": "The Block"}
FIELDS = ["Company", "Amount ($M)", "Round", "Date", "Category"]
SEP = ": "


def col(group: str, field: str) -> str:
    """Flat column name, e.g. col('pitchbook', 'Company') -> 'PitchBook: Company'."""
    return f"{GROUPS[group]}{SEP}{field}"


def _cat_columns(cfg: AppConfig, source: str) -> tuple[str | None, list[str]]:
    s = cfg.sources.get(source) or {}
    main = s.get("master_category") or (s.get("columns") or {}).get("source_category")
    return main, [c for c in (s.get("master_extra_categories") or []) if c != main]


def _json_path(column: str) -> str:
    return '$."' + column.replace('"', '\\"') + '"'


def master_list(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> tuple[pd.DataFrame, dict[str, list[str]]]:
    """(master DataFrame, column groups). Groups: 'default' (the 3 x 5 layout plus Block
    rows merged), 'optional' (raw category extras, ids, rule sources)."""
    sources = ["pitchbook", "block"]
    cats = {s: _cat_columns(cfg, s) for s in sources}

    def cat_expr(column: str | None) -> str:
        if not column:
            return "NULL"
        return f"nullif(trim(json_extract_string(r.source_categories, '{_json_path(column)}')), '')"

    per_source = []
    for s in sources:
        main, extra = cats[s]
        extras = "".join(f", {cat_expr(c)} AS \"x_{i}\"" for i, c in enumerate(extra))
        # PitchBook's date is its Deal Date (close); The Block's "Deal Date" is an announce date.
        date = "r.close_date" if s == "pitchbook" else "coalesce(r.close_date, r.announce_date)"
        per_source.append(f"""
            {s} AS (
                SELECT ds.deal_id, r.source_row_id, r.company_name, r.amount_usd, r.round_type,
                       {date} AS date, r.announce_date, {cat_expr(main)} AS category {extras},
                       count(*) OVER (PARTITION BY ds.deal_id) AS n_rows,
                       row_number() OVER (PARTITION BY ds.deal_id
                                          ORDER BY coalesce(r.close_date, r.announce_date) NULLS LAST,
                                                   r.source_row_id) AS rn
                FROM deal_sources ds JOIN raw_deals r ON r.source_row_id = ds.source_row_id
                WHERE ds.source = '{s}'
            )""")

    select = [
        f'd.company_name AS "{col("consolidation", "Company")}"',
        f'd.amount_usd / 1e6 AS "{col("consolidation", "Amount ($M)")}"',
        f'd.round_type AS "{col("consolidation", "Round")}"',
        f'd.close_date AS "{col("consolidation", "Date")}"',
        f'''CASE WHEN lower(pitchbook.category) = lower(block.category) THEN pitchbook.category END
            AS "{col("consolidation", "Category")}"''',
    ]
    optional = []
    for s in sources:
        select += [
            f'{s}.company_name AS "{col(s, "Company")}"',
            f'{s}.amount_usd / 1e6 AS "{col(s, "Amount ($M)")}"',
            f'{s}.round_type AS "{col(s, "Round")}"',
            f'{s}.date AS "{col(s, "Date")}"',
            f'{s}.category AS "{col(s, "Category")}"',
        ]
    block_rows = col("block", "Block rows merged")
    pb_rows = col("pitchbook", "PitchBook rows merged")
    select.append(f'block.n_rows AS "{block_rows}"')
    default = [c.rsplit(' AS "', 1)[1].rstrip('"') for c in select]

    # optional columns
    opt_select = [f'pitchbook.n_rows AS "{pb_rows}"',
                  f'pitchbook.announce_date AS "{col("pitchbook", "Announced date")}"']
    for s in sources:
        for i, c in enumerate(cats[s][1]):
            label = f"{c} field" if c in FIELDS else c   # e.g. Block "Category" vs the group's Category
            opt_select.append(f'{s}."x_{i}" AS "{col(s, label)}"')
    opt_select += [
        f'd.amount_source AS "{col("consolidation", "Amount from")}"',
        f'd.date_source AS "{col("consolidation", "Date from")}"',
        f'd.source_coverage AS "{col("consolidation", "Sources")}"',
        f'd.deal_id AS "{col("consolidation", "Deal ID")}"',
        f'pitchbook.source_row_id AS "{col("pitchbook", "Row ID")}"',
        f'block.source_row_id AS "{col("block", "Row ID")}"',
    ]
    optional = [c.rsplit(' AS "', 1)[1].rstrip('"') for c in opt_select]

    sql = f"""
        WITH {",".join(per_source)}
        SELECT {", ".join(select + opt_select)}
        FROM deals d
        LEFT JOIN pitchbook ON pitchbook.deal_id = d.deal_id AND pitchbook.rn = 1
        LEFT JOIN block     ON block.deal_id = d.deal_id AND block.rn = 1
        ORDER BY d.close_date DESC NULLS LAST, d.company_name, d.deal_id
    """
    df = con.execute(sql).df()
    return df, {"default": default, "optional": optional}


def group_of(column: str) -> str:
    """'consolidation' | 'pitchbook' | 'block' for a master-list column name."""
    label = column.split(SEP, 1)[0]
    return next(k for k, v in GROUPS.items() if v == label)


def filter_master(df: pd.DataFrame, search: str | None = None, coverage: str | None = None,
                  category: str | None = None, years: tuple[int, int] | None = None,
                  rounds: list[str] | None = None) -> pd.DataFrame:
    """Search (company name in any group, case-insensitive), coverage
    ('Both' | 'PitchBook only' | 'The Block only'), consolidated category
    ('Filled' | 'Blank'), consolidation year range and rounds."""
    out = df
    if search:
        s = search.strip().lower()
        hit = pd.Series(False, index=out.index)
        for g in GROUPS:
            hit |= out[col(g, "Company")].fillna("").str.lower().str.contains(s, regex=False)
        out = out[hit]
    has_pb = out[col("pitchbook", "Company")].notna()
    has_b = out[col("block", "Company")].notna()
    if coverage == "Both":
        out = out[has_pb & has_b]
    elif coverage == "PitchBook only":
        out = out[has_pb & ~has_b]
    elif coverage == "The Block only":
        out = out[~has_pb & has_b]
    cat = col("consolidation", "Category")
    if category == "Filled":
        out = out[out[cat].notna()]
    elif category == "Blank":
        out = out[out[cat].isna()]
    if years:
        y = pd.to_datetime(out[col("consolidation", "Date")]).dt.year
        out = out[(y >= years[0]) & (y <= years[1])]
    if rounds:
        out = out[out[col("consolidation", "Round")].isin(rounds)]
    return out


def export_csv(df: pd.DataFrame, columns: list[str]) -> bytes:
    """CSV of the given columns, group-prefixed headers ("PitchBook: Company")."""
    return df[columns].to_csv(index=False).encode("utf-8")


def summary(df: pd.DataFrame) -> dict[str, Any]:
    has_pb = df[col("pitchbook", "Company")].notna()
    has_b = df[col("block", "Company")].notna()
    return {"deals": len(df), "both": int((has_pb & has_b).sum()), "pitchbook_only": int((has_pb & ~has_b).sum()),
            "block_only": int((~has_pb & has_b).sum()),
            "category_filled": int(df[col("consolidation", "Category")].notna().sum()),
            "block_dupes": int((df[col("block", "Block rows merged")].fillna(0) > 1).sum())}
