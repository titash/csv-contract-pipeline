import json
import tempfile
import unittest
from pathlib import Path

from csv_contract import check_contract, check_value, publish, run

ROOT = Path(__file__).resolve().parent.parent
CUSTOMERS = (ROOT / "contracts" / "customers.json").read_text("utf-8")


def sample(name):
    return (ROOT / "samples" / name).read_bytes()


def stage(result, name):
    return next(s for s in result["stages"] if s["name"] == name)


class BlogExample(unittest.TestCase):
    """The pipeline gives the same answer as the blog post."""

    def setUp(self):
        self.r = run(CUSTOMERS, sample("customers.csv"), "customers.csv")

    def test_counts(self):
        self.assertEqual(self.r["status"], "passed_with_errors")
        self.assertEqual(self.r["summary"]["valid"], 2)
        self.assertEqual(self.r["summary"]["errors"], 6)

    def test_error_lines_and_reasons(self):
        errs = {e["line"]: e["errors"] for e in self.r["error_rows"]}
        self.assertEqual(sorted(errs), [3, 4, 6, 7, 8, 9])
        self.assertIn("pattern", errs[3][0])
        self.assertEqual(errs[4], ["age: -4 is below the minimum 0"])
        self.assertEqual(len(errs[6]), 2)  # bad decimal AND impossible date
        self.assertTrue(errs[7][0].startswith("customer_id: duplicate"))
        self.assertEqual(errs[9], ["expected 7 fields, got 6"])

    def test_quoted_delimiter_is_valid(self):
        names = [row[1] for row in self.r["valid_rows"]]
        self.assertIn("Dana; Jr.", names)

    def test_error_csv_has_line_and_reasons(self):
        lines = self.r["errors_csv"].splitlines()
        self.assertTrue(lines[0].startswith("line_number;customer_id"))
        self.assertTrue(lines[0].endswith(";errors"))
        self.assertEqual(len(lines), 7)


class Stages(unittest.TestCase):
    def test_contract_typo_stops_before_reading_data(self):
        bad = CUSTOMERS.replace('"type": "nvarchar"', '"tpye": "nvarchar"')
        r = run(bad, sample("customers.csv"))
        self.assertEqual(r["status"], "failed")
        self.assertEqual([s["name"] for s in r["stages"]], ["contract"])
        self.assertIn("unknown key 'tpye'", " ".join(stage(r, "contract")["detail"]))

    def test_header_drift_fails_the_file(self):
        r = run(CUSTOMERS, sample("customers-header-drift.csv"))
        self.assertEqual(r["status"], "failed")
        self.assertIn("missing: ['email']", stage(r, "header")["detail"])
        self.assertEqual(r["valid_rows"], [])

    def test_clean_file_passes(self):
        r = run(CUSTOMERS, sample("customers-clean.csv"))
        self.assertEqual(r["status"], "passed")
        self.assertEqual(r["summary"]["errors"], 0)

    def test_wrong_encoding_fails_decode(self):
        data = sample("customers.csv").decode("utf-8").encode("cp1252")
        r = run(CUSTOMERS, data)
        self.assertEqual(stage(r, "decode")["status"], "failed")

    def test_cp1252_contract_reads_cp1252_bytes(self):
        c = json.loads(CUSTOMERS)
        c["file"]["encoding"] = "cp1252"
        data = sample("customers-clean.csv").decode("utf-8").encode("cp1252")
        r = run(json.dumps(c), data)
        self.assertEqual(r["status"], "passed")
        self.assertIn("Björn", [row[1] for row in r["valid_rows"]])

    def test_orders_dialect(self):
        r = run((ROOT / "contracts" / "orders.json").read_text("utf-8"),
                sample("orders.csv"))
        self.assertEqual(stage(r, "parse")["status"], "ok")
        self.assertEqual(r["summary"]["valid"], 1)
        errs = {e["line"]: e["errors"] for e in r["error_rows"]}
        self.assertEqual(len(errs[7]), 3)  # precision, pattern, min
        self.assertIn("smallint range", errs[8][0])


class Values(unittest.TestCase):
    cfg = {"null_values": ["", "NULL"], "decimal_separator": "."}

    def check(self, raw, **col):
        col.setdefault("name", "c")
        return check_value(raw, col, self.cfg)[0]

    def test_nulls(self):
        self.assertIsNone(self.check("NULL", type="int"))
        self.assertEqual(self.check("", type="int", nullable=False), "c: required")

    def test_ints(self):
        self.assertIsNone(self.check("-2147483648", type="int"))
        self.assertIn("range", self.check("2147483648", type="int"))
        self.assertIn("not an", self.check("1.0", type="int"))

    def test_decimal_precision(self):
        self.assertIsNone(self.check("1234567890.12", type="decimal",
                                     precision=12, scale=2))
        self.assertIn("does not fit", self.check("1.234", type="decimal",
                                                 precision=12, scale=2))
        self.assertIn("not a decimal", self.check("NaN", type="decimal"))

    def test_text(self):
        self.assertIn("non-ASCII", self.check("Björn", type="varchar"))
        self.assertIsNone(self.check("Björn", type="nvarchar", length=5))
        self.assertIn("longer", self.check("Björns", type="nvarchar", length=5))

    def test_trace_stops_at_first_failure(self):
        err, trace = check_value("-4", {"name": "age", "type": "int",
                                        "min": 0, "max": 150}, self.cfg)
        self.assertEqual([s["check"] for s in trace],
                         ["null", "type", "range", "min"])
        self.assertFalse(trace[-1]["ok"])


