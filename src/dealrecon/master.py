"""Master list: one row per deal, three column groups side by side.

    Consolidation   the reconciled deal (deals table): company, date, round, amount, category,
                    status
    PitchBook       the PitchBook row's ORIGINAL values (raw_deals, never edited)
    The Block       the Block row's ORIGINAL values (raw_deals, never edited)

Default columns per group: Company, Date, Round, Amount ($M), Category (+ Consolidation Status
and Deal type -- VC round / token sale / commitment / grant / crowdfunding -- + "PitchBook rows
merged" and "Block rows merged"). Every other original column of each source (raw_deals.raw_record) is an
optional column, and so are the Consolidation "Amount from" / "Date from" / "Round from" (where
each consolidated value came from), Sources, Deal ID and Company ID. groups["export"] = every column, in
group order: the CSV export.

A source Round is the source's own label; a label the ingest reads as blank for matching
(e.g. The Block's "Unknown") is still shown as written.

Status (Consolidation):
    unreviewed possible duplicate  a row of the deal is in a pair still waiting for review
    reviewed                       a row of the deal is in a pair a reviewer (or the review
                                   rules) decided -- Match or Not a match
    auto-merged                    several source rows merged by the algorithm, no review
    unique                         no merge (any possible duplicates were rejected)

* A deal found in only one source has the other source's group blank.
* Several rows of one source merged into the deal (within-source duplicates): that
  source's group shows its EARLIEST row (by date, then row id), and
  "<source> rows merged" gives the count.
* Pairs still waiting for review are not merged, so they stay separate rows until decided.
* Source category per group = the column map's master_category for that source
  (real data: PitchBook "Primary PitchBook Industry Code", Block "Subcategory");
  every other raw column (incl. master_extra_categories) is an optional column.
* Consolidation category = the two source categories when they match exactly
  (ignoring case and surrounding spaces), else blank -- the taxonomy fills it later.

Only the Consolidation group ever changes (merge rules, verified / manual amounts,
review decisions and their date / round overrides). Source values come straight
from raw_deals.
"""

from __future__ import annotations

import json
from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig

GROUPS = {"consolidation": "Consolidation", "pitchbook": "PitchBook", "block": "The Block"}
FIELDS = ["Company", "Date", "Round", "Amount ($M)", "Category"]
STATUSES = ["reviewed", "auto-merged", "unreviewed possible duplicate", "unique"]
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


def _headers(spec: Any) -> list[str]:
    if spec is None:
        return []
    return [str(s) for s in spec] if isinstance(spec, list) else [str(spec)]


def _shown_headers(cfg: AppConfig, source: str) -> set[str]:
    """Raw headers already shown as one of the group's default fields (not repeated as
    optional raw columns)."""
    s = cfg.sources.get(source) or {}
    c = s.get("columns") or {}
    out = set(_headers(c.get("company_name")) + _headers(c.get("amount")))
    out |= set(_headers(c.get("close_date") if source == "pitchbook" else
                        (c.get("close_date") or c.get("announce_date"))))
    if len(_headers(c.get("round_type"))) == 1:
        out |= set(_headers(c.get("round_type")))
    main, _ = _cat_columns(cfg, source)
    if main:
        out.add(main)
    return out


