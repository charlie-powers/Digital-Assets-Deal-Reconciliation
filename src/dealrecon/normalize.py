"""Normalization rules: company names, websites, round types, investors, amounts, dates.

All word lists / mappings come from config/normalization.yaml. The Normalizer class
compiles them once; the module-level parse_amount / parse_dates helpers are
config-free.

Examples (with the shipped config):
    company_name("Foo Labs, Inc.")              -> "foo"
    company_name("foo.xyz")                     -> "foo"
    domain("https://www.app.foo.xyz/about")     -> "foo.xyz"
    round_type("Series A-1")                    -> RoundInfo("extension", base="series A")
    round_type("Early Stage VC / ")             -> RoundInfo("unknown")
    parse_amount("$12.5M")                      -> 12_500_000.0
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np
import pandas as pd

# Values that mean "nothing here" in exports.
BLANK_TOKENS = {"", "-", "--", "n/a", "na", "none", "null", "nan", "undisclosed", "unknown", "#n/a"}

_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# A company name that is itself a domain, e.g. "foo.xyz" or "www.foo.io".
_TRAILING_PAREN = re.compile(r"\s*\([^()]*\)\s*$")


def strip_trailing_paren(text: str) -> str:
    """Drop a trailing parenthetical, nested or unclosed too: "Starpower (Electronics (B2C))",
    "Acre (Financial Software))", "Every (Media and Information Services" -> the name before it.
    Cuts at the last "(" that opens at depth 0; returns the text unchanged if there is none or the
    cut would leave nothing."""
    t = str(text).rstrip()
    if "(" not in t or not (t.endswith(")") or t.count("(") > t.count(")")):
        return str(text)
    depth, cut = 0, None
    for i, ch in enumerate(t):
        if ch == "(":
            if depth == 0:
                cut = i
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
    head = t[:cut].strip() if cut is not None else t
    return head or str(text)


_NAME_IS_DOMAIN = re.compile(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+)\.([a-z]{2,10})(?:\.[a-z]{2})?/?$")


def is_blank(value: Any) -> bool:
    """True for None/NaN/empty strings and placeholder text like 'N/A'."""
    if value is None:
        return True
    if isinstance(value, float) and np.isnan(value):
        return True
    return str(value).strip().lower() in BLANK_TOKENS


def _ascii_lower(text: str) -> str:
    """Lowercase and fold accents ("Ünïcode" -> "unicode")."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower().strip()


@dataclass(frozen=True)
class RoundInfo:
    """Result of round-type normalization.

    normalized   one of the standard labels (seed, series A, extension, unknown, ...)
    base         the underlying round for extensions (A-1 -> "series A"); for
                 non-extensions equal to normalized; "unknown" if it can't be told
    is_extension True for extensions, tranches, bridges, follow-ons
    """

    normalized: str
    base: str
    is_extension: bool = False


