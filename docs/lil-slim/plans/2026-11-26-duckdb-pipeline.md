# Bank Recon DuckDB Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use lil-slim:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the single-script reconciler into a layered, idempotent, validated DuckDB pipeline (raw → staging/rejects → matched → report view) with multi-format bank adapters and bank-fee tolerance, keeping the CLI and web UI working.

**Architecture:** `adapters.py` detects the export format and yields raw string rows. `pipeline.py` owns the DuckDB schema, loads raw rows idempotently by file hash, parses and quality-checks them into `staging` / `rejects`, runs the existing Python greedy matcher (`recon.reconcile`, extended with fee tolerance), writes `matched`, and exposes a `report` SQL view. `recon.py` (CLI) and `app.py` (web) both call `pipeline.run`.

**Tech Stack:** Python ≥3.13 (env has 3.14 via `uv`), stdlib, `duckdb` 2.x, `pytest`. Run everything with `uv run`.

**Spec:** `docs/lil-slim/specs/2026-11-25-duckdb-pipeline-design.md`

## Global Constraints

- Dependencies: stdlib + `duckdb` + `pytest` (dev). No others.
- Match scope = per run: one bank file + one ledger file per run; `matched`/report keyed by `run_id`. No carry-over of unmatched rows.
- Re-load of a known `file_hash` = skip raw insert, run still stages + matches from existing raw rows.
- Fee tolerance: credits only. Bank credit = ledger credit − fee, `0 < fee <= fee_max`, default `fee_max = Decimal("10000")`. Status `MATCHED_FEE`.
- Separate fee rows (e.g. `BIAYA ADM`) stay `BANK_ONLY`.
- No cross-file dedupe.
- CSV-injection protection (`recon._safe`, `index.html` `esc`) stays on every CSV output.
- CLI exit codes: `0` all matched, `1` unmatched rows exist, `2` run failed.
- Default DB `recon.duckdb`; `--db :memory:` for UI/tests. Web UI always uses `:memory:`.
- Bank formats are synthetic approximations of BCA/Mandiri exports; README says so.
- Report `HEADER` grows by appending `fee` as the last column (index 10) so existing UI indexes 0–9 don't shift.
- Commit messages: plain, no attribution trailer.

## Review Focus

1. Same bank file loaded in two runs → second run `status='success'`, `raw_rows` count unchanged, identical report. (Task 3 `test_reload_is_idempotent`)
2. A bank credit with both an exact ledger match and a fee-tolerance candidate → exact wins. (Task 1 `test_exact_beats_fee`)
3. Debit (negative) bank row that is ledger − small amount → not `MATCHED_FEE`. (Task 1 `test_fee_credits_only`)
4. BCA export saved from Excel: UTF-8 BOM, CRLF, preamble lines, footer lines → detected and parsed, footer not rejected. (Task 2 `test_bca_preamble_footer_bom`)
5. Description starting with `=` passing through the SQL report path → written as `'=...` in CSV. (Task 4 `test_cli_report_injection_safe`)

---

### Task 0: Repo setup

**Files:**
- Create: `pyproject.toml`, `.gitignore`

- [ ] **Step 1:** `git init` in `bank-recon/`.
- [ ] **Step 2:** `pyproject.toml`: `name = "bank-recon"`, `requires-python = ">=3.13"`, `dependencies = ["duckdb>=2.0"]`, `[dependency-groups] dev = ["pytest"]`. No build backend, no package (`[tool.uv] package = false`).
- [ ] **Step 3:** `.gitignore`: `__pycache__/`, `*.duckdb`, `*.duckdb.wal`, `.venv/`, `.pytest_cache/`, `report.csv` (root only; keep `sample/report.csv`).
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: `2 passed` (existing `test_recon.py`).
- [ ] **Step 5:** Commit all existing files + these two: `git commit -m "chore: initial import, uv project"`.

### Task 1: Fee tolerance in matcher

**Files:**
- Modify: `recon.py` (`reconcile`, `report_rows`, `HEADER`, `main` uses of match tuple)
- Test: `test_recon.py`

