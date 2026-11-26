# Bank Recon: DuckDB Pipeline Design

## Intent
Portfolio piece for a **data engineer** application, in the finance domain. A recruiter should
come away thinking: "this person handles messy real-world data, builds layered, idempotent,
validated pipelines, and understands the business problem." Not a production system.

## Goals
- Ingest raw bank exports in realistic formats (multi-format adapters, auto-detected).
- Layered storage in DuckDB: `raw` → `staging` → `matched` → report.
- Lineage on every row: `source_file`, `file_hash`, `run_id`, `loaded_at`, original line number.
- Idempotent: re-loading the same file (same hash) adds nothing.
- Data quality gate: explicit checks; bad rows go to a `rejects` table with a reason instead of killing the run; run fails only on hard errors (no valid rows, missing columns).
- Run history table (`runs`): counts, status, timestamps.
- Matching rules: exact amount + date window (existing), plus **bank fee tolerance** (bank amount = ledger amount − fee, fee ≤ `--fee-max`, default Rp 10.000) → status `MATCHED_FEE` with fee amount.
- Existing CLI and web UI keep working on top of the pipeline.
- README that explains the problem, architecture diagram, how to run, design decisions, known limits.

## Non-goals
- Split/merged payments (1-to-many), optimal assignment: documented as known limits.
- Airflow, Docker, cloud, auth, multi-user.
- Real bank API integration.

## Anti-goals
- Decorative tooling that adds no function (orchestrators, containers for one batch job).
- Breaking the current CLI/UI flow or its CSV-injection protection.

## Constraints
- Python 3.13, stdlib + `duckdb` (already installed, 2.0.0) + `pytest` for tests. No other deps.
- Bank formats are **synthetic approximations** of BCA/Mandiri-style exports (no real exports
  available); README says so.

## Approaches considered
- A. Ingestion adapters only: cheap, but still reads as a script.
- B. Layered DuckDB pipeline: strongest data-engineering signal; more work.
- C. Matching algorithm depth: strongest finance signal, weakest DE signal.
- **Picked: B as the frame, A's adapters in the ingestion layer, one slice of C (fee tolerance).**

## Decided shape
- Adapters: `generic` (current `date,amount,description`), `bca`-style (preamble rows, `Tanggal,Keterangan,Cabang,Jumlah,CR/DB,Saldo`), `mandiri`-style (separate `Debit`/`Kredit` columns). Detected from header.
- Matching stays in Python (greedy, readable, already tested); staging/rejects/runs/matched live in DuckDB and the report is a SQL view. (Builder's call to move matching to SQL only if it stays readable.)
- DQ checks: unparseable date/amount, future date, exact duplicate within a file, zero amount.
- DB file default `recon.duckdb`; `--db :memory:` for UI/tests.

## Calls settled after builder check (author's calls)
- **Match scope = per run.** A run takes one bank file + one ledger file; `matched`/report keyed by `run_id`, rebuilt from that run's staging rows. Raw/staging persist across runs (history, lineage). No carry-over of unmatched rows.
- **Re-load = successful skip.** Raw insert skipped by `file_hash`; the run still stages from the existing raw rows and matches. "No valid rows" means the file itself has none.
- **Fee tolerance: credits only.** Bank credit = ledger credit − fee, 0 < fee ≤ `--fee-max`. Separate fee rows (`BIAYA ADM`) are left BANK_ONLY: they need a journal entry, which is the correct accounting outcome.
- **No cross-file row dedupe.** Overlapping exports are a README known limit (business-key dedupe risks dropping legit identical transactions).
- **Output contract may grow.** Report gets a `fee` column; UI shows `MATCHED_FEE` and a rejects table. CSV-injection protection kept. CLI exit: 0 all matched, 1 unmatched rows, 2 run failed.

## Left to the builder
Module layout, table column details, exact CLI flags beyond `--days`, `--fee-max`, `--db`.