class ContractCheck(unittest.TestCase):
    def test_sample_contracts_are_valid(self):
        for name in ("customers.json", "orders.json"):
            text = (ROOT / "contracts" / name).read_text("utf-8")
            self.assertEqual(check_contract(json.loads(text)), [], name)

    def test_catches_common_mistakes(self):
        c = json.loads(CUSTOMERS)
        c["columns"][1]["min"] = 1           # min on text
        c["columns"][2]["pattern"] = "(["    # bad regex
        c["columns"][4]["scale"] = 20        # scale > precision
        c["columns"].append({"name": "age", "type": "int"})  # duplicate
        problems = " | ".join(check_contract(c))
        for needle in ("min/max only apply", "bad regex",
                       "scale is larger", "duplicate column"):
            self.assertIn(needle, problems)


class Arrays(unittest.TestCase):
    """type "array": one cell holds several values."""

    CFG = {"null_values": ["", "NULL"]}
    COL = {"name": "tags", "type": "array", "item_separator": "|",
           "items": {"type": "varchar", "length": 5}, "max_items": 3,
           "unique_items": True}

    def check(self, raw, **extra):
        return check_value(raw, {**self.COL, **extra}, self.CFG)[0]

    def test_items(self):
        self.assertIsNone(self.check("a|b|c"))
        self.assertIsNone(self.check(""))  # null cell, nullable by default
        self.assertEqual(self.check("a||b"), "tags[2]: required")
        self.assertEqual(self.check("a|toolong"), "tags[2]: longer than 5 characters")
        self.assertEqual(self.check("a|b|c|d"), "tags: has 4 items, at most 3 allowed")
        self.assertEqual(self.check("a|b|a"), "tags: duplicate item 'a'")
        self.assertEqual(self.check("a", min_items=2), "tags: has 1 items, at least 2 required")

    def test_nullable_items(self):
        col = {**self.COL, "items": {"type": "int", "nullable": True}}
        self.assertIsNone(check_value("1|NULL|", col, self.CFG)[0])

    def test_products_sample(self):
        r = run((ROOT / "contracts" / "products.json").read_text("utf-8"),
                sample("products.csv"), "products.csv")
        self.assertEqual((r["summary"]["valid"], r["summary"]["errors"]), (3, 7))
        self.assertIn("dimensions_cm[1]: -1 is below the minimum 0",
                      [e for x in r["error_rows"] for e in x["errors"]])

    def test_contract_mistakes(self):
        def problems(**col):
            c = json.loads(CUSTOMERS)
            c["columns"].append({"name": "tags", "type": "array", **col})
            return " ; ".join(check_contract(c))
        self.assertIn("needs a non-empty 'item_separator'", problems(items={"type": "int"}))
        self.assertIn("needs an 'items' object", problems(item_separator="|"))
        self.assertIn("must differ from the delimiter",
                      problems(item_separator=";", items={"type": "int"}))
        self.assertIn("items: type must be one of",
                      problems(item_separator="|", items={"type": "array"}))
        self.assertIn("put 'length' in 'items'",
                      problems(item_separator="|", length=3, items={"type": "int"}))
        self.assertIn("max_items is less than min_items",
                      problems(item_separator="|", min_items=3, max_items=1,
                               items={"type": "int"}))
        self.assertIn("item_separator only applies to type array",
                      " ; ".join(check_contract({**json.loads(CUSTOMERS), "columns": [
                          {"name": "x", "type": "int", "item_separator": "|"}]})))


class Publish(unittest.TestCase):
    def test_folder_layout(self):
        raw = sample("customers.csv")
        r = run(CUSTOMERS, raw, "customers.csv")
        with tempfile.TemporaryDirectory() as tmp:
            out = publish(r, tmp, raw)
            for key in ("landing", "valid", "quarantine", "manifest"):
                self.assertTrue(Path(out[key]).is_file(), key)
            manifest = json.loads(Path(out["manifest"]).read_text())
            self.assertEqual(manifest["summary"]["errors"], 6)


if __name__ == "__main__":
    unittest.main()