**Interfaces:**
- Produces: `reconcile(bank, ledger, days=3, fee_max=Decimal("10000")) -> (matches, unmatched_bank, unmatched_ledger)`; each match is `(bank_row, ledger_row, gap: int, sim: float, fee: Decimal)`. `fee == 0` for non-fee matches.
- Produces: `HEADER` = old 10 columns + `"fee"`; `report_rows` emits `MATCHED`, `MATCHED_DATE_DIFF`, `MATCHED_FEE` (fee > 0, regardless of gap), `BANK_ONLY`, `LEDGER_ONLY`; fee cell `str(fee)` for fee matches, `""` otherwise.

- [ ] **Step 1: Failing tests**

```python
def test_fee_match():
    m, ub, ul = reconcile([row("2026-11-05", "4993500", "TRF MASUK")],
                          [row("2026-11-05", "5000000", "Invoice 7")], days=3)
    assert len(m) == 1 and m[0][4] == D("6500") and not ub and not ul
    assert report_rows(m, ub, ul)[0][0] == "MATCHED_FEE"
    assert report_rows(m, ub, ul)[0][10] == "6500"

def test_fee_above_max_unmatched():
    m, ub, ul = reconcile([row("2026-11-05", "4980000")], [row("2026-11-05", "5000000")], fee_max=D("10000"))
    assert not m and len(ub) == 1 and len(ul) == 1

def test_exact_beats_fee():
    bank = [row("2026-11-05", "5000000", "A")]
    ledger = [row("2026-11-05", "5006500", "fee cand"), row("2026-11-07", "5000000", "exact")]
    m, _, ul = reconcile(bank, ledger)
    assert m[0][1]["description"] == "exact" and m[0][4] == 0
    assert [l["description"] for l in ul] == ["fee cand"]

def test_fee_credits_only():
    m, ub, ul = reconcile([row("2026-11-05", "-5006500")], [row("2026-11-05", "-5000000")])
    assert not m
```

Also update `test_reconcile` unpacking if it relies on tuple length (it uses `b, l, *_` — fine).

- [ ] **Step 2:** `uv run pytest -q test_recon.py` → new tests FAIL.
- [ ] **Step 3: Implement.** Candidate rule: same date window; `fee = ledger.amount - bank.amount`; eligible if `fee == 0`, or `bank.amount > 0 and ledger.amount > 0 and 0 < fee <= fee_max`. Sort key `(fee > 0, gap, -sim)` so all exact candidates are consumed before any fee candidate. Update `main` summary (`m[2]` usage still valid) to also print `Matched fee : n  total fees X`.
- [ ] **Step 4:** `uv run pytest -q` → all PASS.
- [ ] **Step 5:** `git commit -am "feat: bank fee tolerance match (MATCHED_FEE)"`

### Task 2: Format adapters

**Files:**
- Create: `adapters.py`, `sample/bca.csv`, `sample/mandiri.csv`
- Test: `test_adapters.py`

**Interfaces:**
- Produces: `parse_export(text: str) -> tuple[str, list[dict]]` returning `(format_name, rows)`; `format_name` in `{"generic", "bca", "mandiri"}`; each row `{"line": int, "raw_date": str, "raw_amount": str, "raw_desc": str}` (`line` = 1-based physical line in the file). Raises `ValueError("unrecognized format: expected one of generic/bca/mandiri headers")` when no header found in the first 20 lines.
- Strips a leading `﻿`; skips fully blank rows.

Formats (header match case-insensitive, cells stripped):
- `generic`: `date, amount, description` → raw as-is.
- `bca`: `Tanggal, Keterangan, Cabang, Jumlah, CR/DB, Saldo`. Header may be preceded by preamble lines (account no., period). `raw_amount = "-" + Jumlah` when `CR/DB == "DB"`, else `Jumlah`. Stops at the first row whose `Tanggal` starts with `Saldo` or `Mutasi` (footer).
- `mandiri`: `Tanggal, Keterangan, Debit, Kredit, Saldo`. Exactly one of Debit/Kredit non-empty and non-zero: Kredit → `raw_amount = Kredit`, Debit → `"-" + Debit`. Both or neither → `raw_amount = f"CR {Kredit} / DB {Debit}"` (unparseable on purpose → becomes a `bad_amount` reject downstream with original values visible).

