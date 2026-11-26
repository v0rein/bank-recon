"""DuckDB pipeline: raw -> staging/rejects -> matched -> report, one `runs` row per attempt.

Layers:
  raw_rows  exactly what the adapter read, keyed by file content hash (load once, replay forever)
  staging   typed, validated rows for one run; rejects holds the rest with one reason each
  matched   one row per report line, produced by recon.reconcile (matching stays in Python)
  report    view joining matched back to staging; columns = run_id + recon.HEADER
"""
import hashlib
from datetime import date
from decimal import Decimal
from uuid import uuid4

import duckdb

from adapters import parse_export
from recon import HEADER, parse_amount, parse_date, reconcile

SCHEMA = """
CREATE TYPE IF NOT EXISTS run_status AS ENUM ('running', 'success', 'failed');
CREATE TYPE IF NOT EXISTS side AS ENUM ('bank', 'ledger');
-- declaration order is the report sort order
CREATE TYPE IF NOT EXISTS match_status AS ENUM
    ('MATCHED', 'MATCHED_DATE_DIFF', 'MATCHED_FEE', 'BANK_ONLY', 'LEDGER_ONLY');

CREATE TABLE IF NOT EXISTS raw_rows (
    file_hash   VARCHAR NOT NULL,              -- sha256 of the uploaded bytes
    source_file VARCHAR NOT NULL,              -- name at first load
    format      VARCHAR NOT NULL,              -- generic | bca | mandiri
    line        INTEGER NOT NULL,              -- line number in the source file
    raw_date    VARCHAR,
    raw_amount  VARCHAR,
    raw_desc    VARCHAR,
    loaded_at   TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'UTC'),
    PRIMARY KEY (file_hash, line)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id      VARCHAR PRIMARY KEY,
    started_at  TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'UTC'),
    finished_at TIMESTAMP,
    status      run_status NOT NULL,
    bank_hash   VARCHAR NOT NULL,
    ledger_hash VARCHAR NOT NULL,
    days        INTEGER NOT NULL,
    fee_max     DECIMAL(18,2) NOT NULL,
    bank_rows   INTEGER,
    ledger_rows INTEGER,
    rejected    INTEGER,
    matched     INTEGER,
    bank_only   INTEGER,
    ledger_only INTEGER,
    error       VARCHAR
);

CREATE TABLE IF NOT EXISTS staging (
    run_id      VARCHAR NOT NULL,
    role        side NOT NULL,
    file_hash   VARCHAR NOT NULL,
    source_file VARCHAR NOT NULL,              -- name in this run
    line        INTEGER NOT NULL,
    date        DATE NOT NULL,
    amount      DECIMAL(18,2) NOT NULL,
    description VARCHAR NOT NULL,
    loaded_at   TIMESTAMP NOT NULL,            -- raw_rows.loaded_at of the source line
    PRIMARY KEY (run_id, role, line)
);

CREATE TABLE IF NOT EXISTS rejects (
    run_id      VARCHAR NOT NULL,
    role        side NOT NULL,
    file_hash   VARCHAR NOT NULL,
    source_file VARCHAR NOT NULL,
    line        INTEGER NOT NULL,
    raw_date    VARCHAR,
    raw_amount  VARCHAR,
    raw_desc    VARCHAR,
    reason      VARCHAR NOT NULL,              -- bad_date | bad_amount | zero_amount | future_date | duplicate_in_file
    loaded_at   TIMESTAMP NOT NULL,            -- raw_rows.loaded_at of the source line
    PRIMARY KEY (run_id, role, line)
);

CREATE TABLE IF NOT EXISTS matched (
    run_id          VARCHAR NOT NULL,
    status          match_status NOT NULL,
    bank_line       INTEGER,                   -- null for LEDGER_ONLY
    ledger_line     INTEGER,                   -- null for BANK_ONLY
    amount          DECIMAL(18,2) NOT NULL,    -- bank amount when a bank side exists
    fee             DECIMAL(18,2),             -- MATCHED_FEE only
    date_gap        INTEGER,
    desc_similarity DOUBLE
);

CREATE VIEW IF NOT EXISTS report AS
SELECT m.run_id, m.status,
       m.bank_line, b.date AS bank_date, b.description AS bank_desc,
       m.ledger_line, l.date AS ledger_date, l.description AS ledger_desc,
       m.amount, m.date_gap, m.desc_similarity, m.fee
FROM matched m
LEFT JOIN staging b ON b.run_id = m.run_id AND b.role = 'bank' AND b.line = m.bank_line
LEFT JOIN staging l ON l.run_id = m.run_id AND l.role = 'ledger' AND l.line = m.ledger_line;
"""

