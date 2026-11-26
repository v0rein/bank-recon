"""Bank export adapters -> raw string rows. No date/amount parsing here.

Bank formats are synthetic approximations of BCA/Mandiri exports. Headers:
  generic: date,amount,description (any order, extra columns ignored)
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
    """Header = first of the top 20 lines containing exactly one format's columns; extra columns are ignored."""
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    fmt = None
    for row in reader:
        if reader.line_num > 20:
            break
        cells = [c.strip().lower() for c in row]
        found = [f for f, h in HEADERS.items() if set(h) <= set(cells)]
        if len(found) == 1:
            fmt, col = found[0], {name: cells.index(name) for name in HEADERS[found[0]]}
            break
    if not fmt:
        raise ValueError("unrecognized format: expected one of generic/bca/mandiri headers")
    rows = []
    for row in reader:
        c = [x.strip() for x in row]
        if not any(c):
            continue
        c += [""] * (max(col.values()) + 1 - len(c))
        if fmt == "generic":
            date, amt, desc = c[col["date"]], c[col["amount"]], c[col["description"]]
        else:
            date, desc = c[col["tanggal"]], c[col["keterangan"]]
            if fmt == "bca":
                if date.lower().startswith(("saldo", "mutasi")):
                    break
                jumlah, marker = c[col["jumlah"]], c[col["cr/db"]].upper()
                # unknown marker -> unparseable amount -> bad_amount reject, never a silent credit
                amt = {"DB": "-" + jumlah, "CR": jumlah}.get(marker, f"CR/DB {marker} {jumlah}")
            else:
                deb, kre = c[col["debit"]], c[col["kredit"]]
                if _filled(kre) != _filled(deb):
                    amt = kre if _filled(kre) else "-" + deb
                else:
                    amt = f"CR {kre} / DB {deb}"
        rows.append({"line": reader.line_num, "raw_date": date, "raw_amount": amt, "raw_desc": desc})
    return fmt, rows
