"""Run a CSV file through a contract, stage by stage.

    contract -> decode -> parse -> header -> rows -> route

Each stage records what it did, so the GUI and the CLI can show the
logic and not just the result. Rows that pass go to the valid output.
Rows that fail go to the errors output with their line number and every
reason they were rejected. Nothing is silently dropped.
"""

import csv
import io
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .contract import ContractError, load_contract
from .validator import check_value

TRACE_LIMIT = 2000  # rows of per-cell trace kept for the GUI


class _Stages:
    def __init__(self, progress=None):
        self.items = []
        self.progress = progress or (lambda event: None)

    def start(self, name):
        self.progress({"type": "stage", "name": name, "status": "running"})
        return time.perf_counter()

    def add(self, name, status, detail, started):
        ms = round((time.perf_counter() - started) * 1000, 2)
        item = {"name": name, "status": status, "detail": detail, "ms": ms}
        self.items.append(item)
        self.progress({"type": "stage", **item})
        return status != "failed"


def _dialect(cfg):
    return dict(
        delimiter=cfg.get("delimiter", ","),
        quotechar=cfg.get("text_qualifier") or '"',
        escapechar=cfg.get("escape_char"),
        doublequote=cfg.get("escape_char") is None,
        lineterminator=cfg.get("line_terminator", "\n"),
    )


