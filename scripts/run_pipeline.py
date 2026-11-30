"""Run ingest + matching + clustering from the command line (same as the app button).

    python scripts/run_pipeline.py                    # uses config/settings.yaml data_source
    python scripts/run_pipeline.py --data-source raw

Close the Streamlit app first if it is using the same database file.
"""

from __future__ import annotations

import argparse
import json
import logging

import _bootstrap  # noqa: F401

from dealrecon.config import load_config
from dealrecon.pipeline import run_all


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-source", choices=["sample", "raw"], default=None)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    cfg = load_config(data_source=args.data_source)
    summary = run_all(cfg, progress=lambda f, m: print(f"[{f:4.0%}] {m}"))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