def master_list(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> tuple[pd.DataFrame, dict[str, list[str]]]:
    """(master DataFrame, column groups). Groups: 'default' (the 3 x 5 layout plus Block
    rows merged + Status), "optional" (every other raw column, ids, where values came from),
    "export" (all of them, in group order)."""
    sources = ["pitchbook", "block"]
    cats = {s: _cat_columns(cfg, s) for s in sources}

    def cat_expr(column: str | None) -> str:
        if not column:
            return "NULL"
        return f"nullif(trim(json_extract_string(r.source_categories, '{_json_path(column)}')), '')"

    def round_expr(s: str) -> str:
        heads = _headers(((cfg.sources.get(s) or {}).get("columns") or {}).get("round_type"))
        if len(heads) != 1:
            return "r.round_type"
        return f"coalesce(r.round_type, nullif(trim(json_extract_string(r.raw_record, '{_json_path(heads[0])}')), ''))"

    per_source = []
    for s in sources:
        main, _ = cats[s]
        # PitchBook's date is its Deal Date (close); The Block's "Deal Date" is an announce date.
        date = "r.close_date" if s == "pitchbook" else "coalesce(r.close_date, r.announce_date)"
        per_source.append(f"""
            {s} AS (
                SELECT ds.deal_id, r.source_row_id, r.company_name, r.amount_usd, {round_expr(s)} AS round_type,
                       {date} AS date, r.announce_date, {cat_expr(main)} AS category, r.raw_record,
                       count(*) OVER (PARTITION BY ds.deal_id) AS n_rows,
                       row_number() OVER (PARTITION BY ds.deal_id
                                          ORDER BY coalesce(r.close_date, r.announce_date) NULLS LAST,
                                                   r.source_row_id) AS rn
                FROM deal_sources ds JOIN raw_deals r ON r.source_row_id = ds.source_row_id
                WHERE ds.source = '{s}'
            )""")

    select = [
        f'd.company_name AS "{col("consolidation", "Company")}"',
        f'd.close_date AS "{col("consolidation", "Date")}"',
        f'd.round_type AS "{col("consolidation", "Round")}"',
        f'd.amount_usd / 1e6 AS "{col("consolidation", "Amount ($M)")}"',
        f'''CASE WHEN lower(pitchbook.category) = lower(block.category) THEN pitchbook.category END
            AS "{col("consolidation", "Category")}"''',
        f'''CASE WHEN st.pending THEN 'unreviewed possible duplicate' WHEN st.reviewed THEN 'reviewed'
                 WHEN d.n_source_rows > 1 THEN 'auto-merged' ELSE 'unique' END
            AS "{col("consolidation", "Status")}"''',
    ]
    for s in sources:
        select += [
            f'{s}.company_name AS "{col(s, "Company")}"',
            f'{s}.date AS "{col(s, "Date")}"',
            f'{s}.round_type AS "{col(s, "Round")}"',
            f'{s}.amount_usd / 1e6 AS "{col(s, "Amount ($M)")}"',
            f'{s}.category AS "{col(s, "Category")}"',
        ]
    block_rows = col("block", "Block rows merged")
    pb_rows = col("pitchbook", "PitchBook rows merged")
    select.insert(6, f'd.deal_type AS "{col("consolidation", "Deal type")}"')
    select.append(f'pitchbook.n_rows AS "{pb_rows}"')
    select.append(f'block.n_rows AS "{block_rows}"')
    default = [c.rsplit(' AS "', 1)[1].rstrip('"') for c in select]

    # optional columns
    opt_select = [
        f'd.amount_from AS "{col("consolidation", "Amount from")}"',
        f'd.date_from AS "{col("consolidation", "Date from")}"',
        f'd.round_from AS "{col("consolidation", "Round from")}"',
        f'd.source_coverage AS "{col("consolidation", "Sources")}"',
        f'd.deal_id AS "{col("consolidation", "Deal ID")}"',
        f'd.company_id AS "{col("consolidation", "Company ID")}"',
        f'pitchbook.source_row_id AS "{col("pitchbook", "Row ID")}"',
        f'block.source_row_id AS "{col("block", "Row ID")}"',
    ]
    optional = [c.rsplit(' AS "', 1)[1].rstrip('"') for c in opt_select]

    status_cte = """
        pair_rows AS (
            SELECT source_row_id_a AS rid, status, decided_by FROM match_candidates
            UNION ALL SELECT source_row_id_b, status, decided_by FROM match_candidates
        ),
        st AS (
            SELECT ds.deal_id, coalesce(bool_or(p.status = 'needs_review'), false) AS pending,
                   coalesce(bool_or(p.decided_by = 'manual'), false) AS reviewed
            FROM deal_sources ds LEFT JOIN pair_rows p ON p.rid = ds.source_row_id
            GROUP BY ds.deal_id
        )"""
    raw_select = ", pitchbook.raw_record AS _raw_pitchbook, block.raw_record AS _raw_block"
    sql = f"""
        WITH {",".join(per_source)}, {status_cte}
        SELECT {", ".join(select + opt_select)} {raw_select}
        FROM deals d
        LEFT JOIN st ON st.deal_id = d.deal_id
        LEFT JOIN pitchbook ON pitchbook.deal_id = d.deal_id AND pitchbook.rn = 1
        LEFT JOIN block     ON block.deal_id = d.deal_id AND block.rn = 1
        ORDER BY d.close_date DESC NULLS LAST, d.company_name, d.deal_id
    """
    df = con.execute(sql).df()
    # PitchBook's round is built from several export columns ("Series A / Series A / Early Stage VC"):
    # show each label once ("Series A / Early Stage VC")
    pbr = col("pitchbook", "Round")
    df[pbr] = [" / ".join(dict.fromkeys(x.strip() for x in v.split(" / "))) if isinstance(v, str) else v
               for v in df[pbr]]

    # every other original column of each source, from raw_record (the export's own text)
    taken = set(df.columns)
    for s in sources:
        raw = df.pop(f"_raw_{s}")
        recs = [json.loads(x) if isinstance(x, str) and x else {} for x in raw]
        rdf = pd.DataFrame.from_records(recs, index=df.index) if recs else pd.DataFrame(index=df.index)
        skip = _shown_headers(cfg, s)
        new = {}
        for h in rdf.columns:
            if h in skip:
                continue
            label = col(s, f"{h} field" if h in FIELDS or col(s, h) in taken else h)
            if label in taken or label in new:
                continue
            v = rdf[h]
            new[label] = v.where(v.notna() & (v.astype(str).str.strip() != ""), None)
            optional.append(label)
        if new:
            df = pd.concat([df, pd.DataFrame(new, index=df.index)], axis=1)
            taken |= set(new)

    order = list(GROUPS)
    every = default + optional
    export = sorted(every, key=lambda c: (order.index(group_of(c)), every.index(c)))
    return df, {"default": default, "optional": optional, "export": export}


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
    """CSV of the given columns, group-prefixed headers ("PitchBook: Company"). The full
    export passes groups["export"]: every column, Consolidation | PitchBook | The Block."""
    return df[columns].to_csv(index=False).encode("utf-8")


def summary(df: pd.DataFrame) -> dict[str, Any]:
    has_pb = df[col("pitchbook", "Company")].notna()
    has_b = df[col("block", "Company")].notna()
    return {"deals": len(df), "both": int((has_pb & has_b).sum()), "pitchbook_only": int((has_pb & ~has_b).sum()),
            "block_only": int((~has_pb & has_b).sum()),
            "category_filled": int(df[col("consolidation", "Category")].notna().sum()),
            "block_dupes": int((df[col("block", "Block rows merged")].fillna(0) > 1).sum()),
            "status": {s: int((df[col("consolidation", "Status")] == s).sum()) for s in STATUSES}}
