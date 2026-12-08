"""Amount verification worklist and results loader (see src/dealrecon/verifications_file.py).

    python scripts/verify_amounts.py status
    python scripts/verify_amounts.py todo --limit 25 --out PATH     # next deals to look up
    python scripts/verify_amounts.py add RESULTS.csv               # append results, rebuild deals

`todo` writes company / round / year / source amounts so a person (or Claude, using web
search) can look each deal up. That file contains licensed-source fields: write it
OUTSIDE the repo (or under data/raw, which is gitignored). Never commit it.

RESULTS.csv needs: source_row_id (the todo file's anchor_row_id), verified_amount_usd
(blank if not found), source_url, source_name, confidence (high|medium|low|not_found),
reason (amount_conflict|undisclosed), note. verified_at is filled in if blank.
Only those columns are appended to data/amount_verifications.csv (committed).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dealrecon.clustering import build_deals_and_companies  # noqa: E402
from dealrecon.config import load_config  # noqa: E402
from dealrecon.db import connection  # noqa: E402
from dealrecon.queries import amount_checks  # noqa: E402
from dealrecon.verifications_file import append_verifications, read_csv  # noqa: E402

CIRCULAR = r"pitchbook\.com|theblock\.co/data|theblock\.co/fundraising"
TODO_COLS = ["anchor_row_id", "deal_id", "company_name", "website_domain", "round_type", "year",
             "close_date", "reason", "block_amounts_m", "pitchbook_amounts_m", "amount_diff_pct"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    t = sub.add_parser("todo")
    t.add_argument("--limit", type=int, default=25)
    t.add_argument("--out", required=True, help="CSV path OUTSIDE the repo")
    t.add_argument("--reason", choices=["amount_conflict", "undisclosed"])
    t.add_argument("--rounds", nargs="+", metavar="ROUND",
                   help="only these normalized round types, e.g. --rounds seed 'series A'")
    t.add_argument("--sample", type=int, metavar="SEED", help="random sample (this seed) instead of priority order")
    a = sub.add_parser("add")
    a.add_argument("results")
    args = ap.parse_args()
    cfg = load_config()

    if args.cmd == "add":
        new = pd.read_csv(args.results, dtype=str, keep_default_na=False)
        new = new.rename(columns={"anchor_row_id": "source_row_id"})
        # The providers being checked are not evidence for themselves.
        circular = new["source_url"].str.contains(CIRCULAR, case=False, regex=True, na=False)
        trusted = new["confidence"].isin(["high", "medium"])
        if (circular & trusted).any():
            print(f"downgraded {int((circular & trusted).sum())} result(s) citing PitchBook / The Block data to low")
            new.loc[circular & trusted, "confidence"] = "low"
        known = set(read_csv(cfg.amount_verifications)["source_row_id"])
        dup = new["source_row_id"].isin(known)
        if dup.any():
            print(f"note: {int(dup.sum())} row(s) re-verify a deal already in the file (latest wins)")
        n = append_verifications(cfg.amount_verifications, new)
        with connection(cfg) as con:                 # reloads the CSV into amount_verifications
            build_deals_and_companies(con, cfg)
        print(f"appended {n} verification(s) to {cfg.amount_verifications}; deals rebuilt")

    with connection(cfg) as con:
        allc = amount_checks(con)
        pending = allc[allc["verification_confidence"].isna()]
    by = allc.groupby(["reason", allc["verification_confidence"].fillna("pending")]).size()
    print("deals needing an amount check:", len(allc), " still pending:", len(pending))
    print(by.to_string())

    if args.cmd == "todo":
        out = Path(args.out).resolve()
        if cfg.root.resolve() in out.parents and "raw" not in out.parts:
            raise SystemExit("refusing to write the worklist inside the repo (it holds licensed fields)")
        todo = pending
        if args.reason:
            todo = todo[todo["reason"] == args.reason]
        if args.rounds:
            todo = todo[todo["round_type"].isin(args.rounds)]
        todo = todo.sample(frac=1, random_state=args.sample) if args.sample is not None else todo
        todo.head(args.limit)[TODO_COLS].to_csv(out, index=False)
        print(f"{len(todo)} matching pending deal(s); wrote {min(args.limit, len(todo))} to {out}")


if __name__ == "__main__":
    main()
