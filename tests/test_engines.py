"""Every engine must produce exactly the same valid and error rows."""

import csv
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from csv_contract import engines
from csv_contract.contract import load_contract
from csv_contract.engines.common import dialect

ROOT = Path(__file__).resolve().parent.parent
RUST = ROOT / "engines/rust/target/release/csv-contract"
CSHARP = ROOT / "engines/csharp/bin/Release/net10.0/CsvContract"

CASES = [
    ("contracts/customers.json", "samples/customers.csv"),
    ("contracts/customers.json", "samples/customers-clean.csv"),
    ("contracts/orders.json", "samples/orders.csv"),
    ("tests/data/edge.json", "tests/data/edge.csv"),
    ("tests/data/edge.json", "tests/data/edge-multiline.csv"),
    ("contracts/products.json", "samples/products.csv"),
    ("tests/data/arrays.json", "tests/data/arrays.csv"),
]


def available():
    names = ["python", "stream"]
    for mod in ("polars", "duckdb"):
        try:
            __import__(mod)
            names.append(mod)
        except ImportError:
            pass
    if RUST.exists():
        names.append("rust")
    if CSHARP.exists():
        names.append("csharp")
    return names


def run_engine(name, contract, data, out):
    if name in ("rust", "csharp"):
        exe = RUST if name == "rust" else CSHARP
        r = subprocess.run([str(exe), contract, data, str(out)],
                           capture_output=True, text=True, check=True)
        return json.loads(r.stdout)
    return engines.get(name)(contract, data, out)


def read(path, cfg):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f, **dialect(cfg)))


class Parity(unittest.TestCase):
    def test_all_engines_agree(self):
        names = available()
        for contract, data in CASES:
            contract, data = str(ROOT / contract), str(ROOT / data)
            cfg = load_contract(Path(contract).read_text("utf-8"))["file"]
            base = None
            for name in names:
                with self.subTest(engine=name, file=Path(data).name):
                    out = Path(tempfile.mkdtemp())
                    try:
                        counts = run_engine(name, contract, data, out)
                        got = (counts, read(out / "valid.csv", cfg),
                               read(out / "errors.csv", cfg))
                    finally:
                        shutil.rmtree(out)
                    if base is None:
                        base = got
                    else:
                        self.assertEqual(got[0], base[0])
                        self.assertEqual(got[1], base[1])
                        self.assertEqual(got[2], base[2])


if __name__ == "__main__":
    unittest.main()