class PipelineError(ValueError):
    """Hard failure. The runs row is already marked failed when this reaches the caller."""

def connect(path=":memory:"):
    con = duckdb.connect(path)
    con.execute(SCHEMA)
    return con

def run(con, bank, ledger, days=3, fee_max=Decimal("10000"), today=None):
    """Reconcile one bank file against one ledger file; sources are (file_name, bytes)."""
    today = today or date.today()
    run_id = uuid4().hex
    sources = {"bank": (*bank, hashlib.sha256(bank[1]).hexdigest()),
               "ledger": (*ledger, hashlib.sha256(ledger[1]).hexdigest())}
    # Written outside the main transaction so a failed run still leaves a record.
    con.execute("INSERT INTO runs (run_id, status, bank_hash, ledger_hash, days, fee_max) "
                "VALUES (?, 'running', ?, ?, ?, ?)",
                [run_id, sources["bank"][2], sources["ledger"][2], days, fee_max])
    try:
        for role, (name, data, file_hash) in sources.items():
            _load_raw(con, role, name, data, file_hash)
        con.begin()
        try:
            staged = {role: _stage(con, run_id, role, name, file_hash, today)
                      for role, (name, _, file_hash) in sources.items()}
            _match(con, run_id, staged["bank"], staged["ledger"], days, fee_max)
            con.commit()
        except BaseException:
            con.rollback()
            raise
        summary = _summary(con, run_id)
    except Exception as e:
        con.execute("UPDATE runs SET status = 'failed', finished_at = now() AT TIME ZONE 'UTC', error = ? WHERE run_id = ?",
                    [str(e) or type(e).__name__, run_id])
        raise
    con.execute("UPDATE runs SET status = 'success', finished_at = now() AT TIME ZONE 'UTC', bank_rows = ?, ledger_rows = ?, "
                "rejected = ?, matched = ?, bank_only = ?, ledger_only = ? WHERE run_id = ?",
                [summary[k] for k in ("bank_rows", "ledger_rows", "rejected", "matched", "bank_only", "ledger_only")]
                + [run_id])
    rows = con.execute(f"SELECT {', '.join(HEADER)} FROM report WHERE run_id = ? "
                       "ORDER BY status, bank_line, ledger_line", [run_id]).fetchall()
    rejects = con.execute("SELECT role, source_file, line, raw_date, raw_amount, raw_desc, reason "
                          "FROM rejects WHERE run_id = ? ORDER BY role, line", [run_id])
    cols = [d[0] for d in rejects.description]
    return {"run_id": run_id, "summary": summary, "header": HEADER,
            "rows": [[_cell(v) for v in r] for r in rows],
            "rejects": [dict(zip(cols, r)) for r in rejects.fetchall()]}

def _load_raw(con, role, name, data, file_hash):
    """Content-addressed load: a known hash is never re-parsed, so re-runs replay the same raw rows."""
    if con.execute("SELECT 1 FROM raw_rows WHERE file_hash = ? LIMIT 1", [file_hash]).fetchone():
        return
    try:
        fmt, rows = parse_export(data.decode("utf-8-sig"))
    except ValueError as e:  # includes UnicodeDecodeError
        raise PipelineError(f"{role} file {name}: {e}") from None
    if not rows:
        raise PipelineError(f"{role} file {name}: no data rows")
    # Own transaction: a raw file is either fully present or absent, whatever happens to the run.
    con.begin()
    try:
        con.executemany("INSERT INTO raw_rows (file_hash, source_file, format, line, raw_date, raw_amount, raw_desc) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [[file_hash, name, fmt, r["line"], r["raw_date"], r["raw_amount"], r["raw_desc"]]
                         for r in rows])
        con.commit()
    except BaseException:
        con.rollback()
        raise

def _check(raw_date, raw_amount, today):
    """First failing rule wins, so every reject carries exactly one reason."""
    try:
        d = parse_date(raw_date)
    except ValueError:
        return "bad_date", None, None
    try:
        a = parse_amount(raw_amount)
    except ValueError:
        return "bad_amount", None, None
    # NaN/Infinity parse as Decimal; >2 places or >16 integer digits would be silently altered by DECIMAL(18,2).
    if not a.is_finite() or abs(a) >= 10**16 or a != round(a, 2):
        return "bad_amount", None, None
    if a == 0:
        return "zero_amount", None, None
    if d > today:
        return "future_date", None, None
    return None, d, a

