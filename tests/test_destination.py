"""Destination SQL (always) and real loads (when a database is set).

    TEST_PG_URL=postgresql://csv:csv@localhost:5432/csvdb \\
    TEST_MYSQL_URL=mysql://csv:csv@127.0.0.1:3306/csvdb \\
    python -m unittest tests.test_destination -v
"""

import copy
import json
import os
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from csv_contract import run
from csv_contract.contract import check_contract, load_contract
from csv_contract.destination import converter, load, plan

ROOT = Path(__file__).resolve().parent.parent
BASE = json.loads((ROOT / "contracts" / "customers-postgres.json").read_text("utf-8"))


def contract(dialect="postgres", **dest):
    c = copy.deepcopy(BASE)
    c["destination"]["type"] = dialect
    c["destination"].update(dest)
    return c


class Plan(unittest.TestCase):
    def test_sample_contracts_are_valid(self):
        for name in ("customers-postgres.json", "customers-mysql.json"):
            c = json.loads((ROOT / "contracts" / name).read_text("utf-8"))
            self.assertEqual(check_contract(c), [], name)

    def test_bad_destination(self):
        c = contract(type="oracle", mode="merge", tabel="x")
        problems = " | ".join(check_contract(c))
        for needle in ("type must be", "mode must be", "unknown key 'tabel'"):
            self.assertIn(needle, problems)

    def test_postgres_upsert(self):
        steps = plan(contract("postgres", mode="upsert"))["steps"]
        sql = "\n".join(steps)
        self.assertIn('"customer_id" BIGINT NOT NULL', sql)
        self.assertIn('"balance" NUMERIC(12,2) NOT NULL', sql)
        self.assertIn('"is_active" BOOLEAN NOT NULL', sql)
        self.assertIn('"created_at" TIMESTAMP(6) NOT NULL', sql)
        self.assertIn('PRIMARY KEY ("customer_id")', sql)
        self.assertIn("COPY csv_stage", sql)
        self.assertIn('ON CONFLICT ("customer_id") DO UPDATE SET', sql)
        self.assertEqual(steps[-1], "COMMIT")

    def test_mysql_modes(self):
        sql = "\n".join(plan(contract("mysql", mode="upsert"))["steps"])
        self.assertIn("`balance` DECIMAL(12,2)", sql)
        self.assertIn("`created_at` DATETIME(6)", sql)
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        sql = "\n".join(plan(contract("mysql", mode="truncate"))["steps"])
        self.assertIn("DELETE FROM `customers`", sql)  # atomic, unlike TRUNCATE
        sql = "\n".join(plan(contract("mysql", mode="replace"))["steps"])
        self.assertIn("DROP TABLE IF EXISTS `customers`", sql)

    def test_array_columns_need_a_key(self):
        c = json.loads((ROOT / "contracts" / "products.json").read_text("utf-8"))
        c["columns"][0].pop("unique")
        c["destination"] = {"type": "postgres", "table": "p"}
        problems = check_contract(c)
        self.assertTrue(any("array columns need a key" in p for p in problems), problems)

    def test_plan_has_child_tables(self):
        c = load_contract((ROOT / "contracts" / "products-mysql.json").read_text("utf-8"))
        steps = "\n".join(plan(c)["steps"])
        self.assertIn("CREATE TABLE IF NOT EXISTS `products_tags`", steps)
        self.assertIn("`value` DECIMAL(6,1) NOT NULL", steps)
        self.assertNotIn("`tags`", steps.split("CREATE TABLE IF NOT EXISTS `products_tags`")[0])

    def test_pipeline_result_includes_plan(self):
        r = run(json.dumps(BASE), (ROOT / "samples" / "customers.csv").read_bytes())
        self.assertEqual(r["destination"]["dialect"], "postgres")

    def test_converters(self):
        cfg = {"null_values": ["", "NULL"], "decimal_separator": ","}
        cols = {c["name"]: c for c in BASE["columns"]}
        self.assertIsNone(converter(cols["email"], cfg, "postgres")("NULL"))
        self.assertEqual(converter(cols["balance"], cfg, "postgres")("5,50"), Decimal("5.50"))
        self.assertIs(converter(cols["is_active"], cfg, "postgres")("1"), True)
        self.assertEqual(converter(cols["is_active"], cfg, "mysql")("1"), 1)
        self.assertEqual(converter(cols["created_at"], cfg, "mysql")("2026-01-05 09:15:00.000000"),
                         datetime(2026, 1, 5, 9, 15))
        day = {"name": "d", "type": "date", "format": "%d.%m.%Y"}
        self.assertEqual(converter(day, cfg, "postgres")("01.03.2026"), date(2026, 3, 1))


