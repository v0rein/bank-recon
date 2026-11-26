import pytest

from adapters import parse_export


def test_generic_passthrough():
    fmt, rows = parse_export('Date,Amount,Description\n01/11/2026,"Rp 1.000,50",X\n\n02/11/2026,oops,Y\n')
    assert fmt == "generic"
    assert rows == [
        {"line": 2, "raw_date": "01/11/2026", "raw_amount": "Rp 1.000,50", "raw_desc": "X"},
        {"line": 4, "raw_date": "02/11/2026", "raw_amount": "oops", "raw_desc": "Y"},
    ]


def test_bca_preamble_footer_bom():
    text = (
        "﻿Informasi Rekening - Mutasi Rekening\r\n"
        "No. Rekening : 1234567890\r\n"
        "Periode : 01/11/2026 - 30/11/2026\r\n"
        "Tanggal,Keterangan,Cabang,Jumlah,CR/DB,Saldo\r\n"
        '01/11/2026,TRF A,0998,"2,750,000.00",DB,"10,000,000.00"\r\n'
        '02/11/2026,TRF B,0998,"5,000,000.00",CR,"15,000,000.00"\r\n'
        "Saldo Awal,,,,,\r\n"
        "Mutasi Kredit,,,,,\r\n"
        "Saldo Akhir,,,,,\r\n"
    )
    fmt, rows = parse_export(text)
    assert fmt == "bca"
    assert len(rows) == 2
    assert rows[0]["raw_amount"] == "-2,750,000.00"
    assert rows[1]["raw_amount"] == "5,000,000.00"
    assert rows[0]["line"] == 5
    assert rows[0]["raw_desc"] == "TRF A"


def test_mandiri_debit_kredit():
    text = (
        "Tanggal,Keterangan,Debit,Kredit,Saldo\n"
        "01/11/2026,OUT,\"2,750,000.00\",,x\n"
        "02/11/2026,IN,,\"5,000,000.00\",x\n"
        "03/11/2026,BOTH,\"1.00\",\"2.00\",x\n"
    )
    fmt, rows = parse_export(text)
    assert fmt == "mandiri"
    assert rows[0]["raw_amount"] == "-2,750,000.00"
    assert rows[1]["raw_amount"] == "5,000,000.00"
    assert rows[2]["raw_amount"].startswith("CR ")


def test_unknown_format_raises():
    with pytest.raises(ValueError, match="unrecognized format"):
        parse_export("a,b,c\n1,2,3\n")
