"""DuckDB connection and schema.

The schema covers all three app pages, so pages 2-3 can be built without migrations.

Table lifecycle on "Run ingest + matching":
    REBUILT every run (derived from the input files + config):
        ingest_log, raw_deals, normalized_deals, match_candidates,
        deals, deal_sources, companies
    PERSISTENT (never cleared by the pipeline):
        review_log                 manual decisions -> override the algorithm on reruns
                                   (mirrored to the committed data/review_decisions.csv)
        taxonomy                   4-level GICS-style hierarchy (pages 2-3, empty for now)
        category_crosswalk         raw source label -> sub_industry_id (empty for now)
        deal_classification_history  per-deal classification over time (empty for now)

Only one process may hold the database file open for writing. Close the Streamlit
app before running scripts/run_pipeline.py against the same file (or vice versa).
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.decisions_file import OVERRIDE_COLUMNS, import_review_decisions
from dealrecon.overrides_file import load_row_overrides
from dealrecon.verifications_file import load_amount_verifications

SCHEMA_SQL = """
-- ---------------------------------------------------------------------------
-- One row per (source, file) per ingest run: counts and drop reasons.
CREATE TABLE IF NOT EXISTS ingest_log (
    run_id                  VARCHAR,
    run_at                  TIMESTAMP,
    source                  VARCHAR,
    source_file             VARCHAR,
    rows_skipped            INTEGER,     -- footer / spacer rows removed before ingest
    rows_read               INTEGER,
    rows_included           INTEGER,
    dropped_below_threshold INTEGER,
    kept_notable_investor   INTEGER,     -- below the minimum but kept (config/notable_investors.yaml)
    dropped_missing_amount  INTEGER,
    dropped_missing_date    INTEGER,
    dropped_missing_name    INTEGER,
    dropped_excluded_status INTEGER,     -- e.g. PitchBook Failed/Cancelled, Upcoming
    included_undisclosed_amount INTEGER, -- kept with amount_disclosed = false
    rows_with_encoding_issues INTEGER,   -- undecodable bytes replaced with U+FFFD
    rows_with_date_flag     INTEGER      -- expected_close_date | no_close_date
);

