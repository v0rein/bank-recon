# Bank Recon

Reconciles a bank statement against an internal ledger. Built as a small but complete data pipeline:
layered storage in DuckDB, row-level lineage, idempotent loads, data-quality rejects and run history.

![Web UI](docs/screenshot.png)

## The problem

Every month finance has to prove that each bank transaction has a matching ledger entry. Doing this by hand is slow,
because the data is messy:

- Each bank exports a different layout: preamble lines, separate debit and credit columns, footer totals.
- Amounts come as `Rp 1.250.000,50`, `(500.000)`, or `1,250,000.00`.
- Bank and ledger dates drift by a day or two.
- On incoming transfers the bank deducts a fee, so the bank shows Rp 4.993.500 while the invoice says Rp 5.000.000.

This tool matches what it can, flags what it can't, and keeps a record of every run.

## Architecture

```mermaid
flowchart LR
    A[bank / ledger CSV] --> B[adapters.py<br/>detect generic / bca / mandiri]
    B --> R[(raw_rows<br/>keyed by file hash)]
    R --> V{DQ checks}
    V -->|valid| S[(staging)]
    V -->|invalid| X[(rejects)]
    S --> M[recon.reconcile<br/>Python matcher]
    M --> T[(matched)]
    T --> P[[report view]]
    S --> P
    P --> CLI[recon.py CLI<br/>CSV report]
    P --> WEB[app.py + index.html<br/>web UI]
    RUN[(runs)] -.one row per attempt.- M
```

| Layer | Holds | Key |
|-------|-------|-----|
| `raw_rows` | exactly what the adapter read, as strings | `(file_hash, line)` |
| `staging` | typed, validated rows for one run | `(run_id, role, line)` |
| `rejects` | rows that failed a check, with one `reason` each | `(run_id, role, line)` |
| `matched` | one row per report line: status, fee, date gap, similarity | — (grouped by `run_id`) |
| `report` | view joining `matched` back to `staging` | — |
| `runs` | status (`running` / `success` / `failed`), counts, error, parameters | `run_id` |

Each staged or rejected row records its `source_file`, `file_hash`, original line number, `run_id` and the raw
`loaded_at`,
so every report line can be traced back to a line in the original file.

## Run it

