# CSV contract pipeline

An end-to-end, runnable version of the blog post
[A JSON contract for validating CSV files](https://titash.github.io/blog/csv-json-contract/).

Describe a CSV feed with a small JSON contract, then run each file
through a pipeline that checks it stage by stage. Rows that pass go to
a valid output. Rows that fail go to an error file in quarantine, with
their line number and **every** reason they were rejected.

**Try it in your browser:**
<https://titash.github.io/csv-contract-pipeline/>
(runs fully client-side with Pyodide; nothing is uploaded)

![Data flow of a run](docs/gui-flow.png)

![Pipeline GUI with the blog example](docs/gui-errors.png)

No dependencies: Python 3.10+ standard library only, for the
validator, the CLI and the web GUI.

## Run the GUI

```sh
git clone https://github.com/titash/csv-contract-pipeline
cd csv-contract-pipeline
python app.py
```

Open <http://localhost:8000>. Then:

1. Pick an example, or upload your own CSV.
2. Edit the CSV in the grid (or as raw text) and the contract.
3. Press **Run pipeline** (or Ctrl+Enter).
4. Read the stages, the error records and the per-cell row trace.
   Download `valid.csv` and `errors.csv`.

Every run is also written to `out/` (see [Outputs](#outputs)).

### Pick an engine

The **Engine** menu chooses what checks the rows: Python in memory
(the default, with live progress and a per-cell trace), streaming
Python, Polars, DuckDB, Rust or C#. The contract, decode, parse and
header steps are shared, so they stop a bad file the same way for every
engine. The chosen engine then runs as its own process on the file,
and the GUI shows its time and peak memory. It also says whether its
`valid.csv` and `errors.csv` match the Python reference: same rows,
same line numbers, same reasons.

**Compare engines** runs all of them on the current input and puts the
results side by side in the **Engines** tab. Engines that are not
installed are listed with what they need (`pip install polars`, a
`cargo build`, and so on). The Docker image includes all six.

![Every engine on the blog example](docs/gui-engines.png)

## Run with Docker

```sh
docker compose up -d --build
```

The GUI is on port 8000. Runs are kept in the `runs` volume. The
container runs as a non-root user with a read-only filesystem.

The image includes all six engines: Polars and DuckDB from pip, and
the Rust and C# engines built in their own stages. The C# binary is
self-contained, so the image needs no .NET runtime. For a smaller
image with only the Python engines:

```sh
docker build --build-arg ENGINES=python -t csv-contract-pipeline:slim .
```

For a URL that anyone can reach, turn on public mode, which writes
nothing to disk and caps uploads at 1 MB:

```sh
CSV_PUBLIC=1 docker compose up -d --build
```

There is no login, so put it behind a reverse proxy or tunnel with
rate limiting before exposing it.

## Browser-only build (GitHub Pages)

```sh
python scripts/build_site.py --out _site
```

This copies the GUI and the `csv_contract` package into `_site/`.
The page loads [Pyodide](https://pyodide.org) from a CDN and runs the
same Python code in the browser, so there is no server. The `Pages`
workflow builds and publishes it on every push to `main`.

## The pipeline

```
contract -> decode -> parse -> header -> rows -> route
```

| Stage | What it checks | On failure |
|---|---|---|
| contract | Keys, types, regexes and rules in the contract itself | Run stops |
| decode | Bytes decode with the contract's `encoding` | Run stops |
| parse | Delimiter, qualifier, escape, `skip_rows` | — |
| header | Header equals the contract's columns, in order | Run stops |
| rows | Field count, then each column, then `unique` | Row quarantined |
| route | Valid rows and error rows to their own files | — |

The **data flow** view draws the stages like an SSIS data flow: row
counts on the arrows, a spinner on the step in progress, and an
outcome icon on each step (passed, warning, failed, skipped, not run),
with an outcomes summary underneath. Turn on **Slow motion** to watch
small files go through step by step.

![Run in progress](docs/gui-flow-running.png)

A file-level failure (bad contract, wrong encoding, header drift)
stops the run before anything is loaded. A row-level failure only
quarantines that row, so a few bad rows don't block the good data.

The **row trace** shows every check that ran on every cell, in order.
The first failing check is the reason:

![Row trace](docs/gui-trace.png)

A typo in the contract fails before any data is read:

![Contract typo](docs/gui-contract-typo.png)

## Load into a database

Add a `destination` section to the contract and pass `--load`. Valid
rows go into the table, and rejected rows can go into an errors table,
all in one transaction.

```json
"destination": {
  "type": "postgres",
  "url": "env:CSV_DB_URL",
  "table": "customers",
  "mode": "upsert",
  "key": ["customer_id"],
  "create_table": true,
  "errors_table": "customers_errors"
}
```

| Key | Meaning |
|---|---|
| `type` | `postgres` or `mysql` |
| `url` | A database URL, or `env:NAME` to read it from a variable |
| `schema`, `table` | Where the rows go |
| `mode` | `append`, `truncate` (empty first), `upsert` (on `key`), `replace` (drop and recreate) |
| `key` | Upsert key; defaults to the `unique` columns |
| `create_table` | Create the table from the contract's types if missing |
| `errors_table` | Optional table for rejected rows: line, raw record as JSON, reasons |
| `batch_size` | Rows per insert batch (MySQL) |

Array columns don't go into the main table. Each one loads into a
child table with one row per item: the parent's key, `position`
(from 1) and `value`, typed by the item rules. An upsert replaces a
parent's items, `truncate` and `replace` clear the child tables too,
and everything stays in the same transaction. An array column needs
a key to link to, which is `key` or a `unique` column.

Contract types map to each database: `decimal(12,2)` becomes
`NUMERIC(12,2)` or `DECIMAL(12,2)`, `bit` becomes `BOOLEAN`,
`datetime2` becomes `TIMESTAMP(6)` or `DATETIME(6)`, and so on.
Postgres loads with `COPY` (through a staging table for upserts).
MySQL uses batched inserts with `ON DUPLICATE KEY UPDATE`.

```sh
pip install -r requirements-db.txt
export CSV_DB_URL=postgresql://csv:csv@localhost:5432/csvdb
python -m csv_contract contracts/customers-postgres.json \
    samples/customers.csv --load
```

With Docker, `docker compose --profile db up -d` starts Postgres
and MySQL next to the app. The GUI shows the SQL a load would run in
the **Destination** tab, but doesn't connect to databases itself.

![Destination SQL](docs/gui-destination.png)

## Engines and performance

The same contract runs on six engines that give identical output:
the GUI pipeline, streaming Python, Polars, DuckDB, Rust and C#.

| Engine | 1M rows | 10M rows |
|---|---|---|
| Rust | 1.3 s · 135 MB | 19.5 s · 1.0 GB |
| DuckDB | 2.7 s · 0.9 GB | 29 s · 6.0 GB |
| C# (.NET 10) | 3.4 s · 274 MB | 42 s · 1.0 GB |
| Polars | 3.7 s · 1.1 GB | 48 s · 8.6 GB |
| Python, streaming | 21.6 s · 121 MB | 229 s · 1.0 GB |

Details, method and how to run it: [bench/README.md](bench/README.md).

## Examples

| Example | Shows |
|---|---|
| Customers: the blog example | The six problems from the post |
| Customers: a clean file | Nulls, `NULL`, a quoted `;` |
| Customers: header drift | `email` renamed to `e_mail` |
| Customers: typo in the contract | `"tpye"` caught up front |
| Orders: pipes, comma decimals, banner rows | `\|`, `,` decimals, `N/A`, `skip_rows: 2`, `dd.mm.yyyy` |

![Orders example](docs/gui-orders.png)

## Command line

```sh
python -m csv_contract contracts/customers.json \
    samples/customers.csv --out out
```

Exit codes: `0` every row valid, `1` some rows quarantined, `2` the
run failed (contract, encoding or header).

## Outputs

```
out/
  landing/<run_id>/customers.csv           the file as received
  valid/<run_id>/customers.valid.csv       rows ready to load
  quarantine/<run_id>/customers.errors.csv rejected rows + reasons
  runs/<run_id>.json                       stages, counts, reasons
```

`errors.csv` keeps the file's dialect and adds `line_number` first and
`errors` last:

```
line_number;customer_id;...;errors
4;3;Chen;...;age: -4 is below the minimum 0
```

## The contract

See the [blog post](https://titash.github.io/blog/csv-json-contract/)
for the full reference, and [contracts/](contracts/) for examples.

- **file**: `encoding`, `delimiter`, `text_qualifier`,
  `escape_char`, `has_header`, `line_terminator`, `null_values`,
  `decimal_separator`, `skip_rows`
- **columns**: `name`, `type`, `nullable`, `unique`, `length`,
  `precision`, `scale`, `format`, `pattern`, `min`, `max`
- **types**: `bit`, `tinyint`, `smallint`, `int`, `bigint`,
  `decimal`, `char`, `varchar`, `nchar`, `nvarchar`, `date`,
  `datetime2`, `array`

### Repeated values in one cell (`array`)

CSV has no way to repeat a field, so a common pattern is to pack the
values into one cell with a second separator: `red|blue|green`. An
`array` column splits the cell and checks every item against its own
rules:

```json
{
  "name": "tags",
  "type": "array",
  "item_separator": "|",
  "items": {"type": "varchar", "length": 20,
            "pattern": "[a-z][a-z0-9-]*"},
  "min_items": 1,
  "max_items": 5,
  "unique_items": true
}
```

| Key | Meaning |
|---|---|
| `item_separator` | Splits the cell. Must differ from the delimiter and the qualifier |
| `items` | Rules for each item: any column rule except `name`, `unique` and arrays |
| `min_items`, `max_items` | How many items are allowed |
| `unique_items` | No item may repeat |
| `child_table` | Name of the child table for loads (default `<table>_<column>`) |

An empty cell (a null value) means no items, and `nullable: false`
makes it required. Items are required unless `items` says
`"nullable": true`, so `a||b` is rejected as `tags[2]: required`.
The checks run in order: the item count, then each item (the first
failing one is reported as `tags[2]: ...`), then repeats.

The other two patterns need nothing new. Numbered columns
(`phone_1`, `phone_2`) are plain columns. A child file with one row
per item (`order_id, item`) gets its own contract.

All six engines implement arrays the same way. See
[contracts/products.json](contracts/products.json) and the
**Products** examples in the GUI.

![Array columns in the GUI](docs/gui-arrays.png)

## Project layout

```
csv_contract/
  validator.py   one value against one column, with a trace
  contract.py    load and check the contract itself
  pipeline.py    the stages, plus publish() to out/
  __main__.py    CLI
csv_contract/engines/
                 batch engines: stream, polars, duckdb
engines/rust/    Rust engine
engines/csharp/  C# engine
bench/           data generator and benchmark
  gui_engines.py run the GUI's input on any engine, compare them
app.py           GUI server (http.server)
scripts/         build_site.py for the GitHub Pages build
web/             GUI (plain HTML, CSS, JS)
contracts/       example contracts
samples/         example CSV files
tests/           python -m unittest
```

## Tests

```sh
python -m unittest -v
```

## Roadmap

[ROADMAP.md](ROADMAP.md) covers the post's suggestions (JSON Schema
for contracts, versioning, error-rate alerts, `datetime2` precision,
streaming large files) and the path to a real ingestion service
with object storage, a queue and a database.

## License

MIT