class Normalizer:
    """Compiled normalization rules. Build once per pipeline run."""

    def __init__(self, cfg: dict[str, Any]):
        name_cfg = cfg.get("company_name", {})
        self.name_suffixes = {s.lower() for s in name_cfg.get("strip_suffixes", [])}
        self.name_prefixes = {s.lower() for s in name_cfg.get("strip_prefixes", [])}
        self.strip_parenthetical = bool(name_cfg.get("strip_trailing_parenthetical", False))

        dom_cfg = cfg.get("domain", {})
        self.multi_part_suffixes = {s.lower() for s in dom_cfg.get("multi_part_suffixes", [])}
        self.ignore_domains = {s.lower() for s in dom_cfg.get("ignore_domains", [])}
        self.wrapper_domains = {s.lower() for s in dom_cfg.get("wrapper_domains", [])}

        r = cfg.get("round_type", {})
        self.unknown_label = r.get("unknown_label", "unknown")
        self.default_label = r.get("default_label", "other")
        self.extension_label = r.get("extension_label", "extension")
        self.ambiguous_patterns = [re.compile(p, re.I) for p in r.get("ambiguous_patterns", [])]
        self.extension_patterns = [re.compile(p, re.I) for p in r.get("extension_patterns", [])]
        self.series_pattern = re.compile(r.get("series_pattern", r"\bseries\s*(?P<letter>[a-z])\b"), re.I)
        self.series_letters = {k.lower(): v for k, v in (r.get("series_letters") or {}).items()}
        self.series_later_label = r.get("series_later_label", "series G+")
        self.round_rules = [
            (rule["label"], [re.compile(p, re.I) for p in rule.get("patterns", [])])
            for rule in r.get("rules", [])
        ]

        inv = cfg.get("investors", {})
        self.investor_split = re.compile(inv.get("split_pattern", r"[,;|]"))
        self.investor_suffixes = {s.lower() for s in inv.get("strip_suffixes", [])}

    # ------------------------------------------------------------------ names
    def company_name(self, name: Any, strip_parenthetical: bool | None = None) -> str | None:
        """Lowercase, fold accents, strip punctuation and configured suffixes/prefixes
        (and a trailing parenthetical such as PitchBook's "(Financial Software)"; pass
        strip_parenthetical=False to keep it, as the stable row ids do)."""
        if is_blank(name):
            return None
        s = _ascii_lower(str(name))
        if self.strip_parenthetical if strip_parenthetical is None else strip_parenthetical:
            s = strip_trailing_paren(s)
        m = _NAME_IS_DOMAIN.match(s)
        if m:  # "foo.xyz" -> "foo"
            s = m.group(1)
        s = s.replace("&", " and ")
        tokens = re.sub(r"[^a-z0-9]+", " ", s).split()
        while len(tokens) > 1 and tokens[0] in self.name_prefixes:
            tokens.pop(0)
        while len(tokens) > 1 and tokens[-1] in self.name_suffixes:
            tokens.pop()
        return " ".join(tokens) or None

    @staticmethod
    def name_prefix(normalized_name: str | None, length: int = 3) -> str | None:
        """First `length` characters of the normalized name with spaces removed (blocking key)."""
        if not normalized_name:
            return None
        return normalized_name.replace(" ", "")[:length] or None

    # ---------------------------------------------------------------- domains
    def domain(self, url: Any) -> str | None:
        """Root domain from a URL: strips scheme, www/subdomains, port, path, query."""
        if is_blank(url):
            return None
        s = str(url).strip().lower()
        s = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", s)            # scheme
        host_and_path = s
        s = re.split(r"[/?#\s]", s, maxsplit=1)[0]                # path / query
        s = s.split("@")[-1].split(":")[0].strip(".")            # credentials / port
        labels = [label for label in s.split(".") if label]
        if len(labels) < 2 or not all(_DOMAIN_LABEL.match(label) for label in labels):
            return None
        if not re.search(r"[a-z]", labels[-1]):                   # IP address
            return None
        keep = 3 if len(labels) >= 3 and ".".join(labels[-2:]) in self.multi_part_suffixes else 2
        root = ".".join(labels[-keep:])
        if root in self.wrapper_domains:  # web.archive.org/web/<ts>/<original url>
            m = re.search(r"/web/[^/]*/(.+)$", host_and_path)
            return self.domain(m.group(1)) if m else None
        if root in self.ignore_domains:   # linkedin.com etc. say nothing about identity
            return None
        return root

    def domain_from_name(self, name: Any) -> str | None:
        """If the company name is itself a domain ("foo.xyz"), return it; else None.
        Used as a fallback when the website column is blank."""
        if is_blank(name) or not _NAME_IS_DOMAIN.match(_ascii_lower(str(name))):
            return None
        return self.domain(name)

    # ------------------------------------------------------------ round types
    def _classify_round(self, s: str) -> str | None:
        """Series letter or keyword rules (no extension check). None if nothing matched."""
        m = self.series_pattern.search(s)
        if m:
            return self.series_letters.get(m.group("letter").lower(), self.series_later_label)
        for label, patterns in self.round_rules:
            if any(p.search(s) for p in patterns):
                return label
        return None

    def round_type(self, raw: Any) -> RoundInfo:
        """Map a raw round label to the standard set, with explicit extension detection."""
        if is_blank(raw):
            return RoundInfo(self.unknown_label, self.unknown_label, False)
        s = _ascii_lower(str(raw))
        s = re.sub(r"\s*/\s*$", "", s).strip()   # "Early Stage VC / " (blank 2nd column)
        if is_blank(s):
            return RoundInfo(self.unknown_label, self.unknown_label, False)
        if any(p.search(s) for p in self.ambiguous_patterns):
            return RoundInfo(self.unknown_label, self.unknown_label, False)

        for pattern in self.extension_patterns:
            m = pattern.search(s)
            if not m:
                continue
            letter = m.groupdict().get("letter")
            if letter:
                base = self.series_letters.get(letter.lower(), self.series_later_label)
            else:
                # Remove the extension words and classify what is left ("Seed extension" -> seed).
                rest = pattern.sub(" ", s)
                base = self._classify_round(rest) or self.unknown_label
                if base in (self.default_label,):
                    base = self.unknown_label
            return RoundInfo(self.extension_label, base, True)

        label = self._classify_round(s) or self.default_label
        return RoundInfo(label, label, False)

    # -------------------------------------------------------------- investors
    def investors(self, raw: Any) -> list[str]:
        """Split a lead-investor string into sorted normalized names."""
        if is_blank(raw):
            return []
        out = set()
        for part in self.investor_split.split(str(raw)):
            tokens = re.sub(r"[^a-z0-9]+", " ", _ascii_lower(part)).split()
            while len(tokens) > 1 and tokens[-1] in self.investor_suffixes:
                tokens.pop()
            if tokens:
                out.add(" ".join(tokens))
        return sorted(out)