def run(contract_text, data, source="input.csv", progress=None):
    """Validate `data` (bytes or str) against the contract JSON text.

    Bytes are decoded with the contract's encoding. A str is taken as
    already decoded (for example text typed into the GUI editor).

    progress, if given, is called with small dicts as the run goes:
    {"type": "stage", "name", "status", ...} when a stage starts or ends,
    and {"type": "rows", "rows", "valid", "errors"} while rows are checked.
    """
    stages = _Stages(progress)
    result = {
        "run_id": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-" + uuid.uuid4().hex[:6],
        "source": source,
        "status": "failed",
        "stages": stages.items,
        "columns": [],
        "valid_rows": [],
        "error_rows": [],
        "trace": [],
        "summary": {"rows": 0, "valid": 0, "errors": 0, "error_rate": 0.0},
        "valid_csv": "",
        "errors_csv": "",
    }

    # 1. contract: is the contract itself usable?
    t = stages.start("contract")
    try:
        contract = load_contract(contract_text)
    except ContractError as exc:
        stages.add("contract", "failed", exc.problems, t)
        return result
    cfg, columns = contract["file"], contract["columns"]
    names = [c["name"] for c in columns]
    result["columns"] = names
    result["contract"] = {"name": contract["contract"],
                          "version": contract["version"]}
    if "destination" in contract:
        from .destination import plan
        result["destination"] = plan(contract)
    stages.add("contract", "ok",
               [f"{contract['contract']} v{contract['version']}, "
                f"{len(columns)} columns"], t)

    # 2. decode: bytes -> text with the contract's encoding
    t = stages.start("decode")
    encoding = cfg.get("encoding", "utf-8")
    if isinstance(data, bytes):
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError) as exc:
            stages.add("decode", "failed",
                       [f"cannot decode as {encoding}: {exc}"], t)
            return result
        if text.startswith("﻿"):
            text = text[1:]
        stages.add("decode", "ok",
                   [f"{len(data)} bytes decoded as {encoding}"], t)
    else:
        text = data
        stages.add("decode", "ok",
                   ["editor text, already decoded",
                    f"({encoding} applies to uploaded files)"], t)

    # 3. parse: split into records with the contract's dialect
    t = stages.start("parse")
    dialect = _dialect(cfg)
    reader = csv.reader(io.StringIO(text, newline=""), **dialect)
    skip = cfg.get("skip_rows", 0)
    for _ in range(skip):
        next(reader, None)
    shown = repr(dialect["delimiter"])
    stages.add("parse", "ok",
               [f"delimiter {shown}, qualifier {dialect['quotechar']!r}, "
                f"skipped {skip} row(s)"], t)

    # 4. header: must match the contract's column names, in order
    t = stages.start("header")
    if cfg.get("has_header", True):
        header = next(reader, [])
        if header != names:
            missing = [n for n in names if n not in header]
            extra = [h for h in header if h not in names]
            detail = [f"expected {names}", f"got {header}"]
            if missing:
                detail.append(f"missing: {missing}")
            if extra:
                detail.append(f"unexpected: {extra}")
            if not missing and not extra:
                detail.append("same columns, different order")
            stages.add("header", "failed", detail, t)
            return result
        stages.add("header", "ok", ["header matches the contract"], t)
    else:
        stages.add("header", "skipped", ["file has no header row"], t)

    # 5. rows: field count, then every column, then uniqueness
    t = stages.start("rows")
    seen = {c["name"]: {} for c in columns if c.get("unique")}
    reasons = {}
    tick = time.perf_counter()

    def report():
        stages.progress({"type": "rows", "rows": result["summary"]["rows"],
                         "valid": len(result["valid_rows"]),
                         "errors": len(result["error_rows"])})

    for row in reader:
        if time.perf_counter() - tick > 0.05:
            report()
            tick = time.perf_counter()
        line = reader.line_num
        if not row:
            continue  # blank line
        result["summary"]["rows"] += 1
        cells, errors = [], []
        if len(row) != len(columns):
            errors.append(f"expected {len(columns)} fields, got {len(row)}")
            reasons["field count"] = reasons.get("field count", 0) + 1
        else:
            for raw, col in zip(row, columns):
                error, steps = check_value(raw, col, cfg)
                cells.append({"column": col["name"], "raw": raw,
                              "error": error, "steps": steps})
                if error:
                    errors.append(error)
                    check = steps[-1]["check"]
                    key = f"{col['name']}: {check}"
                    reasons[key] = reasons.get(key, 0) + 1
            if not errors:
                for cell in cells:
                    if cell["column"] not in seen:
                        continue
                    first = seen[cell["column"]].get(cell["raw"])
                    ok = first is None
                    cell["steps"].append({
                        "check": "unique", "ok": ok,
                        "detail": "must be unique" if ok
                        else f"already seen on line {first}"})
                    if ok:
                        seen[cell["column"]][cell["raw"]] = line
                    else:
                        msg = (f"{cell['column']}: duplicate value "
                               f"'{cell['raw']}' (first on line {first})")
                        cell["error"] = msg
                        errors.append(msg)
                        key = f"{cell['column']}: unique"
                        reasons[key] = reasons.get(key, 0) + 1
        if errors:
            result["error_rows"].append(
                {"line": line, "row": row, "errors": errors})
        else:
            result["valid_rows"].append(row)
        if len(result["trace"]) < TRACE_LIMIT:
            result["trace"].append({
                "line": line, "row": row, "valid": not errors,
                "errors": errors, "cells": cells})

    report()
    s = result["summary"]
    s["valid"], s["errors"] = len(result["valid_rows"]), len(result["error_rows"])
    s["error_rate"] = round(s["errors"] / s["rows"], 4) if s["rows"] else 0.0
    s["reasons"] = dict(sorted(reasons.items(), key=lambda kv: -kv[1]))
    stages.add("rows", "ok" if not s["errors"] else "warning",
               [f"{s['rows']} rows checked: {s['valid']} valid, "
                f"{s['errors']} rejected"], t)

    # 6. route: valid rows and error rows to their own CSV outputs
    t = stages.start("route")
    ok_buf, err_buf = io.StringIO(), io.StringIO()
    ok, bad = csv.writer(ok_buf, **dialect), csv.writer(err_buf, **dialect)
    ok.writerow(names)
    bad.writerow(["line_number", *names, "errors"])
    for row in result["valid_rows"]:
        ok.writerow(row)
    joiner = " ; " if dialect["delimiter"] == "|" else " | "
    for err in result["error_rows"]:
        bad.writerow([err["line"], *err["row"], joiner.join(err["errors"])])
    result["valid_csv"], result["errors_csv"] = ok_buf.getvalue(), err_buf.getvalue()
    stages.add("route", "ok",
               [f"{s['valid']} row(s) -> valid output",
                f"{s['errors']} row(s) -> errors output (quarantine)"], t)

    result["status"] = "passed" if not s["errors"] else "passed_with_errors"
    return result


def publish(result, out_dir, raw=None):
    """Write a run to a landing / valid / quarantine folder layout.

        out/landing/<run_id>/<source>          the file as received
        out/valid/<run_id>/<stem>.valid.csv    rows ready to load
        out/quarantine/<run_id>/<stem>.errors.csv
        out/runs/<run_id>.json                 manifest: stages and counts
    """
    out = Path(out_dir)
    run_id, src = result["run_id"], Path(result["source"])
    written = {}
    if raw is not None:
        p = out / "landing" / run_id / src.name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
        written["landing"] = str(p)
    if result["status"] != "failed":
        p = out / "valid" / run_id / f"{src.stem}.valid.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(result["valid_csv"], encoding="utf-8", newline="")
        written["valid"] = str(p)
        if result["error_rows"]:
            p = out / "quarantine" / run_id / f"{src.stem}.errors.csv"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(result["errors_csv"], encoding="utf-8", newline="")
            written["quarantine"] = str(p)
    manifest = {k: result[k] for k in
                ("run_id", "source", "status", "stages", "summary")}
    manifest["contract"] = result.get("contract")
    manifest["outputs"] = written
    p = out / "runs" / f"{run_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    written["manifest"] = str(p)
    return written
