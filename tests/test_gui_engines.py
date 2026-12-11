"""The GUI's engine picker: every available engine routes like Python."""

import json
import unittest
from pathlib import Path

from csv_contract.gui_engines import available, compare, run_engine

ROOT = Path(__file__).resolve().parent.parent
INDEX = json.loads((ROOT / "samples" / "index.json").read_text("utf-8"))
ENGINES = [e["id"] for e in available() if e["available"] and e["id"] != "python"]


def sample(item):
    return ((ROOT / "contracts" / item["contract"]).read_text("utf-8"),
            (ROOT / "samples" / item["csv"]).read_bytes())


class GuiEngineTests(unittest.TestCase):
    def test_stream_is_always_available(self):
        self.assertIn("stream", ENGINES)

    def test_every_engine_matches_reference_on_every_sample(self):
        for item in INDEX:
            contract, data = sample(item)
            ref = run_engine("python", contract, data, item["csv"])
            for engine in ENGINES:
                for payload in (data, data.decode("utf-8")):
                    with self.subTest(sample=item["id"], engine=engine,
                                      kind=type(payload).__name__):
                        res = run_engine(engine, contract, payload, item["csv"])
                        self.assertEqual(res["status"], ref["status"])
                        self.assertEqual(res["valid_rows"], ref["valid_rows"])
                        self.assertEqual(
                            [(e["line"], e["errors"]) for e in res["error_rows"]],
                            [(e["line"], e["errors"]) for e in ref["error_rows"]])
                        if ref["status"] != "failed":
                            self.assertTrue(res["engine"]["matches_reference"])

    def test_engine_stages_and_progress(self):
        contract, data = sample(INDEX[0])
        events = []
        res = run_engine("stream", contract, data, "c.csv", events.append)
        names = [s["name"] for s in res["stages"]]
        self.assertEqual(names, ["contract", "decode", "parse", "header",
                                 "rows", "route"])
        self.assertIn({"type": "rows", "rows": 8, "valid": 2, "errors": 6},
                      events)

    def test_bad_contract_stops_before_the_engine(self):
        res = run_engine("stream", '{"oops": 1}', "a\n1\n", "x.csv")
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res["engine"]["ran"])

    def test_compare_lists_every_engine(self):
        contract, data = sample(INDEX[0])
        rows = compare(contract, data, "c.csv")
        self.assertEqual([r["id"] for r in rows],
                         ["python", "stream", "polars", "duckdb", "rust", "csharp"])
        for r in rows:
            if r["available"]:
                self.assertTrue(r["matches_reference"], r)

    def test_unknown_engine(self):
        with self.assertRaises(ValueError):
            run_engine("cobol", "{}", "", "x.csv")


if __name__ == "__main__":
    unittest.main()
