from datetime import date
from decimal import Decimal as D

import argparse

import pytest

from recon import days_arg, fee_max_arg, parse_amount, reconcile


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


def test_fee_match():
    m, ub, ul = reconcile([row("2026-11-05", "4993500", "TRF MASUK")],
                          [row("2026-11-05", "5000000", "Invoice 7")], days=3)
    assert len(m) == 1 and m[0][4] == D("6500") and not ub and not ul


def test_fee_above_max_unmatched():
    m, ub, ul = reconcile([row("2026-11-05", "4980000")], [row("2026-11-05", "5000000")], fee_max=D("10000"))
    assert not m and len(ub) == 1 and len(ul) == 1


def test_exact_beats_fee():
    bank = [row("2026-11-05", "5000000", "A")]
    ledger = [row("2026-11-05", "5006500", "fee cand"), row("2026-11-07", "5000000", "exact")]
    m, _, ul = reconcile(bank, ledger)
    assert m[0][1]["description"] == "exact" and m[0][4] == 0
    assert [l["description"] for l in ul] == ["fee cand"]


def test_fee_below_credit():
    m, ub, ul = reconcile([row("2026-11-05", "500")], [row("2026-11-05", "10000")])
    assert not m and len(ub) == 1 and len(ul) == 1

def test_param_validators():
    assert days_arg("0") == 0 and days_arg(31) == 31
    assert fee_max_arg("0") == 0 and fee_max_arg("6500.50") == D("6500.50") and fee_max_arg(1000000) == 1000000
    for bad in ("-1", "32", "x", "2.5"):
        with pytest.raises(argparse.ArgumentTypeError, match="days"):
            days_arg(bad)
    for bad in ("-1", "1000000.01", "1e30", "6500.009", "NaN", "Infinity", "abc"):
        with pytest.raises(argparse.ArgumentTypeError, match="fee max"):
            fee_max_arg(bad)
    with pytest.raises(ValueError):  # app.run catches ValueError
        fee_max_arg("-1")

def test_fee_credits_only():
    m, ub, ul = reconcile([row("2026-11-05", "-5006500")], [row("2026-11-05", "-5000000")])
    assert not m


if __name__ == "__main__":
    test_parse_amount()
    test_reconcile()
    test_fee_match()
    test_fee_above_max_unmatched()
    test_exact_beats_fee()
    test_fee_below_credit()
    test_param_validators()
    test_fee_credits_only()
    print("ok")
