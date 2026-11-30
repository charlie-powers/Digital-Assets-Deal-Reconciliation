"""Generate synthetic Block + PitchBook sample exports and an answer key.

    python scripts/generate_sample_data.py            # writes data/sample/*.csv
    python scripts/generate_sample_data.py --seed 7   # a different random draw

Output (deterministic for a given seed):
    data/sample/block_sample.csv       ~500 rows, Block-style headers/formats
    data/sample/pitchbook_sample.csv   ~500 rows, PitchBook-style headers/formats
    data/sample/answer_key.csv         one row per sample row: true_deal_id, true_company_id,
                                       expected ingest result, and hard-case tags

All companies, investors and deals are FICTIONAL.

Hard cases deliberately included (see `case_tags` in the answer key):
    cross_source       same deal in both files
    date_gap_20_60     ...with Block date 20-60 days away from PitchBook's
    amount_mismatch    ...with amounts 18-40% apart (should go to review, not auto-merge)
    multi_round        company with several distinct rounds
    close_rounds       two different rounds < 180 days apart (must NOT merge)
    extension          A-1 / A+ / "Series A Extension" style rounds (must go to review)
    has_extension      the base round that an extension belongs to
    name_variant       "Foo Labs" vs "Foo Protocol" vs "foo.xyz" across rows
    name_collision     two different companies whose names normalize the same
    missing_website    blank website
    missing_round      blank / generic round type (must go to review)
    sub_1m             amount below $1M (dropped on ingest)
    missing_amount     blank / "Undisclosed" amount (dropped on ingest)
    within_source_dup  the same deal listed twice in one file
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "data" / "sample"
MIN_AMOUNT = 1_000_000

PREFIXES = ["Aur", "Bel", "Cor", "Del", "Eon", "Fyr", "Gal", "Hex", "Ion", "Jov", "Kel", "Lum", "Myr",
            "Nov", "Orb", "Pyx", "Qua", "Rhy", "Sol", "Tes", "Umb", "Vex", "Wyn", "Xel", "Yon", "Zer",
            "Arc", "Bry", "Cyn", "Dra", "Ely", "Fen", "Gry", "Hal", "Iri", "Kai", "Lyr", "Mon", "Nyx",
            "Obe", "Pol", "Rav", "Syl", "Tal", "Ura", "Ves", "Zan"]
ENDINGS = ["a", "ix", "on", "ara", "eon", "ium", "ex", "is", "os", "yn", "ora", "ent", "ica", "um",
           "ar", "ia", "ova", "ith"]
# Suffixes the normalizer strips (safe name variants) ...
STRIPPABLE = ["Labs", "Protocol", "Network", "Finance", "DAO", "Foundation", "Technologies"]
# ... and product words it keeps ("Lumora Wallet").
PRODUCT_WORDS = ["Wallet", "Pay", "Markets", "Exchange", "Chain", "Swap"]
TLDS = [".xyz", ".io", ".com", ".finance", ".fi", ".network", ".org", ".app"]

VERTICALS = [  # (Block category, PitchBook primary industry code, description phrase)
    ("DeFi", "Financial Software", "a decentralized lending and trading protocol"),
    ("Infrastructure", "Network Management Software", "node and RPC infrastructure for blockchains"),
    ("Layer 1", "Internet Software", "a high-throughput layer-1 blockchain"),
    ("Layer 2", "Internet Software", "an Ethereum layer-2 scaling network"),
    ("CeFi", "Other Financial Services", "a regulated digital-asset exchange"),
    ("Trading", "Financial Software", "institutional crypto trading tools"),
    ("Payments", "Financial Software", "stablecoin payment rails for merchants"),
    ("NFTs/Gaming", "Entertainment Software", "a web3 game studio and NFT marketplace"),
    ("Wallets", "Application Software", "a self-custody crypto wallet"),
    ("Security", "Network Management Software", "smart-contract auditing and monitoring"),
    ("Data & Analytics", "Database Software", "on-chain data and analytics"),
    ("Mining", "Specialized Finance", "bitcoin mining and hosting"),
    ("Stablecoins", "Specialized Finance", "a fiat-backed stablecoin issuer"),
    ("Social/Web3", "Application Software", "decentralized social networking"),
    ("Custody", "Other Financial Services", "institutional digital-asset custody"),
]
INVESTORS = ["Halcyon Ventures", "Northwind Capital", "Bluefin Partners", "Granite Peak Ventures",
             "Lattice Fund", "Meridian Digital", "Aster Capital", "Copperline Ventures", "Tidewater Partners",
             "Juniper Block Capital", "Polaris Crypto Fund", "Saltmarsh Ventures", "Kestrel Capital",
             "Orchard Labs Ventures", "Basalt Partners", "Ironwood Digital", "Cobalt Bay Capital",
             "Redshift Ventures", "Sequent Capital", "Harborlight Fund", "Fieldstone Ventures",
             "Quarry Capital", "Lodestar Partners", "Ember Ventures", "Westbrook Digital", "Nimbus Capital",
             "Silver Fern Ventures", "Obsidian Partners", "Larkspur Capital", "Driftwood Ventures"]
CITIES = [("San Francisco, CA", "United States"), ("New York, NY", "United States"), ("London, UK", "United Kingdom"),
          ("Singapore", "Singapore"), ("Zug, Switzerland", "Switzerland"), ("Berlin, Germany", "Germany"),
          ("Austin, TX", "United States"), ("Miami, FL", "United States"), ("Hong Kong", "Hong Kong"),
          ("Toronto, ON", "Canada"), ("Lisbon, Portugal", "Portugal"), ("Dubai, UAE", "United Arab Emirates")]

STAGES = ["pre-seed", "seed", "series A", "series B", "series C", "series D+"]
AMOUNT_RANGE_M = {"pre-seed": (0.25, 2.5), "seed": (0.8, 8), "series A": (5, 30), "series B": (15, 70),
                  "series C": (30, 150), "series D+": (50, 300), "strategic": (1, 40), "token sale": (2, 120),
                  "debt": (5, 100), "M&A": (10, 500)}

BLOCK_LABELS = {"pre-seed": ["Pre-Seed", "Pre-seed"], "seed": ["Seed", "Seed Round"],
                "series A": ["Series A"], "series B": ["Series B"], "series C": ["Series C"],
                "strategic": ["Strategic", "Strategic Round"], "token sale": ["Token Sale", "ICO", "Public Token Sale"],
                "debt": ["Debt Financing", "Debt"], "M&A": ["Acquisition", "M&A"]}
PB_LABELS = {"pre-seed": [("Angel (individual)", ""), ("Accelerator/Incubator", "")],
             "seed": [("Seed Round", "")], "series A": [("Early Stage VC", "Series A")],
             "series B": [("Early Stage VC", "Series B")], "series C": [("Later Stage VC", "Series C")],
             "strategic": [("Corporate", "")], "token sale": [("Initial Coin Offering", "")],
             "debt": [("Debt - General", "")], "M&A": [("Merger/Acquisition", "")]}

BLOCK_HEADERS = ["Company", "Date", "Round", "Amount", "Website", "Category", "Lead Investor",
                 "Other Investors", "Description", "Country"]
PB_HEADERS = ["Deal ID", "Companies", "Company ID", "Deal Date", "Announced Date", "Deal Type", "Series",
              "Deal Size", "Deal Status", "Website", "Primary Industry Code", "Lead/Sole Investors",
              "Investors", "HQ Location", "Description"]


class Generator:
    def __init__(self, seed: int):
        self.r = random.Random(seed)
        self.companies: list[dict] = []
        self.deals: list[dict] = []
        self.block_rows: list[dict] = []
        self.pb_rows: list[dict] = []
        self._pb_ids: set[str] = set()

    # ------------------------------------------------------------ helpers
    def log_uniform(self, lo: float, hi: float) -> float:
        return math.exp(self.r.uniform(math.log(lo), math.log(hi)))

    def round_amount(self, usd: float) -> float:
        step = 50_000 if usd >= 1_000_000 else 10_000
        return max(step, round(usd / step) * step)

    def pb_deal_id(self) -> str:
        while True:
            did = f"{self.r.randint(10000, 999999)}-{self.r.randint(10, 99)}T"
            if did not in self._pb_ids:
                self._pb_ids.add(did)
                return did

    # ---------------------------------------------------------- companies
    def make_companies(self, n: int) -> None:
        bases: set[str] = set()
        while len(bases) < n:
            bases.add(self.r.choice(PREFIXES) + self.r.choice(ENDINGS))
        for i, base in enumerate(sorted(bases)):
            core = base if self.r.random() < 0.85 else f"{base} {self.r.choice(PRODUCT_WORDS)}"
            dom_stem = base.lower() if self.r.random() < 0.7 else base.lower() + self.r.choice(["labs", "hq", "app"])
            self.companies.append(self._company(i, base, core, dom_stem + self.r.choice(TLDS)))
        # Name collisions: a different company whose name normalizes identically.
        for k, src in enumerate(self.r.sample(self.companies[:], 3)):
            word = self.r.choice(["Finance", "Labs", "Protocol"])
            twin = self._company(len(self.companies), src["base"], src["core"],
                                 f"{src['base'].lower()}{word.lower()}{self.r.choice(['.com', '.io'])}")
            twin["brand"] = word
            twin["collision"] = src["company_id"]
            src["collision"] = twin["company_id"]
            self.companies.append(twin)

    def _company(self, i: int, base: str, core: str, domain: str) -> dict:
        v = self.r.randrange(len(VERTICALS))
        city = self.r.choice(CITIES)
        return {"company_id": f"TC{i:04d}", "pb_company_id": f"{self.r.randint(100000, 999999)}-{self.r.randint(10, 99)}",
                "base": base, "core": core, "domain": domain, "vertical": v, "city": city,
                "brand": self.r.choice(STRIPPABLE + ["", ""]), "collision": None,
                "investors": self.r.sample(INVESTORS, 4)}

    def block_name(self, c: dict) -> tuple[str, bool]:
        """Company name as The Block writes it; returns (name, is_variant)."""
        x = self.r.random()
        if x < 0.10 and c["domain"].startswith(c["base"].lower() + "."):
            return c["domain"], True                                    # "lumora.xyz"
        if x < 0.30:
            alt = self.r.choice([s for s in STRIPPABLE if s != c["brand"]])
            return f"{c['core']} {alt}", True                           # "Lumora Protocol"
        return (f"{c['core']} {c['brand']}".strip(), False)

    def pb_name(self, c: dict) -> tuple[str, bool]:
        x = self.r.random()
        if x < 0.15:
            return f"{c['core']} {c['brand'] or 'Labs'}, Inc.".replace("  ", " "), True   # "Lumora Labs, Inc."
        if x < 0.25:
            return c["core"].upper() if len(c["core"]) <= 6 else c["core"], True
        return (f"{c['core']} {c['brand']}".strip(), False)

    # --------------------------------------------------------------- deals
    def make_deals(self) -> None:
        end = dt.date(2025, 10, 31)
        for c in self.companies:
            n = self.r.choices([1, 2, 3, 4, 5], weights=[30, 30, 22, 12, 6])[0]
            start = dt.date(2015, 1, 1) + dt.timedelta(days=int(self.r.triangular(0, 3800, 2200)))
            stage = self.r.choices([0, 1, 2], weights=[25, 45, 30])[0]
            date = start
            company_deals = []
            for k in range(n):
                if date > end:
                    break
                special = None
                if k > 0 and self.r.random() < 0.18:
                    special = self.r.choice(["strategic", "token sale", "debt"])
                    if k == n - 1 and self.r.random() < 0.25:
                        special = "M&A"
                rnd = special or STAGES[min(stage, 5)]
                lo, hi = AMOUNT_RANGE_M[rnd]
                amount = self.round_amount(self.log_uniform(lo, hi) * 1e6)
                d = self._deal(c, rnd, date, amount)
                company_deals.append(d)
                # Extension of a priced round, 60-150 days later.
                if rnd.startswith("series") and self.r.random() < 0.15:
                    ext_date = date + dt.timedelta(days=self.r.randint(60, 150))
                    if ext_date <= end:
                        e = self._deal(c, "extension", ext_date, self.round_amount(amount * self.r.uniform(0.2, 0.6)))
                        e["ext_letter"] = {"series A": "A", "series B": "B", "series C": "C"}.get(rnd, self.r.choice("DE"))
                        e["tags"].add("extension")
                        d["tags"].add("has_extension")  # base round of an extension
                        company_deals.append(e)
                if special is None:
                    stage += 1
                if special == "M&A":
                    break
                gap = self.r.randint(100, 170) if self.r.random() < 0.10 else self.r.randint(220, 650)
                if gap <= 170 and k < n - 1:
                    d["tags"].add("close_rounds")
                    d["close_next"] = True
                date += dt.timedelta(days=gap)
            for i, d in enumerate(company_deals):
                if i > 0 and company_deals[i - 1].get("close_next"):
                    d["tags"].add("close_rounds")
            if len(company_deals) > 1:
                for d in company_deals:
                    d["tags"].add("multi_round")
            if c["collision"]:
                for d in company_deals:
                    d["tags"].add("name_collision")
            self.deals.extend(company_deals)

    def _deal(self, c: dict, rnd: str, date: dt.date, amount: float) -> dict:
        n_leads = self.r.choices([1, 2, 3], weights=[55, 35, 10])[0]
        # deal_id is assigned sequentially in make_rows()
        return {"deal_id": None, "company": c, "round": rnd, "date": date,
                "amount": amount, "leads": self.r.sample(c["investors"], n_leads), "tags": set(),
                "ext_letter": None}

    # ----------------------------------------------------------------- rows
    def round_labels(self, d: dict) -> tuple[str, tuple[str, str]]:
        rnd = d["round"]
        if rnd == "extension":
            L = d["ext_letter"]
            block = self.r.choice([f"Series {L}-1", f"Series {L}+", f"Series {L} Extension"])
            pb = (self.r.choice(["Early Stage VC", "Later Stage VC"]), f"Series {L}{self.r.choice('12')}")
            return block, pb
        if rnd == "series D+":
            L = self.r.choice("DEF")
            return f"Series {L}", ("Later Stage VC", f"Series {L}")
        return self.r.choice(BLOCK_LABELS[rnd]), self.r.choice(PB_LABELS[rnd])

    def block_amount_text(self, usd: float) -> str:
        x = self.r.random()
        if usd < 1_000_000:
            return f"${usd / 1e3:.0f}K" if x < 0.5 else f"${usd:,.0f}"
        if x < 0.4:
            return f"${usd:,.0f}"
        if x < 0.75:
            return f"${usd / 1e6:g}M"
        return f"{usd:.0f}"

    def block_website(self, domain: str) -> str:
        x = self.r.random()
        if x < 0.15:
            return ""
        if x < 0.17:
            return "https://www.linkedin.com/company/" + domain.split(".")[0]
        return self.r.choice([f"https://{domain}", f"{domain}/", f"https://www.{domain}/about", f"http://{domain}"])

    def pb_website(self, domain: str) -> str:
        return "" if self.r.random() < 0.15 else self.r.choice([f"www.{domain}", f"www.{domain}", domain])

    def make_rows(self) -> None:
        for seq, d in enumerate(self.deals):
            d["deal_id"] = f"TD{seq:04d}"
            cov = self.r.choices(["both", "block", "pitchbook"], weights=[50, 22, 28])[0]
            c = d["company"]
            block_label, (pb_type, pb_series) = self.round_labels(d)
            amount_b = amount_p = d["amount"]
            offset = self.r.randint(0, 20)
            tags = set(d["tags"])
            if cov == "both":
                tags.add("cross_source")
                x = self.r.random()
                if x < 0.55:
                    offset = self.r.randint(20, 60) * (1 if self.r.random() < 0.8 else -1)
                    tags.add("date_gap_20_60")
                elif x < 0.90:
                    offset = self.r.randint(0, 10)
                else:
                    offset = -self.r.randint(1, 15)
                y = self.r.random()
                if y < 0.20:
                    amount_b = self.round_amount(amount_p * self.r.uniform(0.88, 1.12))
                elif y < 0.30:
                    amount_b = self.round_amount(amount_p * self.r.choice([self.r.uniform(0.6, 0.82), self.r.uniform(1.22, 1.6)]))
                    tags.add("amount_mismatch")

            if cov in ("both", "block"):
                name, variant = self.block_name(c)
                label = block_label
                if self.r.random() < 0.06:
                    label = self.r.choice(["", "Undisclosed"])
                lead = d["leads"][0] if self.r.random() < 0.6 else ", ".join(d["leads"])
                web = self.block_website(c["domain"])
                row = {
                    "Company": name, "Date": (d["date"] + dt.timedelta(days=offset)).isoformat(),
                    "Round": label, "Amount": self.block_amount_text(amount_b), "Website": web,
                    "Category": VERTICALS[c["vertical"]][0],
                    "Lead Investor": "" if self.r.random() < 0.10 else lead,
                    "Other Investors": ", ".join(self.r.sample(INVESTORS, self.r.randint(0, 3))),
                    "Description": f"{c['core']} builds {VERTICALS[c['vertical']][2]}.",
                    "Country": c["city"][1],
                }
                rt = set(tags)
                if variant:
                    rt.add("name_variant")
                if not web or "linkedin" in web:
                    rt.add("missing_website")
                if label in ("", "Undisclosed"):
                    rt.add("missing_round")
                self.block_rows.append({"row": row, "deal": d, "tags": rt, "amount": amount_b})

            if cov in ("both", "pitchbook"):
                name, variant = self.pb_name(c)
                ptype, pseries = pb_type, pb_series
                if self.r.random() < 0.06:
                    ptype, pseries = ("Early Stage VC", "") if d["round"].startswith("series") or d["round"] == "extension" else ("", "")
                web = self.pb_website(c["domain"])
                ann = "" if self.r.random() < 0.3 else (d["date"] + dt.timedelta(days=self.r.randint(-20, 30))).strftime("%d-%b-%Y")
                row = {
                    "Deal ID": self.pb_deal_id(), "Companies": name, "Company ID": c["pb_company_id"],
                    "Deal Date": d["date"].strftime("%d-%b-%Y"), "Announced Date": ann,
                    "Deal Type": ptype, "Series": pseries, "Deal Size": f"{amount_p / 1e6:.2f}",
                    "Deal Status": "Completed", "Website": web,
                    "Primary Industry Code": VERTICALS[c["vertical"]][1],
                    "Lead/Sole Investors": "" if self.r.random() < 0.10 else ", ".join(d["leads"]),
                    "Investors": ", ".join(sorted(set(d["leads"]) | set(self.r.sample(INVESTORS, 2)))),
                    "HQ Location": c["city"][0],
                    "Description": f"Developer of {VERTICALS[c['vertical']][2]}. {c['core']} is based in {c['city'][0]}.",
                }
                rt = set(tags)
                if variant:
                    rt.add("name_variant")
                if not web:
                    rt.add("missing_website")
                if ptype in ("", "Early Stage VC") and not pseries:
                    rt.add("missing_round")
                self.pb_rows.append({"row": row, "deal": d, "tags": rt, "amount": amount_p})

    def add_missing_amounts(self, n: int = 8) -> None:
        for rows, col, blanks in ((self.block_rows, "Amount", ["", "Undisclosed"]), (self.pb_rows, "Deal Size", [""])):
            for item in self.r.sample(rows, n):
                item["row"][col] = self.r.choice(blanks)
                item["amount"] = None
                item["tags"].add("missing_amount")

    def ensure_sub_1m(self, minimum: int = 20) -> None:
        for rows, src in ((self.block_rows, "block"), (self.pb_rows, "pitchbook")):
            have = sum(1 for i in rows if i["amount"] is not None and i["amount"] < MIN_AMOUNT)
            pool = [i for i in rows if i["amount"] and i["deal"]["round"] in ("pre-seed", "seed")
                    and i["amount"] >= MIN_AMOUNT and "cross_source" not in i["tags"]]
            for item in self.r.sample(pool, max(0, min(len(pool), minimum - have))):
                usd = self.round_amount(self.r.uniform(150_000, 950_000))
                item["amount"] = usd
                if src == "block":
                    item["row"]["Amount"] = self.block_amount_text(usd)
                else:
                    item["row"]["Deal Size"] = f"{usd / 1e6:.2f}"
        for rows in (self.block_rows, self.pb_rows):
            for i in rows:
                if i["amount"] is not None and i["amount"] < MIN_AMOUNT:
                    i["tags"].add("sub_1m")

    def add_within_source_dups(self, n_block: int = 15, n_pb: int = 12) -> None:
        eligible = lambda rows: [i for i in rows if i["amount"] and i["amount"] >= MIN_AMOUNT]  # noqa: E731
        for item in self.r.sample(eligible(self.block_rows), n_block):
            row = dict(item["row"])
            c = item["deal"]["company"]
            if self.r.random() < 0.5:
                row["Company"] = f"{c['core']} {self.r.choice(STRIPPABLE)}"
            date = dt.date.fromisoformat(row["Date"]) + dt.timedelta(days=self.r.randint(0, 4))
            row["Date"] = date.isoformat()
            row["Amount"] = self.block_amount_text(item["amount"])
            item["tags"].add("within_source_dup")
            self.block_rows.append({"row": row, "deal": item["deal"], "tags": set(item["tags"]), "amount": item["amount"]})
        for item in self.r.sample(eligible(self.pb_rows), n_pb):
            row = dict(item["row"])
            row["Deal ID"] = self.pb_deal_id()
            date = dt.datetime.strptime(row["Deal Date"], "%d-%b-%Y").date() + dt.timedelta(days=self.r.randint(0, 3))
            row["Deal Date"] = date.strftime("%d-%b-%Y")
            item["tags"].add("within_source_dup")
            self.pb_rows.append({"row": row, "deal": item["deal"], "tags": set(item["tags"]), "amount": item["amount"]})

    # --------------------------------------------------------------- output
    def write(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        key_rows = []
        for rows, fname, headers, source, name_col, id_col in (
                (self.block_rows, "block_sample.csv", BLOCK_HEADERS, "block", "Company", None),
                (self.pb_rows, "pitchbook_sample.csv", PB_HEADERS, "pitchbook", "Companies", "Deal ID")):
            self.r.shuffle(rows)
            with open(out_dir / fname, "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=headers, lineterminator="\n")  # LF, see .gitattributes
                w.writeheader()
                for item in rows:
                    w.writerow(item["row"])
            for n, item in enumerate(rows, start=1):
                amt = item["amount"]
                reason = "missing_amount" if amt is None else ("below_threshold" if amt < MIN_AMOUNT else "")
                key_rows.append({
                    "source": source, "source_row_number": n,
                    "source_native_id": item["row"][id_col] if id_col else "",
                    "company_name": item["row"][name_col],
                    "true_deal_id": item["deal"]["deal_id"],
                    "true_company_id": item["deal"]["company"]["company_id"],
                    "true_round": item["deal"]["round"],
                    "expected_included": reason == "",
                    "expected_drop_reason": reason,
                    "case_tags": ";".join(sorted(item["tags"])),
                })
        with open(out_dir / "answer_key.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(key_rows[0].keys()), lineterminator="\n")
            w.writeheader()
            w.writerows(key_rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--companies", type=int, default=280)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    args = ap.parse_args()

    g = Generator(args.seed)
    g.make_companies(args.companies)
    g.make_deals()
    g.make_rows()
    g.add_missing_amounts()
    g.ensure_sub_1m()
    g.add_within_source_dups()
    g.write(args.out)

    from collections import Counter
    tags = Counter(t for rows in (g.block_rows, g.pb_rows) for i in rows for t in i["tags"])
    print(f"companies={len(g.companies)} true_deals={len(g.deals)} "
          f"block_rows={len(g.block_rows)} pitchbook_rows={len(g.pb_rows)}")
    print("row tags:", dict(sorted(tags.items())))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
