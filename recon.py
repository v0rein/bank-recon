"""Bank reconciliation: match bank statement rows to internal ledger rows.

Usage: python recon.py bank.csv ledger.csv [--days 3] [--fee-max 10000] [--db recon.duckdb] [--out report.csv]
Formats: generic CSV (date, amount, description) or BCA/Mandiri-style exports, see adapters.py
"""
import argparse
import csv
import os
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from pathlib import Path

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y")


def parse_date(s):
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            pass
    raise ValueError(f"bad date {s!r}")


def parse_amount(s):
    """Accept '1250000', '-1250000.50', 'Rp 1.250.000,50', '(1,250,000.00)'."""
    t = s.strip().replace("Rp", "").replace(" ", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    if "," in t and "." in t:
        # whichever separator comes last is the decimal one
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".") if len(t.split(",")[-1]) <= 2 else t.replace(",", "")
    elif t.count(".") > 1 or (t.count(".") == 1 and len(t.split(".")[-1]) == 3):
        t = t.replace(".", "")  # ID thousands: 1.250.000
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"bad amount {s!r}")
    return -v if neg else v


def similarity(a, b):
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def reconcile(bank, ledger, days=3, fee_max=Decimal("10000")):
    """One-to-one match: equal amount (or credit short by a bank fee, 0 < fee <= fee_max and fee < credit), date within `days`.
    Best pairs first: exact before fee, then closest date, then most similar description.
    ponytail: greedy, not optimal assignment; no split/merged payments (1-to-many). Add when real data needs it.
    """
    candidates = []
    for bi, b in enumerate(bank):
        for li, l in enumerate(ledger):
            fee = l["amount"] - b["amount"]
            if fee and not (b["amount"] > 0 and l["amount"] > 0 and 0 < fee <= fee_max and fee < b["amount"]):
                continue
            gap = abs((b["date"] - l["date"]).days)
            if gap <= days:
                candidates.append((fee > 0, gap, -similarity(b["description"], l["description"]), bi, li, fee))
    candidates.sort()
    used_b, used_l, matches = set(), set(), []
    for _, gap, neg_sim, bi, li, fee in candidates:
        if bi in used_b or li in used_l:
            continue
        used_b.add(bi)
        used_l.add(li)
        matches.append((bank[bi], ledger[li], gap, -neg_sim, fee))
    unmatched_bank = [b for i, b in enumerate(bank) if i not in used_b]
    unmatched_ledger = [l for i, l in enumerate(ledger) if i not in used_l]
    return matches, unmatched_bank, unmatched_ledger


HEADER = ["status", "bank_line", "bank_date", "bank_desc", "ledger_line", "ledger_date",
          "ledger_desc", "amount", "date_gap", "desc_similarity", "fee"]


def _safe(v):
    """Prefix text that Excel would run as a formula (CSV injection)."""
    s = str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            Decimal(s)
        except InvalidOperation:
            return "'" + s
    return v


def write_report(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerows([_safe(c) for c in r] for r in [header, *rows])


class ParamError(argparse.ArgumentTypeError, ValueError):
    """Bad run parameter: argparse prints the message as is (exit 2), app.py turns it into a 400."""

def days_arg(s):
    """Shared by the CLI and app.run so both accept exactly the same values."""
    try:
        v = int(str(s))
    except ValueError:
        v = -1
    if not 0 <= v <= 31:
        raise ParamError(f"days must be a whole number 0-31, got {s!r}")
    return v

def fee_max_arg(s):
    try:
        v = Decimal(str(s))
    except InvalidOperation:
        v = Decimal("NaN")
    # range before quantize: quantize raises on huge values; 2 decimals so the stored DECIMAL(18,2) is the value used
    if not (v.is_finite() and 0 <= v <= 1000000 and v == v.quantize(Decimal("0.01"))):
        raise ParamError(f"fee max must be a number 0-1000000 with at most 2 decimals, got {s!r}")
    return v


def main():
    import duckdb
    import pipeline  # lazy: pipeline imports this module
    p = argparse.ArgumentParser(description="Bank reconciliation")
    p.add_argument("bank")
    p.add_argument("ledger")
    p.add_argument("--days", type=days_arg, default=3, help="max date gap in days (default 3)")
    p.add_argument("--fee-max", type=fee_max_arg, default=Decimal("10000"), help="max bank fee on credits (default 10000)")
    p.add_argument("--db", default="recon.duckdb", help="DuckDB file (default recon.duckdb; :memory: for none)")
    p.add_argument("--out", default="report.csv")
    a = p.parse_args()

    try:
        src = [(os.path.basename(f), Path(f).read_bytes()) for f in (a.bank, a.ledger)]
        con = pipeline.connect(a.db)
        try:
            out = pipeline.run(con, *src, days=a.days, fee_max=a.fee_max)
        finally:
            con.close()
        write_report(a.out, out["header"], out["rows"])
    except (pipeline.PipelineError, OSError, duckdb.Error) as e:
        print(e, file=sys.stderr)
        sys.exit(2)  # sys.exit(str) would exit 1, colliding with "unmatched rows"

    s = {k: Decimal(v) if isinstance(v, str) else v for k, v in out["summary"].items()}
    print(f"Bank rows   : {s['bank_rows']:>5}   total {s['bank_total']:>18,.2f}")
    print(f"Ledger rows : {s['ledger_rows']:>5}   total {s['ledger_total']:>18,.2f}")
    print(f"Matched     : {s['matched']:>5}   ({s['matched_gap']:d} with date gap)")
    print(f"Matched fee : {s['matched_fee']:>5}   total fees {s['fee_total']:>16,.2f}")
    print(f"Bank only   : {s['bank_only']:>5}   total {s['bank_only_total']:>18,.2f}")
    print(f"Ledger only : {s['ledger_only']:>5}   total {s['ledger_only_total']:>18,.2f}")
    print(f"Difference  :          {s['difference']:>18,.2f}")
    print(f"Rejected    : {s['rejected']:>5}   (table rejects in {a.db})")
    print(f"Report      : {a.out}")
    print(f"Run ID      : {out['run_id']}")
    sys.exit(1 if s["bank_only"] or s["ledger_only"] or s["rejected"] else 0)


if __name__ == "__main__":
    main()
