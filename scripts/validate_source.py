"""Check export files against config/column_map.yaml before ingesting.

    python scripts/validate_source.py                         # all sources, current data_source
    python scripts/validate_source.py --data-source raw       # the real exports in data/raw/
    python scripts/validate_source.py --source pitchbook --file "data/raw/PitchBook Deals.xlsx"

Exit code 1 if any file has missing required columns or can't be read.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import _bootstrap  # noqa: F401

from dealrecon.config import load_config
from dealrecon.validate import validate_all, validate_file


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-source", choices=["sample", "raw"], default=None)
    ap.add_argument("--source", default=None, help="block or pitchbook (default: all)")
    ap.add_argument("--file", type=Path, default=None, help="validate this file (requires --source)")
    args = ap.parse_args()

    cfg = load_config(data_source=args.data_source)
    if args.file:
        if not args.source:
            ap.error("--file requires --source")
        reports = [validate_file(args.file, args.source, cfg)]
    else:
        reports = validate_all(cfg, args.source)

    for r in reports:
        print(r.to_text())
        print()
    bad = [r for r in reports if not r.ok]
    print("RESULT:", "all files OK" if not bad else f"{len(bad)} file(s) need attention")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
