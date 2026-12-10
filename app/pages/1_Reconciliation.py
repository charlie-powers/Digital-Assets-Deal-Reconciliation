"""Page 1 - Reconciliation.

Sections:
  1. Run ingest + matching (with progress)
  2. Summary stats
  3. Tabs: Review queue | Conflicts | AI pre-review (incl. bulk approval) | Master list (incl. manual merge of deals) | Matched | Block-only | PitchBook-only | Date discrepancies |
           Verified amounts | Decisions
Sidebar filters (year, round type, amount) apply to the queue and all tables.

All SQL lives in dealrecon.queries. All writes go through dealrecon.pipeline / dealrecon.review.
"""

from __future__ import annotations

import html
import math

import _bootstrap  # noqa: F401
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from dealrecon.clustering import build_deals_and_companies, preview_merge
from dealrecon.manual_merge import list_merges, merge_deals, undo_merge
from dealrecon.prereview_file import corrections_of, latest_prereview
from dealrecon.config import load_config
from dealrecon.db import connect, connection
from dealrecon.flags_file import read_flags
from dealrecon.queue_groups import DUP_RISK, bulk_status, conflict_groups, duplicate_risk, row_suggestion_conflicts
from dealrecon.master import GROUPS as MASTER_GROUPS
from dealrecon.master import col as mcol
from dealrecon.master import export_csv as export_master_csv
from dealrecon.master import filter_master, group_of, master_list
from dealrecon.master import summary as master_summary
from dealrecon.pipeline import run_all
from dealrecon.queries import (DealFilters, amount_checks, date_discrepancies, deals_table, filter_options, has_data,
                               ingest_log, pair_detail, queued_pairs, recent_decisions, review_queue,
                               summary_stats)
from dealrecon.review import clean_corrections, record_decision
from dealrecon.verifications_file import record_manual_amount

st.set_page_config(page_title="Reconciliation", page_icon=":material/join:", layout="wide")
HIGHLIGHT = "background-color: rgba(255, 190, 0, 0.30)"
# Master list column groups (translucent, so they read in light and dark themes)
GROUP_STYLE = {"consolidation": "background-color: rgba(46, 160, 67, 0.16)",
               "pitchbook": "background-color: rgba(56, 132, 255, 0.14)",
               "block": "background-color: rgba(255, 140, 0, 0.14)"}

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


def md_safe(text) -> str:
    """Escape $ so Streamlit markdown doesn't render "$2M ... $3M" as math."""
    return str(text).replace("$", r"\$")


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
    ("Description", "description"), ("Source link", "source_link"), ("Source row id", "source_row_id"),
]
NO_HIGHLIGHT = {"source_row_id", "description", "source_category", "source_link"}  # always differ
LINK_LABELS = {"block": "The Block deal page", "pitchbook": "View on PitchBook"}
LINK_COLUMNS = {src: scfg.get("link_column") for src, scfg in cfg.sources.items() if scfg.get("link_column")}


def cell_html(field: str, side: dict) -> str:
    """One comparison-table cell; links become clickable (http/https only)."""
    if field == "source_link":
        url = side.get("source_link")
        if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
            label = LINK_LABELS.get(side["source"], "Open source page")
            return (f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                    f"{html.escape(label)} &#8599;</a>")
        return "-"
    return html.escape(fmt_value(field, side.get(field)))


def render_card(p: dict, a: dict, b: dict) -> None:
    """Side-by-side comparison with differing fields highlighted, plus score breakdown."""
    col_a, col_b = f"A: {a['source']}", f"B: {b['source']}" + (" (2)" if a["source"] == b["source"] else "")
    body = []
    for label, field in CARD_FIELDS:
        va, vb = fmt_value(field, a.get(field)), fmt_value(field, b.get(field))
        differs = field not in NO_HIGHLIGHT and va.strip().lower() != vb.strip().lower()
        style = f' style="{HIGHLIGHT}"' if differs else ""
        body.append(f"<tr{style}><th>{html.escape(label)}</th><td>{cell_html(field, a)}</td>"
                    f"<td>{cell_html(field, b)}</td></tr>")
    table = (
        "<style>.dr-card{width:100%;border-collapse:collapse;font-size:0.9rem}"
        ".dr-card th,.dr-card td{border:1px solid rgba(128,128,128,0.3);padding:4px 8px;text-align:left;"
        "vertical-align:top}.dr-card thead th{font-weight:600}.dr-card tbody th{font-weight:500;white-space:nowrap}"
        ".dr-card td{word-break:break-word}</style>"
        f'<table class="dr-card"><thead><tr><th>Field</th><th>{html.escape(col_a)}</th>'
        f"<th>{html.escape(col_b)}</th></tr></thead><tbody>{''.join(body)}</tbody></table>"
    )

    left, right = st.columns([3, 2])
    with left:
        st.markdown(table, unsafe_allow_html=True)
    with right:
        st.metric("Total score", f"{p['total_score']:.2f}",
                  help="Weighted average of the feature scores (config/matching.yaml)")
        st.markdown(f"**Why it's here:** {md_safe(p['reason'])}")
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


# --------------------------------------------------------------------------- review helpers
# Buttons carry their shortcut in the label; the key handler below clicks the button
# whose label ends with "[Y]" / "[N]" / "[S]".
BTN_MATCH, BTN_NO, BTN_SKIP = "Match  [Y]", "Not a match  [N]", "Skip  [S]"

KEYBOARD_JS = """
<script>
(function () {
  const P = window.parent, doc = P.document;
  if (P.__dealreconKeys) doc.removeEventListener("keydown", P.__dealreconKeys, true);
  let busyUntil = 0;
  P.__dealreconKeys = function (e) {
    if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target, tag = (t && t.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (t && t.isContentEditable)) return;
    const tagKey = {y: "[Y]", n: "[N]", s: "[S]"}[e.key.toLowerCase()];
    if (!tagKey || Date.now() < busyUntil) return;
    const btn = Array.from(doc.querySelectorAll("button")).find(
      b => b.innerText.trim().endsWith(tagKey) && b.offsetParent !== null && !b.disabled);
    if (!btn) return;
    e.preventDefault();
    busyUntil = Date.now() + 800;   // ignore key bounce while the page reruns
    btn.click();
  };
  doc.addEventListener("keydown", P.__dealreconKeys, true);
})();
</script>
"""


