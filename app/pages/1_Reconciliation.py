"""Page 1 - Reconciliation.

Sections:
  1. Run ingest + matching (with progress)
  2. Summary stats
  3. Tabs: Review queue | Matched | Block-only | PitchBook-only | Date discrepancies | Decisions
Sidebar filters (year, round type, amount) apply to the queue and all tables.

All SQL lives in dealrecon.queries. All writes go through dealrecon.pipeline / dealrecon.review.
"""

from __future__ import annotations

import math

import _bootstrap  # noqa: F401
import pandas as pd
import streamlit as st

from dealrecon.config import load_config
from dealrecon.db import connect
from dealrecon.pipeline import run_all
from dealrecon.queries import (DealFilters, date_discrepancies, deals_table, filter_options, has_data,
                               ingest_log, pair_detail, recent_decisions, review_queue, summary_stats)
from dealrecon.review import record_decision

st.set_page_config(page_title="Reconciliation", page_icon=":material/join:", layout="wide")
HIGHLIGHT = "background-color: rgba(255, 190, 0, 0.30)"

cfg = load_config()
st.title("Reconciliation")
st.caption(f"Data source: **{cfg.data_source}** ({cfg.data_dir})  ·  Database: {cfg.database}")


# --------------------------------------------------------------------------- helpers
def fmt_value(field: str, v) -> str:
    """Display formatting for the review card."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT:
        return "-"
    if field == "amount_usd":
        return f"${v:,.0f}"
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return str(v)


def money_m(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Convert USD columns to $M for compact display."""
    out = df.copy()
    for c in cols:
        if c in out:
            out[c] = out[c] / 1e6
    return out


MONEY_COLS = ["amount_usd", "block_amount", "pitchbook_amount"]
DEAL_COLUMN_CONFIG = {
    "amount_usd": st.column_config.NumberColumn("Amount ($M)", format="%.2f"),
    "block_amount": st.column_config.NumberColumn("Block ($M)", format="%.2f"),
    "pitchbook_amount": st.column_config.NumberColumn("PitchBook ($M)", format="%.2f"),
    "close_date": st.column_config.DateColumn("Close date"),
    "block_date": st.column_config.DateColumn("Block date"),
    "pitchbook_date": st.column_config.DateColumn("PitchBook date"),
    "date_diff_days": st.column_config.NumberColumn("Date diff (days)"),
    "amount_diff_pct": st.column_config.NumberColumn("Amount diff %", format="%.1f"),
}


def show_deals(df: pd.DataFrame, key: str, columns: list[str] | None = None) -> None:
    if df.empty:
        st.info("No deals match the current filters.")
        return
    view = money_m(df, MONEY_COLS)
    if columns:
        view = view[[c for c in columns if c in view]]
    st.caption(f"{len(df):,} deals")
    st.dataframe(view, use_container_width=True, hide_index=True, column_config=DEAL_COLUMN_CONFIG)
    st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8"), f"{key}.csv", "text/csv", key=f"dl_{key}")


CARD_FIELDS = [
    ("Company", "company_name"), ("Normalized name", "company_name_normalized"),
    ("Website domain", "website_domain"), ("Round (raw)", "round_type"),
    ("Round (normalized)", "round_type_normalized"), ("Amount (USD)", "amount_usd"),
    ("Close date", "close_date"), ("Announce date", "announce_date"),
    ("Lead investors", "lead_investors"), ("Category (raw)", "source_category"),
    ("Description", "description"), ("Source row id", "source_row_id"),
]
NO_HIGHLIGHT = {"source_row_id", "description", "source_category"}  # always differ, not informative


def render_card(p: dict, a: dict, b: dict) -> None:
    """Side-by-side comparison with differing fields highlighted, plus score breakdown."""
    col_a, col_b = f"A: {a['source']}", f"B: {b['source']}" + (" (2)" if a["source"] == b["source"] else "")
    rows, differs = [], []
    for label, field in CARD_FIELDS:
        va, vb = fmt_value(field, a.get(field)), fmt_value(field, b.get(field))
        rows.append({"Field": label, col_a: va, col_b: vb})
        differs.append(field not in NO_HIGHLIGHT and va.strip().lower() != vb.strip().lower())
    card = pd.DataFrame(rows).set_index("Field")
    flags = dict(zip(card.index, differs))
    styled = card.style.apply(lambda r: [HIGHLIGHT if flags[r.name] else ""] * len(r), axis=1)

    left, right = st.columns([3, 2])
    with left:
        st.dataframe(styled, use_container_width=True, height=(len(card) + 1) * 35 + 3)
    with right:
        st.metric("Total score", f"{p['total_score']:.2f}",
                  help="Weighted average of the feature scores (config/matching.yaml)")
        st.markdown(f"**Why it's here:** {p['reason']}")
        st.caption(f"Pass: {p['match_pass']}  ·  blocked on: {p['block_keys']}  ·  algorithm said: {p['algo_status']}")
        detail = {
            "domain": {1.0: "same", 0.0: "different"}.get(p["score_domain"], "missing on a side"),
            "name": f"similarity {100 * p['score_name']:.0f}/100",
            "round": p["round_relation"],
            "date": f"{p['date_gap_days']} days apart",
            "amount": f"{p['amount_diff_pct']:.0f}% apart",
            "investors": "missing on a side" if pd.isna(p["score_investors"]) else f"{100 * p['score_investors']:.0f}% overlap",
        }
        weights = cfg.matching["weights"]
        breakdown = pd.DataFrame([{"Feature": f, "Score": p[f"score_{f}"], "Weight": weights[f], "Detail": detail[f]}
                                  for f in ["domain", "name", "round", "date", "amount", "investors"]])
        st.dataframe(breakdown, hide_index=True, use_container_width=True, column_config={
            "Score": st.column_config.ProgressColumn("Score", min_value=0.0, max_value=1.0, format="%.2f")})