def _stage(con, run_id, role, name, file_hash, today):
    """Split raw rows into staging/rejects, then read staging back so matching uses stored values."""
    raw = con.execute("SELECT line, raw_date, raw_amount, raw_desc, loaded_at FROM raw_rows WHERE file_hash = ? ORDER BY line",
                      [file_hash]).fetchall()
    good, bad, seen = [], [], set()
    for line, raw_date, raw_amount, raw_desc, loaded_at in raw:
        reason, d, a = _check(raw_date or "", raw_amount or "", today)
        if not reason and (raw_date, raw_amount, raw_desc) in seen:
            reason = "duplicate_in_file"
        seen.add((raw_date, raw_amount, raw_desc))
        if reason:
            bad.append([run_id, role, file_hash, name, line, raw_date, raw_amount, raw_desc, reason, loaded_at])
        else:
            good.append([run_id, role, file_hash, name, line, d, a, raw_desc or "", loaded_at])
    if not good:
        raise PipelineError(f"{role} file {name}: no valid rows ({len(bad)} rejected)")
    con.executemany("INSERT INTO staging (run_id, role, file_hash, source_file, line, date, amount, description, loaded_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", good)
    if bad:
        con.executemany("INSERT INTO rejects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", bad)
    rows = con.execute("SELECT line, date, amount, description FROM staging WHERE run_id = ? AND role = ? ORDER BY line",
                       [run_id, role]).fetchall()
    return [{"line": l, "date": d, "amount": a, "description": desc} for l, d, a, desc in rows]

def _match(con, run_id, bank, ledger, days, fee_max):
    matches, ub, ul = reconcile(bank, ledger, days, fee_max)
    out = []
    for b, l, gap, sim, fee in matches:
        status = "MATCHED_FEE" if fee > 0 else "MATCHED" if gap == 0 else "MATCHED_DATE_DIFF"
        out.append([run_id, status, b["line"], l["line"], b["amount"], fee if fee > 0 else None, gap, sim])
    out += [[run_id, "BANK_ONLY", b["line"], None, b["amount"], None, None, None] for b in ub]
    out += [[run_id, "LEDGER_ONLY", None, l["line"], l["amount"], None, None, None] for l in ul]
    con.executemany("INSERT INTO matched VALUES (?, ?, ?, ?, ?, ?, ?, ?)", out)

def _summary(con, run_id):
    zero = Decimal("0.00")
    side = {role: (n, total) for role, n, total in con.execute(
        "SELECT role, count(*), sum(amount) FROM staging WHERE run_id = ? GROUP BY role", [run_id]).fetchall()}
    st = {s: (n, total, fees) for s, n, total, fees in con.execute(
        "SELECT status, count(*), sum(amount), sum(fee) FROM matched WHERE run_id = ? GROUP BY status",
        [run_id]).fetchall()}
    count = lambda s: st.get(s, (0,))[0]
    total = lambda s: st.get(s, (0, zero))[1]
    (bank_rows, bank_total), (ledger_rows, ledger_total) = side["bank"], side["ledger"]
    return {
        "bank_rows": bank_rows, "ledger_rows": ledger_rows,
        "matched": count("MATCHED") + count("MATCHED_DATE_DIFF") + count("MATCHED_FEE"),
        "matched_gap": count("MATCHED_DATE_DIFF"), "matched_fee": count("MATCHED_FEE"),
        "bank_only": count("BANK_ONLY"), "ledger_only": count("LEDGER_ONLY"),
        "bank_total": str(bank_total), "ledger_total": str(ledger_total),
        "bank_only_total": str(total("BANK_ONLY")), "ledger_only_total": str(total("LEDGER_ONLY")),
        "difference": str(bank_total - ledger_total),
        "fee_total": str(st.get("MATCHED_FEE", (0, zero, zero))[2]),
        "rejected": con.execute("SELECT count(*) FROM rejects WHERE run_id = ?", [run_id]).fetchone()[0],
    }

def _cell(v):
    """Report cells for CSV/JSON: ints stay ints, null -> ''."""
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.2f}"
    return v if isinstance(v, int | str) else str(v)  # date -> ISO, Decimal -> '6500.00'
