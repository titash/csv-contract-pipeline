"""Batch engines: validate a whole file and write valid/errors CSVs.

All engines implement the same contract rules and produce the same
rows in <out>/valid.csv and <out>/errors.csv. They differ in how they
get there:

    python   csv_contract.pipeline.run: in memory, with a per-cell trace
             (what the GUI uses)
    stream   pure Python, one row at a time, flat memory
    polars   vectorised expressions in Polars
    duckdb   one SQL query in DuckDB

The Rust and C# engines live in engines/rust and engines/csharp.
"""

ENGINES = ("python", "stream", "polars", "duckdb")


def get(name):
    if name == "python":
        from .python_mem import validate_file
    elif name == "stream":
        from .stream import validate_file
    elif name == "polars":
        from .polars_engine import validate_file
    elif name == "duckdb":
        from .duckdb_engine import validate_file
    else:
        raise ValueError(f"unknown engine {name!r}")
    return validate_file
