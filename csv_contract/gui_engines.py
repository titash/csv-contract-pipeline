"""Run the GUI's input through any engine, not just the in-memory one.

The GUI server uses this. The shared checks (contract, decode, parse,
header) run first, in Python, so a broken contract or header stops the
run the same way whichever engine you picked. Then the chosen engine
runs as its own process on a temporary copy of the file, exactly as
the benchmark runs it. Its valid.csv and errors.csv are read back and
compared with the Python reference, so the GUI can show that every
engine routes the same rows for the same reasons.

Not used by the browser-only (Pyodide) build: it has only Python.
"""

import csv
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .pipeline import _Stages, run

ROOT = Path(__file__).resolve().parent.parent

LABELS = {
    "python": "Python, in memory",
    "stream": "Python, streaming",
    "polars": "Polars",
    "duckdb": "DuckDB",
    "rust": "Rust",
    "csharp": "C# (.NET)",
}
RUST_BIN = os.environ.get(
    "CSV_RUST_BIN", str(ROOT / "engines/rust/target/release/csv-contract"))
CSHARP_BIN = os.environ.get(
    "CSV_CSHARP_BIN", str(ROOT / "engines/csharp/bin/Release/net10.0/CsvContract"))
TIMEOUT = 120  # seconds per engine run
PRECHECKS = ("contract", "decode", "parse", "header")


def _command(name):
    """The command line for an engine, or None and why it is missing."""
    if name in ("stream", "polars", "duckdb"):
        module = {"polars": "polars", "duckdb": "duckdb"}.get(name)
        if module and importlib.util.find_spec(module) is None:
            return None, f"pip install {module}"
        return [sys.executable, "-m", "csv_contract.engines", name], None
    binary = {"rust": RUST_BIN, "csharp": CSHARP_BIN}.get(name)
    if binary is None:
        return None, "unknown engine"
    if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
        build = ("cargo build --release in engines/rust" if name == "rust"
                 else "dotnet build engines/csharp -c Release")
        return None, f"not built ({build})"
    return [binary], None


def available():
    """Every engine, with whether this server can run it."""
    out = [{"id": "python", "label": LABELS["python"], "available": True,
            "note": "live progress and a per-cell trace"}]
    for name in ("stream", "polars", "duckdb", "rust", "csharp"):
        cmd, why = _command(name)
        out.append({"id": name, "label": LABELS[name],
                    "available": cmd is not None, "note": why or ""})
    return out


def _run_process(cmd, cwd):
    """Run cmd, return (returncode, stdout, stderr, seconds, peak_mb)."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        t = time.perf_counter()
        proc = subprocess.Popen(cmd, stdout=out, stderr=err, cwd=cwd)
        peak_mb = None
        if hasattr(os, "wait4"):
            deadline = time.monotonic() + TIMEOUT
            while True:
                pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
                if pid:
                    break
                if time.monotonic() > deadline:
                    proc.kill()
                    pid, status, usage = os.wait4(proc.pid, 0)
                    break
                time.sleep(0.002)
            proc.returncode = os.waitstatus_to_exitcode(status)
            # ru_maxrss is KiB on Linux, bytes on macOS
            scale = 1 if sys.platform == "darwin" else 1024
            peak_mb = round(usage.ru_maxrss * scale / 1e6, 1)
        else:
            try:
                proc.wait(TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        seconds = time.perf_counter() - t
        out.seek(0)
        err.seek(0)
        return (proc.returncode, out.read().decode("utf-8", "replace"),
                err.read().decode("utf-8", "replace"), seconds, peak_mb)


def _read_outputs(out_dir, cfg):
    """Read an engine's valid.csv and errors.csv back into GUI rows."""
    d = dict(delimiter=cfg.get("delimiter", ","),
             quotechar=cfg.get("text_qualifier") or '"',
             escapechar=cfg.get("escape_char"),
             doublequote=cfg.get("escape_char") is None)
    sep = " ; " if d["delimiter"] == "|" else " | "
    valid_text = (out_dir / "valid.csv").read_text("utf-8")
    errors_text = (out_dir / "errors.csv").read_text("utf-8")
    valid = list(csv.reader(io.StringIO(valid_text, newline=""), **d))[1:]
    errors = []
    for rec in list(csv.reader(io.StringIO(errors_text, newline=""), **d))[1:]:
        if not rec:
            continue
        errors.append({"line": int(rec[0]), "row": rec[1:-1],
                       "errors": rec[-1].split(sep) if rec[-1] else []})
    return valid, errors, valid_text, errors_text


def _same(ref, valid, errors):
    """Compare an engine's routing with the Python reference."""
    if ref["valid_rows"] != valid:
        return False, (f"valid rows differ: reference {len(ref['valid_rows'])},"
                       f" engine {len(valid)}")
    ref_err = [(e["line"], e["errors"]) for e in ref["error_rows"]]
    got = [(e["line"], e["errors"]) for e in errors]
    if ref_err != got:
        for a, b in zip(ref_err + [None] * len(got), got + [None] * len(ref_err)):
            if a != b:
                return False, f"first difference: reference {a}, engine {b}"
    return True, "same rows, lines and reasons as the Python reference"