def decide(pid: str, decision: str, next_pid: str | None) -> None:
    """Button callback: record the decision, then advance to the next pair.

    Runs before the page re-renders, so it opens its own connection."""
    note = st.session_state.get(f"note_{pid}")
    keep_date = st.session_state.get(f"datepick_{pid}") if decision == "confirmed" else None
    manual_m = st.session_state.get(f"amount_{pid}") if decision == "confirmed" else None
    round_pick = st.session_state.get(f"roundpick_{pid}") if decision == "confirmed" else None
    round_typed = (st.session_state.get(f"round_typed_{pid}") or "").strip() if round_pick == TYPE_ROUND else None
    round_from = round_pick if round_pick not in (None, TYPE_ROUND) else None
    fixes = row_fixes(pid) if decision in ("confirmed", "rejected") else None
    try:
        clean_corrections(fixes)   # check before anything is saved
    except ValueError as exc:
        st.session_state["decision_error"] = f"Not saved: {exc}"
        return
    with connection(cfg) as c:
        if manual_m:   # saved to data/amount_verifications.csv (confidence "manual") before the merge rebuild
            row_a = c.execute("SELECT source_row_id_a FROM match_candidates WHERE pair_id = ?", [pid]).fetchone()[0]
            record_manual_amount(c, cfg.amount_verifications, row_a, manual_m * 1e6,
                                 (st.session_state.get(f"amount_url_{pid}") or "").strip(), note)
        record_decision(c, cfg, pid, decision, note, rebuild=decision != "skipped", date_from_row=keep_date,
                        round_from_row=round_from, round_typed=round_typed or None, corrections=fixes)
    if decision == "skipped":
        st.session_state.setdefault("skipped", set()).add(pid)
    st.session_state["reviewed_session"] = st.session_state.get("reviewed_session", 0) + 1
    st.session_state["review_pick"] = next_pid
    st.session_state["last_decision"] = {"confirmed": "Confirmed: deals updated",
                                         "rejected": "Marked as not a match",
                                         "skipped": "Skipped"}[decision]


TYPE_ROUND = "__typed__"   # review-card round choice: "type one"


def row_fixes(pid: str) -> dict[str, dict]:
    """Per-row corrections typed on the card: {"a": {...}, "b": {...}} (amounts in USD)."""
    out = {}
    for side in ("a", "b"):
        g = lambda f: st.session_state.get(f"fix_{pid}_{side}_{f}")  # noqa: E731
        amt = g("amount")
        fix = {"amount_usd": amt * 1e6 if amt else None, "date": g("date"),
               "round": (g("round") or "").strip() or None, "source_url": (g("url") or "").strip() or None}
        if any(v for k, v in fix.items() if k != "source_url"):
            out[side] = fix
    return out


def row_fix_inputs(pid: str, side: str, label: str) -> None:
    with st.expander(f"Correct row {label} (optional)"):
        c1, c2 = st.columns(2)
        c1.number_input("Correct amount ($M)", min_value=0.0, value=None, step=0.1, format="%.2f",
                        key=f"fix_{pid}_{side}_amount")
        c2.date_input("Correct date", value=None, min_value=pd.Timestamp("1990-01-01"),
                      max_value=pd.Timestamp("2035-12-31"), key=f"fix_{pid}_{side}_date", format="YYYY-MM-DD")
        c1.text_input("Correct round", key=f"fix_{pid}_{side}_round", placeholder="e.g. seed, series A, strategic")
        c2.text_input("Source URL", key=f"fix_{pid}_{side}_url", placeholder="https://...")


def merge_panel(con, company_ids: list[str], preselect: list[str], key: str) -> None:
    """Pick 2+ deals of the company (or, from a review card, of the pair's companies) and merge them,
    with optional corrections for the merged deal. Saved as decisions (undo: Master list -> Manual merges)."""
    deals = con.execute("""
        SELECT deal_id, company_name, round_type, amount_usd, close_date, source_coverage, n_source_rows
        FROM deals WHERE list_contains(?, company_id) ORDER BY close_date NULLS LAST, deal_id
    """, [company_ids]).df()
    if len(deals) < 2:
        st.caption("This company has only one deal.")
        return
    labels = {r.deal_id: f"{r.company_name} · {r.round_type or 'no round'} · "
                         f"{'$%.2fM' % (r.amount_usd / 1e6) if pd.notna(r.amount_usd) else 'undisclosed'} · "
                         f"{fmt_value('close_date', r.close_date)} · {r.source_coverage} "
                         f"({r.n_source_rows} row{'s' if r.n_source_rows > 1 else ''})"
              for r in deals.itertuples(index=False)}
    chosen = st.multiselect("Deals to merge into one", list(labels), default=[d for d in preselect if d in labels],
                            format_func=labels.get, key=f"{key}_deals",
                            help="Corrections below apply to the merged deal.")
    c1, c2 = st.columns(2)
    amt = c1.number_input("Merged amount ($M, optional)", min_value=0.0, value=None, step=0.1, format="%.2f",
                          key=f"{key}_amount", help="E.g. the announced total when the deals are tranches.")
    dt_ = c2.date_input("Merged date (optional)", value=None, min_value=pd.Timestamp("1990-01-01"),
                        max_value=pd.Timestamp("2035-12-31"), key=f"{key}_date", format="YYYY-MM-DD")
    rnd = c1.text_input("Merged round (optional)", key=f"{key}_round", placeholder="e.g. series B")
    url = c2.text_input("Source URL (optional)", key=f"{key}_url", placeholder="https://...")
    note = st.text_input("Note (optional)", key=f"{key}_note")
    if st.button(f"Merge {len(chosen)} deals", type="primary", disabled=len(chosen) < 2, key=f"{key}_go"):
        try:
            mid = merge_deals(con, cfg, chosen, corrections={"amount_usd": amt * 1e6 if amt else None,
                                                             "date": dt_, "round": rnd, "source_url": url},
                              note=note, same_company=len(company_ids) == 1)
        except ValueError as exc:
            st.error(f"Not merged: {exc}")
            return
        st.session_state["merge_msg"] = f"Merged {len(chosen)} deals ({mid}). Undo from Master list -> Manual merges."
        st.session_state["last_decision"] = "Deals merged"
        st.rerun()