# --------------------------------------------------------------------------- 1. run
c_run, c_help = st.columns([1, 3])
run_clicked = c_run.button("Run ingest + matching", type="primary", use_container_width=True)
c_help.caption("Re-reads the source files, re-matches everything, and rebuilds deals and companies. "
               "Manual review decisions are kept and re-applied.")
if run_clicked:
    bar = st.progress(0.0, text="Starting...")
    try:
        summary = run_all(cfg, progress=lambda f, m: bar.progress(min(max(f, 0.0), 1.0), text=m))
        st.session_state["last_run"] = summary
        st.session_state["skipped"] = set()
        bar.empty()
        b = summary["matching"]["blocking"]
        st.success(f"Done in {summary['seconds']}s: {summary['ingest']['rows_read']:,} rows read, "
                   f"{b['candidate_pairs']:,} candidate pairs from blocking "
                   f"(all-vs-all would be {b['all_vs_all_pairs']:,}), "
                   f"{summary['clustering']['deals']:,} deals, {summary['clustering']['companies']:,} companies.")
    except Exception as exc:  # show the error in the page rather than a blank screen
        bar.empty()
        st.error(f"Pipeline failed: {exc}")
        st.exception(exc)
if "last_run" in st.session_state:
    with st.expander("Last run details (JSON)"):
        st.json(st.session_state["last_run"], expanded=False)

try:
    con = connect(cfg)
except Exception as exc:
    st.error(f"Could not open the database ({exc}). Is another process (e.g. scripts/run_pipeline.py) using it?")
    st.stop()

