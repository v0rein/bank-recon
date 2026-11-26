from datetime import date
from pathlib import Path

import pytest

from pipeline import HEADER, PipelineError, connect, run

TODAY = date(2026, 11, 26)
SAMPLE = Path(__file__).with_name("sample")

def csv_bytes(*rows):
    return ("date,amount,description\n" + "".join(r + "\n" for r in rows)).encode()

BANK = csv_bytes("2026-11-01,15000000,SETORAN PT MAJU JAYA", "2026-11-05,-12500000,PAYROLL NOV")
LEDGER = csv_bytes("2026-11-01,15000000,Pelunasan PT Maju Jaya", "2026-11-05,-12500000,Gaji November")

def go(con, bank=BANK, ledger=LEDGER):
    return run(con, ("bank.csv", bank), ("ledger.csv", ledger), today=TODAY)

def test_run_happy_path():
    con = connect()
    out = go(con)
    assert out["summary"]["matched"] == 2
    assert out["summary"]["bank_total"] == "2500000.00"
    assert out["summary"]["difference"] == "0.00"
    assert con.execute("SELECT status FROM runs WHERE run_id = ?", [out["run_id"]]).fetchone() == ("success",)
    assert out["header"] == HEADER
    assert out["rows"][0][0] == "MATCHED"
    assert len(out["rows"][0]) == 11
    assert out["rows"][0][1:3] == [2, "2026-11-01"]
    # the SQL view's columns are the CSV contract
    cols = [d[0] for d in con.execute("SELECT * EXCLUDE (run_id) FROM report LIMIT 0").description]
    assert cols == HEADER

def test_reload_is_idempotent():
    con = connect()
    a = go(con)
    n = con.execute("SELECT count(*) FROM raw_rows").fetchone()
    b = go(con)
    assert con.execute("SELECT count(*) FROM raw_rows").fetchone() == n == (4,)
    assert con.execute("SELECT DISTINCT status FROM runs").fetchall() == [("success",)]
    assert a["rows"] == b["rows"]
    assert a["run_id"] != b["run_id"]

def test_rejects_reasons():
    bank = csv_bytes(
        "xx/11/2026,100,bad date",
        "2026-11-02,abc,bad amount",
        "2026-11-03,0,zero",
        "2026-12-25,100,future",
        "2026-11-01,15000000,SETORAN PT MAJU JAYA",
        "2026-11-01,15000000,SETORAN PT MAJU JAYA",
    )
    ledger = csv_bytes("2026-11-01,15000000,Pelunasan PT Maju Jaya")
    out = go(connect(), bank, ledger)
    assert {r["reason"] for r in out["rejects"]} == {
        "bad_date", "bad_amount", "zero_amount", "future_date", "duplicate_in_file"}
    dup = next(r for r in out["rejects"] if r["reason"] == "duplicate_in_file")
    assert (dup["role"], dup["source_file"], dup["line"]) == ("bank", "bank.csv", 7)
    assert out["summary"]["rejected"] == 5
    assert out["summary"]["matched"] == 1
    assert out["rows"] == [["MATCHED", 6, "2026-11-01", "SETORAN PT MAJU JAYA", 2, "2026-11-01",
                            "Pelunasan PT Maju Jaya", "15000000.00", 0, out["rows"][0][9], ""]]

def test_all_rejected_fails_run():
    con = connect()
    # bank stages fine, ledger fails later in the same transaction
    with pytest.raises(PipelineError, match="ledger file ledger.csv: no valid rows"):
        go(con, ledger=csv_bytes("xx/11/2026,100,bad"))
    status, error = con.execute("SELECT status, error FROM runs").fetchone()
    assert status == "failed" and error
    # main transaction rolled back; raw layer (own transaction) kept
    for table in ("staging", "rejects", "matched"):
        assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
    assert con.execute("SELECT count(*) FROM raw_rows").fetchone() == (3,)

def test_empty_file_fails_run():
    con = connect()
    with pytest.raises(PipelineError, match="bank file bank.csv: no data rows"):
        go(con, csv_bytes())
    assert con.execute("SELECT status, error FROM runs").fetchone() == ("failed", "bank file bank.csv: no data rows")

def test_unknown_format_fails_run():
    con = connect()
    with pytest.raises(PipelineError, match="unrecognized format"):
        go(con, b"foo,bar\n1,2\n")
    assert con.execute("SELECT status FROM runs").fetchone() == ("failed",)

def test_fee_status_in_report():
    out = go(connect(), csv_bytes("2026-11-22,4993500,TRF DARI PT NUSANTARA"),
             csv_bytes("2026-11-22,5000000,Penjualan PT Nusantara"))
    assert out["rows"][0][0] == "MATCHED_FEE"
    assert out["rows"][0][7] == "4993500.00"  # bank amount
    assert out["rows"][0][10] == "6500.00"
    assert out["summary"]["fee_total"] == "6500.00"
    assert (out["summary"]["matched_fee"], out["summary"]["matched_gap"]) == (1, 0)

@pytest.mark.parametrize("name, rejects", [("bca.csv", ["bad_date"]), ("mandiri.csv", [])])
def test_samples_reconcile(name, rejects):
    con = connect()
    out = run(con, (name, (SAMPLE / name).read_bytes()),
              ("ledger.csv", (SAMPLE / "ledger.csv").read_bytes()), today=TODAY)
    statuses = [r[0] for r in out["rows"]]
    assert statuses == sorted(statuses, key=["MATCHED", "MATCHED_DATE_DIFF", "MATCHED_FEE",
                                             "BANK_ONLY", "LEDGER_ONLY"].index)
    assert statuses.count("MATCHED_FEE") == 1
    assert [r["reason"] for r in out["rejects"]] == rejects
    s = out["summary"]
    assert s["matched"] == 7 and s["bank_only"] == 2 and s["ledger_only"] == 1
    assert con.execute("SELECT DISTINCT format FROM raw_rows WHERE source_file = ?", [name]).fetchone() == (name[:-4],)

def test_lineage_loaded_at_is_raw_load_time():
    con = connect()
    go(con, csv_bytes("2026-11-01,15000000,SETORAN PT MAJU JAYA", "xx/11/2026,100,bad"))
    out = go(con, csv_bytes("2026-11-01,15000000,SETORAN PT MAJU JAYA", "xx/11/2026,100,bad"))  # replay, later run
    raw = dict(con.execute("SELECT line, loaded_at FROM raw_rows WHERE file_hash = "
                           "(SELECT file_hash FROM staging WHERE run_id = ? AND role = 'bank' LIMIT 1)",
                           [out["run_id"]]).fetchall())
    staged = con.execute("SELECT line, loaded_at FROM staging WHERE run_id = ? AND role = 'bank'", [out["run_id"]]).fetchall()
    rejected = con.execute("SELECT line, loaded_at FROM rejects WHERE run_id = ?", [out["run_id"]]).fetchall()
    assert staged == [(2, raw[2])] and rejected == [(3, raw[3])]
