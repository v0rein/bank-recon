import csv
import subprocess
import sys
from pathlib import Path

import pytest

import app

ROOT = Path(__file__).parent

def write(p, *rows):
    p.write_text("date,amount,description\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return str(p)

def cli(tmp_path, bank, ledger):
    return subprocess.run([sys.executable, "recon.py", bank, ledger, "--db", ":memory:",
                           "--out", str(tmp_path / "out.csv")], cwd=ROOT, capture_output=True, text=True)

def test_cli_exit_codes(tmp_path):
    ledger = write(tmp_path / "l.csv", "2026-11-01,15000000,Pelunasan PT Maju Jaya")
    ok = cli(tmp_path, write(tmp_path / "b.csv", "2026-11-01,15000000,SETORAN PT MAJU JAYA"), ledger)
    assert ok.returncode == 0, ok.stderr
    assert "Run ID" in ok.stdout and "Rejected" in ok.stdout
    extra = write(tmp_path / "b2.csv", "2026-11-01,15000000,SETORAN PT MAJU JAYA", "2026-11-02,-6500,BIAYA ADM")
    assert cli(tmp_path, extra, ledger).returncode == 1
    (tmp_path / "bad.csv").write_text("foo,bar\n1,2\n", encoding="utf-8")
    bad = cli(tmp_path, str(tmp_path / "bad.csv"), ledger)
    assert bad.returncode == 2 and bad.stderr.strip()

def test_cli_rejects_alone_exit_1(tmp_path):
    ledger = write(tmp_path / "l.csv", "2026-11-01,15000000,Pelunasan PT Maju Jaya")
    bank = write(tmp_path / "b.csv", "2026-11-01,15000000,SETORAN PT MAJU JAYA", "PEND,1000000,TRF PENDING")
    r = cli(tmp_path, bank, ledger)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Bank only   :     0" in r.stdout and "Rejected    :     1" in r.stdout

def test_cli_report_injection_safe(tmp_path):
    desc = '"=HYPERLINK(""x"")"'
    r = cli(tmp_path, write(tmp_path / "b.csv", f"2026-11-01,100,{desc}"),
            write(tmp_path / "l.csv", f"2026-11-01,100,{desc}"))
    assert r.returncode == 0, r.stderr
    header, row = list(csv.reader((tmp_path / "out.csv").read_text(encoding="utf-8").splitlines()))
    assert header[-1] == "fee"
    assert row[3].startswith("'=") and row[6].startswith("'=")

LEDGER = "date,amount,description\n2026-11-01,15000000,Pelunasan PT Maju Jaya\n"

def test_app_run_returns_rejects():
    bank = "\ufeffdate,amount,description\n2026-11-01,15000000,SETORAN\nnot-a-date,100,X\n"
    out = app.run({"bank": bank, "ledger": LEDGER, "days": 3})
    assert out["rejects"][0]["reason"] == "bad_date"
    assert out["rejects"][0]["source_file"] == "bank upload"
    assert "run_id" in out and out["summary"]["matched"] == 1

def test_app_run_rejects_bad_days():
    with pytest.raises(ValueError):
        app.run({"bank": LEDGER, "ledger": LEDGER, "days": 99})
    with pytest.raises(ValueError):
        app.run({"bank": LEDGER, "ledger": LEDGER, "days": 3, "fee_max": "-1"})

def test_app_run_fee_max_zero_disables_fee_match():
    bank = "date,amount,description\n2026-11-01,14993500,SETORAN\n"
    assert app.run({"bank": bank, "ledger": LEDGER, "days": 3})["summary"]["matched_fee"] == 1
    out = app.run({"bank": bank, "ledger": LEDGER, "days": 3, "fee_max": 0})
    assert out["summary"]["matched_fee"] == 0 and out["summary"]["bank_only"] == 1

def test_bad_fee_max_rejected():
    for v in ("NaN", "Infinity"):
        with pytest.raises(ValueError):
            app.run({"bank": LEDGER, "ledger": LEDGER, "fee_max": v})
    r = subprocess.run([sys.executable, "recon.py", "x", "y", "--fee-max", "NaN"], cwd=ROOT, capture_output=True)
    assert r.returncode == 2 and b"--fee-max" in r.stderr

@pytest.mark.parametrize("flag, value", [("--days", "-1"), ("--days", "32"), ("--fee-max", "1e30"),
                                         ("--fee-max", "6500.009"), ("--fee-max", "-1")])
def test_cli_bad_flags_exit_2(tmp_path, flag, value):
    ledger = write(tmp_path / "l.csv", "2026-11-01,15000000,X")
    r = subprocess.run([sys.executable, "recon.py", ledger, ledger, "--db", ":memory:", flag, value,
                        "--out", str(tmp_path / "out.csv")], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 2 and f"argument {flag}" in r.stderr and "invalid" not in r.stderr
    assert not (tmp_path / "out.csv").exists()

def test_app_run_rejects_fee_max_decimals():
    with pytest.raises(ValueError):
        app.run({"bank": LEDGER, "ledger": LEDGER, "fee_max": "6500.009"})

def test_cli_db_error_exits_2(tmp_path):
    ledger = write(tmp_path / "l.csv", "2026-11-01,15000000,X")
    r = subprocess.run([sys.executable, "recon.py", ledger, ledger, "--db", str(tmp_path / "missing" / "r.duckdb"),
                        "--out", str(tmp_path / "out.csv")], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 2 and r.stderr.strip()
