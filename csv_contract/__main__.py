"""Command line: python -m csv_contract CONTRACT CSV [--out DIR]"""

import argparse
import sys
from pathlib import Path

from .pipeline import publish, run


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="python -m csv_contract",
        description="Validate a CSV file against a JSON contract.")
    ap.add_argument("contract", help="path to the JSON contract")
    ap.add_argument("csv", help="path to the CSV file")
    ap.add_argument("--out", default="out",
                    help="output folder (default: out)")
    ap.add_argument("--load", action="store_true",
                    help="load valid rows into the contract's destination")
    ap.add_argument("--db-url", help="database URL (overrides the contract)")
    args = ap.parse_args(argv)

    raw = Path(args.csv).read_bytes()
    contract = Path(args.contract).read_text(encoding="utf-8")
    result = run(contract, raw, source=Path(args.csv).name)

    for st in result["stages"]:
        print(f"[{st['status']:>8}] {st['name']}")
        for line in st["detail"]:
            print(f"           {line}")
    written = publish(result, args.out, raw)
    s = result["summary"]
    if result["status"] == "failed":
        print(f"\nFAILED, nothing loaded. Manifest: {written['manifest']}")
        return 2
    print(f"\n{s['valid']} valid rows -> {written['valid']}")
    if "quarantine" in written:
        print(f"{s['errors']} error rows -> {written['quarantine']}")
    if args.load:
        from .contract import load_contract
        from .destination import load, read_errors, read_valid
        c = load_contract(contract)
        if "destination" not in c:
            print("--load: the contract has no destination section")
            return 2
        cfg = c["file"]
        errors = (read_errors(written["quarantine"], cfg)
                  if "quarantine" in written else ())
        done = load(c, read_valid(written["valid"], cfg), errors,
                    run_id=result["run_id"], url=args.db_url)
        print(f"loaded {done['loaded']} rows into {done['table']} "
              f"({done['dialect']}, {done['mode']})"
              + (f", {done['errors_loaded']} rejected rows into the errors table"
                 if done["errors_loaded"] else ""))
        if done.get("child_tables"):
            print(f"loaded {done['items_loaded']} array items into "
                  + ", ".join(done["child_tables"]))
    return 0 if not s["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