- [ ] **Step 1: Failing tests** — `test_generic_passthrough`, `test_bca_preamble_footer_bom` (input starts with `﻿`, uses `\r\n`, 3 preamble lines, one `DB` and one `CR` row, footer `Saldo Awal`/`Mutasi Kredit`/`Saldo Akhir`; assert format `"bca"`, 2 rows, debit raw_amount starts with `-`, `line` of first row equals its physical line), `test_mandiri_debit_kredit` (debit row → `-` prefix; kredit row → as-is; both-filled row → `raw_amount.startswith("CR ")`), `test_unknown_format_raises` (`pytest.raises(ValueError, match="unrecognized format")`).
- [ ] **Step 2:** `uv run pytest -q test_adapters.py` → FAIL (module missing).
- [ ] **Step 3:** Implement with `csv.reader` over `io.StringIO(text)`. Samples: `sample/bca.csv` and `sample/mandiri.csv` carry the same transactions as `sample/bank.csv` (so they reconcile against `sample/ledger.csv`), plus one bank-fee credit case (ledger 5.000.000, bank 4.993.500) and one deliberately bad row (`PEND` date in BCA).
- [ ] **Step 4:** `uv run pytest -q` → PASS.
- [ ] **Step 5:** `git add adapters.py test_adapters.py sample/bca.csv sample/mandiri.csv && git commit -m "feat: generic/bca/mandiri export adapters"`

### Task 3: DuckDB pipeline

**Files:**
- Create: `pipeline.py`
- Test: `test_pipeline.py`

**Interfaces:**
- Consumes: `adapters.parse_export`, `recon.parse_date`, `recon.parse_amount`, `recon.reconcile`, `recon.HEADER`.
- Produces:
  - `connect(path: str = ":memory:") -> duckdb.DuckDBPyConnection` — opens and creates schema (`CREATE TABLE/VIEW IF NOT EXISTS`).
  - `class PipelineError(ValueError)` — hard failure; run row already written with `status='failed'`.
  - `run(con, bank: tuple[str, bytes], ledger: tuple[str, bytes], days: int = 3, fee_max: Decimal = Decimal("10000"), today: date | None = None) -> dict` — sources are `(source_file_name, file_bytes)`. Returns `{"run_id": str, "summary": dict, "header": list, "rows": list[list], "rejects": list[dict]}`.
  - `summary` keys: all keys today's `app.run` returns (`bank_rows, ledger_rows, matched, matched_gap, bank_only, ledger_only, bank_total, ledger_total, bank_only_total, ledger_only_total, difference`) plus `matched_fee`, `fee_total`, `rejected`. Totals as decimal strings. `matched` counts all three MATCHED_* statuses.
  - `rows`: `SELECT * FROM report WHERE run_id=?` in `HEADER` column order, values as strings/ints like today's `report_rows` (similarity formatted `0.00`, empty string for nulls). Order: MATCHED, MATCHED_DATE_DIFF, MATCHED_FEE, BANK_ONLY, LEDGER_ONLY, then by line.
  - `rejects` items: `{"role", "source_file", "line", "raw_date", "raw_amount", "raw_desc", "reason"}`.

