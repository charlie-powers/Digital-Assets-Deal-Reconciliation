"""Clustering: matched pairs -> deals (+ deal_sources) -> companies.

DEALS
  Union-find over pairs whose status is 'confirmed' (manual) or 'auto_merged'.
  * Confirmed pairs are applied first, then auto-merged pairs by descending score.
  * A union is skipped if it would put two rows a reviewer marked "Not a match"
    into one deal (cannot-link), even transitively.
  * For auto-merged pairs only, a union is also skipped if it would mix two
    different known round types in one deal (transitive-chain guard).
  Every included row not linked to anything becomes a single-source deal.

  deal_id  = "D" + sha1(smallest source_row_id in the cluster)[:12]
             -> stable across reruns as long as that row is still in the cluster.
  Merged values -- ONE function, merge_fields(), used for every merge (auto-merges,
  manual matches, and the review card's "If merged" preview):
    amount        reviewer's manual amount (amount_verifications 'manual', a row correction or a
                  row override) > web-verified high/medium > an AI pre-review correction the
                  reviewer accepted > PitchBook > Block
    company_name  the PitchBook name if a PitchBook row is in the deal, else the longest
                  name that is not truncated (ends in "..." or an ellipsis character)
    round_type    a reviewer's round override (Match with "keep A's / B's round", a typed
                  round or a row correction; latest wins) > an accepted AI round correction
                  > the most specific: a known stage
                  (pre-seed .. series G+) beats other labels (token sale...), which beat
                  strategic, which beats unknown/blank; ties -> source priority
    investors     lead and other investors: union of all rows, de-duplicated on the
                  normalized investor name
    categories    every source's own category kept, unmerged (deals.source_categories)
  Per-row corrections (review card, "Correct row A / B", saved with Match OR Not a match;
  see row_corrections()): a corrected amount / round / date counts as a manual override of
  that row -- same priority as the reviewer's manual amount / round / date override, latest
  wins -- for whatever deal the row ends up in. Corrections saved by accepting the AI
  pre-review (bulk approval, decision note "accepted AI pre-review ...") or by the
  auto-decide rules (note "auto-decided (R...") are AI corrections: they rank BELOW the
  reviewer's own overrides and, for amounts, below a web-verified amount.
  close_date -- see pick_close_date():
    1. a reviewer's date override (Match with "keep A's / B's date") or corrected row date
       (latest wins)                     -> date_source "manual_<source>"
    1b. an accepted AI date correction    -> "ai_<source>"
    2. a real close date (PitchBook Deal Date) -> "pitchbook" -- unless it is January 1 (a
       year-only placeholder) and a Block row has a specific (non-Jan-1) announcement date: then
       the earliest such Block date        -> "block_announced"
    3. otherwise the EARLIEST Block announcement date (e.g. two Block rows of one deal)
                                          -> "block_announced"
    4. otherwise the earliest announcement date of the highest-priority source
                                          -> e.g. "pitchbook_announced"
  Manual row overrides (data/row_overrides.csv, see overrides_file.py): an excluded row is left
  out entirely; a company_name override replaces that row's name; an amount override is a manual
  amount for that row (latest wins, like a row correction), and a BLANK amount override drops the
  row's source amount (e.g. a valuation recorded as the raise).
  Each row's own close / announce dates and amounts stay in deal_sources. amount_source
  says which rule gave the amount (manual | verified | ai_correction | pitchbook | block);
  amount_from / date_from / round_from say the same in words for the Master list
  ("manual", "verified: TechCrunch", "AI correction", "PitchBook", ...). date_diff_days
  is the spread of dates across the deal's source rows.

COMPANIES
  * Deals with a website domain: one company per domain.
  * Deals without a domain: attached to the domain company with the same
    normalized name if exactly one exists; otherwise grouped by normalized name.
  company_id = "C" + sha1("domain:<domain>" or "name:<normalized name>")[:12]
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter, defaultdict
from typing import Any

import duckdb
import pandas as pd

from dealrecon.config import AppConfig
from dealrecon.decisions_file import CORRECTION_COLUMNS
from dealrecon.verifications_file import MANUAL, TRUSTED, latest_verifications
from dealrecon.db import replace_table
from dealrecon.overrides_file import overrides_from_db
from dealrecon.normalize import Normalizer, strip_trailing_paren

log = logging.getLogger(__name__)

UNKNOWN = "unknown"
AI_CORRECTION = "ai_correction"    # verification level of an accepted AI pre-review amount
# Decision notes of corrections that came from the AI pre-review, not typed by the reviewer.
AI_NOTE_PREFIXES = ("accepted AI pre-review", "auto-decided (R")
SOURCE_LABELS = {"pitchbook": "PitchBook", "block": "The Block"}
_RANK = {"manual": 1, "ai": 0}

# Typed "Pre-Series A" / "pre-Series A+" / "Pre-Series B": the normalizer leaves these unknown
# (ambiguous for matching), so a typed one is shown in the standard lowercase style instead.
_PRE_SERIES = re.compile(r"^\s*pre[- ]?series\s*(?P<letter>[a-z])\s*\+?\s*$", re.IGNORECASE)


def pre_series_label(text: Any) -> str | None:
    """'Pre-Series A' / 'pre-Series A' / 'Pre-Series A+' -> 'pre-series A'; else None."""
    m = _PRE_SERIES.match(str(text)) if _present(text) else None
    return f"pre-series {m['letter'].upper()}" if m else None


_GROWTH = re.compile(r"growth\s+equity", re.IGNORECASE)
DEAL_TYPES = ("VC round", "token sale", "commitment", "grant", "crowdfunding")


def display_round(rnd: Any, ext_rows: list[dict], all_rows: list[dict], norm: Normalizer | None) -> Any:
    """Master-list round label. Matching keeps its own labels; only the shown round changes:
      extension -> '<base> extension' (seed extension, series A extension) from the source label
      unknown   -> 'pre-series A' / 'pre-series B' / 'growth equity' when a source row says so."""
    if rnd == "extension" and norm is not None:
        for r in ext_rows:
            lab = r.get("round_type")
            base = norm.round_type(lab).base if _present(lab) else None
            if _present(base) and base not in (UNKNOWN, "extension"):
                return f"{base} extension"
    if rnd == UNKNOWN:
        labels = [r.get("round_type") for r in all_rows if _present(r.get("round_type"))]
        for lab in labels:
            if (p := pre_series_label(lab)) is not None:
                return p
        if any(_GROWTH.search(str(lab)) for lab in labels):
            return "growth equity"
    return rnd


def deal_type(rows: list[dict], rnd: Any, stages: set[str]) -> str:
    """VC round | token sale | commitment | grant | crowdfunding, from the source round labels.
    A commitment (pledged capital, e.g. Block 'Commitment') wins over everything; grant and
    crowdfunding only when the consolidated round is not a VC stage."""
    labels = " | ".join(str(r.get("round_type")).lower() for r in rows if _present(r.get("round_type")))
    if "commitment" in labels:
        return "commitment"
    if rnd not in stages:
        if re.search(r"\bgrant\b", labels):
            return "grant"
        if "crowdfund" in labels:
            return "crowdfunding"
    if rnd == "token sale":
        return "token sale"
    return "VC round"


def correction_origin(note: Any) -> str:
    """'ai' for a decision saved by accepting the AI pre-review (bulk approval or the
    auto-decide rules), else 'manual'."""
    return "ai" if isinstance(note, str) and note.startswith(AI_NOTE_PREFIXES) else "manual"


def _newer_or_stronger(new: dict, cur: dict | None) -> bool:
    """True if `new` should replace `cur`: a manual entry beats an AI one; within a level
    the latest wins."""
    if cur is None:
        return True
    rn, rc = _RANK[new.get("origin", "manual")], _RANK[cur.get("origin", "manual")]
    return rn > rc or (rn == rc and pd.Timestamp(new["at"]) >= pd.Timestamp(cur["at"]))


def _hash_id(prefix: str, key: str) -> str:
    return prefix + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


class ConstrainedUnionFind:
    """Union-find that tracks members, cannot-link pairs and known round types."""

    def __init__(self, items: list[str], rounds: dict[str, str | None], cannot_link: list[tuple[str, str]]):
        self.parent = {i: i for i in items}
        self.members = {i: {i} for i in items}
        self.rounds = {i: ({rounds[i]} if rounds.get(i) else set()) for i in items}
        self.cannot: dict[str, set[str]] = defaultdict(set)
        for a, b in cannot_link:
            self.cannot[a].add(b)
            self.cannot[b].add(a)
        self.skipped_cannot_link = 0
        self.skipped_round_guard = 0

    def find(self, x: str) -> str:
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:  # path compression
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str, round_guard: bool) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        small, big = (ra, rb) if len(self.members[ra]) <= len(self.members[rb]) else (rb, ra)
        for x in self.members[small]:
            if any(self.find(y) == big for y in self.cannot.get(x, ())):
                self.skipped_cannot_link += 1
                return False
        if round_guard and self.rounds[small] and self.rounds[big] and self.rounds[small] != self.rounds[big]:
            self.skipped_round_guard += 1
            return False
        self.parent[small] = big
        self.members[big] |= self.members.pop(small)
        self.rounds[big] |= self.rounds.pop(small)
        return True


def cluster_rows(rows: pd.DataFrame, pairs: pd.DataFrame,
                 round_adjacent: list[list[str]] | None = None,
                 guard_ignore: set[str] | None = None) -> tuple[dict[str, str], dict[str, int]]:
    """Map each source_row_id to a cluster root. Returns (row -> root, stats).

    Labels in one round_adjacent group (pre-seed ~ seed) count as the same round
    for the transitive-chain guard."""
    canon = {}
    for group in round_adjacent or []:   # only groups that may auto-merge (review-only ones never do)
        if isinstance(group, dict):
            continue
        canon.update({label: group[-1] for label in group})
    guard_ignore = guard_ignore or set()   # labels that say nothing about the stage (strategic...)
    known_round = {
        r.source_row_id: (None if r.is_extension or r.round_type_normalized in ({UNKNOWN} | guard_ignore)
                          else canon.get(r.round_type_normalized, r.round_type_normalized))
        for r in rows.itertuples(index=False)
    }
    manual_reject = pairs[(pairs["status"] == "rejected") & (pairs["decided_by"] == "manual")]
    uf = ConstrainedUnionFind(rows["source_row_id"].tolist(), known_round,
                              list(zip(manual_reject["source_row_id_a"], manual_reject["source_row_id_b"])))
    valid = set(uf.parent)
    links = pairs[pairs["status"].isin(["confirmed", "auto_merged"])].copy()
    links["_order"] = (links["status"] != "confirmed").astype(int)
    links = links.sort_values(["_order", "total_score", "pair_id"], ascending=[True, False, True])
    applied = 0
    for r in links.itertuples(index=False):
        if r.source_row_id_a in valid and r.source_row_id_b in valid:
            # an undated row's round label says little (no date to tell rounds apart): the undated
            # rule's same-company + same-amount link is not blocked by the round guard
            guard = r.status == "auto_merged" and getattr(r, "auto_rule", None) != "undated_match"
            applied += uf.union(r.source_row_id_a, r.source_row_id_b, round_guard=guard)
    mapping = {i: uf.find(i) for i in valid}
    return mapping, {"links_applied": int(applied), "skipped_cannot_link": uf.skipped_cannot_link,
                     "skipped_round_guard": uf.skipped_round_guard}


def _merge_investors(values: list[Any], norm: Normalizer) -> str | None:
    """Union of investor names across rows, de-duplicated on the normalized name."""
    seen, out = set(), []
    for v in values:
        if not isinstance(v, str):
            continue
        for part in re.split(norm.investor_split, v):
            part = part.strip()
            key = "|".join(norm.investors(part))
            if part and key and key not in seen:
                seen.add(key)
                out.append(part)
    return "; ".join(out) or None


def _present(v: Any) -> bool:
    return v is not None and not (isinstance(v, float) and v != v) and v is not pd.NaT


def date_overrides(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """source_row_id -> {"at": decided_at, "origin": "manual" | "ai"}, for rows whose date a
    reviewer chose to keep.

    Only the latest decision per pair counts, and only if it is a confirm with
    date_from_row set (an undo or a later reject drops the override)."""
    rows = con.execute("""
        SELECT date_from_row, decided_at, note FROM (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset')
        ) WHERE rn = 1 AND decision = 'confirmed' AND date_from_row IS NOT NULL
        ORDER BY decided_at
    """).fetchall()
    out: dict[str, Any] = {}
    for rid, at, note in rows:
        o = {"at": at, "origin": correction_origin(note)}
        if _newer_or_stronger(o, out.get(rid)):
            out[rid] = o
    return out


def round_overrides(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    """source_row_id -> {at, from_row, typed} for both rows of every pair whose latest
    decision is a confirm with a round override (an undo or a later reject drops it)."""
    rows = con.execute("""
        SELECT source_row_id_a, source_row_id_b, decided_at, round_from_row, round_typed, note FROM (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset')
        ) WHERE rn = 1 AND decision = 'confirmed'
          AND (round_from_row IS NOT NULL OR round_typed IS NOT NULL)
    """).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for a, b, at, from_row, typed, note in rows:
        o = {"at": at, "from_row": from_row, "typed": typed, "origin": correction_origin(note)}
        for rid in (a, b):
            cur = out.get(rid)
            if cur is None or _RANK[o["origin"]] > _RANK[cur["origin"]] or (
                    _RANK[o["origin"]] == _RANK[cur["origin"]] and pd.Timestamp(at) > pd.Timestamp(cur["at"])):
                out[rid] = o   # manual beats AI; within a level the strictly newer one wins
    return out


def _pick_round_override(rows: list[dict], round_ovr: dict[str, dict] | None,
                         norm: Normalizer | None = None) -> tuple[Any, Any] | None:
    """(round_type, is_extension) from the reviewer's latest round override touching the deal
    (an accepted AI round correction only if the reviewer set none), or None.
    A typed round is normalized like the source labels ("Series E" / "Seed Round" -> "series E" /
    "seed") when the normalizer recognizes it; otherwise the typed text is kept."""
    found = [round_ovr[r["source_row_id"]] for r in rows if round_ovr and r["source_row_id"] in round_ovr]
    if not found:
        return None
    o = max(found, key=lambda o: (_RANK[o.get("origin", "manual")], pd.Timestamp(o["at"])))
    if o.get("typed"):
        if norm is not None:
            info = norm.round_type(o["typed"])
            if info.normalized and info.normalized != UNKNOWN:
                return info.normalized, bool(info.is_extension)
        return pre_series_label(o["typed"]) or o["typed"], False
    row = next((r for r in rows if r["source_row_id"] == o.get("from_row")), None)
    if row is None:
        return None
    rnd = row.get("round_type_normalized")
    return (rnd if _present(rnd) else UNKNOWN), bool(row.get("is_extension")) if _present(row.get("is_extension")) else False


def row_corrections(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, dict[str, Any]]]:
    """source_row_id -> {"amount" | "date" | "round": {"at", "value", "url", "origin"}}: the
    per-row corrections from the review card (saved with Match or Not a match). origin is
    'ai' when the decision accepted the AI pre-review, else 'manual'; a manual correction
    beats an AI one of the same field.

    Only the latest decision per pair counts (an undo drops that pair's corrections); across
    pairs, the latest correction of each field of a row wins."""
    cols = ", ".join(CORRECTION_COLUMNS)
    rows = con.execute(f"""
        SELECT source_row_id_a, source_row_id_b, decided_at, note, {cols} FROM (
            SELECT *, row_number() OVER (PARTITION BY source_row_id_a, source_row_id_b
                                         ORDER BY decided_at DESC, review_id DESC) AS rn
            FROM review_log WHERE decision IN ('confirmed', 'rejected', 'reset')
        ) WHERE rn = 1 AND decision IN ('confirmed', 'rejected')
    """).df()
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for r in rows.to_dict("records"):
        for side in ("a", "b"):
            rid, url = r[f"source_row_id_{side}"], r[f"{side}_source_url"]
            for field, key in (("amount_usd", "amount"), ("date", "date"), ("round", "round")):
                v = r[f"{side}_{field}"]
                if not _present(v) or not str(v).strip():
                    continue
                value = float(v) if key == "amount" else (pd.Timestamp(v).normalize() if key == "date" else str(v))
                fix = {"at": r["decided_at"], "value": value, "url": url if _present(url) else None,
                       "origin": correction_origin(r["note"])}
                cur = out.setdefault(rid, {}).get(key)
                if _newer_or_stronger(fix, cur):
                    out[rid][key] = fix
    return out


def apply_row_overrides(records: list[dict], ovr: dict[str, dict[str, dict[str, Any]]],
                        verifs: dict[str, dict]) -> tuple[list[dict], dict[str, dict]]:
    """Apply manual row overrides (overrides_file.py) to source-row records before merging.
    Returns (records without excluded rows, verifs with amount overrides as manual amounts).
    The records are copied; the caller's rows are not changed."""
    if not ovr:
        return records, verifs
    verifs, out = dict(verifs), []
    for r in records:
        o = ovr.get(r["source_row_id"])
        if not o:
            out.append(r)
            continue
        if o.get("exclude", {}).get("value"):
            continue
        r = dict(r)
        if (name := o.get("company_name")) is not None:
            r["company_name"] = name["value"]
        if (amt := o.get("amount_usd")) is not None:
            if amt["value"] is None:
                r["amount_usd"] = None
                cur = verifs.get(r["source_row_id"])
                if cur is not None and cur["confidence"] == MANUAL and pd.Timestamp(cur["verified_at"]) < amt["at"]:
                    del verifs[r["source_row_id"]]
            else:
                cur = verifs.get(r["source_row_id"])
                if cur is None or cur["confidence"] != MANUAL or pd.Timestamp(cur["verified_at"]) <= amt["at"]:
                    verifs[r["source_row_id"]] = {"confidence": MANUAL, "verified_amount_usd": amt["value"],
                                                  "verified_at": amt["at"], "source_url": amt["url"],
                                                  "source_name": "Reviewer (row override)"}
        out.append(r)
    return out, verifs


def fold_corrections(verifs: dict[str, dict], round_ovr: dict[str, dict],
                     fixes: dict[str, dict[str, dict[str, Any]]]) -> tuple[dict, dict, dict[str, dict]]:
    """Fold per-row corrections into the inputs of merge_fields: a corrected amount becomes a
    'manual' verification of that row (an AI correction: an 'ai_correction' entry under the key
    "ai:<row id>", so it never hides a web verification of the row), a corrected round a typed
    round override of that row (manual beats AI; within a level only if newer).
    Returns (verifs, round_ovr, date_fixes)."""
    verifs, round_ovr, date_fixes = dict(verifs), dict(round_ovr), {}
    for rid, f in fixes.items():
        if (a := f.get("amount")) is not None:
            if a.get("origin") == "ai":
                verifs["ai:" + rid] = {"confidence": AI_CORRECTION, "verified_amount_usd": a["value"],
                                       "verified_at": a["at"], "source_url": a["url"],
                                       "source_name": "AI pre-review correction"}
            else:
                cur = verifs.get(rid)
                if cur is None or cur["confidence"] != MANUAL or pd.Timestamp(a["at"]) >= pd.Timestamp(cur["verified_at"]):
                    verifs[rid] = {"confidence": MANUAL, "verified_amount_usd": a["value"], "verified_at": a["at"],
                                   "source_url": a["url"], "source_name": "Reviewer (row correction)"}
        if (r := f.get("round")) is not None:
            o = {"at": r["at"], "from_row": None, "typed": r["value"], "origin": r.get("origin", "manual")}
            if _newer_or_stronger(o, round_ovr.get(rid)):
                round_ovr[rid] = o
        if (d := f.get("date")) is not None:
            date_fixes[rid] = d
    return verifs, round_ovr, date_fixes


def pick_close_date(rows: list[dict], prio: dict[str, int],
                    overrides: dict[str, Any] | None = None,
                    date_fixes: dict[str, dict] | None = None) -> tuple[Any, str, str]:
    """(close_date, date_source, rule in words) for one deal's source rows.

    Each row needs source, source_row_id, close_date, announce_date."""
    overrides, date_fixes = overrides or {}, date_fixes or {}
    manual = []   # (when, date, source, rule)
    for r in rows:
        rid = r["source_row_id"]
        if rid in overrides:
            o = overrides[rid]
            at, origin = (o["at"], o.get("origin", "manual")) if isinstance(o, dict) else (o, "manual")
            date = r["close_date"] if _present(r["close_date"]) else r["announce_date"]
            who = "reviewer" if origin == "manual" else "accepted AI pre-review"
            manual.append((_RANK[origin], pd.Timestamp(at), date, r["source"], origin,
                           f"{who} kept the {r['source']} row's date"))
        if rid in date_fixes:
            fx = date_fixes[rid]
            origin = fx.get("origin", "manual")
            who = "reviewer's" if origin == "manual" else "accepted AI"
            manual.append((_RANK[origin], pd.Timestamp(fx["at"]), fx["value"], r["source"], origin,
                           f"{who} corrected date for the {r['source']} row"))
    if manual:   # the reviewer's latest choice wins; an AI correction only if the reviewer set none
        _, _, date, source, origin, rule = max(manual, key=lambda m: (m[0], m[1]))
        return date, f"{'manual' if origin == 'manual' else 'ai'}_{source}", rule
    ordered = sorted(rows, key=lambda r: (prio.get(r["source"], len(prio)), r["source_row_id"]))
    close_row = next((r for r in ordered if _present(r["close_date"])), None)
    block = [r["announce_date"] for r in ordered if r["source"] == "block" and _present(r["announce_date"])]
    if close_row is not None:
        cd = pd.Timestamp(close_row["close_date"])
        specific = [d for d in block if not (pd.Timestamp(d).month == 1 and pd.Timestamp(d).day == 1)]
        if close_row["source"] == "pitchbook" and cd.month == 1 and cd.day == 1 and specific:
            return (min(specific, key=pd.Timestamp), "block_announced",
                    "pitchbook date is a Jan-1 placeholder; earliest block announce date")
        return close_row["close_date"], close_row["source"], f"{close_row['source']} close date (Deal Date)"
    if block:
        return min(block, key=pd.Timestamp), "block_announced", "earliest block announce date"
    top = ordered[0]["source"]
    dated = [r["announce_date"] for r in ordered if r["source"] == top and _present(r["announce_date"])]
    date = min(dated, key=pd.Timestamp) if dated else None
    return date, f"{top}_announced", f"earliest {top} announce date"


DEFAULT_STAGES = ["pre-seed", "seed", "series A", "series B", "series C", "series D", "series E",
                  "series F", "series G+"]
TRUNCATED = ("...", "\u2026")


def _round_rank(label: Any, stages: set[str]) -> int:
    if not isinstance(label, str) or not label or label == UNKNOWN:
        return 3
    if label in stages:
        return 0
    return 2 if label == "strategic" else 1


def _pick_name(rows: list[dict]) -> Any:
    pb = [r["company_name"] for r in rows if r["source"] == "pitchbook" and _present(r["company_name"])]
    if pb:
        return pb[0]
    names = [r["company_name"] for r in rows if _present(r["company_name"])]
    if not names:
        return None
    full = [x for x in names if not str(x).rstrip().endswith(TRUNCATED)] or names
    return max(full, key=lambda x: (len(str(x)), -names.index(x)))


def _pick_verification(rows: list[dict], verifs: dict[str, dict]) -> tuple[dict | None, dict | None]:
    """(verification that sets the amount, verification to show). Manual beats
    high/medium regardless of date, which beats an accepted AI correction; within a level
    the latest wins. AI corrections never count as the verification to show."""
    found = [verifs[r["source_row_id"]] for r in rows if r["source_row_id"] in verifs]
    ai = [verifs["ai:" + r["source_row_id"]] for r in rows if "ai:" + r["source_row_id"] in verifs]

    def latest(vs):
        return max(vs, key=lambda v: pd.Timestamp(v["verified_at"])) if vs else None

    manual = latest([v for v in found if v["confidence"] == MANUAL and _present(v["verified_amount_usd"])])
    trusted = latest([v for v in found if v["confidence"] in TRUSTED and _present(v["verified_amount_usd"])])
    used = manual or trusted or latest([v for v in ai if _present(v["verified_amount_usd"])])
    return used, (manual or trusted or latest(found))


def merge_fields(rows: list[dict], prio: dict[str, int], verifs: dict[str, dict] | None = None,
                 overrides: dict[str, Any] | None = None, norm: Normalizer | None = None,
                 stages: list[str] | None = None, round_ovr: dict[str, dict] | None = None,
                 date_fixes: dict[str, dict] | None = None) -> dict[str, Any]:
    """Merged values for one deal's source rows (see module docstring). Used by
    build_deals_and_companies and the review-card preview, so every merge follows
    the same rules."""
    g = sorted(rows, key=lambda r: (prio.get(r["source"], len(prio)), r["source_row_id"]))
    stage_set = set(stages or DEFAULT_STAGES)
    rnd_row = min(g, key=lambda r: _round_rank(r.get("round_type_normalized"), stage_set))   # ties: priority
    close_date, date_source, date_rule = pick_close_date(g, prio, overrides, date_fixes)
    amount_row = next((r for r in g if _present(r.get("amount_usd"))), None)
    amount_usd = float(amount_row["amount_usd"]) if amount_row is not None else None
    amount_source = amount_row["source"] if amount_row is not None else None
    amount_from = SOURCE_LABELS.get(amount_source, amount_source) if amount_source else None
    used, shown = _pick_verification(g, verifs or {})
    if used is not None:
        amount_usd = float(used["verified_amount_usd"])
        if used["confidence"] == MANUAL:
            amount_source, amount_from = "manual", "manual"
        elif used["confidence"] == AI_CORRECTION:
            amount_source, amount_from = AI_CORRECTION, "AI correction"
        else:
            name = used.get("source_name")
            amount_source = "verified"
            amount_from = f"verified: {name}" if _present(name) and str(name).strip() else "verified"
    cats = []
    for r in g:
        c = r.get("source_category")
        if _present(c) and str(c).strip() and f"{r['source']}: {c}" not in cats:
            cats.append(f"{r['source']}: {c}")
    rnd = rnd_row.get("round_type_normalized")
    rnd = rnd if _present(rnd) else UNKNOWN
    is_ext = bool(rnd_row.get("is_extension")) if _present(rnd_row.get("is_extension")) else False
    round_source = "rule"
    round_from = SOURCE_LABELS.get(rnd_row["source"], rnd_row["source"]) if rnd != UNKNOWN else None
    if (ovr := _pick_round_override(g, round_ovr, norm)) is not None:
        found = [round_ovr[r["source_row_id"]] for r in g if r["source_row_id"] in round_ovr]
        ai_only = all(o.get("origin") == "ai" for o in found)
        (rnd, is_ext) = ovr
        round_source, round_from = ("ai_correction", "AI correction") if ai_only else ("manual", "manual")
        o = max(found, key=lambda o: (_RANK[o.get("origin", "manual")], pd.Timestamp(o["at"])))
        ext_rows = ([r for r in g if r["source_row_id"] == o.get("from_row")]
                    or [r for r in g if _present(r.get("is_extension")) and r.get("is_extension")])
        all_rows = ext_rows
    else:
        ext_rows, all_rows = [rnd_row], g
    rnd = display_round(rnd, ext_rows, all_rows, norm)
    out = {
        "company_name": _pick_name(g),
        "round_type": rnd,
        "is_extension": is_ext,
        "round_source": round_source,
        "round_from": round_from,
        "deal_type": deal_type(g, rnd, stage_set),
        "amount_usd": amount_usd,
        "amount_source": amount_source,
        "amount_from": amount_from,
        "close_date": close_date,
        "date_source": date_source,
        "date_from": date_label(date_source),
        "date_rule": date_rule,
        "verification": shown,
        "source_categories": " | ".join(cats) or None,
    }
    if norm is not None:
        out["lead_investors"] = _merge_investors([r.get("lead_investors") for r in g], norm)
        out["investors"] = _merge_investors([r.get("investors") for r in g], norm)
    return out


def date_label(date_source: Any) -> str | None:
    """Master list "Date from" for a date_source value."""
    if not isinstance(date_source, str) or not date_source:
        return None
    if date_source.startswith("manual_"):
        return "manual"
    if date_source.startswith("ai_"):
        return "AI correction"
    if date_source.endswith("_announced"):
        src = date_source[: -len("_announced")]
        return f"{SOURCE_LABELS.get(src, src)} (earliest announced date)"
    return f"{SOURCE_LABELS.get(date_source, date_source)} close date"


def _stages(cfg: AppConfig) -> list[str]:
    wild = (cfg.matching.get("broad_auto_merge") or {}).get("wildcards") or {}
    return list(wild.get("compatible_with") or DEFAULT_STAGES)


def preview_merge(con: duckdb.DuckDBPyConnection, cfg: AppConfig, row_a: str, row_b: str,
                  date_from_row: str | None = None, manual_amount: float | None = None,
                  round_from_row: str | None = None, round_typed: str | None = None,
                  corrections: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """merge_fields() for what a Match on (row_a, row_b) would produce: the union of both
    rows' current deals, existing overrides, plus the optional new date / amount / round."""
    cols = ("source, source_row_id, company_name, round_type_normalized, is_extension, amount_usd, "
            "close_date, announce_date, lead_investors, investors, source_category")
    rows = con.execute(f"""
        SELECT {cols} FROM normalized_deals WHERE source_row_id IN (
            SELECT source_row_id FROM deal_sources
            WHERE deal_id IN (SELECT deal_id FROM deal_sources WHERE source_row_id IN (?, ?))
            UNION SELECT ? UNION SELECT ?)
    """, [row_a, row_b, row_a, row_b]).df().to_dict("records")
    overrides = date_overrides(con)
    if date_from_row:
        overrides = {**overrides, date_from_row: pd.Timestamp.max}
    verifs = latest_verifications(con)
    if manual_amount is not None:
        verifs = {**verifs, row_a: {"confidence": MANUAL, "verified_amount_usd": float(manual_amount),
                                    "verified_at": pd.Timestamp.max, "source_url": None, "source_name": "Reviewer"}}
    rovr = round_overrides(con)
    typed = (round_typed or "").strip() or None
    if typed or round_from_row:
        o = {"at": pd.Timestamp.max, "from_row": None if typed else round_from_row, "typed": typed}
        rovr = {**rovr, row_a: o, row_b: o}
    fixes = row_corrections(con)
    for side, rid in (("a", row_a), ("b", row_b)):   # what is typed on the card right now
        for field, key in (("amount_usd", "amount"), ("date", "date"), ("round", "round")):
            v = (corrections or {}).get(side, {}).get(field)
            if v is not None and not (isinstance(v, str) and not v.strip()):
                value = float(v) if key == "amount" else (pd.Timestamp(v).normalize() if key == "date" else str(v).strip())
                fixes.setdefault(rid, {})[key] = {"at": pd.Timestamp.max, "value": value, "url": None}
    verifs, rovr, date_fixes = fold_corrections(verifs, rovr, fixes)
    rows, verifs = apply_row_overrides(rows, overrides_from_db(con), verifs)
    prio = {s: i for i, s in enumerate(cfg.source_priority)}
    return merge_fields(rows, prio, verifs, overrides, Normalizer(cfg.normalization), _stages(cfg), rovr,
                        date_fixes)


def preview_merged_date(con: duckdb.DuckDBPyConnection, cfg: AppConfig, row_a: str, row_b: str,
                        date_from_row: str | None = None) -> tuple[Any, str, str]:
    """The close_date a Match on (row_a, row_b) would give: the union of both rows'
    current deals, with existing overrides plus the optional new one."""
    rows = con.execute("""
        SELECT source, source_row_id, close_date, announce_date FROM deal_sources
        WHERE deal_id IN (SELECT deal_id FROM deal_sources WHERE source_row_id IN (?, ?))
    """, [row_a, row_b]).df().to_dict("records")
    if not rows:   # deals not built yet: just the two rows
        rows = con.execute("""SELECT source, source_row_id, close_date, announce_date
                              FROM normalized_deals WHERE source_row_id IN (?, ?)""",
                           [row_a, row_b]).df().to_dict("records")
    overrides = date_overrides(con)
    if date_from_row:
        overrides = {**overrides, date_from_row: pd.Timestamp.max}
    prio = {s: i for i, s in enumerate(cfg.source_priority)}
    return pick_close_date(rows, prio, overrides)


def build_deals_and_companies(con: duckdb.DuckDBPyConnection, cfg: AppConfig) -> dict[str, Any]:
    """Rebuild deals, deal_sources and companies from match_candidates."""
    rows = con.execute("SELECT * FROM normalized_deals WHERE included").df()
    row_ovr = overrides_from_db(con)
    excluded = {rid for rid, f in row_ovr.items() if f.get("exclude", {}).get("value")}
    if excluded:   # not a funding round: out of the deals and the master list
        rows = rows[~rows["source_row_id"].isin(excluded)].reset_index(drop=True)
    pairs = con.execute("""
        SELECT pair_id, source_row_id_a, source_row_id_b, status, decided_by, total_score, auto_rule
        FROM match_candidates
    """).df()
    norm = Normalizer(cfg.normalization)

    adjacent = list(cfg.matching_for_pass("cross_source").get("round_adjacent") or [])
    bcfg = cfg.matching.get("broad_auto_merge") or {}
    ignore = set()
    if bcfg.get("enabled"):   # the broad rule merges these, so the chain guard must allow them
        adjacent += [list(g) for g in bcfg.get("adjacent") or []]
        ignore = set((bcfg.get("wildcards") or {}).get("labels") or [])
    mapping, cstats = cluster_rows(rows, pairs, adjacent, ignore)
    rows["_root"] = rows["source_row_id"].map(mapping)
    prio = {s: i for i, s in enumerate(cfg.source_priority)}
    rows["_prio"] = rows["source"].map(prio).fillna(len(prio))
    rows = rows.sort_values(["_root", "_prio", "source_row_id"])

    # Plain-Python loop over records: a pandas groupby with per-group indexing
    # took ~30 s on the real data (17k deals); this takes well under a second.
    present = _present
    overrides = date_overrides(con)
    verifs = latest_verifications(con)
    rovr = round_overrides(con)
    verifs, rovr, date_fixes = fold_corrections(verifs, rovr, row_corrections(con))
    stages = _stages(cfg)
    if row_ovr:   # company names and amounts fixed by hand (excluded rows are already gone)
        # (deal_sources keeps each row's original values; only the merged deal uses the fix)
        _, verifs = apply_row_overrides([{"source_row_id": rid} for rid in row_ovr], row_ovr, verifs)
    conflict_pct = float(cfg.matching.get("amount_conflict_pct", 15))

    cols = ["_root", "source", "source_row_id", "company_name", "company_name_normalized", "website_domain",
            "round_type", "round_type_normalized", "is_extension", "amount_usd", "close_date", "announce_date",
            "match_date", "lead_investors", "investors", "source_category"]
    records = rows[cols].to_dict("records")
    deal_records, source_records = [], []
    i, n = 0, len(records)
    while i < n:
        root = records[i]["_root"]
        j = i
        while j < n and records[j]["_root"] == root:
            j += 1
        g = records[i:j]
        i = j

        deal_id = _hash_id("D", min(r["source_row_id"] for r in g))
        gm = g
        if row_ovr and any(r["source_row_id"] in row_ovr for r in g):
            gm, _ = apply_row_overrides(g, row_ovr, {})
        m = merge_fields(gm, prio, verifs, overrides, norm, stages, rovr, date_fixes)
        verif = m["verification"]
        dates = [pd.Timestamp(r["match_date"]) for r in g if present(r["match_date"])]
        amounts = [float(r["amount_usd"]) for r in gm if present(r["amount_usd"])]
        diff_pct = ((max(amounts) - min(amounts)) / max(amounts) * 100) if amounts and max(amounts) else None
        # A row whose company a reviewer fixed by hand (row override) keeps its source website,
        # which belongs to the company the source filed it under: it does not group companies.
        renamed = {r["source_row_id"] for r in g if "company_name" in (row_ovr or {}).get(r["source_row_id"], {})}
        domains = Counter(r["website_domain"] for r in g
                          if present(r["website_domain"]) and r["source_row_id"] not in renamed)
        names = {r["company_name_normalized"] for r in g
                 if present(r["company_name_normalized"]) and r["source_row_id"] not in renamed}
        names |= {norm.company_name(row_ovr[rid]["company_name"]) for rid in renamed} - {None, ""}
        deal_records.append({
            "deal_id": deal_id,
            "tmp_root": root,
            "tmp_names": names,
            "tmp_domain": (domains.most_common(1) or [(None, 0)])[0][0],
            "tmp_domains": set(domains),
            "company_name": m["company_name"],
            "round_type": m["round_type"],
            "is_extension": m["is_extension"],
            "amount_usd": m["amount_usd"],
            "amount_disclosed": m["amount_usd"] is not None,
            "amount_source": m["amount_source"],
            "amount_from": m["amount_from"],
            "close_date": m["close_date"],
            "date_source": m["date_source"],
            "date_from": m["date_from"],
            "round_from": m["round_from"],
            "deal_type": m["deal_type"],
            "tmp_name_fixed": bool(row_ovr) and any("company_name" in row_ovr.get(r["source_row_id"], {}) for r in g),
            "date_diff_days": int((max(dates) - min(dates)).days) if dates else 0,
            "amount_diff_pct": diff_pct,
            "amount_conflict": bool(len(amounts) > 1 and diff_pct is not None and diff_pct > conflict_pct),
            "verified_amount_usd": (float(verif["verified_amount_usd"])
                                    if verif is not None and present(verif["verified_amount_usd"]) else None),
            "verification_confidence": verif["confidence"] if verif is not None else None,
            "verification_url": verif["source_url"] if verif is not None and present(verif["source_url"]) else None,
            "verification_source": (verif["source_name"]
                                    if verif is not None and present(verif["source_name"]) else None),
            "lead_investors": m["lead_investors"],
            "investors": m["investors"],
            "source_categories": m["source_categories"],
            "source_coverage": "+".join(sorted({r["source"] for r in g})),
            "n_source_rows": len(g),
        })
        for k, r in enumerate(g):
            source_records.append({
                "deal_id": deal_id, "source": r["source"], "source_row_id": r["source_row_id"],
                "company_name": r["company_name"], "round_type": r["round_type"],
                "round_type_normalized": r["round_type_normalized"], "amount_usd": r["amount_usd"],
                "close_date": r["close_date"], "announce_date": r["announce_date"],
                "lead_investors": r["lead_investors"], "investors": r["investors"],
                "source_category": r["source_category"],
                "is_primary": k == 0,
            })

    deals = pd.DataFrame(deal_records)
    deal_sources = pd.DataFrame(source_records)
    # $1M floor after corrections: a deal that a correction (manual / verified / AI) puts below the
    # ingest floor (its source rows were at or above it, or undisclosed) leaves the master list unless
    # a notable investor is on one of its rows (same exception as at ingest). Its rows are listed in
    # floor_excluded (master export: Excluded sheet).
    floor_out = pd.DataFrame(columns=["source_row_id", "deal_id", "amount_usd", "amount_from"])
    if len(deals):
        notable = set(rows.loc[rows["notable_investors"].notna(), "source_row_id"]) if "notable_investors" in rows else set()
        has_notable = deal_sources.assign(n=deal_sources["source_row_id"].isin(notable)).groupby("deal_id")["n"].any()
        below = (deals["amount_usd"].notna() & (deals["amount_usd"] < cfg.min_amount_usd)
                 & deals["amount_source"].isin(["manual", "verified", AI_CORRECTION])
                 & ~deals["deal_id"].map(has_notable).fillna(False).astype(bool))
        if below.any():
            out_ids = set(deals.loc[below, "deal_id"])
            floor_out = deal_sources.loc[deal_sources["deal_id"].isin(out_ids), ["source_row_id", "deal_id"]].merge(
                deals.loc[below, ["deal_id", "amount_usd", "amount_from"]], on="deal_id")
            deals = deals[~below].reset_index(drop=True)
            deal_sources = deal_sources[~deal_sources["deal_id"].isin(out_ids)].reset_index(drop=True)
    replace_table(con, "floor_excluded", floor_out.astype({"source_row_id": str, "deal_id": str, "amount_from": str}))
    hints = con.execute("""
        SELECT source_row_id,
               coalesce(nullif(trim(json_extract_string(raw_record, '$."Company City"')), ''),
                        nullif(trim(split_part(json_extract_string(raw_record, '$.Headquarters'), ',', 1)), '')) AS city
        FROM raw_deals""").df()
    companies, deals = _build_companies(deals, deal_sources, prio,
                                        (cfg.normalization.get("domain_aliases") or {}),
                                        dict(zip(hints["source_row_id"], hints["city"])))

    replace_table(con, "deals", deals.drop(columns=["tmp_root", "tmp_names", "tmp_domain", "tmp_domains", "tmp_name_fixed"],
                                           errors="ignore"))
    replace_table(con, "deal_sources", deal_sources)
    replace_table(con, "companies", companies)

    coverage = deals["source_coverage"].value_counts().to_dict() if len(deals) else {}
    return {"deals": len(deals), "companies": len(companies),
            "coverage": {k: int(v) for k, v in coverage.items()}, **cstats}


_SUFFIX = re.compile(r"\s*\([^()]*\)\s*$")   # PitchBook "(Financial Services)", "(LON: QBT)"


def canonical_names(ds: pd.DataFrame) -> dict[str, str]:
    """company_id -> one canonical name: the most frequent PitchBook name with PitchBook's
    trailing parenthetical (industry / ticker) stripped; with no PitchBook row, the longest
    untruncated name (as for a single deal). ds: deal_sources rows with company_id."""
    out: dict[str, str] = {}
    for cid, g in ds.groupby("company_id", sort=False):
        pb = [strip_trailing_paren(str(x)) for x in g.loc[g["source"] == "pitchbook", "company_name"]
              if _present(x)]
        if pb:
            counts = Counter(pb)
            out[cid] = max(counts, key=lambda x: (counts[x], -pb.index(x)))
            continue
        names = [str(x) for x in g["company_name"] if _present(x)]
        if names:
            full = [x for x in names if not x.rstrip().endswith(TRUNCATED)] or names
            out[cid] = max(full, key=lambda x: (len(x), -names.index(x)))
    return out


def disambiguate_names(canonical: dict[str, str], ds: pd.DataFrame, cities: dict[str, Any],
                       domains: dict[str, str | None]) -> dict[str, str]:
    """Different companies with the same canonical name get a short disambiguator:
    "Beam (Tel Aviv)". Per company the first label that is present and unique within the
    name group: its HQ city (PitchBook Company City, else The Block Headquarters), PitchBook's
    own trailing parenthetical ("RISE (Sydney)"), its website domain, else its company id; one
    company left without a label keeps the bare name.
    ds: deal_sources rows with company_id; cities: source_row_id -> city."""
    groups: dict[str, list[str]] = defaultdict(list)
    for cid, name in canonical.items():
        if _present(name):
            groups[str(name).casefold()].append(cid)
    rows = {cid: g for cid, g in ds.groupby("company_id", sort=False)}

    def most_common(values: list[Any]) -> str | None:
        vals = [str(v).strip() for v in values if _present(v) and str(v).strip()]
        if not vals:
            return None
        c = Counter(vals)
        return max(c, key=lambda v: (c[v], -vals.index(v)))

    def city(cid: str) -> str | None:
        g = rows.get(cid)
        return None if g is None else most_common([cities.get(r) for r in g["source_row_id"]])

    def paren(cid: str) -> str | None:
        g = rows.get(cid)
        if g is None:
            return None
        tails = []
        for n in g.loc[g["source"] == "pitchbook", "company_name"]:
            if _present(n):
                head = strip_trailing_paren(str(n))
                tail = str(n)[len(head):].strip().strip("()").strip()
                if tail and head != str(n):
                    tails.append(tail)
        return most_common(tails)

    out = dict(canonical)
    for cids in groups.values():
        if len(cids) < 2:
            continue
        labels: dict[str, str] = {}
        for level in (city, paren, lambda c: domains.get(c), lambda c: c):
            todo = [c for c in cids if c not in labels]
            if not todo or (len(todo) == 1 and level not in (city, paren)):
                break       # one company left without a label keeps the bare name
            cand = {c: level(c) for c in todo}
            taken = {v.casefold() for v in labels.values()}
            counts = Counter(str(v).casefold() for v in cand.values() if v)
            for c, v in cand.items():
                if v and counts[str(v).casefold()] == 1 and str(v).casefold() not in taken:
                    labels[c] = str(v)
        for c, label in labels.items():
            out[c] = f"{canonical[c]} ({label})"
    return out


def _build_companies(deals: pd.DataFrame, deal_sources: pd.DataFrame, prio: dict[str, int],
                     domain_aliases: dict[str, str] | None = None,
                     cities: dict[str, Any] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Assign company_id to deals and build the companies table.

    One company = deals linked by ANY shared website domain of their source rows
    (normalization.yaml domain_aliases maps a company's old domain to its new one); a deal with
    no domain joins the company of its normalized name when that name points to exactly one
    domain, else it is keyed by its name."""
    if deals.empty:
        return pd.DataFrame(), deals.assign(company_id=None)
    alias = {str(k).lower(): str(v).lower() for k, v in (domain_aliases or {}).items()}
    recs = list(deals.itertuples(index=False))
    doms = [{alias.get(x, x) for x in (getattr(d, "tmp_domains", None) or ({d.tmp_domain} if d.tmp_domain else set()))}
            for d in recs]
    parent = list(range(len(recs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, ds in enumerate(doms):
        for x in ds:
            if x in first:
                parent[find(i)] = find(first[x])
            else:
                first[x] = i
    # normalized name -> set of domains seen on deals with that name
    name_to_domains: dict[str, set[str]] = defaultdict(set)
    for d, ds in zip(recs, doms):
        for n in d.tmp_names:
            name_to_domains[n] |= ds
    name_first: dict[str, int] = {}
    for i, (d, ds) in enumerate(zip(recs, doms)):
        if ds:
            continue
        candidates = set().union(*(name_to_domains.get(n, set()) for n in d.tmp_names)) if d.tmp_names else set()
        if len(candidates) == 1:
            parent[find(i)] = find(first[next(iter(candidates))])
        elif d.tmp_names:
            k = min(d.tmp_names)
            if k in name_first:
                parent[find(i)] = find(name_first[k])
            else:
                name_first[k] = i
    # company key: the component's most common primary domain, else its name
    comp: dict[int, list[int]] = defaultdict(list)
    for i in range(len(recs)):
        comp[find(i)].append(i)
    keys = [""] * len(recs)
    for members in comp.values():
        c = Counter(alias.get(recs[i].tmp_domain, recs[i].tmp_domain) for i in members if recs[i].tmp_domain)
        if c:
            key = "domain:" + max(sorted(c), key=lambda x: c[x])
        else:
            names = set().union(*(recs[i].tmp_names for i in members))
            key = f"name:{min(names)}" if names else f"name:{recs[members[0]].deal_id}"
        for i in members:
            keys[i] = key
    deals = deals.copy()
    deals["tmp_company_key"] = keys
    deals["company_id"] = [_hash_id("C", k) for k in keys]

    ds_cid = deal_sources.merge(deals[["deal_id", "company_id"]], on="deal_id")
    canonical = canonical_names(ds_cid)
    # a company whose every deal has a hand-fixed name (row override) is called by that name
    if "tmp_name_fixed" in deals:
        fx = deals.groupby("company_id").agg(all_fixed=("tmp_name_fixed", "all"), name=("company_name", "first"))
        canonical.update(fx.loc[fx["all_fixed"], "name"].to_dict())
    key_of = dict(zip(deals["company_id"], deals["tmp_company_key"]))
    domains = {c: (k.split(":", 1)[1] if k.startswith("domain:") else None) for c, k in key_of.items()}
    if "source_row_id" in ds_cid:
        canonical = disambiguate_names(canonical, ds_cid, cities or {}, domains)
    # One name per company on every deal (Consolidation "Company"), unless a reviewer fixed the
    # company of a row by hand (row override): that deal keeps the fixed name.
    fixed = deals["tmp_name_fixed"] if "tmp_name_fixed" in deals else pd.Series(False, index=deals.index)
    deals["company_name"] = [n if f else canonical.get(c, n)
                             for n, f, c in zip(deals["company_name"], fixed, deals["company_id"])]

    companies = deals.groupby("company_id").agg(
        tmp_company_key=("tmp_company_key", "first"),
        n_deals=("deal_id", "size"),
        first_deal_date=("close_date", "min"),
        last_deal_date=("close_date", "max"),
        total_raised_usd=("amount_usd", "sum"),
    ).reset_index()
    companies["canonical_name"] = companies["company_id"].map(canonical)
    companies["website_domain"] = companies["tmp_company_key"].map(
        lambda k: k.split(":", 1)[1] if k.startswith("domain:") else None)
    names = deals.groupby("company_id")["tmp_names"].agg(lambda s: min(set().union(*s)) if set().union(*s) else None)
    companies["company_name_normalized"] = companies["company_id"].map(names)
    companies["primary_sub_industry_id"] = None
    companies["secondary_tags"] = None
    deals = deals.drop(columns=["tmp_company_key"])
    return companies.drop(columns=["tmp_company_key"]), deals
