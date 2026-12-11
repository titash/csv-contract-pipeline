"""Pure Python, one row at a time. Memory stays flat, except for the
values of `unique` columns, which have to be remembered."""

import csv
from pathlib import Path

from ..validator import check_value
from .common import dialect, joiner, prepare


def validate_file(contract_path, csv_path, out_dir):
    contract, path, first_line = prepare(contract_path, csv_path, out_dir)
    cfg, columns = contract["file"], contract["columns"]
    names = [c["name"] for c in columns]
    d, sep, n = dialect(cfg), joiner(cfg), len(columns)
    out = Path(out_dir)
    uniq = [(i, {}) for i, c in enumerate(columns) if c.get("unique")]
    counts = {"rows": 0, "valid": 0, "errors": 0}

    with open(path, encoding="utf-8", newline="") as fin, \
         open(out / "valid.csv", "w", encoding="utf-8", newline="") as fok, \
         open(out / "errors.csv", "w", encoding="utf-8", newline="") as ferr:
        reader = csv.reader(fin, **d)
        ok, bad = csv.writer(fok, **d), csv.writer(ferr, **d)
        while reader.line_num < first_line - 1:
            next(reader)
        ok.writerow(names)
        bad.writerow(["line_number", *names, "errors"])
        for row in reader:
            if not row:
                continue
            counts["rows"] += 1
            line = reader.line_num
            if len(row) != n:
                errors = [f"expected {n} fields, got {len(row)}"]
            else:
                errors = []
                for raw, col in zip(row, columns):
                    e = check_value(raw, col, cfg)[0]
                    if e:
                        errors.append(e)
                if not errors:
                    for i, seen in uniq:
                        first = seen.get(row[i])
                        if first is None:
                            seen[row[i]] = line
                        else:
                            errors.append(
                                f"{names[i]}: duplicate value '{row[i]}' "
                                f"(first on line {first})")
            if errors:
                bad.writerow([line, *row, sep.join(errors)])
                counts["errors"] += 1
            else:
                ok.writerow(row)
                counts["valid"] += 1
    return counts
