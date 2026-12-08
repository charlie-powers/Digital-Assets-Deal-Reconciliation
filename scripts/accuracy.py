"""Score matching on the synthetic sample against data/sample/answer_key.csv.

    python scripts/accuracy.py              # prints a report, saves reports/accuracy_latest.md
    python scripts/accuracy.py --json       # also dump raw metrics as JSON

Runs the full pipeline into a TEMPORARY database with no manual decisions, so it
measures the algorithm alone and never touches your real database or review log.

All metrics are pairwise over rows that pass the ingest filter. A "true pair" is
two rows of the same true deal (within one source = duplicate, across = match).

  blocking recall        true pairs that blocking turned into candidates
  auto-merge precision   auto-merged pairs that really are the same deal  <- most important
  auto-merge recall      true pairs merged without human help
  review precision       share of the review queue that are real matches
  caught recall          true pairs that are auto-merged OR in the review queue
  final deals (no review)      pairwise P/R of the deals table as built by the algorithm
  final deals (oracle review)  same, if a reviewer answered every queued pair correctly
"""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from itertools import combinations
from pathlib import Path

import _bootstrap  # noqa: F401
import duckdb
import pandas as pd

from dealrecon.clustering import build_deals_and_companies
from dealrecon.config import load_config
from dealrecon.pipeline import run_all
from dealrecon.review import record_decision


def canon(a: tuple[str, str], b: tuple[str, str]) -> tuple[str, str]:
    """Order a pair like match_candidates does: by (source, source_row_id)."""
    return (a[1], b[1]) if a <= b else (b[1], a[1])


def group_pairs(df: pd.DataFrame, group_col: str) -> set[tuple[str, str]]:
    """All row pairs sharing a value of group_col (df needs source, source_row_id)."""
    out = set()
    for _, g in df.groupby(group_col):
        keys = list(zip(g["source"], g["source_row_id"]))
        out.update(canon(a, b) for a, b in combinations(keys, 2))
    return out


def prf(pred: set, truth: set) -> dict[str, float]:
    tp = len(pred & truth)
    p = tp / len(pred) if pred else 1.0
    r = tp / len(truth) if truth else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4),
            "tp": tp, "predicted": len(pred), "true": len(truth)}


def pct(x: float) -> str:
    return f"{100 * x:5.1f}%"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--enable", action="append", default=[], metavar="SECTION",
                    help="switch on a matching.yaml section for this run only, e.g. --enable broad_auto_merge")
    args = ap.parse_args()

    base = load_config(data_source="sample")
    for section in args.enable:
        base.matching[section] = {**(base.matching.get(section) or {}), "enabled": True}
    tmp = Path(tempfile.mkdtemp(prefix="dealrecon_acc_"))
    cfg = replace(base, database=tmp / "accuracy.duckdb", parquet_dir=tmp / "parquet", review_decisions=None)
    summary = run_all(cfg)

    con = duckdb.connect(str(cfg.database))
    key = pd.read_csv(base.sample_dir / "answer_key.csv", dtype={"source_native_id": str})
    rows = con.execute("""
        SELECT r.source, r.source_row_number, r.source_row_id, n.included, n.drop_reason,
               n.is_extension, n.round_type_normalized
        FROM raw_deals r JOIN normalized_deals n USING (source_row_id)
    """).df()
    m = key.merge(rows, on=["source", "source_row_number"], how="inner")
    assert len(m) == len(key), "answer key rows didn't all match ingested rows"

    # ---- ingest filter
    filt_ok = (m["included"] == m["expected_included"]).mean()
    reason_ok = (m["drop_reason"].fillna("") == m["expected_drop_reason"].fillna("")).mean()

    inc = m[m["included"]].copy()
    truth = group_pairs(inc, "true_deal_id")
    truth_company = group_pairs(inc, "true_company_id")
    src = dict(zip(inc["source_row_id"], inc["source"]))
    is_cross = lambda p: src[p[0]] != src[p[1]]  # noqa: E731

    cands = con.execute("SELECT source_row_id_a, source_row_id_b, algo_status, match_pass, reason FROM match_candidates").df()
    pair = lambda df: set(zip(df["source_row_id_a"], df["source_row_id_b"]))  # noqa: E731
    blocked = pair(cands)
    auto = pair(cands[cands["algo_status"] == "auto_merged"])
    review = pair(cands[cands["algo_status"] == "needs_review"])

    # Pairs that the rules say must never be auto-merged.
    # Extensions must always be reviewed. A blank round may be auto-merged only
    # cross-source by matching.yaml relaxed_auto_merge (same website, <=30 days, amounts agree).
    ext = set(inc.loc[inc["is_extension"], "source_row_id"])
    blank = set(inc.loc[inc["round_type_normalized"] == "unknown", "source_row_id"])
    must_review_true = {p for p in truth if p[0] in ext or p[1] in ext}
    blank_true = {p for p in truth if (p[0] in blank or p[1] in blank) and p not in must_review_true}
    deal_of = dict(zip(inc["source_row_id"], inc["true_deal_id"]))
    comp_of = dict(zip(inc["source_row_id"], inc["true_company_id"]))
    same_company_diff_deal_merged = [p for p in auto
                                     if comp_of[p[0]] == comp_of[p[1]] and deal_of[p[0]] != deal_of[p[1]]]

    results: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"),
                     "rows": {"answer_key": len(key), "included": len(inc)},
                     "ingest_filter_accuracy": round(filt_ok, 4), "drop_reason_accuracy": round(reason_ok, 4),
                     "blocking": summary["matching"]["blocking"]}
    for name, sel in (("all", lambda p: True), ("within_source", lambda p: not is_cross(p)),
                      ("cross_source", is_cross)):
        t = {p for p in truth if sel(p)}
        a = {p for p in auto if sel(p)}
        rv = {p for p in review if sel(p)}
        results[name] = {
            "true_pairs": len(t),
            "blocking_recall": round(len(t & blocked) / len(t), 4) if t else 1.0,
            "auto_merge": prf(a, t),
            "review_queue": {"size": len(rv), "precision": round(len(rv & t) / len(rv), 4) if rv else 1.0,
                             "true_pairs_routed_to_review": len(rv & t)},
            "caught_recall": round(len((a | rv) & t) / len(t), 4) if t else 1.0,
        }
    results["hard_rules"] = {
        "true pairs with an extension (must be reviewed)": len(must_review_true),
        "  ...of which auto-merged (must be 0)": len(must_review_true & auto),
        "  ...of which routed to review": len(must_review_true & review),
        "true pairs with a blank round": len(blank_true),
        "  ...auto-merged by relaxed_auto_merge": len(blank_true & auto),
        "  ...routed to review": len(blank_true & review),
        "same company, different deal, auto-merged (must be 0)": len(same_company_diff_deal_merged),
    }

    # ---- final deals / companies, algorithm only
    def cluster_metrics() -> tuple[dict, dict]:
        ds = con.execute("""
            SELECT s.source, s.source_row_id, s.deal_id, d.company_id
            FROM deal_sources s JOIN deals d USING (deal_id)
        """).df()
        return prf(group_pairs(ds, "deal_id"), truth), prf(group_pairs(ds, "company_id"), truth_company)

    results["final_deals_no_review"], results["final_companies_no_review"] = cluster_metrics()

    # ---- oracle: answer every review pair correctly, rebuild
    queue = con.execute("SELECT pair_id, source_row_id_a, source_row_id_b FROM match_candidates WHERE status = 'needs_review'").df()
    for r in queue.itertuples(index=False):
        decision = "confirmed" if (r.source_row_id_a, r.source_row_id_b) in truth else "rejected"
        record_decision(con, cfg, r.pair_id, decision, note="oracle", reviewer="accuracy.py", rebuild=False)
    build_deals_and_companies(con, cfg)
    results["final_deals_oracle_review"], results["final_companies_oracle_review"] = cluster_metrics()

    # ---- missed true pairs (neither auto nor review), with the algorithm's reason
    missed = cands[[(a, b) in truth and (a, b) not in auto and (a, b) not in review
                    for a, b in zip(cands["source_row_id_a"], cands["source_row_id_b"])]]
    tags = dict(zip(inc["source_row_id"], inc["case_tags"].fillna("")))
    missed_examples = [{"a": r.source_row_id_a, "b": r.source_row_id_b, "reason": r.reason,
                        "tags_a": tags[r.source_row_id_a]} for r in missed.head(15).itertuples(index=False)]
    results["missed_true_pairs_rejected_by_algorithm"] = len(missed)
    results["missed_true_pairs_not_blocked"] = len(truth - blocked)
    con.close()

    report = render(results, missed_examples)
    print(report)
    out = base.root / "reports"
    out.mkdir(exist_ok=True)
    (out / "accuracy_latest.md").write_text(report, encoding="utf-8")
    if args.json:
        print(json.dumps(results, indent=2))