class Load:
    """Mixed into one TestCase per database below."""
    url_env = dialect = None

    def setUp(self):
        self.url = os.environ.get(self.url_env)
        if not self.url:
            self.skipTest(f"{self.url_env} is not set")

    def run_and_load(self, sample, **dest):
        c = contract(self.dialect, table="t_customers",
                     errors_table="t_customers_errors", **dest)
        r = run(json.dumps(c), (ROOT / "samples" / sample).read_bytes())
        errors = [(e["line"], e["row"], e["errors"]) for e in r["error_rows"]]
        return load(c, r["valid_rows"], errors, run_id=r["run_id"], url=self.url)

    def count(self, table):
        from csv_contract.destination import connect
        conn = connect(self.dialect, self.url)
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT count(*) FROM {table}")
                return cur.fetchone()[0]
        finally:
            conn.close()

    def test_modes(self):
        done = self.run_and_load("customers.csv", mode="replace")
        self.assertEqual((done["loaded"], done["errors_loaded"]), (2, 6))
        self.assertEqual(self.count("t_customers"), 2)

        # upsert: ids 1 and 2 already there (1 is updated), 3 and 4 are new
        self.run_and_load("customers-clean.csv", mode="upsert")
        self.assertEqual(self.count("t_customers"), 4)

        # append of the same ids violates the key: nothing changes
        with self.assertRaises(Exception):
            self.run_and_load("customers-clean.csv", mode="append")
        self.assertEqual(self.count("t_customers"), 4)

        # truncate then load: only this file's valid rows remain
        self.run_and_load("customers.csv", mode="truncate")
        self.assertEqual(self.count("t_customers"), 2)
        self.assertEqual(self.count("t_customers_errors"), 6 + 6)


    def products(self, text, mode):
        c = json.loads((ROOT / "contracts" / "products.json").read_text("utf-8"))
        c["destination"] = {"type": self.dialect, "table": "t_products",
                            "mode": mode, "key": ["product_id"]}
        r = run(json.dumps(c), text)
        return load(c, r["valid_rows"], run_id=r["run_id"], url=self.url)

    def test_arrays_go_to_child_tables(self):
        sample = (ROOT / "samples" / "products.csv").read_text("utf-8")
        done = self.products(sample, "replace")
        self.assertEqual(done["loaded"], 3)
        # tags: 2 + none + 2, dimensions: 3 x 3, restock dates: 2 + 3
        self.assertEqual(done["items_loaded"], 4 + 9 + 5)
        self.assertEqual(self.count("t_products_tags"), 4)
        self.assertEqual(self.count("t_products_dimensions_cm"), 9)
        self.assertEqual(self.count("t_products_restock_dates"), 5)

        # upsert replaces a product's items instead of adding to them
        again = sample.replace("1,Desk lamp,lighting|desk,", "1,Desk lamp,lighting,")
        self.products(again, "upsert")
        self.assertEqual(self.count("t_products"), 3)
        self.assertEqual(self.count("t_products_tags"), 3)
        self.assertEqual(self.count("t_products_dimensions_cm"), 9)

        # truncate empties the child tables too
        self.products(sample, "truncate")
        self.assertEqual(self.count("t_products_tags"), 4)


class PostgresLoad(Load, unittest.TestCase):
    url_env, dialect = "TEST_PG_URL", "postgres"


class MySQLLoad(Load, unittest.TestCase):
    url_env, dialect = "TEST_MYSQL_URL", "mysql"


if __name__ == "__main__":
    unittest.main()