try:
    if not has_data(con):
        st.info("No reconciled data yet. Click **Run ingest + matching** to start.")
        st.stop()

    # ----------------------------------------------------------------------- 2. stats
    s = summary_stats(con)
    bs = s["by_source"]
    r1 = st.columns(5)
    r1[0].metric("Block rows", f"{bs.get('block', {}).get('rows_read', 0):,}")
    r1[1].metric("PitchBook rows", f"{bs.get('pitchbook', {}).get('rows_read', 0):,}")
    r1[2].metric("Dropped on ingest", f"{sum(v.get('dropped', 0) for v in bs.values()):,}",
                 help=f"Below ${cfg.min_amount_usd:,.0f}, or missing amount / date / name. Details below.")
    r1[3].metric("Candidate pairs", f"{s['candidate_pairs']:,}", help="Pairs produced by blocking")
    r1[4].metric("Companies", f"{s['companies']:,}")
    r2 = st.columns(5)
    r2[0].metric("Auto-merged pairs", f"{s['auto_merged']:,}")
    r2[1].metric("Needs review", f"{s['needs_review']:,}")
    r2[2].metric("Matched across sources", f"{s['matched']:,}", help="Deals with both a Block and a PitchBook row")
    r2[3].metric("Block-only deals", f"{s['block_only']:,}")
    r2[4].metric("PitchBook-only deals", f"{s['pitchbook_only']:,}")
    with st.expander("Ingest log and dropped rows"):
        st.dataframe(ingest_log(con), hide_index=True, use_container_width=True)
        st.dataframe(s["drops"], hide_index=True, use_container_width=True)

    # ----------------------------------------------------------------------- sidebar filters
    opts = filter_options(con)
    with st.sidebar:
        st.header("Filters")
        f = DealFilters()
        if opts["year_min"] and opts["year_max"] and opts["year_min"] < opts["year_max"]:
            f.year_min, f.year_max = st.slider("Close year", opts["year_min"], opts["year_max"],
                                               (opts["year_min"], opts["year_max"]))
        f.round_types = st.multiselect("Round type", opts["round_types"]) or None
        amax = math.ceil((opts["amount_max"] or 0) / 1e6)
        lo = st.number_input("Min amount ($M)", min_value=0.0, value=0.0, step=1.0)
        hi = st.number_input("Max amount ($M)", min_value=0.0, value=float(amax), step=10.0)
        f.amount_min_usd = lo * 1e6 if lo > 0 else None
        f.amount_max_usd = hi * 1e6 if hi < amax else None

    # ----------------------------------------------------------------------- 3. tabs
    t_review, t_matched, t_block, t_pb, t_dates, t_log = st.tabs(
        [f"Review queue ({s['needs_review']:,})", "Matched", "Block-only", "PitchBook-only",
         "Date discrepancies", "Decisions"])

    with t_review:
        queue = review_queue(con, f)
        skipped: set = st.session_state.setdefault("skipped", set())
        pending = queue[~queue["pair_id"].isin(skipped)]
        st.caption(f"{len(pending):,} pairs waiting (filtered from {s['needs_review']:,}); "
                   f"{len(skipped)} skipped this session.")
        if pending.empty:
            st.success("Nothing left to review with the current filters.")
            if skipped and st.button("Show skipped pairs again"):
                st.session_state["skipped"] = set()
                st.rerun()
        else:
            labels = {r.pair_id: f"{r.company_a} ({r.source_a}, {r.round_a or 'no round'})  vs  "
                                 f"{r.company_b} ({r.source_b}, {r.round_b or 'no round'})  ·  score {r.total_score:.2f}"
                      for r in pending.itertuples(index=False)}
            # The key changes as the queue shrinks, so a decided pair is never left selected.
            pid = st.selectbox("Pair", list(labels), format_func=labels.get, key=f"pair_{len(pending)}")
            detail = pair_detail(con, pid)
            if detail:
                render_card(*detail)
                note = st.text_input("Note (optional)", key=f"note_{pid}")
                b1, b2, b3, _ = st.columns([1, 1, 1, 3])
                if b1.button("Confirm Match", type="primary", use_container_width=True):
                    record_decision(con, cfg, pid, "confirmed", note)
                    st.toast("Confirmed: deals updated")
                    st.rerun()
                if b2.button("Not a Match", use_container_width=True):
                    record_decision(con, cfg, pid, "rejected", note)
                    st.toast("Marked as not a match")
                    st.rerun()
                if b3.button("Skip", use_container_width=True):
                    record_decision(con, cfg, pid, "skipped", note, rebuild=False)
                    skipped.add(pid)
                    st.rerun()
            with st.expander("Whole queue"):
                st.dataframe(pending, hide_index=True, use_container_width=True)

    with t_matched:
        show_deals(deals_table(con, "block+pitchbook", f), "matched")
    with t_block:
        show_deals(deals_table(con, "block", f), "block_only",
                   ["deal_id", "company_name", "website_domain", "round_type", "amount_usd", "close_date",
                    "block_round", "block_category", "lead_investors", "n_source_rows"])
    with t_pb:
        show_deals(deals_table(con, "pitchbook", f), "pitchbook_only",
                   ["deal_id", "company_name", "website_domain", "round_type", "amount_usd", "close_date",
                    "pitchbook_round", "pitchbook_category", "lead_investors", "n_source_rows"])
    with t_dates:
        st.caption("Matched deals whose Block and PitchBook dates differ, largest gap first. "
                   "The deal's close_date comes from the source named in date_source.")
        show_deals(date_discrepancies(con, f), "date_discrepancies",
                   ["deal_id", "company_name", "round_type", "date_diff_days", "close_date", "date_source",
                    "block_date", "pitchbook_date", "block_amount", "pitchbook_amount", "amount_diff_pct"])

    with t_log:
        log_df = recent_decisions(con)
        if log_df.empty:
            st.info("No manual decisions yet.")
        else:
            st.dataframe(log_df.drop(columns=["source_row_id_a", "source_row_id_b"]),
                         hide_index=True, use_container_width=True)
            # Latest decision per pair (log_df is newest-first); only live confirm/reject can be undone.
            latest = log_df[log_df["pair_id"].notna() & (log_df["decision"] != "skipped")].drop_duplicates("pair_id")
            undoable = latest[latest["decision"].isin(["confirmed", "rejected"])]
            if not undoable.empty:
                undo_labels = {r.pair_id: f"{r.decision}: {r.company_a} vs {r.company_b} ({r.decided_at:%Y-%m-%d %H:%M})"
                               for r in undoable.itertuples(index=False)}
                c1, c2 = st.columns([3, 1])
                choice = c1.selectbox("Undo a decision (returns the pair to the algorithm's verdict)",
                                      list(undo_labels), format_func=undo_labels.get)
                if c2.button("Undo", use_container_width=True):
                    record_decision(con, cfg, choice, "reset", "undo from Decisions tab")
                    st.rerun()
finally:
    con.close()
