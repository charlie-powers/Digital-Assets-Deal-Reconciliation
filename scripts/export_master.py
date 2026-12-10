"""Export the master list: reports/master_list_<date>.xlsx and .csv (git-ignored: licensed data).

CSV: every column of the Master list (the app's full CSV export): Consolidation | PitchBook |
The Block, each source with ALL its original columns, plus where each consolidated amount /
date / round came from ("Amount from" / "Date from" / "Round from") and the deal status.

Sheets (xlsx)
  Master list  one row per deal: Consolidation | PitchBook | The Block default columns (as in the
               app's Master list tab) plus where the amount / date / round came from and the deal id
  Summary      deals and $ raised by year, by round and by source coverage
  About        how the list was built, scope rules, source cut-off dates, how the review was decided, caveats
  Excluded     every source row not in the master list (ingest filter or manual fix) with its reason
               (also written as reports/excluded_rows_<date>.csv)

Usage:  python scripts/export_master.py [--out PATH]
Opens the database read-only (retries while the app holds it), so the app can stay running.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

import _bootstrap  # noqa: F401
import duckdb
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from dealrecon.config import load_config
from dealrecon.master import GROUPS, col, export_csv, group_of, master_list
from dealrecon.queries import EXCLUDED_ROWS_SQL

FILL = {"consolidation": "D9EAD3", "pitchbook": "D6E4FF", "block": "FFE5CC"}
EXTRA = ["Amount from", "Date from", "Round from", "Sources", "Deal ID", "Company ID"]


def open_ro(cfg, tries: int = 600) -> duckdb.DuckDBPyConnection:
    for _ in range(tries):
        try:
            return duckdb.connect(str(cfg.database), read_only=True)
        except duckdb.IOException:
            time.sleep(0.5)
    sys.exit("The database stayed locked; try again in a moment.")


def review_stats(con) -> pd.DataFrame:
    """Latest decision per pair, grouped by how it was made."""
    df = con.execute("""
        SELECT decision, coalesce(note, '') AS note FROM (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset'))
        WHERE rn = 1 AND decision IN ('confirmed', 'rejected')""").df()
    how = pd.Series("Reviewed by hand", index=df.index)
    how[df["note"].str.startswith("accepted AI pre-review")] = "Accepted AI recommendation (bulk)"
    how[df["note"].str.startswith("Conflicts view")] = "Decided per company (Conflicts tab)"
    how[df["note"].str.startswith("auto-decided")] = "Decided by rule (no credible source either way)"
    how[df["note"].str.startswith("tranches of one round") | df["note"].str.contains("manual merge", case=False)] = \
        "Manual merge of tranches"
    out = (df.assign(how=how, decision=df["decision"].map({"confirmed": "Match", "rejected": "Not a match"}))
             .pivot_table(index="how", columns="decision", aggfunc="size", fill_value=0))
    out["Total"] = out.sum(axis=1)
    return out.reset_index().rename(columns={"how": "How decided"})


def write_df(ws, df: pd.DataFrame, start_row: int = 1, money: tuple[str, ...] = ()) -> int:
    for j, c in enumerate(df.columns, 1):
        cell = ws.cell(start_row, j, c)
        cell.font = Font(bold=True)
    for i, row in enumerate(df.itertuples(index=False), start_row + 1):
        for j, v in enumerate(row, 1):
            cell = ws.cell(i, j, None if pd.isna(v) else v)
            if df.columns[j - 1] in money:
                cell.number_format = "#,##0.0"
    return start_row + len(df) + 2


SOURCE_NAMES = {"block": "The Block", "pitchbook": "PitchBook"}
REASONS = {
    "below_threshold": "under the $1M floor (no notable investor)",
    "excluded_status": "deal not completed (Deal Status: {status})",
    "missing_name": "no company name",
    "missing_amount": "no amount",
    "out_of_scope_company": "out of scope: not a crypto / digital-asset company",
    "before_scope_date": "out of scope: dated before {min_date}",
}


def excluded_rows(con, cfg) -> pd.DataFrame:
    """Every source row not in the master list: dropped at ingest (drop_reason) or excluded by a
    manual row fix (row_overrides exclude), with a reason in words."""
    from dealrecon.undated import find_undated_matches
    df = con.execute(f"""
        SELECT n.source, n.source_row_id, n.company_name, coalesce(n.close_date, n.announce_date)::DATE AS date,
               n.amount_usd / 1e6 AS amount_m, n.round_type, n.deal_status, n.drop_reason,
               n.source_row_id IN ({EXCLUDED_ROWS_SQL}) AS manual, o.note,
               f.amount_usd / 1e6 AS floor_amount_m, f.amount_from AS floor_from
        FROM normalized_deals n
        LEFT JOIN floor_excluded f USING (source_row_id)
        LEFT JOIN (SELECT source_row_id, note FROM row_overrides WHERE field = 'exclude'
                   QUALIFY row_number() OVER (PARTITION BY source_row_id ORDER BY set_at DESC) = 1) o
          USING (source_row_id)
        WHERE NOT n.included OR n.source_row_id IN ({EXCLUDED_ROWS_SQL}) OR f.source_row_id IS NOT NULL
        ORDER BY n.source, date NULLS FIRST, n.company_name""").df()
    und = find_undated_matches(con, cfg).set_index("source_row_id")["n_matches"].to_dict()
    min_date = cfg.scope.get("min_date", "")

    def reason(r) -> tuple[str, str]:
        if r.manual:
            return "manual fix", (r.note or "excluded by hand")
        if pd.notna(r.floor_amount_m):
            return "floor", (f"below the $1M floor after a correction: the deal's amount is ${r.floor_amount_m:,.2f}M "
                             f"(from {r.floor_from}); no notable investor")
        if r.drop_reason == "missing_date":
            n = und.get(r.source_row_id)
            if n is None:
                return "ingest", "no close or announcement date (and under the $1M floor)"
            if n > 1:
                return "ingest", f"no close or announcement date; {n} deals of the company have this amount (ambiguous)"
            return "ingest", "no close or announcement date; no deal of the same company with this amount"
        text = REASONS.get(r.drop_reason, r.drop_reason or "")
        return "ingest", text.format(status=r.deal_status or "blank", min_date=min_date)

    by, why = zip(*[reason(r) for r in df.itertuples(index=False)]) if len(df) else ((), ())
    return pd.DataFrame({"Source": df["source"].map(SOURCE_NAMES), "Source row": df["source_row_id"],
                         "Company": df["company_name"], "Date": df["date"], "Amount ($M)": df["amount_m"],
                         "Source round": df["round_type"], "Deal status": df["deal_status"],
                         "Excluded by": list(by), "Reason": list(why)})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    cfg = load_config()
    out = args.out or cfg.root / "reports" / f"master_list_{date.today().isoformat()}.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)

    con = open_ro(cfg)
    try:
        df, cols = master_list(con, cfg)
        stats = review_stats(con)
        queue = con.execute("SELECT count(*) FROM match_candidates WHERE status = 'needs_review'").fetchone()[0]
        n_rows = con.execute("SELECT count(*) FROM deal_sources").fetchone()[0]
        overrides = con.execute("SELECT count(*) FROM row_overrides").fetchone()[0]
        excluded_all = excluded_rows(con, cfg)
        n_undated_out = int(excluded_all["Reason"].str.startswith("no close or announcement date; no deal").sum())
        stages = ('pre-seed', 'seed', 'series A', 'series B', 'series C', 'series D', 'series E', 'series F', 'series G+')
        n_stage_conflict = con.execute(f"""
            WITH r AS (SELECT deal_id, source, any_value(round_type_normalized) AS rt FROM deal_sources
                       WHERE round_type_normalized IN {stages} GROUP BY ALL)
            SELECT count(*) FROM r p JOIN r b ON p.deal_id = b.deal_id
            WHERE p.source = 'pitchbook' AND b.source = 'block' AND p.rt <> b.rt""").fetchone()[0]
        n_first, n_jan1 = con.execute("""
            SELECT count(*) FILTER (WHERE day(close_date) = 1),
                   count(*) FILTER (WHERE day(close_date) = 1 AND month(close_date) = 1) FROM deals""").fetchone()
        cutoffs = con.execute("""
            SELECT source, max(coalesce(close_date, announce_date))::DATE AS latest
            FROM normalized_deals WHERE included GROUP BY source""").df().set_index("source")["latest"].to_dict()
        # Rows taken out of the master list by hand ("not a funding round"), for the About sheet.
        excluded = con.execute(f"""
            SELECT n.source AS "Source", n.source_row_id AS "Source row", n.company_name AS "Company",
                   coalesce(n.close_date, n.announce_date)::DATE AS "Date", n.amount_usd / 1e6 AS "Amount ($M)",
                   n.round_type AS "Source round", o.note AS "Reason"
            FROM normalized_deals n
            JOIN (SELECT source_row_id, note FROM row_overrides WHERE field = 'exclude'
                  QUALIFY row_number() OVER (PARTITION BY source_row_id ORDER BY set_at DESC) = 1) o
              USING (source_row_id)
            WHERE n.source_row_id IN ({EXCLUDED_ROWS_SQL})
            ORDER BY "Date" """).df()
    finally:
        con.close()

    csv_out = out.with_suffix(".csv")
    csv_out.write_bytes(export_csv(df, cols["export"]))
    print(f"wrote {csv_out}  ({len(df):,} deals, {len(cols['export'])} columns)")

    shown = cols["default"] + [col("consolidation", f) for f in EXTRA]
    master = df[shown].copy()
    for c in master.columns:
        if c.endswith("Date"):
            master[c] = pd.to_datetime(master[c]).dt.date

    wb = Workbook()
    ws = wb.active
    ws.title = "Master list"
    # row 1: group bands, row 2: field names
    j = 1
    for g, label in GROUPS.items():
        span = [c for c in shown if group_of(c) == g]
        ws.cell(1, j, label).font = Font(bold=True)
        ws.merge_cells(start_row=1, start_column=j, end_row=1, end_column=j + len(span) - 1)
        for k in range(len(span)):
            ws.cell(1, j + k).fill = PatternFill("solid", fgColor=FILL[g])
            ws.cell(2, j + k).fill = PatternFill("solid", fgColor=FILL[g])
        j += len(span)
    # group order in `shown` is consolidation defaults, pb, block, then consolidation extras: reorder
    ordered = sorted(shown, key=lambda c: (list(GROUPS).index(group_of(c)), shown.index(c)))
    master = master[ordered]
    for jj, c in enumerate(ordered, 1):
        cell = ws.cell(2, jj, c.split(": ", 1)[1])
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    for i, row in enumerate(master.itertuples(index=False), 3):
        for jj, v in enumerate(row, 1):
            ws.cell(i, jj, None if (v is None or (isinstance(v, float) and v != v) or v is pd.NaT) else v)
    for jj, c in enumerate(ordered, 1):
        letter = get_column_letter(jj)
        field = c.split(": ", 1)[1]
        width = {"Company": 28, "Category": 26, "Round": 16, "Deal ID": 16, "Date from": 22,
                 "Amount from": 22, "Round from": 14, "Sources": 16, "Status": 16}.get(field, 12)
        ws.column_dimensions[letter].width = width
        fmt = "#,##0.00" if field.endswith("($M)") else "yyyy-mm-dd" if field.endswith("Date") else None
        if fmt:
            for r in range(3, len(master) + 3):
                ws[f"{letter}{r}"].number_format = fmt
    ws.freeze_panes = "B3"
    ws.auto_filter.ref = f"A2:{get_column_letter(len(ordered))}{len(master) + 2}"

    # Summary
    s = wb.create_sheet("Summary")
    amt, dt = col("consolidation", "Amount ($M)"), col("consolidation", "Date")
    has_pb, has_b = df[col("pitchbook", "Company")].notna(), df[col("block", "Company")].notna()
    cov = pd.Series("Both sources", index=df.index).where(has_pb & has_b,
                                                          pd.Series("PitchBook only", index=df.index).where(has_pb, "The Block only"))
    dtype = df[col("consolidation", "Deal type")]
    full = df.assign(Coverage=cov, Year=pd.to_datetime(df[dt]).dt.year, Round=df[col("consolidation", "Round")],
                     **{"Deal type": dtype, "Status": df[col("consolidation", "Status")]})
    counted = dtype != "commitment"        # commitments (pledged capital) are not counted in the totals
    base = full[counted]
    agg = lambda g, b=None: (base if b is None else b).groupby(g).agg(   # noqa: E731
        **{"Deals": (amt, "size"), "Disclosed": (amt, "count"), "Raised ($M)": (amt, "sum")}).reset_index()
    both = int((base["Coverage"] == "Both sources").sum())    # same count as the Coverage table
    s.cell(1, 1, f"Master list as of {date.today().isoformat()}: {len(df):,} deals from {n_rows:,} source rows; "
                 f"{len(base):,} counted below ({both:,} in both sources)").font = Font(bold=True, size=12)
    s.cell(2, 1, f"Totals below exclude the {int((~counted).sum()):,} commitments (pledged capital, not a "
                 f"raise; ${full.loc[~counted, amt].sum():,.1f}M) -- see the Deal type table.")
    r = write_df(s, agg("Coverage"), 3, money=("Raised ($M)",))
    by_year = agg("Year").sort_values("Year", ascending=False)
    by_year["Year"] = by_year["Year"].astype("Int64")
    r = write_df(s, by_year, r, money=("Raised ($M)",))
    r = write_df(s, agg("Round").sort_values("Raised ($M)", ascending=False), r, money=("Raised ($M)",))
    r = write_df(s, agg("Status").sort_values("Deals", ascending=False), r, money=("Raised ($M)",))
    write_df(s, agg("Deal type", full).sort_values("Deals", ascending=False), r, money=("Raised ($M)",))
    for letter, w in zip("ABCD", (18, 10, 10, 14)):
        s.column_dimensions[letter].width = w

    # About
    a = wb.create_sheet("About")
    lines = [
        ("How this list was built", True),
        ("The Block and PitchBook exports were matched pair by pair (company, website, round, date, amount, investors). "
         "Pairs the algorithm was sure about were merged automatically; the rest were reviewed.", False),
        ("Each row is one deal. Consolidation = the reconciled values. PitchBook / The Block = each source's original "
         "values, never edited (a deal in one source only has the other group blank).", False),
        ("Amount: a reviewer's manual amount or row correction > web-verified amount (high / medium) > an AI "
         "pre-review correction the reviewer accepted > PitchBook > The Block ('Amount from'). "
         "Date: a reviewer's date > an accepted AI date correction > PitchBook close date > earliest Block "
         "announce date ('Date from'). Round: a reviewer's round > an accepted AI round correction > the more "
         "specific source round ('Round from'). Company: one canonical name per company -- the most frequent "
         "PitchBook name with PitchBook's industry / ticker suffix stripped, else the longest untruncated name; "
         "different companies with the same name get a short disambiguator (HQ city, else PitchBook's own "
         "suffix or the website), e.g. \"Beam (Tel Aviv)\". Consolidation Company ID identifies the company.", False),
        ("Status: reviewed (a reviewer or the review rules decided a possible duplicate), auto-merged (merged by "
         "the algorithm), unreviewed possible duplicate (still in the review queue), unique (no merge: any possible "
         "duplicates were rejected).", False),
        ("Consolidation category is filled only where both sources' categories match exactly; the taxonomy "
         "(next step) will fill the rest.", False),
        ("Deal type: VC round / token sale / commitment / grant / crowdfunding, from the source round labels; "
         "the Summary totals exclude commitments.", False),
        ("", False),
        ("Scope", True),
        (f"$1M floor: deals under ${cfg.min_amount_usd / 1e6:,.0f}M are left out, unless an investor is on the "
         "notable-investor list (config/notable_investors.yaml), then the deal is kept. Undisclosed amounts are "
         "kept.", False),
        ("Completed deals only: PitchBook rows whose Deal Status is not Completed (failed, cancelled, upcoming) "
         "are left out.", False),
        ("Tranche rule: a round raised in tranches is one deal at the combined total, dated at the final close.",
         False),
        (f"Out of scope: deals dated before {cfg.scope.get('min_date', 'n/a')}, and non-crypto conglomerates "
         f"that matched the export keywords ({', '.join(e.get('name', '') for e in cfg.scope.get('exclude_companies') or [])})"
         ". Undated PitchBook rows join an existing deal of the same company with the same amount; the rest "
         "are left out.", False),
        ("Source cut-off dates (latest deal date in each export): "
         + "; ".join(f"{SOURCE_NAMES.get(k, k)} {str(v)[:10]}" for k, v in sorted(cutoffs.items())) + ".", False),
        (f"Every row left out (at ingest or by a manual fix) is on the Excluded sheet with its reason: "
         f"{len(excluded_all):,} rows.", False),
        ("", False),
        ("Open questions for Joe", True),
        ("Pre-2016 deals, token sales and grants are kept for now; filter them out with the Date and "
         "Consolidation Deal type columns if they are out of scope.", False),
        (f"{n_undated_out:,} undated PitchBook deals (no close or announcement date, no matching deal of the same "
         "company and amount) are on the Excluded sheet.", False),
        (f"The Block's export ends {str(cutoffs.get('block', ''))[:10]}, so later deals are PitchBook-only.", False),
        ("", False),
        ("How the review queue was decided", True),
    ]
    for i, (text, bold) in enumerate(lines, 1):
        c = a.cell(i, 1, text)
        c.font = Font(bold=bold)
        c.alignment = Alignment(wrap_text=True)
    r = write_df(a, stats, len(lines) + 1)
    notes = [
        ("Caveats", True),
        (f"Where the two sources name different stages ({n_stage_conflict:,} merged deals), the list uses "
         "PitchBook's label unless a reviewer chose otherwise ('Round from').", False),
        (f"{n_first:,} deals are dated the 1st of a month, {n_jan1:,} of them on January 1: usually the source "
         "only knew the month or the year. Where PitchBook's date is January 1 and The Block has a specific "
         "announcement date, the list uses The Block's date.", False),
        ("Polymarket's two 2026 $1B PitchBook rows (Apr and Sep 2026) are unverified: no credible source "
         "confirms either round.", False),
        (f"Deals that a correction put below the $1M floor, with no notable investor, are left out "
         f"(Excluded sheet, 'floor').", False),
        ("'Decided by rule' pairs had no credible public source either way. Ambiguous pairs lean Match (one deal) "
         "so a round is not counted twice; this can merge a few genuinely separate small or undisclosed deals.", False),
        ("A standard accelerator / incubator check (YC, a16z CSX, Alliance DAO, Techstars...) is a separate deal "
         "from the round that follows, unless the source says the round's total includes it.", False),
        (f"Manual row fixes applied: {overrides} (currency conversions, a misattributed company, non-funding rows "
         "excluded (listed below), valuations recorded as amounts). Pairs still in the review queue: "
         f"{queue}.", False),
        ("In scope (crypto/digital assets): some PitchBook rows matched the export's \"blockchain\" keyword but "
         "are not crypto or digital-asset companies. They are kept here for now; the taxonomy (next step) will "
         "tag them so they can be filtered out.", False),
        ("Open questions and data issues from the AI pre-review: docs/prereview_notes.md in the repository.", False),
        ("", False),
        (f"Rows excluded from the master list (manual fix: not a funding round): {len(excluded)}", True),
    ]
    for i, (text, bold) in enumerate(notes, r):
        c = a.cell(i, 1, text)
        c.font = Font(bold=bold)
        c.alignment = Alignment(wrap_text=True)
    write_df(a, excluded, r + len(notes), money=("Amount ($M)",))
    a.column_dimensions["A"].width = 110
    for letter in "BCD":
        a.column_dimensions[letter].width = 14

    # Excluded: every source row not in the master list, with the reason
    x = wb.create_sheet("Excluded")
    x.cell(1, 1, f"Source rows not in the master list: {len(excluded_all):,}").font = Font(bold=True, size=12)
    write_df(x, excluded_all, 3, money=("Amount ($M)",))
    for letter, w in zip("ABCDEFGHI", (11, 24, 34, 12, 12, 28, 14, 16, 90)):
        x.column_dimensions[letter].width = w
    x.freeze_panes = "A4"
    if len(excluded_all):   # filter buttons on the header row
        x.auto_filter.ref = f"A3:{get_column_letter(excluded_all.shape[1])}{3 + len(excluded_all)}"
    excluded_all.to_csv(out.with_name(out.stem.replace("master_list", "excluded_rows") + ".csv"), index=False)

    wb.save(out)
    print(f"wrote {out}  ({len(df):,} deals)")


if __name__ == "__main__":
    main()
