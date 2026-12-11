# Benchmark: six engines, one contract

Same contract (`contracts/customers.json`), same generated files, same
output. `tests/test_engines.py` checks that every engine writes exactly
the same `valid.csv` and `errors.csv`, with the same line numbers and
messages.

## Results

Wall time for the whole run (start-up, read, validate, write both
files) and peak memory (max RSS). Best of 3 runs, 1 run at 10M.

| Engine | 100k rows (7 MB) | 1M rows (75 MB) | 10M rows (766 MB) |
|---|---|---|---|
| Rust (csv crate) | **0.12 s** · 14 MB | **1.32 s** · 135 MB | **19.5 s** · 1.0 GB |
| DuckDB | 0.62 s · 220 MB | 2.74 s · 911 MB | 29.0 s · 6.0 GB |
| C# (.NET 10) | 0.93 s · 130 MB | 3.42 s · 274 MB | 42.0 s · 1.0 GB |
| Polars | 0.53 s · 222 MB | 3.68 s · 1.1 GB | 48.0 s · 8.6 GB |
| Python, streaming | 2.10 s · 29 MB | 21.6 s · 121 MB | 229 s · 1.0 GB |
| Python, in memory (GUI) | 2.52 s · 142 MB | 26.4 s · 1.2 GB | not run |

Throughput at 1M rows: Rust 760k rows/s, DuckDB 365k, C# 292k,
Polars 272k, Python 46k.

Machine: 4 vCPU cloud container, 15 GB RAM, Linux. Python 3.13,
Polars 2.2.0, DuckDB 2.0.1, Rust 1.97, .NET 10.0.

## What the numbers say

- **A million rows takes about 1.3 s in Rust and about 22 s in plain
  Python.** Rust is 16x faster than the streaming Python engine, on
  one core.
- **DuckDB is the fastest of the "no compiled code" options** and
  the easiest to change, because the whole contract is one SQL query.
- **Polars and DuckDB use all 4 cores but hold the file in memory.**
  At 10M rows that is 6 to 9 GB. They also pay for Python start-up, a
  UTF-8 check, reading the file twice (lines and values), and Python
  work on the few rows that are rejected or quoted.
- **Rust, C# and streaming Python keep memory flat**, apart from the
  set of `customer_id` values needed for the `unique` check. At 10M
  rows that set is most of the 1 GB, and it is why 10M takes more than
  10x the 1M time.
- **C# pays about 0.8 s of .NET start-up and JIT.** That is noticeable
  on small files and not on big ones.
- The in-memory GUI pipeline keeps a per-cell trace, so it was not run
  at 10M rows.

## The engines

| Engine | Where | How |
|---|---|---|
| Python, in memory | `csv_contract/pipeline.py` | The GUI pipeline, with a trace |
| Python, streaming | `csv_contract/engines/stream.py` | Row by row, flat memory |
| Polars | `csv_contract/engines/polars_engine.py` | One expression per rule |
| DuckDB | `csv_contract/engines/duckdb_engine.py` | One SQL query |
| Rust | `engines/rust` | Streaming, `csv` and `regex` crates |
| C# | `engines/csharp` | Streaming, no packages |

To give identical results, the rules are defined tightly: ASCII digits
only, no exponents in decimals, and dates must match a fixed text shape
before the calendar check. Polars and DuckDB hand a file to the
streaming engine if it has quoted line breaks or an escape character,
or if any quoted line splits differently from Python's `csv` module.

## Run it

```sh
pip install -r requirements-engines.txt
cargo build --release --manifest-path engines/rust/Cargo.toml
dotnet build engines/csharp -c Release \
    -o engines/csharp/bin/Release/net10.0

python bench/run.py 100000 1000000 10000000 --repeat 3
```

`bench/generate.py` writes the test files. About 3% of rows break
one rule: bad emails, out-of-range ages, impossible or 7-digit dates,
wrong flags, duplicate ids, short and long rows, overlong or non-ASCII
text. Valid rows include quoted delimiters, NULLs and Unicode names.
Raw results are in `results.json`.

To run one engine on your own file:

```sh
python -m csv_contract.engines duckdb contract.json data.csv out/
engines/rust/target/release/csv-contract contract.json data.csv out/
```