-- ---------------------------------------------------------------------------
-- Every ingested row, untouched except column mapping + type casting.
-- raw_record keeps ALL original columns (JSON) so nothing is lost.
CREATE TABLE IF NOT EXISTS raw_deals (
    source              VARCHAR NOT NULL,      -- block | pitchbook
    source_row_id       VARCHAR PRIMARY KEY,   -- stable id, e.g. "pitchbook:12345-67T"
    source_file         VARCHAR,
    source_row_number   INTEGER,               -- 1-based data row in the file
    company_name        VARCHAR,
    website             VARCHAR,
    round_type          VARCHAR,
    amount_usd          DOUBLE,                -- NULL = undisclosed
    amount_disclosed    BOOLEAN,
    close_date          DATE,
    announce_date       DATE,
    date_flag           VARCHAR,               -- expected_close_date | no_close_date
    lead_investors      VARCHAR,
    investors           VARCHAR,
    source_category     VARCHAR,
    source_categories   JSON,                  -- all raw category fields (taxonomy phase)
    description         VARCHAR,
    deal_status         VARCHAR,               -- PitchBook Deal Status (NULL for Block)
    encoding_issue      BOOLEAN,               -- row had undecodable bytes
    raw_record          JSON,                  -- every original column except exclude_columns
    ingested_at         TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- Common deal schema (both sources) + normalized matching keys + ingest filter.
CREATE TABLE IF NOT EXISTS normalized_deals (
    source                     VARCHAR NOT NULL,
    source_row_id              VARCHAR PRIMARY KEY,
    company_name               VARCHAR,
    company_name_normalized    VARCHAR,
    website_domain             VARCHAR,
    round_type                 VARCHAR,     -- raw label
    round_type_normalized      VARCHAR,     -- standard set (seed, series A, extension, unknown...)
    round_base                 VARCHAR,     -- underlying round for extensions (A-1 -> series A)
    is_extension               BOOLEAN,
    amount_usd                 DOUBLE,      -- NULL = undisclosed
    amount_disclosed           BOOLEAN,
    close_date                 DATE,
    announce_date              DATE,
    match_date                 DATE,        -- close_date, else announce_date
    match_year                 INTEGER,
    date_flag                  VARCHAR,
    deal_status                VARCHAR,
    lead_investors             VARCHAR,
    lead_investors_normalized  VARCHAR,     -- '|' separated
    investors                  VARCHAR,
    investors_normalized       VARCHAR,     -- all investors, else lead; used for overlap
    source_category            VARCHAR,
    description                VARCHAR,
    name_prefix                VARCHAR,     -- blocking key
    notable_investors          VARCHAR,     -- notable-list investors matched ("; "), see notable.py
    included                   BOOLEAN,     -- passed the ingest filter
    drop_reason                VARCHAR      -- missing_name | excluded_status | missing_amount | missing_date | out_of_scope_company | before_scope_date | below_threshold
);

-- ---------------------------------------------------------------------------
-- Candidate pairs from blocking, with feature scores and routing status.
-- Pair order is canonical: (source_a, source_row_id_a) < (source_b, source_row_id_b),
-- so cross-source pairs are always a = block, b = pitchbook.
CREATE TABLE IF NOT EXISTS match_candidates (
    pair_id          VARCHAR PRIMARY KEY,
    source_row_id_a  VARCHAR,
    source_row_id_b  VARCHAR,
    source_a         VARCHAR,
    source_b         VARCHAR,
    match_pass       VARCHAR,   -- within_source | cross_source
    block_keys       VARCHAR,   -- which blocking rule(s) produced the pair: domain, name_prefix, manual
    score_domain     DOUBLE,    -- NULL = not computable (missing on a side)
    score_name       DOUBLE,
    score_round      DOUBLE,
    score_date       DOUBLE,
    score_amount     DOUBLE,
    score_investors  DOUBLE,
    total_score      DOUBLE,
    date_gap_days    INTEGER,
    amount_diff_pct  DOUBLE,
    round_relation   VARCHAR,   -- same | extension | unknown | conflict
    same_company     BOOLEAN,
    algo_status      VARCHAR,   -- what the algorithm decided
    status           VARCHAR,   -- auto_merged | needs_review | rejected | confirmed (manual wins)
    decided_by       VARCHAR,   -- algorithm | manual
    reason           VARCHAR,
    auto_rule        VARCHAR,   -- auto-merges only: rule + version that made it, e.g. broad-v1
    review_flag      VARCHAR,   -- data/review_flags.csv label, e.g. "flagged by lookup"
    review_flag_url  VARCHAR,
    review_flag_note VARCHAR,
    scored_at        TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- Every manual decision. Keyed by the two source_row_ids (not pair_id or deal_id)
-- so decisions survive reruns. The latest decision per pair wins.
CREATE SEQUENCE IF NOT EXISTS review_log_seq START 1;
CREATE TABLE IF NOT EXISTS review_log (
    review_id        BIGINT DEFAULT nextval('review_log_seq') PRIMARY KEY,
    source_row_id_a  VARCHAR NOT NULL,
    source_row_id_b  VARCHAR NOT NULL,
    decision         VARCHAR NOT NULL,   -- confirmed | rejected | skipped
    note             VARCHAR,
    reviewer         VARCHAR,
    algo_status      VARCHAR,            -- what the algorithm had said, for auditing
    total_score      DOUBLE,
    decided_at       TIMESTAMP NOT NULL,
    date_from_row    VARCHAR,            -- confirmed only: keep this row's date for the merged deal
    round_from_row   VARCHAR,            -- confirmed only: keep this row's round
    round_typed      VARCHAR,            -- confirmed only: round label typed by the reviewer
    -- per-row corrections (confirmed or rejected), stored as text: amount in USD, ISO date
    a_amount_usd VARCHAR, a_date VARCHAR, a_round VARCHAR, a_source_url VARCHAR,
    b_amount_usd VARCHAR, b_date VARCHAR, b_round VARCHAR, b_source_url VARCHAR
);

-- ---------------------------------------------------------------------------
-- Web-verified amounts. PERSISTENT; reloaded from data/amount_verifications.csv
-- on every open (see verifications_file.py). Original source amounts are never changed.
CREATE TABLE IF NOT EXISTS amount_verifications (
    source_row_id        VARCHAR NOT NULL,   -- any source row of the deal
    verified_amount_usd  DOUBLE,
    source_url           VARCHAR,
    source_name          VARCHAR,
    confidence           VARCHAR NOT NULL,   -- high | medium | low | not_found
    reason               VARCHAR,            -- amount_conflict | undisclosed
    verified_at          TIMESTAMP NOT NULL,
    note                 VARCHAR
);

-- ---------------------------------------------------------------------------
-- Manual row overrides. PERSISTENT; reloaded from data/row_overrides.csv on every open
-- (see overrides_file.py). Original source values are never changed.
CREATE TABLE IF NOT EXISTS row_overrides (
    source_row_id  VARCHAR NOT NULL,
    field          VARCHAR NOT NULL,   -- amount_usd | company_name | exclude
    value          VARCHAR,
    source_url     VARCHAR,
    note           VARCHAR,
    set_at         TIMESTAMP NOT NULL
);

-- ---------------------------------------------------------------------------
-- Master companies (one per cluster of deals).
CREATE TABLE IF NOT EXISTS companies (
    company_id               VARCHAR PRIMARY KEY,
    canonical_name           VARCHAR,
    company_name_normalized  VARCHAR,
    website_domain           VARCHAR,
    n_deals                  INTEGER,
    first_deal_date          DATE,
    last_deal_date           DATE,
    total_raised_usd         DOUBLE,
    primary_sub_industry_id  VARCHAR,     -- null for now (page 3 roadmap)
    secondary_tags           VARCHAR[]    -- null for now
);

-- ---------------------------------------------------------------------------
-- Master deals (one per cluster of source rows).
CREATE TABLE IF NOT EXISTS deals (
    deal_id                  VARCHAR PRIMARY KEY,   -- stable across reruns
    company_id               VARCHAR,
    company_name             VARCHAR,
    round_type               VARCHAR,     -- normalized label
    is_extension             BOOLEAN,
    amount_usd               DOUBLE,      -- NULL = undisclosed in every source
    amount_disclosed         BOOLEAN,
    amount_source            VARCHAR,     -- manual | verified | ai_correction | pitchbook | block
    amount_from              VARCHAR,     -- the same in words for the Master list ("verified: TechCrunch")
    close_date               DATE,
    date_source              VARCHAR,     -- pitchbook | block | block_announced | pitchbook_announced | manual_<src> | ai_<src>
    date_from                VARCHAR,     -- in words ("manual", "PitchBook close date", ...)
    round_from               VARCHAR,     -- in words ("manual", "AI correction", "PitchBook", "The Block")
    deal_type                VARCHAR,     -- VC round | token sale | commitment | grant | crowdfunding
    date_diff_days           INTEGER,     -- max - min date across the deal's source rows
    amount_diff_pct          DOUBLE,      -- (max - min) / max across source rows
    amount_conflict          BOOLEAN,     -- source amounts differ by more than amount_conflict_pct
    verified_amount_usd      DOUBLE,      -- latest web verification (amount_verifications)
    verification_confidence  VARCHAR,     -- high | medium | low | not_found
    verification_url         VARCHAR,
    verification_source      VARCHAR,
    lead_investors           VARCHAR,
    investors                VARCHAR,
    source_categories        VARCHAR,     -- every source's own category, unmerged: "block: X | pitchbook: Y"
    source_coverage          VARCHAR,     -- block | pitchbook | block+pitchbook
    n_source_rows            INTEGER,
    primary_sub_industry_id  VARCHAR,     -- null for now
    secondary_tags           VARCHAR[]    -- null for now
);

-- ---------------------------------------------------------------------------
-- Links each deal to its source rows, keeping each source's own values so
-- discrepancies stay visible.
CREATE TABLE IF NOT EXISTS deal_sources (
    deal_id          VARCHAR,
    source           VARCHAR,
    source_row_id    VARCHAR,
    company_name     VARCHAR,
    round_type       VARCHAR,     -- raw label as given by the source
    round_type_normalized VARCHAR,
    amount_usd       DOUBLE,
    close_date       DATE,
    announce_date    DATE,
    lead_investors   VARCHAR,
    investors        VARCHAR,
    source_category  VARCHAR,     -- raw category label (feeds category_crosswalk later)
    is_primary       BOOLEAN,     -- the row whose values were used for the deal
    PRIMARY KEY (deal_id, source_row_id)
);

-- Rows of deals that a correction put below the ingest floor ($1M) with no notable
-- investor: out of the deals and the master list (export: Excluded sheet). Rebuilt with the deals.
CREATE TABLE IF NOT EXISTS floor_excluded (
    source_row_id    VARCHAR,
    deal_id          VARCHAR,
    amount_usd       DOUBLE,      -- the deal's corrected amount
    amount_from      VARCHAR
);

-- ---------------------------------------------------------------------------
-- Pages 2-3 (roadmap). Created now, left empty.
-- 4-level GICS-style hierarchy, one row per sub-industry (flat for easy sunbursts).
CREATE TABLE IF NOT EXISTS taxonomy (
    sub_industry_id     VARCHAR PRIMARY KEY,
    sub_industry        VARCHAR,
    industry_id         VARCHAR,
    industry            VARCHAR,
    industry_group_id   VARCHAR,
    industry_group      VARCHAR,
    sector_id           VARCHAR,
    sector              VARCHAR,
    definition          VARCHAR,
    created_at          TIMESTAMP
);

-- Raw source category label -> sub-industry.
CREATE TABLE IF NOT EXISTS category_crosswalk (
    source           VARCHAR,
    raw_label        VARCHAR,
    sub_industry_id  VARCHAR,
    confidence       DOUBLE,
    mapped_by        VARCHAR,     -- manual | rule | model
    mapped_at        TIMESTAMP,
    note             VARCHAR,
    PRIMARY KEY (source, raw_label)
);

-- Classification history per deal (company explorer shows changes over time).
CREATE TABLE IF NOT EXISTS deal_classification_history (
    deal_id                  VARCHAR,
    primary_sub_industry_id  VARCHAR,
    secondary_tags           VARCHAR[],
    method                   VARCHAR,
    classified_at            TIMESTAMP,
    note                     VARCHAR
);
"""

# Tables the pipeline clears and rebuilds on each run.
REBUILT_TABLES = ["ingest_log", "raw_deals", "normalized_deals", "match_candidates",
                  "deals", "deal_sources", "companies"]

# Bump when a REBUILT table's columns change: on open, an older database has its
# rebuilt tables dropped and recreated (they are regenerated by the next pipeline run).
# Persistent tables (review_log, taxonomy...) are never touched by this.
SCHEMA_VERSION = 7


def connect(cfg: AppConfig, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open the database (creating folder, file and schema if needed)."""
    db_path = Path(cfg.database)
    if read_only and not db_path.exists():
        read_only = False  # first run: must create the file
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path), read_only=read_only)
    if not read_only:
        init_schema(con, cfg)
    return con


