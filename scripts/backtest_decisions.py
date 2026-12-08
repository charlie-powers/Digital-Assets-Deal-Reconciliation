"""Backtest matching rules against the reviewer's decisions in data/review_decisions.csv.

Runs the full pipeline on a TEMPORARY copy of the database (the real database, the
review log and the committed decisions file are never changed), optionally with
extra matching.yaml sections switched on, then compares the ALGORITHM's verdict
(match_candidates.algo_status, before manual overrides) with the latest decision
per pair:

    python scripts/backtest_decisions.py                          # current rules
    python scripts/backtest_decisions.py --enable broad_auto_merge

Reports: Y (confirmed) pairs the algorithm would auto-merge, and EVERY N (rejected)
pair it would auto-merge (these must be 0 before a rule is switched on), plus the
review queue size the rules would leave.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import duckdb
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dealrecon.config import load_config  # noqa: E402
from dealrecon.pipeline import run_all  # noqa: E402


def latest_decisions(path: Path) -> pd.DataFrame:
    d = pd.read_csv(path, dtype=str, keep_default_na=False)
    d["decided_at"] = pd.to_datetime(d["decided_at"])
    d = d.sort_values("decided_at").groupby(["source_row_id_a", "source_row_id_b"]).tail(1)
    return d[d["decision"].isin(["confirmed", "rejected"])]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--enable", action="append", default=[], metavar="SECTION")
    ap.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                    help="override one setting for this run, e.g. --set broad_auto_merge.max_date_gap_days=60")
    ap.add_argument("--keep", metavar="PATH", help="also save the temporary database here for inspection")
    args = ap.parse_args()

    base = load_config()
    for section in args.enable:
        base.matching[section] = {**(base.matching.get(section) or {}), "enabled": True}
    for item in args.set:
        key, value = item.split("=", 1)
        section, name = key.split(".", 1)
        base.matching[section] = {**(base.matching.get(section) or {}), name: yaml_value(value)}

    tmp = Path(tempfile.mkdtemp(prefix="dealrecon_backtest_"))
    if base.database.exists():
        shutil.copy2(base.database, tmp / "db.duckdb")       # keeps review_log for the queue size
    cfg = replace(base, database=tmp / "db.duckdb", parquet_dir=tmp / "parquet", review_decisions=None)
    run_all(cfg)

    con = duckdb.connect(str(cfg.database), read_only=True)
    m = con.execute("""SELECT m.source_row_id_a, m.source_row_id_b, m.algo_status, m.reason, m.match_pass,
                              a.company_name company_a, b.company_name company_b,
                              a.round_type round_a, b.round_type round_b, m.date_gap_days
                       FROM match_candidates m
                       JOIN normalized_deals a ON a.source_row_id = m.source_row_id_a
                       JOIN normalized_deals b ON b.source_row_id = m.source_row_id_b""").df()
    queue = con.execute("SELECT count(*) FROM match_candidates WHERE status = 'needs_review'").fetchone()[0]
    auto = con.execute("SELECT match_pass, count(*) FROM match_candidates WHERE algo_status = 'auto_merged' "
                       "GROUP BY 1 ORDER BY 1").fetchall()
    con.close()

    dec = latest_decisions(base.review_decisions)
    j = dec.merge(m, on=["source_row_id_a", "source_row_id_b"], how="left")
    y, n = j[j["decision"] == "confirmed"], j[j["decision"] == "rejected"]
    print(f"rules switched on: {args.enable or 'none'} {args.set or ''}")
    print(f"review queue: {queue:,}   auto-merged pairs by pass: {dict(auto)}")
    print(f"Y decisions: {len(y)}  -> algorithm would auto-merge {int((y['algo_status'] == 'auto_merged').sum())}, "
          f"review {int((y['algo_status'] == 'needs_review').sum())}, reject {int((y['algo_status'] == 'rejected').sum())}, "
          f"pair not produced {int(y['algo_status'].isna().sum())}")
    bad = n[n["algo_status"] == "auto_merged"]
    print(f"N decisions: {len(n)}  -> algorithm would AUTO-MERGE {len(bad)} (must be 0)")
    for r in bad.itertuples(index=False):
        print(f"  ! {r.company_a} ({r.round_a}) vs {r.company_b} ({r.round_b}), {r.date_gap_days} days: {r.reason}")
    if args.keep:
        shutil.copy2(cfg.database, args.keep)
    shutil.rmtree(tmp, ignore_errors=True)


def yaml_value(text: str):
    import yaml
    return yaml.safe_load(text)


if __name__ == "__main__":
    main()
