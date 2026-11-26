from datetime import date
from decimal import Decimal as D

from recon import parse_amount, reconcile


def row(d, amt, desc=""):
    return {"line": 0, "date": date.fromisoformat(d), "amount": D(amt), "description": desc}


def test_parse_amount():
    assert parse_amount("1250000") == D("1250000")
    assert parse_amount("Rp 1.250.000,50") == D("1250000.50")
    assert parse_amount("1,250,000.00") == D("1250000.00")
    assert parse_amount("(500.000)") == D("-500000")
    assert parse_amount("-75000.5") == D("-75000.5")


def test_reconcile():
    bank = [row("2026-11-01", "-500000", "TRF PT ABC"),
            row("2026-11-03", "-500000", "TRF CV XYZ"),
            row("2026-11-05", "1000000", "SETORAN"),
            row("2026-11-20", "-6500", "BIAYA ADM")]
    ledger = [row("2026-11-03", "-500000", "Bayar CV XYZ"),
              row("2026-11-01", "-500000", "Bayar PT ABC"),
              row("2026-11-02", "1000000", "Penjualan"),   # 3-day gap, in tolerance
              row("2026-11-25", "200000", "Piutang")]
    m, ub, ul = reconcile(bank, ledger, days=3)
    pairs = {(b["description"], l["description"]) for b, l, *_ in m}
    assert pairs == {("TRF PT ABC", "Bayar PT ABC"), ("TRF CV XYZ", "Bayar CV XYZ"),
                     ("SETORAN", "Penjualan")}
    assert [b["description"] for b in ub] == ["BIAYA ADM"]
    assert [l["description"] for l in ul] == ["Piutang"]
    # tighter tolerance drops the 3-day match
    m, ub, ul = reconcile(bank, ledger, days=2)
    assert len(m) == 2 and len(ub) == 2 and len(ul) == 2


if __name__ == "__main__":
    test_parse_amount()
    test_reconcile()
    print("ok")
