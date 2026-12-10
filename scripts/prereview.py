"""AI pre-review worklist and results loader (see src/dealrecon/prereview_file.py).

    python scripts/prereview.py status
    python scripts/prereview.py todo --limit 60 --out PATH      # next queued pairs, largest deals first
    python scripts/prereview.py add RESULTS.csv                 # validate + append to data/ai_prereview.csv

`todo` writes both rows' company / round / amount / date / website / investors so a person
(or Claude, using web search) can research each pair. That file holds licensed-source
fields: it must be written OUTSIDE the repo. Never commit it.

By default `todo` skips pairs the proposed within-source auto-reject rule would remove
(matching.yaml within_source_auto_reject thresholds, even while it is disabled), so
searches go to pairs that stay in the queue either way. --include-autoreject turns that off.

RESULTS.csv columns: see prereview_file.COLUMNS (reviewed_at is filled in if blank).
Rows citing a deal database (PitchBook, The Block, Crunchbase...) are stored as unsure / low.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dealrecon.config import load_config  # noqa: E402
from dealrecon.db import connection  # noqa: E402
from dealrecon.prereview_file import append_prereview, latest_prereview, read_prereview  # noqa: E402
from dealrecon.scoring import auto_reject_within_source  # noqa: E402

QUEUE_SQL = """
    SELECT m.pair_id, m.source_row_id_a, m.source_row_id_b, m.source_a, m.source_b, m.reason, m.review_flag,
           m.status, x.company_name AS company_a, x.website_domain AS website_a, x.round_type AS round_a, x.round_type_normalized AS round_type_normalized_a,
           x.amount_usd AS amount_usd_a, x.match_date AS match_date_a, x.close_date AS close_a,
           x.announce_date AS announce_a, coalesce(x.lead_investors, x.investors) AS investors_a,
           y.company_name AS company_b, y.website_domain AS website_b, y.round_type AS round_b, y.round_type_normalized AS round_type_normalized_b,
           y.amount_usd AS amount_usd_b, y.match_date AS match_date_b, y.close_date AS close_b,
           y.announce_date AS announce_b, coalesce(y.lead_investors, y.investors) AS investors_b
    FROM match_candidates m
    JOIN normalized_deals x ON x.source_row_id = m.source_row_id_a
    JOIN normalized_deals y ON y.source_row_id = m.source_row_id_b
    WHERE m.status = 'needs_review'
"""


def would_auto_reject(q: pd.DataFrame, matching: dict) -> pd.Series:
    rcfg = {**(matching.get("within_source_auto_reject") or {}), "enabled": True}
    out = auto_reject_within_source(q.copy(), {**matching, "within_source_auto_reject": rcfg})
    return out["status"] == "rejected"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    t = sub.add_parser("todo")
    t.add_argument("--limit", type=int, default=60)
    t.add_argument("--out", required=True, help="CSV path OUTSIDE the repo")
    t.add_argument("--include-autoreject", action="store_true")
    t.add_argument("--redo", action="store_true", help="also queued pairs that already have a pre-review")
    a = sub.add_parser("add")
    a.add_argument("results")
    args = ap.parse_args()
    cfg = load_config()

    if args.cmd == "add":
        new = pd.read_csv(args.results, dtype=str, keep_default_na=False)
        n = append_prereview(cfg.ai_prereview, new.to_dict("records"))
        print(f"appended {n} pre-review row(s) to {cfg.ai_prereview}")

    with connection(cfg, read_only=True) as con:
        q = con.execute(QUEUE_SQL).df()
    done = latest_prereview(cfg.ai_prereview)
    q["prereviewed"] = [(a, b) in done for a, b in zip(q["source_row_id_a"], q["source_row_id_b"])]
    q["auto_reject"] = would_auto_reject(q, cfg.matching)
    pr = read_prereview(cfg.ai_prereview)
    print(f"queue: {len(q):,}; pre-reviewed: {int(q['prereviewed'].sum()):,}; "
          f"proposed auto-reject: {int(q['auto_reject'].sum()):,}")
    if not pr.empty:
        latest = pd.DataFrame(done.values())
        print(latest.groupby(["recommendation", "confidence"]).size().to_string())

    if args.cmd == "todo":
        out = Path(args.out).resolve()
        if ROOT in out.parents and "raw" not in out.parts:
            sys.exit(f"refusing to write licensed fields inside the repo: {out}")
        todo = q[(args.redo | ~q["prereviewed"]) & (args.include_autoreject | ~q["auto_reject"])].copy()
        todo["max_amount"] = todo[["amount_usd_a", "amount_usd_b"]].max(axis=1)
        todo = todo.sort_values(["max_amount", "pair_id"], ascending=[False, True], na_position="last")
        todo = todo.head(args.limit)
        for s in ("a", "b"):
            todo[f"amount_m_{s}"] = (todo[f"amount_usd_{s}"] / 1e6).round(3)
        cols = ["pair_id", "source_row_id_a", "source_row_id_b", "reason",
                *[f"{c}_{s}" for s in ("a", "b") for c in
                  ("company", "website", "round", "amount_m", "close", "announce", "investors")]]
        todo[cols].to_csv(out, index=False)
        print(f"wrote {len(todo)} pair(s) to {out}")


if __name__ == "__main__":
    main()
