"""Benchmark every engine on generated customer files.

    python bench/run.py                    # 100k and 1M rows
    python bench/run.py 100000 1000000 10000000 --repeat 3

Each run is a fresh process. Wall time includes start-up, reading,
validating and writing both output files. Peak memory is the process's
maximum resident set size. Results go to bench/results.json and a
Markdown table is printed.
"""

import argparse
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bench.generate import generate  # noqa: E402

CONTRACT = ROOT / "contracts" / "customers.json"
PY = [sys.executable, "-m", "csv_contract.engines"]
ENGINES = {
    "python": PY + ["python"],
    "stream": PY + ["stream"],
    "polars": PY + ["polars"],
    "duckdb": PY + ["duckdb"],
    "rust": [str(ROOT / "engines/rust/target/release/csv-contract")],
    "csharp": [str(ROOT / "engines/csharp/bin/Release/net10.0/CsvContract")],
}
LABELS = {
    "python": "Python, in memory (GUI pipeline)",
    "stream": "Python, streaming",
    "polars": "Polars",
    "duckdb": "DuckDB",
    "rust": "Rust (csv crate)",
    "csharp": "C# (.NET 10)",
}
# The in-memory pipeline keeps every row and a trace: skip it on huge files.
MAX_ROWS = {"python": 2_000_000}


def measure(cmd, out):
    """Run cmd in a child that reports its own peak RSS."""
    wrapper = (
        "import resource, subprocess, sys, time, json\n"
        "t = time.perf_counter()\n"
        "r = subprocess.run(sys.argv[1:], capture_output=True, text=True)\n"
        "dt = time.perf_counter() - t\n"
        "rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss\n"
        "print(json.dumps({'rc': r.returncode, 'sec': dt, 'rss_kb': rss,"
        " 'out': r.stdout[-500:], 'err': r.stderr[-2000:]}))\n"
    )
    r = subprocess.run([sys.executable, "-c", wrapper, *cmd, str(out)],
                       capture_output=True, text=True, cwd=ROOT)
    return json.loads(r.stdout)


def human(n):
    return f"{n // 1_000_000}M" if n >= 1_000_000 else f"{n // 1000}k"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sizes", nargs="*", type=int, default=[100_000, 1_000_000])
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--engines", default=",".join(ENGINES))
    ap.add_argument("--data", default=str(ROOT / "bench" / "data"))
    args = ap.parse_args()
    names = args.engines.split(",")

    results = []
    for n in args.sizes:
        data = Path(args.data) / f"customers_{human(n)}.csv"
        if not data.exists():
            print(f"generating {data} ...", file=sys.stderr)
            generate(n, data)
        size_mb = data.stat().st_size / 1e6
        counts = None
        for name in names:
            if n > MAX_ROWS.get(name, n):
                results.append({"rows": n, "engine": name, "skipped": True})
                continue
            runs = []
            for _ in range(args.repeat if n < 10_000_000 else 1):
                with tempfile.TemporaryDirectory() as out:
                    m = measure(ENGINES[name] + [str(CONTRACT), str(data)], out)
                if m["rc"] != 0:
                    print(f"{name} failed: {m['err']}", file=sys.stderr)
                    break
                runs.append(m)
            if not runs:
                continue
            best = min(runs, key=lambda m: m["sec"])
            got = json.loads(best["out"].strip().splitlines()[-1])
            counts = counts or got
            assert got == counts, f"{name} counts differ: {got} vs {counts}"
            results.append({"rows": n, "engine": name, "mb": round(size_mb, 1),
                            "sec": round(best["sec"], 2),
                            "peak_mb": round(best["rss_kb"] / 1024),
                            "rows_per_sec": round(n / best["sec"]),
                            "counts": got})
            print(f"{human(n):>4} {name:<8} {best['sec']:7.2f}s "
                  f"{best['rss_kb'] / 1024:7.0f} MB", file=sys.stderr)

    meta = {"cpu": platform.processor() or platform.machine(),
            "cores": os.cpu_count(), "python": platform.python_version()}
    out = ROOT / "bench" / "results.json"
    out.write_text(json.dumps({"meta": meta, "results": results}, indent=2))
    print(table(results))


def table(results):
    sizes = sorted({r["rows"] for r in results})
    head = "| Engine | " + " | ".join(f"{human(s)} rows" for s in sizes) + " |"
    lines = [head, "|---|" + "---|" * len(sizes)]
    for name in ENGINES:
        cells = []
        for s in sizes:
            r = next((x for x in results if x["rows"] == s and x["engine"] == name), None)
            if r is None:
                cells.append("–")
            elif r.get("skipped"):
                cells.append("not run")
            else:
                cells.append(f"{r['sec']:.2f} s · {r['peak_mb']} MB")
        if any(c != "–" for c in cells):
            lines.append(f"| {LABELS[name]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
