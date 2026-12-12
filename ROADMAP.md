# Roadmap

Where this demo goes next. The first section is the "Taking it further"
list from the [blog post](https://titash.github.io/blog/csv-json-contract/).
The later sections turn the demo into a small but real data platform
piece: object storage in, a queue in the middle, a database out.

Status: ✅ done · 🟡 partly done · ⬜ not started

## 0. What the demo does today

- ✅ JSON contract with file settings and typed columns (SQL Server names)
- ✅ Contract is checked before any data is read (stdlib checker)
- ✅ Stage-by-stage pipeline: contract, decode, parse, header, rows, route
- ✅ Every rejected row keeps its line number and *all* its reasons
- ✅ Landing / valid / quarantine / runs folder layout with a manifest
- ✅ Local GUI: grid and raw-text editing, upload, per-cell trace
- ✅ CLI with exit codes (0 clean, 1 rows quarantined, 2 run failed)
- ✅ Six engines with identical output: Python (in memory and
  streaming), Polars, DuckDB, Rust and C#, plus a benchmark
- ✅ Pick the engine in the GUI, and compare all six side by side
  against the Python reference
- ✅ `array` columns: repeated values in one cell, every item checked,
  loaded into child tables
- ✅ Unit tests and CI

## 1. Suggestions from the blog post

### 1.1 Validate the contract itself with JSON Schema — 🟡

Today `csv_contract/contract.py` catches unknown keys, wrong types, bad
regexes and impossible combinations, without dependencies.

- ⬜ Publish `schema/contract.schema.json` (Draft 2020-12)
- ⬜ Validate every file in `contracts/` against it in CI
- ⬜ Point editors at it with `"$schema"` so typos are underlined
- ⬜ Keep the stdlib checker for the cross-field rules a schema
  can't express well (scale <= precision, min/max only on numbers)

### 1.2 Version contracts — ⬜

- ⬜ Enforce semantic versioning: a CI job diffs a changed contract
  against `main` and fails if the change is breaking but only the
  minor/patch number moved
- ⬜ Breaking: column removed, renamed, reordered, type narrowed,
  `nullable` true to false, new `unique`
- ⬜ Non-breaking: column appended as nullable, length widened,
  `max` raised
- ⬜ Record the contract version in every run manifest (done for the
  name and version; add a hash of the contract text)
- ⬜ Let a file declare which contract version it was produced for

### 1.3 Quarantine, don't delete, and alert on the error rate — 🟡

- ✅ Error rows go to `quarantine/<run_id>/` with line and reasons
- ⬜ `max_error_rate` in the contract: above it the whole file is
  quarantined and nothing is loaded (a 60% bad file usually means
  the source broke, not that 60% of customers are wrong)
- ⬜ `max_error_rows` as an absolute cap for small files
- ⬜ Export run metrics (rows, valid, rejected, error rate, duration
  per stage) in Prometheus format and alert on the rate, not only
  on failures
- ⬜ Replay: re-run a quarantined file after the contract or the
  source is fixed, and link the new run to the old one

### 1.4 Watch the edges: datetime2 precision — ⬜

SQL Server `datetime2` takes 7 fractional digits; Python's `%f` reads 6.

- ⬜ Add `fraction_digits` (0 to 7) to date columns and parse the
  fraction with our own code instead of `%f`
- ⬜ Decide per contract whether 7 digits are truncated, rounded or
  rejected, and say which in the error message
- ⬜ Add `date`, `time` and `datetimeoffset` (with time zone) types
- ⬜ Test leap days, DST gaps and `24:00:00`

### 1.5 Stream large files — 🟡

See [bench/README.md](bench/README.md) for the numbers.

- ✅ A streaming Python engine that writes valid and error rows
  straight to their files and keeps only counters in memory
- ✅ Polars, DuckDB, Rust and C# engines with identical output,
  checked by `tests/test_engines.py`
- ✅ Benchmark at 100k, 1M and 10M rows (time and peak memory)
- ⬜ Use the Rust engine from Python (PyO3) so the GUI and CLI get
  its speed without a separate binary
- ⬜ Polars and DuckDB: read the file once instead of twice (lines
  and values), and use the streaming engine for multi-GB files
- ⬜ Parallel streaming: split the file at line boundaries, validate
  chunks on all cores, then do `unique` in a second pass
- ⬜ Replace the in-memory `unique` set with a SQLite table for big
  files, or a Bloom filter with an exact second pass on "maybe seen"
- ⬜ Fail fast: stop after N errors or once the error rate passes a
  threshold, instead of reading the whole file

### 1.6 Repeated values — 🟡

- ✅ `array` type: `item_separator`, item rules, `min_items`,
  `max_items`, `unique_items`, in all six engines
- ✅ Child tables in Postgres and MySQL, one row per item
- ⬜ Parent/child files: one contract per file plus a relation
  (`order_lines.order_id` must exist in `orders`), checked across files
- ⬜ Numbered column groups (`phone_1..phone_3`) declared once and
  loaded like an array
- ⬜ Key/value items (`color=red|size=L`) into a child table with a
  key column

## 2. Make it a real ingestion service

These line up with the hands-on mastery plan (object storage, broker,
data quality, observability).

### 2.1 Object storage landing zone — ⬜

- ⬜ Docker Compose with SeaweedFS (S3 API)
- ⬜ Buckets/prefixes: `landing/`, `valid/`, `quarantine/`, `runs/`
- ⬜ Pick the contract from the object key, for example
  `landing/customers/2026-12-11/file.csv` uses `contracts/customers.json`
- ⬜ Write outputs with a temporary key and rename, so readers never
  see half a file

### 2.2 Queue between arrival and validation — ⬜

- ⬜ S3 event or a poller publishes "file arrived" to RabbitMQ
- ⬜ A worker validates, then publishes "file validated" with the
  manifest; failures go to a dead-letter queue after N retries
- ⬜ Idempotency: the run key is the object's ETag, so a redelivered
  message doesn't load the same file twice

### 2.3 Load the valid rows — 🟡

- ✅ `destination` section in the contract: Postgres and MySQL, modes
  append, truncate, upsert and replace, optional errors table
- ✅ Generate the `CREATE TABLE` from the contract's types
- ✅ Postgres `COPY` (staging table for upserts), MySQL batched inserts
- ✅ Load in one transaction; tested against real Postgres and MySQL
- ⬜ SQL Server (bulk copy), SQLite and DuckDB destinations
- ⬜ A `runs` table recording each load (file, counts, contract version)
- ⬜ Load from the fast engines' output so 10M-row files load too
- ⬜ A Load button in the GUI when the server has a database configured
- ⬜ Credentials from a secrets store instead of environment variables

### 2.4 Observability and runbook — ⬜

- ⬜ Structured JSON logs with `run_id` on every line
- ⬜ Grafana dashboard: files per hour, error rate per contract,
  stage durations
- ⬜ `RUNBOOK.md`: what to do when the error rate alert fires

## 3. GUI and developer experience

- ⬜ Form editor for columns (add, reorder, change type) next to the JSON
- ⬜ Infer a first draft contract from a sample file
- ⬜ Show the contract diff and version bump between two runs
- ⬜ Runs history page from `out/runs/*.json`
- ✅ Run fully in the browser (Pyodide, in a Web Worker) on GitHub Pages
- ✅ Port the validator to C# (.NET) and Rust, checked against the
  same samples as the Python engines
- ✅ SSIS-style data flow diagram with live row counts, the running
  step, status icons and an outcomes summary
- ⬜ Let the GUI run big files with the fast engines and show
  rows per second on the diagram
