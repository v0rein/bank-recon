"""Bank export adapters -> raw string rows. No date/amount parsing here.

Bank formats are synthetic approximations of BCA/Mandiri exports. Headers:
  generic: date,amount,description
  bca:     Tanggal,Keterangan,Cabang,Jumlah,CR/DB,Saldo  (preamble + footer allowed)
  mandiri: Tanggal,Keterangan,Debit,Kredit,Saldo
"""
import csv
import io

HEADERS = {
    "generic": ["date", "amount", "description"],
    "bca": ["tanggal", "keterangan", "cabang", "jumlah", "cr/db", "saldo"],
    "mandiri": ["tanggal", "keterangan", "debit", "kredit", "saldo"],
}


def _filled(s):
    return any(c in "123456789" for c in s)  # empty or 0 / 0.00 / 0,00 -> False


def parse_export(text):
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    fmt = None
    for row in reader:
        if reader.line_num > 20:
            break
        cells = [c.strip().lower() for c in row]
        fmt = next((f for f, h in HEADERS.items() if cells == h), None)
        if fmt:
            break
    if not fmt:
        raise ValueError("unrecognized format: expected one of generic/bca/mandiri headers")
    rows = []
    for row in reader:
        c = [x.strip() for x in row]
        if not any(c):
            continue
        if fmt == "generic":
            date, amt, desc = (c + ["", "", ""])[:3]
        else:
            c += [""] * 6
            date, desc = c[0], c[1]
            if fmt == "bca":
                if date.startswith(("Saldo", "Mutasi")):
                    break
                amt = "-" + c[3] if c[4].upper() == "DB" else c[3]
            else:
                deb, kre = c[2], c[3]
                if _filled(kre) != _filled(deb):
                    amt = kre if _filled(kre) else "-" + deb
                else:
                    amt = f"CR {kre} / DB {deb}"
        rows.append({"line": reader.line_num, "raw_date": date, "raw_amount": amt, "raw_desc": desc})
    return fmt, rows