Schema (column names fixed; types builder's call, amounts `DECIMAL(18,2)`):
- `raw_rows(file_hash, source_file, format, line, raw_date, raw_amount, raw_desc, loaded_at)`, PK `(file_hash, line)`.
- `runs(run_id PK, started_at, finished_at, status, bank_hash, ledger_hash, days, fee_max, bank_rows, ledger_rows, rejected, matched, bank_only, ledger_only, error)`; `status` in `running|success|failed`.
- `staging(run_id, role, file_hash, source_file, line, date, amount, description, loaded_at)`; `role` in `bank|ledger`.
- `rejects(run_id, role, file_hash, source_file, line, raw_date, raw_amount, raw_desc, reason)`.
- `matched(run_id, status, bank_line, ledger_line, amount, fee, date_gap, desc_similarity)` — one row per report line, including BANK_ONLY / LEDGER_ONLY (null side).
- View `report`: `matched` joined to `staging` for dates/descriptions, columns = `run_id` + `HEADER`.

Flow per side: `file_hash = sha256(bytes).hexdigest()`; decode `utf-8-sig`; if hash already in `raw_rows` skip insert, else `parse_export` + insert. Then stage from `raw_rows WHERE file_hash=?`. One reject reason per row, checked in this order: `bad_date`, `bad_amount`, `zero_amount`, `future_date` (date > `today`, default `date.today()`), `duplicate_in_file` (same raw_date+raw_amount+raw_desc as an earlier line in the same file; first kept). Hard errors (→ `runs.status='failed'`, `error` set, raise `PipelineError`): unrecognized format, file with zero valid rows. `run_id = uuid4().hex`. Write all of a run's staging/rejects/matched in one transaction; the `runs` row is written outside it so failures are recorded.

- [ ] **Step 1: Failing tests** (build bytes inline with small generic CSVs; `today=date(2026, 11, 26)`):
  - `test_run_happy_path`: 2 bank + 2 ledger rows, both match → `summary["matched"] == 2`, `runs` row `status == "success"`, `rows[0][0] == "MATCHED"`, `len(rows[0]) == 11`.
  - `test_reload_is_idempotent`: same `con`, same inputs, `run` twice → `SELECT count(*) FROM raw_rows` equal after both; both runs success; `rows` identical; two distinct `run_id`s.
  - `test_rejects_reasons`: bank rows with `xx/11/2026`, amount `abc`, amount `0`, date `2026-12-25`, and a duplicated line → `{r["reason"] for r in rejects} == {"bad_date","bad_amount","zero_amount","future_date","duplicate_in_file"}`, one valid row still matched, `summary["rejected"] == 5`.
  - `test_all_rejected_fails_run`: bank file whose only row is bad → `pytest.raises(PipelineError)`; `SELECT status, error FROM runs` → `("failed", <non-empty>)`.
  - `test_unknown_format_fails_run`: header `foo,bar` → `PipelineError`, run recorded failed.
  - `test_fee_status_in_report`: bank `4993500` vs ledger `5000000` → `rows[0][0] == "MATCHED_FEE"`, `rows[0][10] == "6500.00"`, `summary["fee_total"] == "6500.00"`.
  - `test_samples_reconcile`: `sample/bca.csv` and `sample/mandiri.csv` each vs `sample/ledger.csv` → run succeeds, ≥1 `MATCHED_FEE`, BCA has 1 reject (`bad_date`).
- [ ] **Step 2:** `uv run pytest -q test_pipeline.py` → FAIL.
- [ ] **Step 3:** Implement `pipeline.py` per above. Use parameterized queries only (`?`), never f-string SQL with values.
- [ ] **Step 4:** `uv run pytest -q` → all PASS.
- [ ] **Step 5:** `git add pipeline.py test_pipeline.py && git commit -m "feat: layered DuckDB pipeline with lineage, DQ rejects, run history"`

### Task 4: CLI and web on the pipeline

**Files:**
- Modify: `recon.py` (`main`, `write_report`), `app.py` (`run`, `do_POST`)
- Test: `test_cli_app.py`

**Interfaces:**
- Consumes: `pipeline.connect`, `pipeline.run`, `pipeline.PipelineError`.
- Produces: CLI `python recon.py BANK LEDGER [--days 3] [--fee-max 10000] [--db recon.duckdb] [--out report.csv]`; `write_report(path, header, rows)` (applies `_safe` to every cell). `app.run(payload) -> dict` returns `pipeline.run` output (adds `rejects`, `run_id`, `summary` extra keys); `payload["days"]` 0–31 check kept; `fee_max` optional in payload, default 10000, must be 0–1000000. `PipelineError` → HTTP 400 `{"error": msg}`.

- [ ] **Step 1: Failing tests**
  - `test_cli_exit_codes`: `subprocess.run([sys.executable, "recon.py", ...,"--db", ":memory:", "--out", tmp])` → `0` for fully matching pair, `1` with an unmatched row, `2` for unknown-format bank file (stderr non-empty).
  - `test_cli_report_injection_safe`: bank+ledger description `=HYPERLINK("x")` matched → output CSV cell starts with `'=`; header last column `fee`.
  - `test_app_run_returns_rejects`: `app.run({"bank": text_with_one_bad_row, "ledger": ..., "days": 3})` → `out["rejects"][0]["reason"]`, `"run_id" in out`.
  - `test_app_run_rejects_bad_days`: `days=99` → `ValueError`.
- [ ] **Step 2:** `uv run pytest -q test_cli_app.py` → FAIL.
- [ ] **Step 3:** Implement. CLI prints the existing summary lines plus `Matched fee`, `Rejected : n (table rejects in <db>)`, `Run ID`. `app.run` encodes payload strings to UTF-8 bytes with names `"bank upload"` / `"ledger upload"`, uses `pipeline.connect(":memory:")` per request, closes it in `finally`. Delete `recon.load`/`load_rows` if unused after rewire.
- [ ] **Step 4:** `uv run pytest -q` → all PASS. Manual: `uv run python recon.py sample/bca.csv sample/ledger.csv --db :memory:` prints summary.
- [ ] **Step 5:** `git commit -am "feat: CLI and web UI run on DuckDB pipeline"`

### Task 5: Web UI for fee + rejects (designer lane)

**Files:**
- Modify: `index.html`

**Interfaces:**
- Consumes: `/api/reconcile` response from Task 4: `rows[i][10]` = fee, `summary.matched_fee`, `summary.fee_total`, `summary.rejected`, `rejects[]`.

- [ ] **Step 1:** Add `MATCHED_FEE: "Cocok, potong biaya"` to `LABEL` + badge style; fee column in the table; "Cocok" card subtitle mentions fee matches; new card "Ditolak" (count, bad when > 0); rejects table (Sumber, Baris, Tanggal, Jumlah, Keterangan, Alasan) hidden when empty, reasons shown in Indonesian (`bad_date` → "Tanggal tidak valid", `bad_amount` → "Jumlah tidak valid", `zero_amount` → "Jumlah nol", `future_date` → "Tanggal di masa depan", `duplicate_in_file` → "Duplikat dalam file"). Optional fee-max number input (default 10000) sent as `fee_max`.
- [ ] **Step 2:** All dynamic text via `textContent` (no `innerHTML` with data); CSV download keeps `esc`.
- [ ] **Step 3:** Manual check: `uv run python app.py`, upload `sample/bca.csv` + `sample/ledger.csv`, see MATCHED_FEE row and one reject. Screenshot for README (`docs/screenshot.png`).
- [ ] **Step 4:** `git commit -am "feat(ui): fee matches and rejects table"`

### Task 6: README

**Files:**
- Create: `README.md`

- [ ] **Step 1:** Sections: problem (why bank recon is painful, in 3–4 lines), architecture diagram (Mermaid: adapters → raw_rows → staging/rejects → matched → report → CLI/UI; side tables runs), how to run (`uv sync`, CLI with samples, web UI, `uv run pytest`), data model table (one line per table), design decisions (per-run scope, hash idempotency, fee credits-only, Python matcher), DQ rules, known limits (greedy not optimal, no 1-to-many, no cross-file dedupe, synthetic bank formats), example SQL queries against `recon.duckdb` (run history, rejects by reason, lineage of one report row).
- [ ] **Step 2:** Run every command in "how to run"; they succeed as written.
- [ ] **Step 3:** `git add README.md && git commit -m "docs: README with architecture and decisions"`

---

**Final validation (orchestrator):** `uv run pytest -q` all pass; CLI on all three sample bank files exits as expected; arbiter review of whole branch.