def run_engine(engine, contract_text, data, source="input.csv", progress=None):
    """Like pipeline.run, but the row checks are done by `engine`."""
    if engine in (None, "", "python"):
        return run(contract_text, data, source=source, progress=progress)
    cmd, why = _command(engine)
    if cmd is None:
        raise ValueError(f"engine {engine!r} is not available: {why}")

    emit = progress or (lambda event: None)

    # 1. The shared checks, from the reference pipeline. Their stage
    #    events go to the GUI; the reference's own row checks don't.
    def pre(event):
        if event.get("type") == "stage" and event.get("name") in PRECHECKS:
            emit(event)

    ref = run(contract_text, data, source=source, progress=pre)
    done = {s["name"] for s in ref["stages"]}
    if "rows" not in done:  # stopped by contract, decode or header
        ref["engine"] = {"id": engine, "label": LABELS[engine], "ran": False,
                         "note": "stopped by the shared checks before "
                                 "the engine ran"}
        return ref

    result = dict(ref)
    result["stages"] = [s for s in ref["stages"] if s["name"] in PRECHECKS]
    stages = _Stages(emit)
    stages.items = result["stages"]
    contract = json.loads(contract_text)
    cfg = contract["file"]

    with tempfile.TemporaryDirectory(prefix="csv-engine-") as tmp:
        tmp = Path(tmp)
        csv_path = tmp / (Path(source).stem + ".csv")
        if isinstance(data, bytes):
            csv_path.write_bytes(data)
        else:
            # Editor text is already decoded: hand it over as UTF-8.
            csv_path.write_text(data, encoding="utf-8", newline="")
            contract = dict(contract, file=dict(cfg, encoding="utf-8"))
        contract_path = tmp / "contract.json"
        contract_path.write_text(json.dumps(contract), encoding="utf-8")
        out_dir = tmp / "out"
        out_dir.mkdir()

        # 2. rows: the engine, as its own process
        t = stages.start("rows")
        rc, out, err, sec, peak = _run_process(
            [*cmd, str(contract_path), str(csv_path), str(out_dir)], ROOT)
        info = {"id": engine, "label": LABELS[engine], "ran": True,
                "seconds": round(sec, 4), "peak_mb": peak, "exit_code": rc}
        result["engine"] = info
        if rc != 0 or not (out_dir / "valid.csv").exists():
            lines = [ln for ln in (err or out).strip().splitlines() if ln.strip()]
            info["error"] = lines[-1] if lines else f"exit code {rc}"
            stages.add("rows", "failed",
                       [f"{LABELS[engine]} failed: {info['error']}"], t)
            result.update(status="failed", valid_rows=[], error_rows=[],
                          valid_csv="", errors_csv="")
            return result
        valid, errors, valid_text, errors_text = _read_outputs(out_dir, cfg)

    s = {"rows": len(valid) + len(errors), "valid": len(valid),
         "errors": len(errors)}
    s["error_rate"] = round(s["errors"] / s["rows"], 4) if s["rows"] else 0.0
    same, why = _same(ref, valid, errors)
    s["reasons"] = ref["summary"]["reasons"] if same else {}
    info.update(matches_reference=same, comparison=why)
    emit({"type": "rows", **{k: s[k] for k in ("rows", "valid", "errors")}})
    stages.add("rows", "ok" if not s["errors"] else "warning",
               [f"{LABELS[engine]}: {s['rows']} rows checked, {s['valid']} "
                f"valid, {s['errors']} rejected",
                f"process took {sec * 1000:.0f} ms"
                + (f", peak memory {peak} MB" if peak else "")], t)

    # 3. route: the engine already wrote both files
    t = stages.start("route")
    stages.add("route", "ok" if same else "warning",
               [f"{s['valid']} row(s) -> valid.csv",
                f"{s['errors']} row(s) -> errors.csv",
                ("matches" if same else "DIFFERS FROM") + " the Python "
                "reference" + ("" if same else f": {why}")], t)

    result.update(summary=s, valid_rows=valid, error_rows=errors,
                  valid_csv=valid_text, errors_csv=errors_text,
                  status="passed" if not s["errors"] else "passed_with_errors")
    return result


def compare(contract_text, data, source="input.csv"):
    """Run every available engine on the same input, for a side by side."""
    rows = []
    for item in available():
        if not item["available"]:
            rows.append({"id": item["id"], "label": item["label"],
                         "available": False, "note": item["note"]})
            continue
        t = time.perf_counter()
        res = run_engine(item["id"], contract_text, data, source)
        eng = res.get("engine", {})
        row = {"id": item["id"], "label": item["label"], "available": True,
               "status": res["status"], **res["summary"]}
        row.pop("reasons", None)
        row.pop("error_rate", None)
        if item["id"] == "python":
            row.update(seconds=round(time.perf_counter() - t, 4),
                       peak_mb=None, matches_reference=True,
                       note="the reference (runs inside the GUI server)")
        else:
            row.update(seconds=eng.get("seconds"), peak_mb=eng.get("peak_mb"),
                       matches_reference=eng.get("matches_reference"),
                       note=eng.get("error") or eng.get("note")
                       or eng.get("comparison", ""))
        if res["status"] == "failed" and not eng.get("error"):
            failed = [st for st in res["stages"] if st["status"] == "failed"]
            if failed:
                row["note"] = f"{failed[0]['name']} stage failed"
        rows.append(row)
    return rows


__all__ = ["available", "run_engine", "compare", "LABELS"]