Requires [uv](https://docs.astral.sh/uv/). Python ≥ 3.13 and `duckdb` are installed by `uv`.

```sh
uv sync

# CLI: writes report.csv, keeps history in recon.duckdb
uv run python recon.py sample/bca.csv sample/ledger.csv
uv run python recon.py sample/mandiri.csv sample/ledger.csv --days 2 --fee-max 5000 --out report.csv
uv run python recon.py sample/bank.csv sample/ledger.csv --db :memory:   # no history kept

# Web UI at http://127.0.0.1:8000 (in-memory DB per request)
uv run python app.py

# Tests
uv run pytest -q
```

CLI exit codes: `0` every row reconciled, `1` needs attention (unmatched or rejected rows), `2` the run failed
(unrecognized file, no valid rows, DB error, invalid flag). That makes it usable from cron or CI.

### Input formats

| Format | Header | Notes |
|--------|--------|-------|
| generic | `date,amount,description` | any column order, extra columns ignored; dates `YYYY-MM-DD`, `DD/MM/YYYY`, `DD-MM-YYYY` |
| bca-style | `Tanggal,Keterangan,Cabang,Jumlah,CR/DB,Saldo` | preamble and `Saldo…`/`Mutasi…` footer skipped; `CR/DB` other than `CR`/`DB` is rejected as `bad_amount` |
| mandiri-style | `Tanggal,Keterangan,Debit,Kredit,Saldo` | exactly one of Debit/Kredit filled |

The format is detected from the header (case-insensitive, trailing empty cells ignored). The BCA and Mandiri layouts are **synthetic approximations** of those
banks' exports. I did not have real exports to build them from.

## Match statuses

| Status | Rule |
|--------|------|
| `MATCHED` | same amount, same date |
| `MATCHED_DATE_DIFF` | same amount, dates within `--days` (default 3) |
| `MATCHED_FEE` | bank credit = ledger credit − fee, 0 < fee ≤ `--fee-max` (default Rp 10.000) and fee < bank credit |
| `BANK_ONLY` / `LEDGER_ONLY` | no counterpart. These need follow-up (e.g. a journal entry for a bank charge) |

Exact matches are always taken before fee matches.

## Data-quality rules

A row is rejected with the first reason that applies, in this order:

| Reason | Example |
|--------|---------|
| `bad_date` | `PEND` (BCA marks pending items this way), `31/02/2026` |
| `bad_amount` | `abc`, `NaN`, more than 2 decimals, out of `DECIMAL(18,2)` range |
| `zero_amount` | `0` |
| `future_date` | after today |
| `duplicate_in_file` | same date, amount and description as an earlier line in the same file (the first one is kept) |

A rejected row does not fail the run. The run fails only on hard errors: an unrecognized header, or a file with no
valid rows.

## Design decisions

- **Matching is scoped to one run.** A run takes one bank file and one ledger file. Unmatched rows are not carried
  into the next run. This keeps results reproducible: the same two files always give the same report.
- **Loads are idempotent by content hash.** A file whose SHA-256 is already in `raw_rows` is not inserted again,
  and the run still stages and matches from the stored rows. Re-running a month adds no raw rows; each run gets its
  own `staging`, `rejects` and `matched` rows keyed by `run_id`.
- **Raw rows are stored before validation.** Validation and matching run on the stored raw rows, not on the upload.
- **A failed run leaves no partial data.** All of a run's staging, rejects and matched rows are written in one
  transaction. The `runs` row is written outside it, so the failure and its error message stay recorded.
- **Matching stays in Python.** The greedy matcher is short, readable and unit-tested. Writing it in SQL would make
  it harder to follow without making it faster at this size.
- **Fee tolerance applies to credits only.** A bank charge billed as its own row (`BIAYA ADM`) stays `BANK_ONLY` on
  purpose, because the right fix is a journal entry, not a match.
- **Kept small on purpose.** No Airflow, Docker or cloud. This is one batch job on one machine, and `duckdb` is the
  only runtime dependency.
- **Output is safe to open in Excel.** Descriptions that start with `=`, `+`, `-` or `@` are prefixed with `'` in
  every CSV export, so they can't run as formulas.

## Querying the history

The default `recon.duckdb` can be opened from any DuckDB client:

```sql
-- run history
SELECT run_id, status, bank_rows, rejected, matched, bank_only, ledger_only, error
FROM runs ORDER BY started_at DESC;

-- what got rejected, and why
SELECT reason, source_file, line, raw_date, raw_amount, raw_desc FROM rejects;

-- idempotency: each file is stored once, however many runs used it
SELECT source_file, format, count(*) AS rows FROM raw_rows GROUP BY ALL;

-- lineage: trace a fee match back to the original file and line
SELECT r.status, s.source_file, s.file_hash, s.line, r.amount, r.fee
FROM report r
JOIN staging s ON s.run_id = r.run_id AND s.role = 'bank' AND s.line = r.bank_line
WHERE r.status = 'MATCHED_FEE';
```

## Known limits

- **Greedy matching, not optimal assignment.** Candidates are paired best-first (exact before fee, then closest
  date, then most similar description). This can miss the globally best pairing, e.g. one row taking the only
  candidate another row had.
- **No split or merged payments.** One bank row matches one ledger row only. A payment split across two invoices
  shows as unmatched.
- **No dedupe across files.** If two exports overlap in time, their shared transactions are counted twice.
  Deduplicating on date + amount + description would risk dropping real transactions that happen to be identical.
- **Fee cap is absolute.** Any credit short by up to `--fee-max` (as long as the fee is below the credit itself)
  is a fee match, whatever the transfer size. A small credit can still pair with a slightly larger invoice.
- **Raw rows are frozen per file hash.** They are the adapter's output at first load; an adapter fix does not
  re-parse a file that is already stored.
- **No schema migration.** After upgrading, delete `recon.duckdb`; it is recreated on the next run.
- **Synthetic bank formats.** Real BCA and Mandiri exports will differ in details.
- **Timestamps are naive UTC.**
- **An interrupted run stays `running`.** A run killed with Ctrl+C keeps that status in `runs`; it is not marked
  `failed`.
- **Single user, localhost only.** The web UI binds to `127.0.0.1`, has no authentication, and caps uploads at 20 MB.

## Project layout

```
adapters.py      bank export formats -> raw string rows
pipeline.py      DuckDB schema, load / validate / match / report, run history
recon.py         parsing helpers, matcher, CLI
app.py           stdlib HTTP server for the web UI
index.html       single-page UI (vanilla JS)
sample/          demo bank exports (generic, bca, mandiri) and a ledger
docs/            design spec and implementation plan
test_*.py        pytest suite
```

## License

MIT. See [LICENSE](LICENSE).
