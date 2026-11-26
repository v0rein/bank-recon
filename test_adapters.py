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
        "\ufeffInformasi Rekening - Mutasi Rekening\r\n"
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

@pytest.mark.parametrize("header, line", [
    ("date,amount,description,account", "2026-11-01,100,X,ACC1"),
    ("description,date,amount", "X,2026-11-01,100"),
    ("date,amount,description,,", "2026-11-01,100,X,,"),
])
def test_generic_tolerant_header(header, line):
    fmt, rows = parse_export(f"{header}\n{line}\n")
    assert fmt == "generic"
    assert rows == [{"line": 2, "raw_date": "2026-11-01", "raw_amount": "100", "raw_desc": "X"}]

BCA_HEAD = "Tanggal,Keterangan,Cabang,Jumlah,CR/DB,Saldo\n"

def test_bca_upper_footer_skipped():
    fmt, rows = parse_export(BCA_HEAD + "01/11/2026,A,0998,100.00,CR,x\nSALDO AWAL,,,,,0.00\nMUTASI KREDIT,,,,,1\n")
    assert fmt == "bca" and [r["raw_desc"] for r in rows] == ["A"]

def test_bca_sign_marker():
    from recon import parse_amount
    fmt, rows = parse_export(BCA_HEAD + "01/11/2026,A,0998,100.00,db,x\n02/11/2026,B,0998,100.00, cr ,x\n"
                             "03/11/2026,C,0998,100.00,,x\n04/11/2026,D,0998,100.00,XX,x\n")
    assert [r["raw_amount"] for r in rows] == ["-100.00", "100.00", "CR/DB  100.00", "CR/DB XX 100.00"]
    for r in rows[2:]:
        with pytest.raises(ValueError):
            parse_amount(r["raw_amount"])