# --------------------------------------------------------------------- amounts
_AMOUNT_UNITS = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "mn": 1e6, "million": 1e6,
                 "b": 1e9, "bn": 1e9, "billion": 1e9}
_AMOUNT_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*([a-z]+)?$")


def parse_amount(value: Any, multiplier: float = 1.0) -> float | None:
    """Parse '$12.5M', '1,200,000', '800K', 12.5 -> float USD. Blank/unparseable -> None.

    `multiplier` applies only to plain numbers (e.g. PitchBook sizes in $M);
    an explicit unit in the text ("12.5M") always wins.
    """
    if is_blank(value):
        return None
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value) * multiplier
    s = str(value).strip().lower().replace(",", "").replace("$", "").replace("usd", "").strip()
    m = _AMOUNT_RE.match(s)
    if not m:
        return None
    number, unit = float(m.group(1)), m.group(2)
    if unit:
        if unit not in _AMOUNT_UNITS:
            return None
        return number * _AMOUNT_UNITS[unit]
    return number * multiplier


def parse_dates(values: pd.Series, fmt: str | None = None) -> pd.Series:
    """Parse a column of date strings to datetime64 (NaT when blank/unparseable).

    Tries `fmt` first, then falls back to pandas' flexible parser for leftovers.
    """
    s = values.astype("string").str.strip()
    s = s.where(~s.str.lower().isin(BLANK_TOKENS), None)
    out = pd.to_datetime(s, format=fmt, errors="coerce") if fmt else pd.Series(pd.NaT, index=s.index)
    todo = out.isna() & s.notna()
    if todo.any():
        out.loc[todo] = pd.to_datetime(s[todo], errors="coerce", format="mixed")
    return out.dt.normalize()


def join_columns(df: pd.DataFrame, columns: Iterable[str], sep: str = " / ") -> pd.Series:
    """Join several text columns row-wise, skipping blanks ('Early Stage VC' + 'Series A')."""
    cols = list(columns)
    parts = df[cols].fillna("").astype(str).apply(lambda col: col.str.strip())
    return parts.apply(lambda row: sep.join(v for v in row if v and not is_blank(v)), axis=1)
