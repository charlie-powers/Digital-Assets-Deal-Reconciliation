"""Notable investors: exception to the minimum deal size.

A deal below settings ingest.min_amount_usd is kept when any of its investors
(investors or lead_investors) matches config/notable_investors.yaml.

Matching is strict -- NOT Normalizer.investors(), which strips words like "Capital",
"Labs" and "Crypto" (that would make "Alliance Capital" match "Alliance"):
  * split on , ; |
  * drop a trailing "(...)"  (PitchBook adds the partner: "Y Combinator(Jared Friedman)")
  * lowercase, punctuation -> space, collapse spaces, drop trailing llc / lp / inc / ltd
  * must EQUAL the canonical name or a variant (no substring matching)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

import yaml

LEGAL_SUFFIXES = {"llc", "lp", "inc", "ltd"}
SPLIT = re.compile(r"[,;|]")


def match_key(name: str) -> str:
    s = re.sub(r"\([^)]*\)\s*$", "", str(name))
    s = re.sub(r"[^\w\s]", " ", s.lower())
    toks = s.split()
    while len(toks) > 1 and toks[-1] in LEGAL_SUFFIXES:
        toks.pop()
    return " ".join(toks)


def load_notable(path: Path | None) -> list[dict[str, Any]]:
    """Entries [{name, variants}] from the YAML file ([] if no file)."""
    if not path or not Path(path).exists():
        return []
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out = []
    for e in data.get("notable_investors") or []:
        if not e or not e.get("name"):
            raise ValueError(f"{path}: every entry needs a name: {e!r}")
        out.append({"name": str(e["name"]), "variants": [str(v) for v in (e.get("variants") or [])]})
    return out


class NotableMatcher:
    def __init__(self, entries: list[dict[str, Any]]):
        self.lookup: dict[str, str] = {}
        for e in entries:
            for v in [e["name"], *e.get("variants", [])]:
                k = match_key(v)
                if k in self.lookup and self.lookup[k] != e["name"]:
                    raise ValueError(f"notable investor spelling {v!r} is listed under both "
                                     f"{self.lookup[k]!r} and {e['name']!r}")
                self.lookup[k] = e["name"]

    def __bool__(self) -> bool:
        return bool(self.lookup)

    def match(self, values: Iterable[Any]) -> list[str]:
        """Canonical names matched by any investor in the given strings (sorted, unique)."""
        hits = set()
        for v in values:
            if not isinstance(v, str):
                continue
            for part in SPLIT.split(v):
                part = part.strip()
                if part and (canon := self.lookup.get(match_key(part))):
                    hits.add(canon)
        return sorted(hits)
