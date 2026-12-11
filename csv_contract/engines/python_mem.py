"""The GUI pipeline (csv_contract.pipeline.run) as a batch engine.

It reads the whole file and keeps every row and a per-cell trace in
memory, which is what makes the GUI's row trace possible."""

from pathlib import Path

from ..pipeline import run


def validate_file(contract_path, csv_path, out_dir):
    raw = Path(csv_path).read_bytes()
    result = run(Path(contract_path).read_text("utf-8"), raw,
                 Path(csv_path).name)
    if result["status"] == "failed":
        bad = next(s for s in result["stages"] if s["status"] == "failed")
        from .common import FileError
        raise FileError(f"{bad['name']}: {bad['detail']}")
    out = Path(out_dir)
    (out / "valid.csv").write_text(result["valid_csv"], "utf-8", newline="")
    (out / "errors.csv").write_text(result["errors_csv"], "utf-8", newline="")
    s = result["summary"]
    return {"rows": s["rows"], "valid": s["valid"], "errors": s["errors"]}
