# Raptor Digital: Digital-Asset Deal Reconciliation

A private internal app that merges two large crypto / digital-asset deal datasets, **The Block** and
**PitchBook** (about 10 years of deals), into one clean master database of **deals** and **companies**.

| Page | Status | What it does |
|---|---|---|
| 1. Reconciliation | **built** | Ingest, match, review uncertain pairs, inspect discrepancies |
| 2. Company Explorer | placeholder | Company profile, round history, classification changes |
| 3. Taxonomy Explorer | placeholder | GICS-style sector hierarchy, sunburst of deal counts and $ raised |

The database schema already covers all three pages (see [Database tables](#database-tables)).

Stack: Python 3.11+, Streamlit (multi-page), DuckDB (one local file), pandas, rapidfuzz.

---

## Contents
- [Setup](#setup)
- [How to run](#how-to-run)
- [Real data checklist](#real-data-checklist)
- [Repository layout](#repository-layout)
- [How the pipeline works](#how-the-pipeline-works)
- [How matching works](#how-matching-works)
- [Tuning thresholds](#tuning-thresholds)
- [Manual review and reruns](#manual-review-and-reruns)
- [Handoff: review decisions travel with the repo](#handoff-review-decisions-travel-with-the-repo)
- [Amount verification](#amount-verification)
- [Database tables](#database-tables)
- [Testing and accuracy](#testing-and-accuracy)
- [Large files, Git, and Git LFS](#large-files-git-and-git-lfs)
- [Troubleshooting](#troubleshooting)
- [Roadmap: pages 2 and 3](#roadmap-pages-2-and-3)

---

## Setup

Requires Python 3.11 or newer.

```powershell
# 1. Create a virtual environment. If this folder syncs through OneDrive/SharePoint,
#    keep the venv OUTSIDE it (thousands of small files make sync slow and flaky).
python -m venv $HOME\venvs\dealrecon
& $HOME\venvs\dealrecon\Scripts\Activate.ps1

# 2. Install pinned dependencies, then this package in editable mode
pip install -r requirements.txt
pip install -e .
```

`requirements.txt` pins the direct dependencies. `requirements-lock.txt` is a full `pip freeze`
from a known-good environment, for reproducing it exactly: `pip install -r requirements-lock.txt`.

(macOS/Linux: `python3 -m venv ~/venvs/dealrecon && source ~/venvs/dealrecon/bin/activate`.)

## How to run

```powershell
streamlit run app/Home.py
```

Open **Reconciliation** in the sidebar and click **Run ingest + matching**. The default
`data_source` is **`raw`**: the real exports in `data/raw/` (git-ignored, so a fresh clone needs
them copied in first). A run on the real data takes about 25 seconds. To use the synthetic sample
instead, run `python scripts/run_pipeline.py --data-source sample`, or set
`DEALRECON_DATA_SOURCE=sample` before starting the app. Tests and `scripts/accuracy.py` always use
the sample.

Command-line equivalents (close the app first; only one process can write to the DuckDB file):

```powershell
python scripts/validate_source.py      # check input files against config/column_map.yaml
python scripts/run_pipeline.py         # ingest + match + cluster (same as the button)
python scripts/accuracy.py             # score matching against the sample answer key
python scripts/export_master.py        # master list -> reports/master_list_<date>.csv + .xlsx (git-ignored)
python -m pytest                       # unit + end-to-end tests
python scripts/generate_sample_data.py # regenerate the synthetic sample (deterministic)
```

---

## Real data checklist

The app reads the real exports by default (`data_source: raw`). The repo also ships
**synthetic** sample exports in `data/sample/`. When a new real export arrives:

1. **Drop the files in `data/raw/`.** CSV or XLSX. Name them so they match the globs in
   `config/column_map.yaml`: `companies-and-deals*` for The Block (its export's default name,
   e.g. `companies-and-deals (6).csv`) and `pitchbook*` for PitchBook (e.g.
   `PitchBook_Search_Result_Columns_2026_12_03_15_57_34.xlsx`; matching ignores case on Windows).
   Several files per source are fine; they are concatenated, so keep only one export of each in
   the folder unless you mean to combine them.
   `data/raw/` is git-ignored: the files never get committed.
2. **Check `config/column_map.yaml`.** It is already set up for the current real exports
   (the synthetic sample has its own `config/column_map.sample.yaml`; `settings.yaml →
   column_map_files` picks one per `data_source`). If a new export changes its headers, this
   should be the only file you need to edit: put the exact header text next to each common field.
   The file's header comment documents every per-source option. See *How the real exports are
   read* below for what each option does today.
3. **Run validation:**
   ```powershell
   python scripts/validate_source.py --data-source raw
   ```
   It reports missing mapped columns (required ones are errors), unmapped columns, parse rates
   for amounts, dates and websites, the median amount (to sanity-check the multiplier), and any
   raw round labels that fall through to "other". For those, add a rule to
   `config/normalization.yaml` → `round_type.rules`. Repeat until it says `all files OK`.
4. **`data_source` is already `raw`** in `config/settings.yaml` (the default).
5. **Run matching:** click *Run ingest + matching* in the app (or `python scripts/run_pipeline.py`).
   Check the blocking numbers in *Last run details*, then work through the review queue.

### How the real exports are read

| | The Block (`companies-and-deals*.csv`) | PitchBook (`PitchBook*.xlsx`) |
|---|---|---|
| Reading | UTF-8 with BOM; undecodable bytes become U+FFFD. Affected rows are logged with their row numbers and flagged `raw_deals.encoding_issue` (52 rows in the Dec-2026 export). | Sheet `Data`, headers on Excel row 8 (`header_row: 7`). The Disclaimer and hidden sheets are ignored. Read with openpyxl *keeping formulas*, so `=HYPERLINK(...)` cells in Company Website / View Company Online give their URL. Rows with no Companies (spacer, "© PitchBook" footer) are skipped and counted in `ingest_log.rows_skipped`. |
| Row id | Hash of stable identity fields. **Deal Link is not unique** (2,314 repeats, placeholder links), so it is not used. | `Deal ID`. |
| Dates | `Deal Date` is an **announcement** date → `announce_date` (no close date). | `Deal Date` → `close_date`. A blank date falls back to `Announced Date` and is flagged `no_close_date`. "Expected DD-Mon-YYYY" is parsed and flagged `expected_close_date`. |
| Amounts | `Amount ($MM)`. `"--"` = undisclosed: **kept** with `amount_disclosed = false` (`keep_undisclosed_amounts: true`); the $1M minimum applies to disclosed amounts only. | `Deal Size` ($MM). |
| Status | n/a | Only `Deal Status = Completed` is matched (`include_statuses`). Failed/Cancelled, Upcoming and Announced/In Progress stay in `raw_deals` / `normalized_deals` with `drop_reason = excluded_status` and are not in `deals`. |
| Never stored | n/a | `exclude_columns`: the six CEO columns (name, PBId, phone, email, biography, education). They are dropped as soon as the file is read: not in `raw_record`, not in Parquet. |
| Categories | Category, Subcategory, Blockchain | Industry sector / group / code, all industries, verticals, emerging spaces, keywords |

All raw category fields are copied to `raw_deals.source_categories` (JSON) for the taxonomy
phase. Every other original column is kept in `raw_deals.raw_record`.

**Merged deal values:** `close_date` is chosen in this order (`clustering.pick_close_date`):
1. a reviewer's override: Match with "keep A's / B's date" → `date_source = manual_block` /
   `manual_pitchbook`;
2. a PitchBook Deal Date → `pitchbook`;
3. otherwise the **earliest** announcement date of the highest-priority source in the deal. For a
   Block-only deal with two Block rows, that is the earlier Block date → `block_announced`.

Every row's own close and announce dates stay in `deal_sources`, and `deals.date_diff_days` holds
the spread. The amount is the first *disclosed* amount in
`source_priority` order, so an undisclosed Block amount is backfilled from the matched PitchBook
deal (`deals.amount_source` says which source supplied it).

**Round labels** (`normalization.yaml → round_type`):
- Block: `Pre-Series A/B` and `Growth Equity` → `unknown` (`ambiguous_patterns`); `STO` → token sale;
  `Commitment`, `Crowdfunding` → other; `Unknown` = blank.
- PitchBook: Series / Deal Type 2 / Deal Type are joined. `Series A1/A2/B1...` → extension of A/B...;
  `Early/Later Stage VC` with no series, `Series 1/2/3`, `Series AA`, `Restart` → `unknown`.
  Angel and accelerator deals → pre-seed.
- Series D, E and F are separate round types (G and later → `series G+`), so Series D vs Series E
  is a round conflict.
- Extension rounds never auto-merge. `unknown` rounds auto-merge only through the cross-source
  relaxed rule (see *Routing*); otherwise they go to review.

**Shared-host websites:** Block links dead sites to `web.archive.org/web/<ts>/<url>`; the domain
is taken from the archived URL (`wrapper_domains`). `t.co`, `bit.ly` and `linktr.ee` count as no
website, and hosted subdomains (`foo.webflow.io`, `foo.com.cn`...) keep their own label
(`multi_part_suffixes`). Without this, 147 unrelated companies shared the domain `archive.org`.

> Tip: very large XLSX files are slow to read. If an export is hundreds of MB, save it as CSV first;
> ingest then converts it to Parquet in `data/parquet/`.

---

## Repository layout

```
app/
  Home.py                       Streamlit entry point
  pages/1_Reconciliation.py     page 1 (built)
  pages/2_Company_Explorer.py   placeholder
  pages/3_Taxonomy_Explorer.py  placeholder
config/
  settings.yaml                 data_source (sample|raw), paths, $1M threshold, source priority
  column_map.yaml               real export headers -> common deal schema   <- edit for real data
  column_map.sample.yaml        same for the synthetic sample
  normalization.yaml            name suffixes, domain rules, round-type mapping, investor rules
  matching.yaml                 blocking, weights, hard rules, thresholds
  notable_investors.yaml        investors whose sub-$1M deals are kept anyway (name + variants)
src/dealrecon/
  config.py      load YAML into an AppConfig
  validate.py    pre-ingest file check
  ingest.py      CSV/XLSX -> Parquet -> raw_deals + normalized_deals (+ $1M filter)
  normalize.py   name / domain / round / amount / date / investor normalization
  notable.py     strict notable-investor matcher (minimum-size exception)
  master.py      Master list: Consolidation | PitchBook | The Block, one row per deal
  db.py          DuckDB connection + full schema (all pages)
  blocking.py    candidate-pair generation (SQL equi-joins, no all-vs-all)
  scoring.py     feature scores, hard rules, routing
  matching.py    two passes + manual overrides -> match_candidates
  clustering.py  pairs -> deals -> companies, stable ids
  review.py      record a manual decision, rebuild immediately
  manual_merge.py  merge 2+ deals of a company into one (stored as decisions, undoable)
  tranches.py    possible-tranche check: rows that may be part of a merged total deal -> review
  final_scan.py  final duplicate scan over the built deals -> review pairs flagged "final scan"
  decisions_file.py  export/import of data/review_decisions.csv (committed)
  verifications_file.py  data/amount_verifications.csv <-> amount_verifications table
  overrides_file.py  data/row_overrides.csv <-> row_overrides table (manual row fixes)
  queue_groups.py  review queue groups: conflicts, duplicate risk, bulk approval
  pipeline.py    run everything
  queries.py     read-only SQL used by the pages
scripts/         validate_source, run_pipeline, accuracy, generate_sample_data, export_master
tests/           pytest: normalization, matching rules, end-to-end pipeline
data/sample/     synthetic exports + answer_key.csv   (committed)
data/review_decisions.csv  manual review decisions, ids only (committed)
data/amount_verifications.csv  web-verified amounts: row id + public source (committed)
data/review_flags.csv      pairs flagged for review (ids, label, public link) (committed)
data/ai_prereview.csv      AI pre-review recommendations (ids, public link, own figures) (committed)
data/row_overrides.csv     manual row fixes: amount / company name / exclude (ids + own values) (committed)
docs/prereview_notes.md    notes from the AI pre-review batches (open questions, conflicts, data issues)
data/raw/        real exports                         (git-ignored)
data/parquet/    Parquet copies made on ingest        (git-ignored)
data/reconciliation.duckdb                            (git-ignored)
```

---

## How the pipeline works

```
data/{sample|raw}/*.csv|xlsx
  │  ingest.py: map headers (column_map.yaml), cast types, stable source_row_id
  ▼
raw_deals  (every row; all original columns kept as JSON)   + data/parquet/*.parquet
  │  normalize.py + ingest filter
  ▼
normalized_deals  (common schema + matching keys; included=false rows carry a drop_reason)
  │  blocking.py → scoring.py → matching.py (+ review_log overrides)
  ▼
match_candidates  (pairs with feature scores and status)
  │  clustering.py
  ▼
deals + deal_sources + companies
```

**Common deal schema** (both sources map into it): `source, source_row_id, company_name,
company_name_normalized, website_domain, round_type, round_type_normalized, amount_usd,
amount_disclosed, close_date, announce_date, date_flag, deal_status, lead_investors, investors,
source_category, description`.

**Ingest filter:** only deals with `amount_usd >= 1,000,000` (`settings.yaml → ingest.min_amount_usd`)
are matched. A dropped row stays in `normalized_deals` with `included = false` and a `drop_reason`
(first failing check): `missing_name`, `excluded_status` (deal status not in `include_statuses`),
`missing_amount` (only when `keep_undisclosed_amounts` is false), `missing_date` (no close or
announcement date), `below_threshold` (disclosed amounts only). Counts per file are in
`ingest_log` and on the page under *Ingest log and dropped rows*.

**Notable-investor exception:** a deal below the minimum is **kept** when any investor (The Block:
*Investors*; PitchBook: *Investors* or *Lead/Sole Investors*) matches
`config/notable_investors.yaml` (`settings.yaml → ingest.notable_investors`; null disables it).
Each entry is a canonical name plus its spelling variants. Matching is strict: after dropping a
trailing `(partner name)`, case, punctuation and legal suffixes (LLC / LP / Inc / Ltd), the name must
**equal** a listed spelling, so "Alliance" never catches "Alliance Capital" or "Enterprise Ethereum
Alliance". Kept rows record the match in `normalized_deals.notable_investors`;
`ingest_log.kept_notable_investor` counts them. To add a spelling, add it to `variants` and rerun.

**Schema changes:** `db.SCHEMA_VERSION` is bumped whenever a rebuilt table's columns change. On
open, an older database has its rebuilt tables dropped and recreated (the next pipeline run fills
them). `review_log` and the taxonomy tables are never touched.

**Normalization** (all lists live in `config/normalization.yaml`):
- *Company names:* lowercase, fold accents, strip punctuation, strip trailing suffixes
  (inc, llc, ltd, labs, protocol, foundation, network, finance, dao, technologies, xyz, io, com, ...)
  and a leading "the". "Foo Labs", "Foo Protocol" and "foo.xyz" all become `foo`.
- *Website:* root domain only (scheme, `www`, subdomains, port and path stripped). Social and other
  generic hosts (linkedin.com, twitter.com, ...) count as no website. If the website is blank but
  the company name is itself a domain ("foo.xyz"), that domain is used. **Domain is the strongest
  identity signal.**
- *Round type:* mapped to `pre-seed, seed, series A, series B, series C, series D, series E, series F, series G+, strategic,
  extension, token sale, debt, M&A, other`, plus `unknown` for blank or generic labels such as
  PitchBook "Early Stage VC" with no series. **Extension detection runs first and is explicit:**
  `A-1`, `A1`, `A+`, `Series A extension`, tranche, second close, bridge, follow-on. An extension
  keeps its *base* round (A-1 → base `series A`).
- *Amounts:* "$12.5M", "1,200,000", "800K" and $M columns (via `amount_multiplier`) all become USD floats.
- *Dates:* `date_format` first, then automatic parsing as a fallback, stored as ISO dates.

---

## How matching works

### 1. Blocking (scales to very large datasets)
Rows are only compared if they **share a website domain OR share the first 3 characters of the
normalized name**, **and** their close years are the same or adjacent. This runs as two SQL
equi-joins in DuckDB, so nothing is compared all-vs-all. Each run reports how many candidate pairs
blocking produced against the all-vs-all count (sample data: about 4,100 against 441,000).

### 2. Two passes
1. **Within-source dedup:** Block vs Block, PitchBook vs PitchBook.
2. **Cross-source match:** Block vs PitchBook.

### 3. Features (each 0..1)
| Feature | Score |
|---|---|
| domain | 1 same root domain, 0 both present and different, *left out* if missing on a side |
| name | rapidfuzz `token_set_ratio` of normalized names ÷ 100 |
| round | same 1.0 · adjacent (cross-source) 0.7 · extension-compatible 0.6 · blank on a side or wildcard 0.5 · conflict 0 |
| date | 1 − gap_days ÷ 180 |
| amount | smaller ÷ larger (*left out* if either amount is undisclosed) |
| investors | Jaccard overlap of normalized investors: the full investor list where a source has one (Block, PitchBook), else lead investors (*left out* if missing) |

`total_score` is the weighted average of the features that could be computed (weights in `matching.yaml`).

### 4. Hard rules: same company ≠ same deal
Companies raise many rounds, so these run before any score:
- **Different normalized round types (seed vs series A) → never the same deal.** Extensions compare
  on their base round, so A-1 vs seed is a conflict but A-1 vs series A is not. Cross-source
  exceptions (`pass_overrides.cross_source` in `matching.yaml`):
  - **Pre-Seed ~ Seed** (`round_adjacent`): *adjacent*. Reviewed, or relaxed-auto-merged.
  - **Seed ~ Series A** (`round_adjacent`, `review_only`): adjacent **only if ≤ 30 days apart and
    both amounts are disclosed and within 15%**, then sent to review (never auto-merged).
    Otherwise it stays a round conflict and is rejected.
  - **Strategic / Token Sale vs any stage round** (`round_wildcards`): *wildcard*. Never rejected on
    round alone and never auto-merged, so it goes to review when the other review rules pass.
    Extensions count by their base round. Strategic vs Token Sale is still a conflict.
  - **Same amount, close dates** (`hard_rules.round_conflict_review`, both passes): two different
    known rounds with amounts **within 5%** and dates **≤ 30 days** apart (e.g. Series A vs Series B,
    $8M, same day) are sent to **review** instead of being rejected: likely one deal labelled
    differently. Never auto-merged.
  - **Block vs PitchBook, same company, ≤ 7 days** (`round_conflict_review.cross_source_max_date_gap_days`):
    never rejected on round labels alone, whatever the amounts (PitchBook amounts are often
    cumulative): sent to review, flagged "final review". When merging, the AI pre-review puts the
    single round's own amount in the cumulative row's correction.
- **Exact duplicates within one source → auto-merged.** If the normalized name, website domain,
  round type, date and amount are all identical (both amounts undisclosed counts as identical),
  the pair auto-merges even for unknown or extension rounds, because nothing differs
  (`pass_overrides.within_source.exact_duplicate_auto_merge`).
- **Close dates more than 180 days apart → different deals.** Within one source the limit is
  90 days (`pass_overrides.within_source.review.max_date_gap_days`); 31-90 days goes to review.
- **An extension or tranche on either side → never auto-merged.** A blank (`unknown`) round
  auto-merges only through the cross-source relaxed rule below; otherwise the pair goes to review
  if it plausibly involves the same company, else it is rejected.

### 5. Routing
| Status | When |
|---|---|
| `auto_merged` | same company (domain match, or name ≥ 90 with no conflicting website) **and** identical known round **and** ≤ 90 days **and** amounts within ±15% (an undisclosed amount sends the pair to review while `auto_merge.require_amount: true`) **and** total ≥ 0.80 |
| `auto_merged` (relaxed, cross-source only) | **same website domain and** ≤ 30 days **and** total ≥ 0.80 **and** either (a) round unknown or adjacent on a side and both amounts disclosed and within ±15%, or (b) identical round with an amount undisclosed (the deal then takes the disclosed amount). `relaxed_auto_merge` in `matching.yaml` |
| `auto_merged` (broad, `broad_auto_merge`, on since 2026-12-08) | same company (same website domain, or name ≥ 95 when a side has no domain) **and** either the same normalized round ≤ 120 days apart (≤ 90 within one source), or a compatible round (one side unknown, pre-seed vs seed, Strategic/Token Sale vs a stage) ≤ 30 days apart. An amount difference does **not** block it; the deal gets `amount_conflict = true` when amounts differ by > 15%. Two different known stages never merge; extensions stay in review. **One-to-one:** if a row has more than one possible match (in either pass), all its pairs go to review. Backtest first: `python scripts/backtest_decisions.py --enable broad_auto_merge` |
| | Strategic / Token Sale vs a stage round auto-merges under the broad rule only when **both amounts are disclosed and within 15%**; otherwise it goes to review. |
| `needs_review` | passes the hard rules, looks like the same company (domain match or name ≥ 80), total ≥ 0.55 |
| `rejected` | everything else |
| `confirmed` | set only by a person in the review queue |

**Guardrails on every auto-merge rule** (`matching.yaml → auto_merge_guards`): if both amounts
are disclosed and the larger is more than **2x** the smaller, or a **Strategic vs Strategic** pair is
more than **14 days** apart, the pair goes to review instead of merging.

**Flagged pairs** (`data/review_flags.csv`, committed; ids + public link only): a pair listed there
goes back to review if it was auto-merged and appears **first in the review queue**, marked ⚑ with
its label (e.g. "flagged by lookup"), a one-line note and the source link. Used for merged deals
that amount lookups showed to combine two different rounds.

**Rule versions / undo:** every auto-merge records the rule that made it in
`match_candidates.auto_rule` (`strict-v2`, `relaxed-v2`, `exact_duplicate-v1`, `broad-v2`;
versions in `matching.yaml → rule_versions`, bump one when a rule changes). To undo a batch, add
its tag to `undo_rule_tags` (e.g. `[broad-v1]`) and rerun: those pairs go back to review, while
manual decisions still apply.

Each pair gets a plain-English `reason` (for example "extension/tranche involved; amounts differ 23%"),
shown on the review card.

### 6. Building deals and companies
- **Scope** (`settings.yaml` → `ingest`): deals under $1M are left out unless an investor is on the
  notable-investor list; PitchBook rows must be Completed; rows dated before `scope.min_date`
  (2009-01-01) and companies in `scope.exclude_companies` (Ant Group, JD Digits: non-crypto) are left
  out (`drop_reason` before_scope_date / out_of_scope_company).
- **Undated PitchBook rows** (`undated.py`): a row with no date that matches exactly one built deal of
  the same company (domain or normalized name) with the same amount (within 1%) joins that deal; the
  rest stay out. Every row left out is on the master export's **Excluded** sheet with its reason.
- **Final duplicate scan** (`final_scan.py`) rule (c): a Block-only deal and a PitchBook-only deal of
  the same company ≤ 7 days apart are queued with flag "final review". Rule (d): two deals of the same
  company whose amounts are within 2% (both ≥ $1M) and ≤ 730 days apart are queued too ("final review"
  when one is Block-only and the other PitchBook-only, else "final scan"): usually one round dated by
  PitchBook's close date (or a Jan-1 placeholder) and by The Block's announcement.
- **Jan-1 placeholder dates:** a merged deal whose PitchBook close date is January 1 takes the earliest
  specific (non-Jan-1) Block announcement date instead (`pick_close_date`).
- **Hand-fixed company names:** a row whose company name was fixed by row override no longer joins a
  company through its website (the source filed it under another company's site).
- **Master-list labels:** one canonical company name per company (most frequent PitchBook name with its
  "(Industry)" / ticker suffix stripped, else the longest untruncated name; a hand-fixed company name
  wins); round shown as `pre-series A/B`, `growth equity`, `<base> extension` (seed extension, series A
  extension) where the matcher's own label is unknown / extension; **Deal type** = VC round / token
  sale / commitment / grant / crowdfunding (commitments are left out of the Summary totals).
- **Deals:** union-find over `confirmed` and `auto_merged` pairs. A reviewer's "Not a match" is a
  hard cannot-link, even through a chain of other matches. Auto-merges are also blocked from mixing
  different known round types in one deal.
- **Merged values** are picked by one function, `clustering.merge_fields()`, used for every merge:
  auto-merges, your manual matches, and the review card's "If merged" preview.

  | Field | Rule |
  |---|---|
  | Amount | your correct amount (merged amount in `amount_verifications`, confidence `manual`, a corrected row amount, or a row override; latest wins) > web-verified high/medium > an AI pre-review correction you accepted > PitchBook > Block. `deals.amount_source` = manual / verified / ai_correction / pitchbook / block; `deals.amount_from` says it in words ("verified: TechCrunch"). Low-confidence lookups are never used. |
  | Company name | the PitchBook name if the deal has a PitchBook row, else the longest name that is not truncated (`...`). (`companies.canonical_name` is separate: the company's most common name.) |
  | Round | your round override or a corrected row round from the review card (latest wins) > an accepted AI round correction > the most specific: a known stage (pre-seed … series G+) > other labels (token sale…) > strategic > unknown/blank; ties follow source priority |
  | Date | your date override or a corrected row date (latest wins) > an accepted AI date correction > PitchBook close date > the earliest Block announce date > the earliest PitchBook announced date (see *Merged deal values*) |
  | Lead / other investors | union of all rows, de-duplicated on the normalized investor name |
  | Categories | every source's own category, unmerged: `deals.source_categories` (e.g. `pitchbook: Fintech \| block: DeFi`) |

  **AI corrections:** a correction saved by accepting the AI pre-review (bulk approval, decision note
  `accepted AI pre-review …`) or by the auto-decide rules (`auto-decided (R…`) ranks below your own
  overrides (and, for amounts, below a web-verified amount), whatever its date. `deals.amount_from`,
  `date_from` and `round_from` record which step gave each value ("manual", "verified: CoinDesk",
  "AI correction", "PitchBook", "The Block", "PitchBook close date", ...).

  Each source row keeps its own values in `deal_sources`; `deals.date_diff_days` and
  `amount_diff_pct` show the disagreement.
- **Correct amount on the review card:** fill **Correct amount ($M)** (and optionally **Source URL**)
  before pressing Match. The amount is appended to `data/amount_verifications.csv` as a `manual`
  entry (committed; row id + amount + link, nothing else) and overrides every other amount for
  that deal, on every rerun.
- **Round on the review card:** "Round to keep if you press Match" offers *Normal rule*, *A's round*,
  *B's round* or *Type one*. The choice is saved with the decision in `data/review_decisions.csv`
  (`round_from_row` = a row id, or `round_typed` = the label you typed) and re-applied on every
  rerun; an undo or a later "Not a match" drops it, like the date override. A typed label is
  normalized like the source labels; a typed "Pre-Series A" / "pre-Series A+" / "Pre-Series B" shows as
  `pre-series A` / `pre-series B` (source rows with those labels stay `unknown` for matching).
- **Row corrections on the review card:** *Correct row A* / *Correct row B* each take an optional
  correct amount ($M), date, round and source URL. They are saved when you press **Match** or
  **Not a match** (never on Skip) into `data/review_decisions.csv` (`a_…` / `b_…` columns) and
  re-applied on every rerun. Each counts as a manual override of that row -- same priority as the
  manual amount / round / date overrides, the latest manual choice wins -- for whatever deal the
  row is in: on a match, the merged deal; on a not-a-match, each row's own deal. An undo drops
  that decision's corrections. Original source values are never changed (`deal_sources`, Master
  list source groups).
- **Master list tab:** one row per deal with three column groups side by side (tinted green /
  blue / orange): **Consolidation** (company, date, round, amount, category, status: the
  reconciled values), **PitchBook** and **The Block** (company, date, round, amount, category:
  each source's original values from `raw_deals`, never edited; a label such as Block "Unknown"
  is shown as written). **Status:** *reviewed* (a row of the deal was in a pair you or the review
  rules decided), *auto-merged*, *unreviewed possible duplicate* (a pair still in the queue) or
  *unique*. A deal in one source only has the other group blank; merged within-source Block
  duplicates show the earliest Block row plus **Block rows merged**; pairs still in the review
  queue stay separate rows. Source category = the column map's `master_category` (PitchBook
  *Primary PitchBook Industry Code*, Block *Subcategory*). **More columns** offers every other
  original column of each source (`raw_deals.raw_record`, so never the excluded CEO fields) plus
  Consolidation *Amount from* / *Date from* / *Round from*, Sources and Deal ID.
  Consolidation category is filled only when both sources' categories match exactly (ignoring
  case), else blank until the taxonomy maps it. Search, source / category filters, the sidebar
  filters, and **Download CSV** (all filtered rows and ALL columns, in group order, group-prefixed
  headers such as `PitchBook: Company`; `scripts/export_master.py` writes the same CSV for every
  deal plus an Excel workbook to `reports/`). Code: `src/dealrecon/master.py`.
- **Companies:** one per website domain. A deal with no domain joins the domain company with the
  same normalized name if exactly one exists; otherwise deals are grouped by normalized name.
- **Stable IDs:**
  - `source_row_id` is the source's own id (PitchBook Deal ID) or a hash of stable identity
    fields: normalized name, domain, normalized round and close date (`ingest.identity_key`).
  - `deal_id` = `D` + hash of the smallest `source_row_id` in the deal.
  - `company_id` = `C` + hash of its domain (or normalized name).

  Re-running on the same files gives the same IDs.

---

## Tuning thresholds

Every number above lives in `config/matching.yaml` (blocking, weights, round scores, hard rules,
auto_merge, review); word lists and round mappings live in `config/normalization.yaml`. No code
changes are needed. The workflow:

1. Edit the YAML.
2. Run `python scripts/accuracy.py` to see precision and recall on the sample answer key.
3. Run `python -m pytest` (the rule tests use the shipped config).
4. Click *Run ingest + matching*. Manual decisions are re-applied automatically.

Rules of thumb:
- **Too many false auto-merges** (the costly error): raise `auto_merge.min_total_score`, or lower
  `auto_merge.max_date_gap_days` / `max_amount_diff_pct`.
- **Review queue too long:** raise `review.min_total_score` or `review.min_name_similarity`. Watch
  the accuracy script's "caught R" column; true matches that drop out of the queue are lost.
- **Blocking too slow / too many pairs** on real data: raise `blocking.name_prefix_length` to 4.
  The run log warns when one prefix block is very large.
- **Stricter dedup inside a source:** use `pass_overrides.within_source`, for example
  `{auto_merge: {max_date_gap_days: 30}}`. It currently sets `review: {max_date_gap_days: 90}`.
- **Relaxed cross-source auto-merge** (`relaxed_auto_merge`, enabled in
  `pass_overrides.cross_source`): to turn it off, set `enabled: false` there. To make it stricter,
  lower `max_date_gap_days` or `max_amount_diff_pct`, or set `allow_undisclosed_amount: false`.
- **Adjacent rounds:** `pass_overrides.cross_source.round_adjacent` lists label groups that the
  two sources use for the same round. A plain list (`[pre-seed, seed]`) may auto-merge, and the
  clustering round guard treats it as one round. A mapping with `review_only: true` and
  `max_date_gap_days` / `max_amount_diff_pct` only ever goes to review.
- **Wildcard rounds:** `pass_overrides.cross_source.round_wildcards` (`labels`, `compatible_with`).
  Remove a label to make it a normal round type again.
- Within one source, an extension and its base round (Series A and A-1) are usually separate
  deals, yet the rules send them to review as required. If they swamp the queue on real data,
  consider an override that rejects extension-vs-base pairs within the same source.

---

## Manual review and reruns

- **Review queue** (page 1): a side-by-side card of the two rows with differing fields highlighted,
  the score breakdown, and **Match [Y] / Not a match [N] / Skip [S]** with an optional note.
  - **Keyboard:** press **Y**, **N** or **S** anywhere on the page. Keys are ignored while a text box
    has focus, so you can type a note; click the page background to use the keys again.
  - **Order and auto-advance:** AI pre-reviewed pairs come first: flagged ones, then high, medium
    and low / unsure confidence. Then the pairs not yet pre-reviewed: possible tranches, flagged
    pairs, then by score (highest first). The dropdown shows the AI recommendation in brackets.
    After each decision the next pair opens automatically. The dropdown jumps to any pair.
  - **Progress:** a bar shows how many pairs you reviewed this session and how many are left
    (with the sidebar filters applied), plus "X pre-reviewed pairs left".
  - **Merge preview:** "If merged: close_date = X (rule: ...)" shows which date a Match will keep,
    computed over both rows' current deals.
  - **Date override:** "Date to keep if you press Match" lets you choose A's or B's date when you've
    checked the source. It is saved with the decision (`review_log.date_from_row`), exported, and
    re-applied on every rerun; an undo or a later reject drops it.
  - **Source links:** the comparison table links to The Block deal page (`Deal Link`) and PitchBook
    (`View Company Online`). Set per source by `link_column` in `column_map.yaml`.

  Each decision:
  1. appends to `review_log` (timestamp, reviewer = OS user, note, what the algorithm had said)
  2. rewrites the committed export `data/review_decisions.csv` (see [Handoff](#handoff-review-decisions-travel-with-the-repo))
  3. updates the pair's status in `match_candidates`
  4. **rebuilds deals and companies immediately** (about 1.5 s on the real data; skips don't rebuild)
- **Reruns never lose decisions.** Decisions are keyed by the two `source_row_id`s, not by
  `deal_id`, and the latest confirm/reject for a pair overrides the algorithm on every rerun. A
  decision for a pair that blocking no longer produces (after a config change) is still applied.
- **Undo:** in the *Decisions* tab, pick a decision and click Undo. This logs a `reset` and returns
  the pair to the algorithm's verdict.
- **Persistence beyond the database:** decisions are mirrored to `data/review_decisions.csv`, which
  is committed to git and reloaded automatically. See the next section.

---

**Manual row overrides** (`data/row_overrides.csv`, committed; `src/dealrecon/overrides_file.py`):
data fixes for a single source row that no pair decision can express. `amount_usd` = the row's
correct USD amount (a manual amount, e.g. a foreign-currency figure converted; blank = the source
figure is not an amount, e.g. a valuation), `company_name` = the company the row really belongs to,
`exclude` = `true` for a row that is not a funding round (left out of the deals and the master list;
its queued pairs leave the queue; listed with its reason on the master export's About sheet). Latest row per (row, field) wins; source values are never
changed. Applied on the next rebuild (any decision, or *Run ingest + matching*).

## Handoff: review decisions travel with the repo

Review work is the one thing a rerun can't recreate, so it is kept **in git**, separate from the
(git-ignored) database and the licensed data.

**The file:** `data/review_decisions.csv` (path set by `settings.yaml → paths.review_decisions`).
It holds **only** these columns:

| Column | Example |
|---|---|
| `source_row_id_a` | `block:h2181c51e7d7edea3` |
| `source_row_id_b` | `pitchbook:217727-33T` |
| `decision` | `confirmed`, `rejected`, or `reset` (undo) |
| `decided_at` | `2026-11-30T13:26:15.463847` |
| `note` | free text the reviewer typed |
| `date_from_row` | on a confirm with a date override: the `source_row_id` whose date to keep (else blank) |
| `round_from_row` | on a confirm with a round override: the `source_row_id` whose round to keep (else blank) |
| `round_typed` | on a confirm: a round label you typed on the review card (else blank) |
| `a_amount_usd`, `a_date`, `a_round`, `a_source_url` (and `b_…`) | on a match **or** not-a-match: your corrections for row A / B from the review card (amount in USD, ISO date) |
| `merge_id` | on the confirms written by a manual merge of deals: an opaque id grouping them, so the merge can be undone as one (else blank) |

There are no company names, source amounts / dates / round labels, investors, categories, scores
or reviewer names. `round_typed` and the `a_…` / `b_…` correction columns, like `note`, hold only
what you typed: your own figures and an optional public link. A `source_row_id` is an opaque key: PitchBook's own Deal ID, or a hash of the Block row.
Skips aren't exported because they don't change results.

> **Keep deal details out of review notes.** The note is the only free-text field, and it is
> committed. Write "checked press release", not company names or amounts.

**How it stays in sync** (`src/dealrecon/decisions_file.py`):
- **Export:** the file is rewritten from `review_log` after every Confirm / Not a Match / Undo and
  at the end of every pipeline run. Rows are sorted by time, so a git diff shows only new decisions.
- **Import:** whenever the app or a script opens the database, any decision in the file that
  `review_log` doesn't have yet is inserted (matched on both ids + decision + timestamp, so nothing
  is duplicated). The next *Run ingest + matching* applies it.

**What this means in practice:**
- **Fresh setup (for example Joe's first day):** clone the repo, put the exports in `data/raw/`,
  run the pipeline. Every prior decision is re-applied, with no database file to hand over.
- **Two people reviewing:** each commits `data/review_decisions.csv` and pulls the other's. After a
  pull, the next run merges the decisions in. If both edited the file, resolve the git conflict by
  keeping **all** rows from both sides; order doesn't matter. When two decisions on the same pair
  disagree, the latest `decided_at` wins.
- **Deleted or corrupted database, or a schema change:** delete the `.duckdb` file and rerun.
  Decisions come back from the CSV.
- **Commit it regularly:** after a review session run `git add data/review_decisions.csv`, then
  `git commit -m "Review decisions"`. Decisions not yet committed exist only on that machine.
- **Decisions are tied to source rows:** they re-apply as long as the same exports produce the same
  `source_row_id`s. A PitchBook row keeps its Deal ID across exports. A Block row's id is a hash of
  **stable identity fields only**: normalized company name, website domain, normalized round type
  and close date. (The id keeps the name as it was normalized before
  `strip_trailing_parenthetical`; matching and blocking drop PitchBook's "(Financial Software)",
  the id does not, so no id moved when that option was added.) Corrections to the amount, category, investors or description, and cosmetic
  changes ("Foo Labs" vs "Foo Protocol", `https://www.foo.xyz/` vs `foo.xyz`, "Series A" vs
  "Early Stage VC / Series A"), keep the same id. If The Block changes the company's identity,
  domain, round or close date, the row gets a new id and its pairs come back for review.
  Rows that share all four fields are told apart with a `-dup2` suffix, assigned by amount and
  raw text rather than file order.

---

## AI pre-review and the within-source auto-reject rule

**Priority: no duplicates.** A wrong "not a match" leaves one round in the data twice, so anything
automatic that says *not a match* is conservative, and pairs stay in review when unsure.

**Within-source auto-reject (on):** `matching.yaml → within_source_auto_reject`
(`enabled: true`). A within-source pair still in review is called two separate deals only if
**all** hold: different source ids (ignoring `-dupN` copies of one row), match dates more than
`min_days_apart` (60) apart, both amounts disclosed and differing by more than
`min_amount_diff_pct` (15%), the pair is not flagged, and - stricter option - if both rows have the
same normalized round (blank counts as the same), they are more than `same_round_min_days` (180)
apart. Such pairs get `auto_rule = within_reject-v1`; `undo_rule_tags: [within_reject-v1]` sends
them back to review.
- **Never splits a merge:** an already auto-merged pair that meets the conditions is not rejected;
  it goes to the review queue instead (reason "... review instead of splitting").

**Tranches are one deal:** tranches or closes of one announced round (e.g. a $400M first close and
a $350M extension announced as one $750M Series B) are a **Match**, and the merged amount is set to
the announced total (as a row correction on both rows).

**Final duplicate scan** (`src/dealrecon/final_scan.py`, `matching.yaml → final_scan`): after
clustering, every pipeline run compares the built deals (the Master list). Two deals of the same
company (shared website domain or the same normalized name) are queued when (a) their amounts are
identical and they are ≤ 180 days apart, or (b) they carry the same known round ≤ 30 days apart
with an amount missing on at least one side, or (d) their amounts are within 2% (both ≥ $1M) and
they are ≤ 730 days apart. Each deal pair becomes one review pair (each deal's
primary row) flagged **"final scan"**; a pair the algorithm had rejected or auto-merged goes back to
review. Pairs you already marked **Not a match** are not re-queued: they are listed (pipeline
summary, `matching.final_scan_not_a_match_pairs`) for you to re-confirm.

**Possible-tranche check** (`src/dealrecon/tranches.py`, `matching.yaml → tranche_check`): when a
merged deal carries a round's *total* (e.g. PitchBook's cumulative $130M merged with a $70M
extension), an earlier tranche row of the same company (a $60M row) can still sit in its own deal
and be counted twice. After clustering, every pipeline run looks for such rows and puts them at the
**top of the not-yet-pre-reviewed part of the review queue** with the reason *"possible tranche of <company> <round> <total>"*.
- **Total deal:** 2+ rows, and its amount is more than `total_margin_pct` (5%) above its smallest
  row amount.
- **Evidence it includes tranches** (any one): an extension / tranche row (in the deal or the
  candidate), a manual amount on the deal, one row's amount equal to the sum of 2+ others, or the
  candidate's amount plus the deal's partial row(s) adding up to the total.
- **Candidate row:** same company, same round base (or a blank round), a close / announce / match
  date within `max_days` (365) of any of the deal's row dates, an amount smaller than the total, and
  no manual decision yet with a row of the deal.
- Answer them with **Match** (the row joins the deal), **Not a match**, or a manual merge.

**Manual merge of deals** (`src/dealrecon/manual_merge.py`): on the *Master list* tab (*Merge deals of
one company*) or on a review card (*Merge with more deals of this company*), pick two or more deals
and merge them into one, optionally with the merged amount (e.g. the announced total), date, round
and source link.
- **Stored as decisions** in `data/review_decisions.csv`: a confirm linking the first deal's row to
  each other deal's row, plus a confirm for every queued pair between the merged deals. All carry
  the same `merge_id`; the corrections are saved on the first deal's row.
- **Undo:** *Master list → Manual merges → Undo merge* resets every link of that merge.
- Refused if the deals belong to different companies (a review card may merge across its pair's two
  companies) or if a *Not a match* decision separates two of them (undo that first).

**AI pre-review:** `data/ai_prereview.csv` (committed; `src/dealrecon/prereview_file.py`) holds a
web-research recommendation per queued pair: `Y` / `N` / `unsure`, confidence (high / medium /
low), suggested corrections for row A / B (amount, date, round), one public source link and a
one-line rationale. Credible sources only (company announcements, reputable news, SEC filings);
a row citing a deal database (PitchBook, The Block, Crunchbase, Dealroom...) or no source at all
is stored as `unsure` / `low`.
- **Review card:** a banner shows the recommendation, and the suggested corrections are pre-filled
  in the *Correct row A / B* boxes (once; your edits win). **Nothing is saved until you press
  Match or Not a match.**
- **AI pre-review tab:** counts by recommendation, and **bulk approval**: every high- or
  medium-confidence Match / Not a match recommendation with checkboxes and **Accept selected**
  (= pressing that button on the card with the suggested corrections, logged like any decision and
  undoable from *Decisions*). Never offered in bulk (see `src/dealrecon/queue_groups.py`): unsure /
  low confidence, Conflicts and duplicate-risk pairs, other flagged pairs, and any Not a match where
  the rows have the same normalized round, dates within 60 days and amounts within 15% (or an amount
  missing on either side).
- **Conflicts tab:** companies whose queued pairs have contradictory AI calls or suggested
  corrections (a row with two different suggested amounts / dates / rounds, or A=B, B=C but A!=C),
  or that are flagged `conflict` in `data/review_flags.csv`, leave the review queue and are decided
  once per company: number the rows by deal (same number = one round), optionally give each deal its
  corrections, and Save writes every queued pair of the company as Match / Not a match.
- **Duplicate risk:** pairs flagged `duplicate risk` in `data/review_flags.csv` come first in the
  queue with a warning on the card. Both labels are read live from the file (no rerun needed).
- **Accelerator rule:** a standard accelerator / incubator check (YC, a16z CSX, Alliance DAO,
  Techstars, Outlier, Binance MVB / YZi EASY, Stanford / Berkeley programs, Plug and Play, Surge...)
  is a separate deal from the round that follows, unless the source explicitly says the round's
  announced total includes it.
- **Running batches:** `python scripts/prereview.py todo --limit 60 --out <path outside the repo>`
  lists the next queued pairs, largest deals first (skipping pairs the auto-reject
  rule would remove; only matters while the rule is off); research them; then `python scripts/prereview.py add results.csv` and
  commit `data/ai_prereview.csv`. `status` prints progress.

---

## Amount verification

When the sources disagree on a deal's amount (`deals.amount_conflict`: amounts more than
`amount_conflict_pct` = 15% apart) or a Block-only deal has no amount, the amount can be looked up
on the web and recorded in **`data/amount_verifications.csv`** (committed; path in
`settings.yaml → paths.amount_verifications`).

- **Columns:** `source_row_id` (opaque id of a row in the deal), `verified_amount_usd`, `source_url`,
  `source_name`, `confidence`, `reason` (amount_conflict | undisclosed), `verified_at`, `note`.
  No company names or other licensed-source fields are stored.
- **Confidence:** `high` = company announcement/blog or SEC Form D; `medium` = reputable outlet
  (TechCrunch, The Block, CoinDesk, Bloomberg, Fortune...); `low` = conflicting or unclear;
  `not_found` = searched, nothing credible (often: "amount not disclosed").
- **Never circular:** results citing pitchbook.com or The Block's own data pages are downgraded to
  `low` by `add` (those are the providers being checked).
- **Effect:** the original source amounts are never changed (they stay in `deal_sources`). At
  `high`/`medium` the deal's displayed `amount_usd` becomes the verified figure and
  `amount_source = 'verified'`; otherwise the normal rule applies and the deal stays flagged.
  The latest verification per deal wins. The file is reloaded into the `amount_verifications`
  table whenever the database is opened.
- **Workflow:**
  ```powershell
  python scripts/verify_amounts.py status
  python scripts/verify_amounts.py todo --limit 100 --out $env:TEMP	odo.csv   # outside the repo
  #   filters: --reason amount_conflict|undisclosed  --rounds seed "series A" ...  --sample <seed>
  # look each deal up (company + round + year), fill a results CSV, then:
  python scripts/verify_amounts.py add results.csv                             # appends + rebuilds deals
  ```
- **UI:** Reconciliation page → **Verified amounts** tab (original amounts per source, verified
  amount, confidence, clickable source link).

---

## Database tables

One DuckDB file (`data/reconciliation.duckdb`, configurable). DDL with column comments is in
`src/dealrecon/db.py`.

| Table | Rebuilt each run? | Purpose |
|---|---|---|
| `ingest_log` | yes | rows read / included / dropped by reason, per file |
| `raw_deals` | yes | every ingested row, untouched except type casting; `raw_record` = all original columns (JSON) |
| `normalized_deals` | yes | common deal schema + matching keys + `included` / `drop_reason` |
| `match_candidates` | yes | candidate pairs: 6 feature scores, `total_score`, `algo_status`, `status` (auto_merged / needs_review / rejected / confirmed), `reason` |
| `deals` | yes | `deal_id, company_id, round_type, amount_usd, amount_disclosed, amount_source, amount_from, amount_diff_pct, amount_conflict, verified_amount_usd, verification_confidence, verification_url, verification_source, close_date, date_source, date_from, round_from, date_diff_days, lead_investors, investors, source_coverage, primary_sub_industry_id`†, `secondary_tags`† |
| `deal_sources` | yes | links each deal to its source rows, keeping each source's own date, amount, round and category |
| `companies` | yes | `company_id, canonical_name, website_domain, primary_sub_industry_id`†, `secondary_tags`†, plus deal stats |
| `amount_verifications` | from CSV | web-verified amounts; reloaded from the committed `data/amount_verifications.csv` on every open |
| `row_overrides` | from CSV | manual row fixes (amount / company name / exclude); reloaded from the committed `data/row_overrides.csv` on every open, applied when deals are built |
| `review_log` | **never** | every manual decision with timestamp and note; mirrored to the committed `data/review_decisions.csv` |
| `taxonomy` | **never** | 4-level GICS-style hierarchy (sector > industry group > industry > sub-industry); empty for now |
| `category_crosswalk` | **never** | raw source label → `sub_industry_id`; empty for now |
| `deal_classification_history` | **never** | per-deal classification over time (for page 2); empty for now |

† null for now, filled by the page 2/3 work.

Ad-hoc queries: `python -c "import duckdb; print(duckdb.connect('data/reconciliation.duckdb', read_only=True).sql('select * from deals limit 5'))"`
or open the file in DBeaver or the DuckDB CLI.

---

## Testing and accuracy

```powershell
python -m pytest              # 124 tests, a few seconds
python scripts/accuracy.py    # writes reports/accuracy_latest.md
```

- `tests/test_normalize.py`: names, domains, round types (including extensions), investors, amounts, dates.
- `tests/test_scoring.py`: the matching rules, including **two different rounds from the same company
  never merge** and **an extension goes to review**.
- `tests/test_row_ids.py`: Block row ids change only with identity fields. A category change
  (also checked end to end), amount correction or name/website formatting keeps the id.
- `tests/test_pipeline.py`: end-to-end on tiny files. Covers the ingest filter, cross-source merge
  with the date discrepancy recorded, confirm and reject persisting across reruns, undo, and stable
  IDs. It also checks that `review_decisions.csv` holds no deal data, re-applies decisions on a
  fresh setup, and merges a teammate's pulled decisions without duplicates.
- `tests/test_real_ingest.py`: the real-export column map on tiny synthetic files shaped like the
  real ones. Covers the BOM and bad bytes, `--` amounts kept and backfilled, PitchBook `=HYPERLINK`
  URLs, header row 8, footer rows, status exclusion, Expected dates, CEO columns never stored,
  real round labels, archive.org links, and the schema-version rebuild.

**Synthetic sample data:** `scripts/generate_sample_data.py` (seed 42) writes about 500 rows per
source with deliberate hard cases:
- the same deal 20–60 days apart across sources
- multiple rounds per company, some less than 180 days apart
- extensions (A-1 / A+ / "Series A Extension")
- name variants ("Foo Labs" / "Foo Protocol" / "foo.xyz") and name collisions between different companies
- missing websites, blank round types, sub-$1M deals, missing amounts
- duplicates within one source

`data/sample/answer_key.csv` gives each row's `true_deal_id`, `true_company_id`, expected ingest
result and `case_tags`. `scripts/accuracy.py` runs the pipeline into a **temporary** database (your
real one and its review log are untouched) and reports:
- blocking recall
- auto-merge precision and recall
- review-queue precision
- caught recall (auto-merged or queued)
- hard-rule violations
- final deal and company precision and recall, both as built and with every review answered correctly

---

## Large files, Git, and Git LFS

- `data/raw/`, `data/parquet/`, `*.duckdb`, `.env` and `reports/` are git-ignored. From `data/`,
  only the synthetic `data/sample/` and `data/review_decisions.csv` (ids and decisions only, see
  [Handoff](#handoff-review-decisions-travel-with-the-repo)) are committed.
- GitHub rejects files over 100 MB. Real exports should stay out of git. Keep them on the shared
  drive and copy them into `data/raw/` locally.
- If you ever must version a large file, use **Git LFS** (`git lfs install`,
  `git lfs track "data/raw/*.xlsx"`, commit `.gitattributes`). LFS has storage and bandwidth quotas,
  and licensed vendor data generally shouldn't sit in a repo at all.
- Keep the GitHub repository **private**.
- **Line endings:** `.gitattributes` stores and checks out text files with LF on every OS
  (`.bat/.cmd/.ps1` keep CRLF; `.xlsx/.parquet/.duckdb` are binary). The CSV writers also emit LF,
  so regenerating the sample or exporting decisions never creates line-ending diffs.

---

## Troubleshooting

- **"Could not set lock on file" / "database is locked":** another process has the DuckDB file open.
  Close the Streamlit app before running `scripts/run_pipeline.py`, or the reverse.
- **"File in use" or odd errors in a OneDrive/SharePoint folder:** point `paths.database` in
  `settings.yaml` (or `DEALRECON_DB`) at a non-synced location such as `~/dealrecon/reconciliation.duckdb`.
- **"No input files for 'block'":** the `files.raw` glob in `column_map.yaml` doesn't match
  anything in `data/raw/`.
- **Schema changed in a new version:** delete the `.duckdb` file and rerun. Review decisions come back
  from `data/review_decisions.csv`.

---

## Roadmap: pages 2 and 3

The tables for these already exist (`taxonomy`, `category_crosswalk`, `deal_classification_history`,
and the `primary_sub_industry_id` / `secondary_tags` columns on `deals` and `companies`).

1. **Taxonomy build from clustered source labels.** Collect the distinct raw categories from
   `deal_sources.source_category` (Block "Category", PitchBook "Primary Industry Code"). Cluster
   them (text similarity or embeddings, plus deal co-occurrence across sources) into a 4-level
   GICS-style hierarchy: sector > industry group > industry > sub-industry. Store it in `taxonomy`
   and the label → sub-industry map in `category_crosswalk`, with `mapped_by` and `confidence`.
2. **Per-deal classification.** Each deal gets one **primary sub-industry** and **secondary tags**
   (for example DeFi + Payments), from the crosswalk plus the description. Write results to
   `deals.primary_sub_industry_id` / `secondary_tags`, and append every (re)classification to
   `deal_classification_history`, so reruns keep history and manual overrides.
3. **Page 2, Company Explorer.** Search companies. Show the latest classification (from the most
   recent deal, or a company-level override), the round history with Block/PitchBook values side
   by side (`deal_sources`), and how the classification changed across rounds.
   A company-level manual merge/split tool fits here too, for companies with two domains.
4. **Page 3, Taxonomy Explorer.** A sunburst (sector → sub-industry) sized by deal count or
   $ raised, with year, round and source filters, and drill-down to the deal list.
