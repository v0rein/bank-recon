"""Bank reconciliation: match bank statement rows to internal ledger rows.

Usage: python recon.py bank.csv ledger.csv [--days 3] [--out report.csv]
CSV columns (header required): date, amount, description
"""
import argparse
import csv
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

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


def load_rows(f, label):
    """Parse an open text stream / line iterable. Raises ValueError on bad input."""
    rows = []
    reader = csv.DictReader(f)
    missing = {"date", "amount", "description"} - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"{label}: missing columns {sorted(missing)}")
    for i, r in enumerate(reader, start=2):
        try:
            rows.append({"line": i, "date": parse_date(r["date"]),
                         "amount": parse_amount(r["amount"]),
                         "description": (r["description"] or "").strip()})
        except ValueError as e:
            raise ValueError(f"{label} line {i}: {e}") from None
    if not rows:
        raise ValueError(f"{label}: no data rows")
    return rows


def load(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return load_rows(f, path)


def similarity(a, b):
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def reconcile(bank, ledger, days=3, fee_max=Decimal("10000")):
    """One-to-one match: equal amount (or credit short by a bank fee, 0 < fee <= fee_max), date within `days`.
    Best pairs first: exact before fee, then closest date, then most similar description.
    ponytail: greedy, not optimal assignment; no split/merged payments (1-to-many). Add when real data needs it.
    """
    candidates = []
    for bi, b in enumerate(bank):
        for li, l in enumerate(ledger):
            fee = l["amount"] - b["amount"]
            if fee and not (b["amount"] > 0 and l["amount"] > 0 and 0 < fee <= fee_max):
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


def report_rows(matches, ub, ul):
    out = []
    for b, l, gap, sim, fee in matches:
        status = "MATCHED_FEE" if fee > 0 else "MATCHED" if gap == 0 else "MATCHED_DATE_DIFF"
        out.append([status, b["line"], str(b["date"]), b["description"], l["line"], str(l["date"]),
                    l["description"], str(b["amount"]), gap, f"{sim:.2f}", str(fee) if fee > 0 else ""])
    for b in ub:
        out.append(["BANK_ONLY", b["line"], str(b["date"]), b["description"], "", "", "", str(b["amount"]), "", "", ""])
    for l in ul:
        out.append(["LEDGER_ONLY", "", "", "", l["line"], str(l["date"]), l["description"], str(l["amount"]), "", "", ""])
    return out


def _safe(v):
    """Prefix text that Excel would run as a formula (CSV injection)."""
    s = str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            Decimal(s)
        except InvalidOperation:
            return "'" + s
    return v


def write_report(path, matches, ub, ul):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows([_safe(c) for c in r] for r in report_rows(matches, ub, ul))


def main():
    p = argparse.ArgumentParser(description="Bank reconciliation")
    p.add_argument("bank")
    p.add_argument("ledger")
    p.add_argument("--days", type=int, default=3, help="max date gap in days (default 3)")
    p.add_argument("--out", default="report.csv")
    a = p.parse_args()

    try:
        bank, ledger = load(a.bank), load(a.ledger)
    except (ValueError, OSError) as e:
        sys.exit(str(e))
    matches, ub, ul = reconcile(bank, ledger, a.days)
    write_report(a.out, matches, ub, ul)

    total = lambda rows: sum((r["amount"] for r in rows), Decimal(0))
    print(f"Bank rows   : {len(bank):>5}   total {total(bank):>18,.2f}")
    print(f"Ledger rows : {len(ledger):>5}   total {total(ledger):>18,.2f}")
    print(f"Matched     : {len(matches):>5}   ({sum(1 for m in matches if m[2]):d} with date gap)")
    print(f"Matched fee : {sum(1 for m in matches if m[4]):>5}   total fees {sum((m[4] for m in matches), Decimal(0)):>16,.2f}")
    print(f"Bank only   : {len(ub):>5}   total {total(ub):>18,.2f}")
    print(f"Ledger only : {len(ul):>5}   total {total(ul):>18,.2f}")
    print(f"Difference  :          {total(bank) - total(ledger):>18,.2f}")
    print(f"Report      : {a.out}")
    sys.exit(1 if ub or ul else 0)


if __name__ == "__main__":
    main()
