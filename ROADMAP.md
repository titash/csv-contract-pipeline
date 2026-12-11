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

The core reads one row at a time. The GUI and `run()` still keep rows
in memory so they can be shown.

- ⬜ A streaming mode that writes valid and error rows straight to
  their files and keeps only counters in memory
- ⬜ Replace the in-memory `unique` set with a SQLite table for big
  files, or a Bloom filter with an exact second pass on "maybe seen"
- ⬜ Benchmark: 1 GB file, memory flat, rows per second recorded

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

### 2.3 Load the valid rows — ⬜

- ⬜ PostgreSQL `COPY` and SQL Server bulk insert into a staging table
- ⬜ Generate the `CREATE TABLE` from the contract (types map 1:1)
- ⬜ Load and mark the run as loaded in one transaction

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
- ⬜ Run fully in the browser (Pyodide) so it can be hosted on
  GitHub Pages next to the blog post
- ⬜ Port the validator to C# (.NET) with the same test cases, so both
  implementations are checked against one shared set of samples