@contextlib.contextmanager
def connection(cfg: AppConfig, read_only: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
    """`with connection(cfg) as con:` -- always closes the file handle."""
    con = connect(cfg, read_only=read_only)
    try:
        yield con
    finally:
        con.close()


def init_schema(con: duckdb.DuckDBPyConnection, cfg: AppConfig | None = None) -> None:
    """Create all tables if missing, then load any decisions from the committed
    data/review_decisions.csv that review_log doesn't have yet (see decisions_file.py)."""
    con.execute("CREATE TABLE IF NOT EXISTS schema_meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    row = con.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()
    if row is None or int(row[0]) != SCHEMA_VERSION:
        for table in REBUILT_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        con.execute("INSERT OR REPLACE INTO schema_meta VALUES ('version', ?)", [str(SCHEMA_VERSION)])
    con.execute(SCHEMA_SQL)
    # review_log is persistent, so new columns are added in place (never dropped).
    for col in OVERRIDE_COLUMNS:
        con.execute(f"ALTER TABLE review_log ADD COLUMN IF NOT EXISTS {col} VARCHAR")
    for col in ("amount_from", "date_from", "round_from", "deal_type"):   # deals is rebuilt; columns added in place
        con.execute(f"ALTER TABLE deals ADD COLUMN IF NOT EXISTS {col} VARCHAR")
    if cfg is not None:
        import_review_decisions(con, cfg.review_decisions)
        load_amount_verifications(con, cfg.amount_verifications)
        load_row_overrides(con, cfg.row_overrides)


def replace_table(con: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> None:
    """Delete all rows of `table` and insert `df` (matching columns by name)."""
    con.execute(f"DELETE FROM {table}")
    if df is None or df.empty:
        return
    con.register("_replace_df", df)
    con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM _replace_df")
    con.unregister("_replace_df")


def table_exists_and_filled(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    try:
        return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > 0
    except duckdb.Error:
        return False