def render(r: dict, missed: list[dict]) -> str:
    L = ["# Matching accuracy on synthetic sample", "", f"_generated {r['generated_at']}_", "", "```"]
    b = r["blocking"]
    L.append(f"Rows in answer key: {r['rows']['answer_key']}   included after $1M filter: {r['rows']['included']}")
    L.append(f"Ingest filter (included/dropped) correct: {pct(r['ingest_filter_accuracy'])}   "
             f"drop reason correct: {pct(r['drop_reason_accuracy'])}")
    L.append(f"Blocking: {b['candidate_pairs']:,} candidate pairs vs {b['all_vs_all_pairs']:,} all-vs-all "
             f"({b['reduction_pct']}% fewer)")
    L.append("")
    L.append(f"{'':16}{'true':>6}{'block':>8}{'AUTO P':>9}{'AUTO R':>9}{'queue':>7}{'queue P':>9}{'caught R':>10}")
    for k in ("within_source", "cross_source", "all"):
        x = r[k]
        L.append(f"{k:16}{x['true_pairs']:>6}{pct(x['blocking_recall']):>8}{pct(x['auto_merge']['precision']):>9}"
                 f"{pct(x['auto_merge']['recall']):>9}{x['review_queue']['size']:>7}"
                 f"{pct(x['review_queue']['precision']):>9}{pct(x['caught_recall']):>10}")
    L.append("")
    L.append("Hard rules:")
    for k, v in r["hard_rules"].items():
        L.append(f"  {k}: {v}")
    L.append("")
    for k in ("final_deals_no_review", "final_deals_oracle_review",
              "final_companies_no_review", "final_companies_oracle_review"):
        x = r[k]
        L.append(f"{k:32} precision {pct(x['precision'])}  recall {pct(x['recall'])}  F1 {pct(x['f1'])}")
    L.append("")
    L.append(f"True pairs missed (rejected by algorithm): {r['missed_true_pairs_rejected_by_algorithm']}   "
             f"not produced by blocking: {r['missed_true_pairs_not_blocked']}")
    for e in missed:
        L.append(f"  - {e['a']} / {e['b']}: {e['reason']}  [{e['tags_a']}]")
    L.append("```")
    return "\n".join(L)


if __name__ == "__main__":
    main()