def row_company(con, row_id: str) -> tuple[str | None, str | None]:
    r = con.execute("""SELECT d.company_id, s.deal_id FROM deal_sources s JOIN deals d USING (deal_id)
                       WHERE s.source_row_id = ?""", [row_id]).fetchone()
    return (r[0], r[1]) if r else (None, None)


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
    prereviews = latest_prereview(cfg.ai_prereview)
    # Read live (no pipeline rerun needed): duplicate-risk / conflict flags, then the groups.
    live_flags = {frozenset((r.source_row_id_a, r.source_row_id_b)): r.label
                  for r in read_flags(cfg.review_flags).itertuples(index=False)}
    qpairs = queued_pairs(con)
    conflicts = conflict_groups(qpairs, prereviews, live_flags)          # pair_id -> group id
    dup_risk = duplicate_risk(qpairs, live_flags)
    n_conflict_groups = len(set(conflicts.values()))
    t_review, t_conf, t_ai, t_master, t_matched, t_block, t_pb, t_dates, t_verified, t_log = st.tabs(
        [f"Review queue ({len(qpairs) - len(conflicts):,})", f"Conflicts ({n_conflict_groups})", "AI pre-review",
         "Master list", "Matched", "Block-only", "PitchBook-only", "Date discrepancies", "Verified amounts",
         "Decisions"])

    with t_review:
        queue = review_queue(con, f)              # possible tranches, flagged, then highest score
        queue = queue[~queue["pair_id"].isin(conflicts)]   # decided together in the Conflicts tab
        # Duplicate-risk pairs first; then pre-reviewed pairs: flagged, then high / medium / low-or-unsure
        # confidence; then the rest in the order above. Stable sort, so each group keeps that order.
        pair_rows = con.execute("""SELECT pair_id, source_row_id_a, source_row_id_b FROM match_candidates
                                   WHERE status = 'needs_review'""").fetchall()
        pre_of = {pid_: prereviews.get((a_, b_)) for pid_, a_, b_ in pair_rows}
        conf_tier = {"high": 1, "medium": 2}

        def queue_tier(r) -> int:
            if r.pair_id in dup_risk:
                return -1
            pr = pre_of.get(r.pair_id)
            if pr is None:
                return 4
            if r.review_flag:
                return 0
            return conf_tier.get(pr["confidence"], 3) if pr["recommendation"] in ("Y", "N") else 3

        queue = queue.assign(_tier=[queue_tier(r) for r in queue.itertuples(index=False)])
        queue = queue.sort_values("_tier", kind="stable").drop(columns="_tier")
        skipped: set = st.session_state.setdefault("skipped", set())
        pending = queue[~queue["pair_id"].isin(skipped)]
        n_pre_left = int(sum(pre_of.get(x) is not None for x in pending["pair_id"]))
        done = st.session_state.get("reviewed_session", 0)
        if msg := st.session_state.pop("last_decision", None):
            st.toast(msg)
        if err := st.session_state.pop("decision_error", None):
            st.error(err)

        # Progress: decisions made this session vs what is left (current filters).
        total = done + len(pending)
        st.progress(done / total if total else 1.0,
                    text=f"**{done:,} reviewed this session** · {len(pending):,} left "
                         f"(of {s['needs_review']:,} in the queue) · {len(skipped)} skipped")
        st.markdown(f"**{n_pre_left:,} pre-reviewed pairs left** (shown first)" if n_pre_left
                    else "No pre-reviewed pairs left with the current filters.")
        if pending.empty:
            st.success("Nothing left to review with the current filters.")
            if skipped and st.button("Show skipped pairs again"):
                st.session_state["skipped"] = set()
                st.rerun()
        else:
            ids = pending["pair_id"].tolist()
            ai_tag = {"Y": "AI: match", "N": "AI: not a match", "unsure": "AI: unsure"}
            labels = {r.pair_id: ("⚠ duplicate risk · " if r.pair_id in dup_risk else "") +
                                 ("⚑ " if r.review_flag and r.pair_id not in dup_risk else "") +
                                 (f"[{ai_tag[pre_of[r.pair_id]['recommendation']]}, "
                                  f"{pre_of[r.pair_id]['confidence']}] " if pre_of.get(r.pair_id) else "") +
                                 f"{r.company_a} ({r.source_a}, {r.round_a or 'no round'})  vs  "
                                 f"{r.company_b} ({r.source_b}, {r.round_b or 'no round'})  ·  score {r.total_score:.2f}"
                      for r in pending.itertuples(index=False)}
            if st.session_state.get("review_pick") not in labels:
                st.session_state["review_pick"] = ids[0]   # start (or restart) at the highest score
            pid = st.selectbox("Pair (duplicate risk first; then pre-reviewed: flagged, high, medium, low/unsure; then "
                               "possible tranches, flagged, by score)", ids, format_func=labels.get,
                               key="review_pick")
            pos = ids.index(pid)
            # After a decision, move to the pair that followed this one.
            next_pid = ids[pos + 1] if pos + 1 < len(ids) else (ids[pos - 1] if pos > 0 else None)
            st.caption(f"Pair {pos + 1:,} of {len(ids):,} · keys: **Y** match · **N** not a match · **S** skip "
                       "(click the page background first if a text box has focus)")
            detail = pair_detail(con, pid, LINK_COLUMNS)
            if detail:
                flag = detail[0].get("review_flag")
                if pid in dup_risk:
                    st.error("**Duplicate risk:** this company has a probable duplicate that the AI pre-review "
                             "left unsure or called N. Check both rows before you decide; a wrong *Not a match* "
                             "keeps the same round twice.", icon=":material/warning:")
                elif isinstance(flag, str) and flag:
                    url = detail[0].get("review_flag_url")
                    link = f" · [source]({url})" if isinstance(url, str) and url else ""
                    st.warning(f"**{flag.capitalize()}:** {md_safe(detail[0].get('review_flag_note') or '')}{link}",
                               icon=":material/flag:")
                render_card(*detail)
                _, side_a, side_b = detail
                pre = prereviews.get((side_a["source_row_id"], side_b["source_row_id"]))
                if pre is not None:
                    rec = {"Y": "Match", "N": "Not a match", "unsure": "Unsure"}[pre["recommendation"]]
                    src = (f" · [{pre['source_name'] or 'source'}]({pre['source_url']})"
                           if pre["source_url"] else "")
                    fixes_txt = "; ".join(
                        f"row {side.upper()}: " + ", ".join(f"{k.replace('_usd', '')} = "
                                                            f"{('$%.2fM' % (v / 1e6)) if k == 'amount_usd' else v}"
                                                            for k, v in fix.items() if v and k != "source_url")
                        for side, fix in corrections_of(pre).items())
                    banner = (f"**AI pre-review: {rec}** ({pre['confidence']} confidence){src}  \n"
                              f"{md_safe(pre['rationale'])}"
                              + (f"  \nSuggested corrections (pre-filled below): {md_safe(fixes_txt)}"
                                 if fixes_txt else ""))
                    (st.success if pre["recommendation"] == "Y" else
                     st.error if pre["recommendation"] == "N" else st.warning)(banner, icon=":material/smart_toy:")
                    if not st.session_state.get(f"prefilled_{pid}"):   # pre-fill once; your edits win
                        for side, fix in corrections_of(pre).items():
                            if fix.get("amount_usd") is not None:
                                st.session_state[f"fix_{pid}_{side}_amount"] = fix["amount_usd"] / 1e6
                            if fix.get("date"):
                                st.session_state[f"fix_{pid}_{side}_date"] = pd.Timestamp(fix["date"]).date()
                            if fix.get("round"):
                                st.session_state[f"fix_{pid}_{side}_round"] = fix["round"]
                            if fix.get("source_url"):
                                st.session_state[f"fix_{pid}_{side}_url"] = fix["source_url"]
                        st.session_state[f"prefilled_{pid}"] = True
                fa, fb = st.columns(2)
                with fa:
                    row_fix_inputs(pid, "a", "A")
                with fb:
                    row_fix_inputs(pid, "b", "B")
                st.caption("Row corrections are saved when you press **Match** (they feed the merged deal) or "
                           "**Not a match** (each row's own deal). They override that row's source values, "
                           "like a manual amount; the original source values are never changed.")
                with st.expander("Merge with more deals of this company (e.g. other tranches)"):
                    (ca_id, da_id), (cb_id, db_id) = (row_company(con, side_a["source_row_id"]),
                                                      row_company(con, side_b["source_row_id"]))
                    st.caption("Merges the deals you pick (both rows' deals are pre-selected) into one deal, "
                               "with the corrections below. Saved like a decision; undo from Master list -> "
                               "Manual merges. Use this instead of Match when more than two deals are one round.")
                    merge_panel(con, sorted({c for c in (ca_id, cb_id) if c}),
                                [d for d in dict.fromkeys((da_id, db_id)) if d], f"cardmerge_{pid}")

                def side_date(side: dict) -> str:
                    if pd.notna(side.get("close_date")):
                        return f"{fmt_value('close_date', side['close_date'])} ({side['source']} close date)"
                    return f"{fmt_value('announce_date', side.get('announce_date'))} ({side['source']} announce date)"

                date_choices = {None: "Normal rule", side_a["source_row_id"]: f"A's date: {side_date(side_a)}",
                                side_b["source_row_id"]: f"B's date: {side_date(side_b)}"}
                keep = st.radio("Date to keep if you press Match", list(date_choices), format_func=date_choices.get,
                                horizontal=True, key=f"datepick_{pid}",
                                help="Override the date rule when you've checked the source and the other "
                                     "date is correct. Saved with the decision and re-applied on every rerun.")
                def side_round(side: dict) -> str:
                    raw, normed = side.get("round_type"), side.get("round_type_normalized")
                    raw = raw if isinstance(raw, str) and raw else "no round"
                    return f"{raw} ({normed})" if isinstance(normed, str) and normed and normed != raw else raw

                round_choices = {None: "Normal rule", side_a["source_row_id"]: f"A's round: {side_round(side_a)}",
                                 side_b["source_row_id"]: f"B's round: {side_round(side_b)}",
                                 TYPE_ROUND: "Type one"}
                rpick = st.radio("Round to keep if you press Match", list(round_choices),
                                 format_func=round_choices.get, horizontal=True, key=f"roundpick_{pid}",
                                 help="Override the round rule (most specific stage wins). Saved with the "
                                      "decision and re-applied on every rerun.")
                rtyped = None
                if rpick == TYPE_ROUND:
                    rtyped = st.text_input("Round (typed)", key=f"round_typed_{pid}",
                                           placeholder="e.g. series A, seed, strategic").strip() or None
                ca, cu = st.columns([1, 2])
                manual_m = ca.number_input("Correct amount ($M)", min_value=0.0, value=None, step=0.1,
                                           format="%.2f", key=f"amount_{pid}",
                                           help="Optional. If filled, this amount overrides every other amount "
                                                "for the merged deal when you press Match.")
                cu.text_input("Source URL", key=f"amount_url_{pid}", placeholder="https://...",
                              help="Optional link backing the correct amount (saved with it).")
                mp = preview_merge(con, cfg, side_a["source_row_id"], side_b["source_row_id"], keep,
                                   manual_m * 1e6 if manual_m else None,
                                   rpick if rpick not in (None, TYPE_ROUND) else None, rtyped,
                                   row_fixes(pid))
                rule = mp["date_rule"]
                if keep:
                    rule = f"your override: keep {'A' if keep == side_a['source_row_id'] else 'B'}'s date"
                amt_rule = {"manual": "your correct amount" if manual_m or any(
                                    f.get("amount_usd") for f in row_fixes(pid).values()) else "earlier manual amount",
                            "verified": "web-verified", "pitchbook": "PitchBook",
                            "block": "Block"}.get(mp["amount_source"], "none disclosed")
                st.info(md_safe(
                    f"**If merged:** close_date = **{fmt_value('close_date', mp['close_date'])}** (rule: {rule}) · "
                    f"amount = **{fmt_value('amount_usd', mp['amount_usd'])}** ({amt_rule}) · "
                    f"name = **{mp['company_name']}** · round = **{mp['round_type']}** "
                    f"({'your override' if mp['round_source'] == 'manual' else 'most specific'})"))
                st.text_input("Note (optional)", key=f"note_{pid}")
                b1, b2, b3, _ = st.columns([1, 1, 1, 3])
                b1.button(BTN_MATCH, type="primary", use_container_width=True,
                          on_click=decide, args=(pid, "confirmed", next_pid))
                b2.button(BTN_NO, use_container_width=True, on_click=decide, args=(pid, "rejected", next_pid))
                b3.button(BTN_SKIP, use_container_width=True, on_click=decide, args=(pid, "skipped", next_pid))
                components.html(KEYBOARD_JS, height=0)
            with st.expander("Whole queue"):
                st.dataframe(pending, hide_index=True, use_container_width=True)

    with t_conf:
        st.caption("Companies whose queued pairs have contradictory AI pre-review calls or suggested corrections "
                   "(or that are flagged \"conflict\"). Decide each company **once** here instead of card by card: "
                   "put the rows that are one round in the same deal, then press Save. Every queued pair of the "
                   "company is then saved as Match (same deal) or Not a match (different deals), with the deal's "
                   "corrections on each of its rows.")
        if msg := st.session_state.pop("conflict_msg", None):
            st.success(msg)
        if not conflicts:
            st.info("No conflicts in the queue.")
        else:
            cq = qpairs[qpairs["pair_id"].isin(conflicts)].assign(group=lambda d: d["pair_id"].map(conflicts))
            glabel = {}
            for g, gq in cq.groupby("group"):
                names = pd.concat([gq["company_a"], gq["company_b"]]).value_counts()
                nrows = len(set(gq["source_row_id_a"]) | set(gq["source_row_id_b"]))
                glabel[g] = f"{names.index[0]} ({len(gq)} pairs, {nrows} rows)"
            gid = st.selectbox("Company", sorted(glabel, key=lambda g: glabel[g].lower()), format_func=glabel.get,
                               key="conflict_pick")
            gdf = cq[cq["group"] == gid]
            row_ids = sorted(set(gdf["source_row_id_a"]) | set(gdf["source_row_id_b"]))
            rinfo = con.execute(f"""
                SELECT n.source_row_id, n.source, n.company_name, n.round_type, n.amount_usd / 1e6 AS amount_m,
                       n.match_date, n.lead_investors, s.deal_id
                FROM normalized_deals n LEFT JOIN deal_sources s USING (source_row_id)
                WHERE n.source_row_id IN ({",".join("?" * len(row_ids))})""", row_ids).df().set_index("source_row_id")
            clash = row_suggestion_conflicts(gdf, prereviews)
            sugg: dict[str, list[str]] = {rid: [] for rid in row_ids}
            for r in gdf.itertuples(index=False):
                pr = prereviews.get((r.source_row_id_a, r.source_row_id_b))
                if pr is None:
                    continue
                for side, rid in (("a", r.source_row_id_a), ("b", r.source_row_id_b)):
                    bits = [f"amount ${float(pr[side + '_amount_usd']) / 1e6:.2f}M" if pr[side + "_amount_usd"] else "",
                            f"date {pr[side + '_date']}" if pr[side + "_date"] else "",
                            f"round {pr[side + '_round']}" if pr[side + "_round"] else ""]
                    if any(bits):
                        sugg[rid].append(", ".join(b for b in bits if b))

            def _union_find(ids):
                par = {x: x for x in ids}

                def find(x):
                    while par[x] != x:
                        par[x] = par[par[x]]
                        x = par[x]
                    return x

                def union(x, y):
                    rx, ry = find(x), find(y)
                    if rx != ry:
                        par[ry] = rx
                return find, union

            # Default deals: the rows the AI says are the same round (Y) share a deal number.
            find_y, union_y = _union_find(row_ids)
            for r in gdf.itertuples(index=False):
                pr = prereviews.get((r.source_row_id_a, r.source_row_id_b))
                if pr is not None and pr["recommendation"] == "Y":
                    union_y(r.source_row_id_a, r.source_row_id_b)
            roots = list(dict.fromkeys(find_y(x) for x in row_ids))
            letters = {rid: chr(65 + i) if i < 26 else f"R{i + 1}" for i, rid in enumerate(row_ids)}
            rows_view = pd.DataFrame([{
                "row": letters[rid], "deal": roots.index(find_y(rid)) + 1, "source": rinfo.loc[rid, "source"],
                "company": rinfo.loc[rid, "company_name"], "round": rinfo.loc[rid, "round_type"],
                "amount_m": rinfo.loc[rid, "amount_m"], "date": rinfo.loc[rid, "match_date"],
                "lead_investors": rinfo.loc[rid, "lead_investors"],
                "ai_suggestions": " | ".join(dict.fromkeys(sugg[rid])) or "-",
                "clash": ", ".join(clash.get(rid, {})), "source_row_id": rid} for rid in row_ids])
            st.markdown("**Rows** (set **Deal**: rows with the same number are one round)")
            edited_rows = st.data_editor(
                rows_view, hide_index=True, use_container_width=True, key=f"conf_rows_{gid}",
                disabled=[c for c in rows_view.columns if c != "deal"],
                column_config={"deal": st.column_config.NumberColumn("Deal", min_value=1, max_value=len(row_ids),
                                                                     step=1, required=True),
                               "amount_m": st.column_config.NumberColumn("Amount ($M)", format="%.2f"),
                               "date": st.column_config.DateColumn("Date"),
                               "ai_suggestions": st.column_config.TextColumn("AI-suggested corrections"),
                               "clash": st.column_config.TextColumn("Clashing fields")})
            pre_g = [prereviews.get((a, b)) for a, b in zip(gdf["source_row_id_a"], gdf["source_row_id_b"])]
            pv = pd.DataFrame({
                "A": gdf["source_row_id_a"].map(letters).values, "B": gdf["source_row_id_b"].map(letters).values,
                "ai": [f"{p['recommendation']} {p['confidence']}" if p is not None else "-" for p in pre_g],
                "rationale": [p["rationale"] if p is not None else "" for p in pre_g],
                "source": [(p["source_url"] or None) if p is not None else None for p in pre_g]})
            st.markdown("**Queued pairs and AI calls**")
            st.dataframe(pv, hide_index=True, use_container_width=True,
                         column_config={"source": st.column_config.LinkColumn("Source", display_text="open")})
            deal_of = {rid: int(d) for rid, d in zip(edited_rows["source_row_id"], edited_rows["deal"].fillna(1))}
            deals_used = sorted(set(deal_of.values()))
            st.markdown("**Corrections per deal** (optional; applied to every row of that deal)")
            deal_fix: dict[int, dict] = {}
            for d in deals_used:
                members = ", ".join(letters[r] for r in row_ids if deal_of[r] == d)
                c1, c2, c3, c4 = st.columns([1, 1, 1, 2])
                amt = c1.number_input(f"Deal {d} ({members}) amount ($M)", min_value=0.0, value=None, step=0.1,
                                      format="%.2f", key=f"conf_{gid}_{d}_amt")
                dt_ = c2.date_input(f"Deal {d} date", value=None, min_value=pd.Timestamp("1990-01-01"),
                                    max_value=pd.Timestamp("2035-12-31"), key=f"conf_{gid}_{d}_date",
                                    format="YYYY-MM-DD")
                rnd = c3.text_input(f"Deal {d} round", key=f"conf_{gid}_{d}_round")
                url = c4.text_input(f"Deal {d} source URL", key=f"conf_{gid}_{d}_url", placeholder="https://...")
                deal_fix[d] = {"amount_usd": amt * 1e6 if amt else None, "date": dt_, "round": rnd.strip() or None,
                               "source_url": url.strip() or None}
            # Every deal of 2+ rows must be linked by queued pairs inside it (or already be one deal).
            find_l, union_l = _union_find(row_ids)
            for r in gdf.itertuples(index=False):
                if deal_of[r.source_row_id_a] == deal_of[r.source_row_id_b]:
                    union_l(r.source_row_id_a, r.source_row_id_b)
            for x in row_ids:
                for y in row_ids:
                    if (x < y and deal_of[x] == deal_of[y] and pd.notna(rinfo.loc[x, "deal_id"])
                            and rinfo.loc[x, "deal_id"] == rinfo.loc[y, "deal_id"]):
                        union_l(x, y)
            broken = [d for d in deals_used if len({find_l(r) for r in row_ids if deal_of[r] == d}) > 1]
            if broken:
                st.warning(f"Deal(s) {', '.join(map(str, broken))} join rows that no queued pair links. Give those "
                           "rows separate deal numbers here, save, then merge the deals from Master list -> Merge "
                           "deals of one company.")
            note = st.text_input("Note (optional)", key=f"conf_{gid}_note")
            n_match = sum(deal_of[a] == deal_of[b] for a, b in zip(gdf["source_row_id_a"], gdf["source_row_id_b"]))
            if st.button(f"Save: {n_match} match, {len(gdf) - n_match} not a match", type="primary",
                         disabled=bool(broken), key=f"conf_{gid}_save"):
                try:
                    for r in gdf.itertuples(index=False):
                        a, b = r.source_row_id_a, r.source_row_id_b
                        fixes = {side: dict(deal_fix[deal_of[rid]]) for side, rid in (("a", a), ("b", b))
                                 if any(v for k, v in deal_fix[deal_of[rid]].items() if k != "source_url")}
                        record_decision(con, cfg, r.pair_id, "confirmed" if deal_of[a] == deal_of[b] else "rejected",
                                        f"Conflicts view: one decision for the company. {note}".strip(),
                                        rebuild=False, corrections=fixes)
                    build_deals_and_companies(con, cfg)
                except ValueError as exc:
                    st.error(f"Not saved: {exc}")
                else:
                    st.session_state["conflict_msg"] = f"Saved {len(gdf)} pair(s) for {glabel[gid]}."
                    st.rerun()

    with t_ai:
        st.caption("Web-research recommendations for queued pairs (credible public sources only, never the "
                   "PitchBook / The Block databases). They are shown on each review card with suggested row "
                   "corrections pre-filled; **nothing is saved until you decide**. Here you can accept "
                   "high- and medium-confidence recommendations in bulk (the exceptions are listed below).")
        pairs_q = con.execute("""SELECT pair_id, source_row_id_a, source_row_id_b FROM match_candidates
                                 WHERE status = 'needs_review'""").df()
        pre_rows = []
        for r in pairs_q.itertuples(index=False):
            pr = prereviews.get((r.source_row_id_a, r.source_row_id_b))
            if pr is not None:
                pre_rows.append({"pair_id": r.pair_id, **pr})
        pre_df = pd.DataFrame(pre_rows)
        if pre_df.empty:
            st.info("No pre-reviewed pairs in the queue yet.")
        else:
            counts = pre_df.groupby(["recommendation", "confidence"]).size().rename("pairs").reset_index()
            st.caption(f"**{len(pre_df):,} queued pairs pre-reviewed** (of {len(pairs_q):,} in the queue).")
            st.dataframe(counts, hide_index=True)
            bs = bulk_status(qpairs, prereviews, live_flags, conflicts)
            elig = bs[bs["bulk"].fillna(False)]
            manual = bs[~bs["bulk"].fillna(False)]
            n_y, n_n = int((elig["recommendation"] == "Y").sum()), int((elig["recommendation"] == "N").sum())
            st.markdown(f"**{len(elig):,} pairs can be approved in bulk** ({n_y:,} Match, {n_n:,} Not a match) · "
                        f"**{len(manual):,} remain for manual review**")
            with st.expander("Why pairs stay for manual review"):
                st.dataframe(manual["why_manual"].value_counts().rename("pairs").rename_axis("reason").reset_index(),
                             hide_index=True)
            st.caption("Bulk approval covers high- and medium-confidence Match and Not a match recommendations, "
                       "except: unsure / low confidence, Conflicts and duplicate-risk pairs, other flagged pairs, "
                       "and any Not a match where the rows have the same normalized round, dates within 60 days and "
                       "amounts within 15% (or an amount missing on either side). Accepting = pressing the button on "
                       "each card **with the suggested corrections**, saved to data/review_decisions.csv like any "
                       "other decision (undo from Decisions).")
            if elig.empty:
                st.info("No recommendations can be approved in bulk.")
            else:
                c1, c2, c3 = st.columns([1, 1, 1])
                recs = c1.multiselect("Recommendation", ["Y", "N"], default=["Y", "N"], key="bulk_recs")
                confs = c2.multiselect("Confidence", ["high", "medium"], default=["high", "medium"], key="bulk_confs")
                select_all = c3.checkbox("Select all shown", value=False, key="bulk_select_all")
                view = elig[elig["recommendation"].isin(recs) & elig["confidence"].isin(confs)].copy()
                recs_by_pid = {p: prereviews[(a, b)] for p, a, b in
                               zip(view["pair_id"], view["source_row_id_a"], view["source_row_id_b"])}
                view["amount_a"] = view["amount_a"] / 1e6
                view["amount_b"] = view["amount_b"] / 1e6
                view["corrections"] = [
                    "; ".join(f"{side.upper()}: " + ", ".join(
                        f"{k.replace('_usd', '')} {('$%.2fM' % (v / 1e6)) if k == 'amount_usd' else v}"
                        for k, v in fix.items() if v and k != "source_url")
                        for side, fix in corrections_of(recs_by_pid[p]).items()) or "none"
                    for p in view["pair_id"]]
                view["source_url"] = [recs_by_pid[p]["source_url"] or None for p in view["pair_id"]]
                view["rationale"] = [recs_by_pid[p]["rationale"] for p in view["pair_id"]]
                view.insert(0, "accept", select_all)
                shown_cols = ["accept", "recommendation", "confidence", "company_a", "round_a", "amount_a", "date_a",
                              "company_b", "round_b", "amount_b", "date_b", "corrections", "source_url", "rationale",
                              "pair_id"]
                edited = st.data_editor(
                    view[shown_cols], hide_index=True, use_container_width=True,
                    key=f"bulk_editor_{select_all}_{'-'.join(recs)}_{'-'.join(confs)}",
                    disabled=[c for c in shown_cols if c != "accept"],
                    column_config={
                        "accept": st.column_config.CheckboxColumn("Accept", default=False),
                        "recommendation": st.column_config.TextColumn("AI"),
                        "amount_a": st.column_config.NumberColumn("A ($M)", format="%.2f"),
                        "amount_b": st.column_config.NumberColumn("B ($M)", format="%.2f"),
                        "date_a": st.column_config.DateColumn("A date"),
                        "date_b": st.column_config.DateColumn("B date"),
                        "source_url": st.column_config.LinkColumn("Source", display_text="open"),
                    })
                chosen = edited[edited["accept"]]["pair_id"].tolist()
                n_cy = sum(recs_by_pid[p]["recommendation"] == "Y" for p in chosen)
                if st.button(f"Accept selected ({n_cy} Match, {len(chosen) - n_cy} Not a match)", type="primary",
                             disabled=not chosen, key="bulk_accept_btn"):
                    for cpid in chosen:
                        pr = recs_by_pid[cpid]
                        record_decision(con, cfg, cpid, "confirmed" if pr["recommendation"] == "Y" else "rejected",
                                        f"accepted AI pre-review (bulk, {pr['recommendation']} {pr['confidence']})",
                                        rebuild=False, corrections=corrections_of(pr))
                    build_deals_and_companies(con, cfg)
                    st.session_state["last_decision"] = f"Accepted {len(chosen)} AI recommendation(s)"
                    st.rerun()

    with t_master:
        if msg := st.session_state.pop("merge_msg", None):
            st.success(msg)
        with st.expander("Merge deals of one company"):
            st.caption("Pick two or more deals of the same company (e.g. tranches of one round) and merge them "
                       "into one deal, optionally with the merged amount (e.g. the announced total), date, round "
                       "and source. Saved in data/review_decisions.csv like other decisions; undo below.")
            mq = st.text_input("Company name", key="mm_company_q", placeholder="type part of the name")
            if mq.strip():
                comps = con.execute("""
                    SELECT company_id, any_value(company_name) AS name, count(*) AS n
                    FROM deals WHERE company_name ILIKE ? AND company_id IS NOT NULL
                    GROUP BY company_id HAVING count(*) >= 2 ORDER BY name LIMIT 50""",
                    [f"%{mq.strip()}%"]).df()
                if comps.empty:
                    st.caption("No company with two or more deals matches.")
                else:
                    comp_labels = {c: f"{n} ({k} deals)" for c, n, k in
                                   zip(comps["company_id"], comps["name"], comps["n"])}
                    cid = st.selectbox("Company", list(comp_labels), key="mm_company", format_func=comp_labels.get)
                    merge_panel(con, [cid], [], f"mastermerge_{cid}")
        merges = list_merges(con)
        with st.expander(f"Manual merges ({len(merges)})"):
            if merges.empty:
                st.caption("No manual merges yet.")
            else:
                st.dataframe(merges.assign(amount_usd=merges["amount_usd"] / 1e6), hide_index=True,
                             use_container_width=True, column_config={
                                 "amount_usd": st.column_config.NumberColumn("Amount ($M)", format="%.2f"),
                                 "n_pairs": st.column_config.NumberColumn("Links"),
                                 "n_source_rows": st.column_config.NumberColumn("Rows in deal")})
                undo_labels_m = {m: f"{c} · {r or ''} · {m}" for m, c, r in
                                 zip(merges["merge_id"], merges["company"], merges["round_type"])}
                u1, u2 = st.columns([3, 1])
                undo_id = u1.selectbox("Undo a manual merge", list(undo_labels_m), key="mm_undo",
                                       format_func=undo_labels_m.get)
                if u2.button("Undo merge", use_container_width=True, key="mm_undo_btn"):
                    n = undo_merge(con, cfg, undo_id)
                    st.session_state["merge_msg"] = f"Undid manual merge {undo_id} ({n} link(s) reset)."
                    st.rerun()
        mdf, mcols = master_list(con, cfg)
        st.caption("One row per deal. **Consolidation** = the reconciled values (merge rules, verified and "
                   "manual amounts, your review decisions). **PitchBook** and **The Block** = each source's "
                   "original values, never edited. Status says whether the deal was reviewed, auto-merged, "
                   "is still a possible duplicate in the queue, or is unique. Pairs still in the review queue "
                   "stay separate rows until you decide them. Consolidation category is filled only when both sources' categories "
                   "match exactly (ignoring case).")
        st.markdown(
            "".join(f'<span style="{GROUP_STYLE[g]}; padding: 2px 10px; margin-right: 8px; border-radius: 4px;">'
                    f"<b>{label}</b></span>" for g, label in MASTER_GROUPS.items()),
            unsafe_allow_html=True)
        m1, m2, m3 = st.columns([2, 1, 1])
        search = m1.text_input("Search company (any group)", key="master_search")
        coverage = m2.selectbox("Sources", ["All", "Both", "PitchBook only", "The Block only"], key="master_cov")
        category = m3.selectbox("Consolidation category", ["All", "Filled", "Blank"], key="master_cat")
        extra = st.multiselect("More columns", mcols["optional"], key="master_extra",
                               help="Every other original column of each source, where each consolidated "
                                    "value came from (Amount / Date / Round from), sources, deal and row ids. "
                                    "The CSV export always has all of them.")
        mview = filter_master(mdf, search or None, None if coverage == "All" else coverage,
                              None if category == "All" else category,
                              (f.year_min, f.year_max) if f.year_min is not None else None, f.round_types)
        amt = mcol("consolidation", "Amount ($M)")
        if f.amount_min_usd is not None:
            mview = mview[mview[amt] >= f.amount_min_usd / 1e6]
        if f.amount_max_usd is not None:
            mview = mview[mview[amt] <= f.amount_max_usd / 1e6]
        # keep the three groups together: Consolidation | PitchBook | The Block
        order = {"consolidation": 0, "pitchbook": 1, "block": 2}
        shown = sorted(mcols["default"] + [c for c in extra if c not in mcols["default"]],
                       key=lambda c: (order[group_of(c)], (mcols["default"] + mcols["optional"]).index(c)))
        ms = master_summary(mview)
        st.caption(f"**{ms['deals']:,} deals** · {ms['both']:,} in both sources · {ms['pitchbook_only']:,} "
                   f"PitchBook only · {ms['block_only']:,} The Block only · {ms['block_dupes']:,} with merged "
                   f"Block rows · {ms['category_filled']:,} with a consolidation category  \n"
                   + " · ".join(f"{n:,} {s}" for s, n in ms["status"].items()))
        page_size = 500
        pages = max(1, math.ceil(len(mview) / page_size))
        pc1, pc2 = st.columns([1, 5])
        page = pc1.number_input("Page", 1, pages, 1, key="master_page") if pages > 1 else 1
        pc2.caption(f"Showing rows {min(len(mview), (page - 1) * page_size + 1):,}-"
                    f"{min(len(mview), page * page_size):,} of {len(mview):,} (the export has all of them)")
        chunk = mview.iloc[(page - 1) * page_size: page * page_size][shown]
        styler = chunk.style.apply(lambda s: [GROUP_STYLE[group_of(s.name)]] * len(s), axis=0)   # group tint
        fmt = {}
        for c in shown:
            if c.endswith("($M)"):
                fmt[c] = st.column_config.NumberColumn(c, format="%.2f")
            elif c.lower().endswith("date"):
                fmt[c] = st.column_config.DateColumn(c, format="YYYY-MM-DD")
            elif c.endswith("rows merged"):
                fmt[c] = st.column_config.NumberColumn(c, format="%d")
        st.dataframe(styler, use_container_width=True, hide_index=True, height=560, column_config=fmt)
        st.download_button("Download CSV (all filtered rows, all columns)", export_master_csv(mview, mcols["export"]),
                           "master_list.csv", "text/csv", key="dl_master", type="primary")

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

    with t_verified:
        checks = amount_checks(con)
        done = checks[checks["verification_confidence"].notna()]
        n_conf = int(checks["amount_conflict"].sum())
        st.caption(f"Deals whose amount needs a web check: **{len(checks):,}** "
                   f"({n_conf:,} with conflicting source amounts, {len(checks) - n_conf:,} Block-only with no "
                   f"amount). Verified so far: **{len(done):,}**. Source amounts are never changed; the deal's "
                   "amount uses the verified figure only at high / medium confidence.")
        show_all = st.toggle("Include deals not yet verified", value=False, key="verified_show_all")
        vdf = checks if show_all else done
        if vdf.empty:
            st.info("No verified amounts yet." if not show_all else "No deals need an amount check.")
        else:
            vview = vdf.copy()
            for c in ("amount_usd", "verified_amount_usd"):
                vview[c] = vview[c] / 1e6
            vview = vview[["company_name", "round_type", "close_date", "reason", "block_amounts_m",
                           "pitchbook_amounts_m", "verified_amount_usd", "verification_confidence",
                           "verification_source", "verification_url", "amount_usd", "amount_source", "deal_id"]]
            st.dataframe(vview, use_container_width=True, hide_index=True, column_config={
                "close_date": st.column_config.DateColumn("Close date"),
                "block_amounts_m": st.column_config.TextColumn("Block ($M)"),
                "pitchbook_amounts_m": st.column_config.TextColumn("PitchBook ($M)"),
                "verified_amount_usd": st.column_config.NumberColumn("Verified ($M)", format="%.2f"),
                "verification_confidence": st.column_config.TextColumn("Confidence"),
                "verification_source": st.column_config.TextColumn("Source"),
                "verification_url": st.column_config.LinkColumn("Source link", display_text="open"),
                "amount_usd": st.column_config.NumberColumn("Shown amount ($M)", format="%.2f"),
                "amount_source": st.column_config.TextColumn("Shown from"),
            })
            st.download_button("Download CSV", vdf.to_csv(index=False).encode("utf-8"), "verified_amounts.csv",
                               "text/csv", key="dl_verified")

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
