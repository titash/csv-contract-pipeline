"""Load valid rows into a database named in the contract.

    "destination": {
      "type": "postgres",              postgres | mysql
      "url": "env:CSV_DB_URL",         a URL, or env:NAME to read one
      "schema": "public",              optional
      "table": "customers",
      "mode": "upsert",                append | truncate | upsert | replace
      "key": ["customer_id"],          upsert key (default: unique columns)
      "create_table": true,            create the table if it is missing
      "errors_table": "customers_errors",   optional: rejected rows too
      "batch_size": 5000
    }

Array columns ("type": "array") do not go in the main table. Each one
gets a child table, <table>_<column> unless the column sets
"child_table", with one row per item: the parent's key, the item's
position (1-based) and its value, typed by the item rules.

plan() builds the SQL without touching a database (the GUI shows it).
load() runs it in one transaction: either every valid row is loaded,
or none is.
"""

import csv
import json
import os
from datetime import datetime
from decimal import Decimal
from urllib.parse import unquote, urlparse

DIALECTS = ("postgres", "mysql")
MODES = ("append", "truncate", "upsert", "replace")
DEST_KEYS = {"type": str, "url": str, "schema": str, "table": str,
             "mode": str, "key": list, "create_table": bool,
             "errors_table": str, "batch_size": int}


def check_destination(dest):
    """Problems with a contract's destination section (empty if fine)."""
    if not isinstance(dest, dict):
        return ["'destination' must be an object"]
    problems = []
    for k, v in dest.items():
        if k not in DEST_KEYS:
            problems.append(f"destination: unknown key '{k}'")
        elif not isinstance(v, DEST_KEYS[k]) or (
                DEST_KEYS[k] is int and isinstance(v, bool)):
            problems.append(f"destination: '{k}' has the wrong type")
    if dest.get("type") not in DIALECTS:
        problems.append(f"destination: type must be one of {', '.join(DIALECTS)}")
    if not dest.get("table"):
        problems.append("destination: 'table' is required")
    if dest.get("mode", "append") not in MODES:
        problems.append(f"destination: mode must be one of {', '.join(MODES)}")
    return problems


def check_arrays(contract):
    """Problems linking array columns to child tables (empty if fine)."""
    arrays = array_columns(contract)
    if not arrays or not isinstance(contract.get("destination"), dict):
        return []
    problems = []
    key = key_columns(contract)
    names = {c["name"] for c in contract["columns"] if isinstance(c, dict)}
    if not key:
        problems.append("destination: array columns need a key (destination.key "
                        "or a unique column) to link their child rows")
    for k in key:
        if k not in names:
            problems.append(f"destination: key column '{k}' is not in the contract")
        elif k in {c["name"] for c in arrays}:
            problems.append(f"destination: key column '{k}' cannot be an array")
    return problems


def array_columns(contract):
    return [c for c in contract.get("columns", [])
            if isinstance(c, dict) and c.get("type") == "array"]


def scalar_columns(contract):
    return [c for c in contract["columns"] if c.get("type") != "array"]


def child_table(contract, col):
    dest = contract["destination"]
    return col.get("child_table") or f"{dest['table']}_{col['name']}"


# ---------- SQL generation ----------

def q(dialect, name):
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def table_name(dest, table=None):
    d, t = dest["type"], table or dest["table"]
    if dest.get("schema"):
        return f"{q(d, dest['schema'])}.{q(d, t)}"
    return q(d, t)


def sql_type(col, dialect):
    kind = col["type"]
    n = col.get("length")
    if kind in ("varchar", "nvarchar", "char", "nchar"):
        if n is None:
            return "TEXT"
        base = "CHAR" if kind in ("char", "nchar") else "VARCHAR"
        return f"{base}({n})"
    pg = {"tinyint": "SMALLINT", "smallint": "SMALLINT", "int": "INTEGER",
          "bigint": "BIGINT", "bit": "BOOLEAN", "date": "DATE",
          "datetime2": "TIMESTAMP(6)"}
    my = {"tinyint": "TINYINT UNSIGNED", "smallint": "SMALLINT",
          "int": "INT", "bigint": "BIGINT", "bit": "BOOLEAN",
          "date": "DATE", "datetime2": "DATETIME(6)"}
    if kind == "decimal":
        p, s = col.get("precision", 18), col.get("scale", 0)
        return f"{'NUMERIC' if dialect == 'postgres' else 'DECIMAL'}({p},{s})"
    return (pg if dialect == "postgres" else my)[kind]


def key_columns(contract):
    dest = contract["destination"]
    if dest.get("key"):
        return dest["key"]
    return [c["name"] for c in contract["columns"]
            if isinstance(c, dict) and c.get("unique") and c.get("type") != "array"]


def create_table_sql(contract):
    dest = contract["destination"]
    d = dest["type"]
    key = key_columns(contract)
    lines = []
    for c in scalar_columns(contract):
        null = "" if c.get("nullable", True) else " NOT NULL"
        lines.append(f"  {q(d, c['name'])} {sql_type(c, d)}{null}")
    if key:
        lines.append(f"  PRIMARY KEY ({', '.join(q(d, k) for k in key)})")
    for c in scalar_columns(contract):
        if c.get("unique") and [c["name"]] != key:
            lines.append(f"  UNIQUE ({q(d, c['name'])})")
    tail = " DEFAULT CHARSET=utf8mb4" if d == "mysql" else ""
    return (f"CREATE TABLE IF NOT EXISTS {table_name(dest)} (\n"
            + ",\n".join(lines) + f"\n){tail}")


def child_table_sql(contract, col):
    """One row per item: parent key, position, value."""
    dest = contract["destination"]
    d = dest["type"]
    by_name = {c["name"]: c for c in contract["columns"]}
    key = key_columns(contract)
    lines = [f"  {q(d, k)} {sql_type(by_name[k], d)} NOT NULL" for k in key]
    lines.append(f"  {q(d, 'position')} INTEGER NOT NULL")
    item = col["items"]
    null = " NOT NULL" if not item.get("nullable", False) else ""
    lines.append(f"  {q(d, 'value')} {sql_type(item, d)}{null}")
    lines.append(f"  PRIMARY KEY ({', '.join(q(d, k) for k in [*key, 'position'])})")
    tail = " DEFAULT CHARSET=utf8mb4" if d == "mysql" else ""
    return (f"CREATE TABLE IF NOT EXISTS {table_name(dest, child_table(contract, col))} (\n"
            + ",\n".join(lines) + f"\n){tail}")


def child_insert_sql(contract, col):
    dest = contract["destination"]
    d = dest["type"]
    cols = [*key_columns(contract), "position", "value"]
    return (f"INSERT INTO {table_name(dest, child_table(contract, col))} "
            f"({', '.join(q(d, c) for c in cols)}) "
            f"VALUES ({', '.join(['%s'] * len(cols))})")


def child_delete_sql(contract, col):
    """Upsert: drop a parent's old items before inserting the new ones."""
    dest = contract["destination"]
    d = dest["type"]
    ct = table_name(dest, child_table(contract, col))
    key = key_columns(contract)
    if d == "postgres":
        cond = " AND ".join(f"c.{q(d, k)} = s.{q(d, k)}" for k in key)
        return f"DELETE FROM {ct} c USING csv_stage s WHERE {cond}"
    cond = " AND ".join(f"{q(d, k)} = %s" for k in key)
    return f"DELETE FROM {ct} WHERE {cond}"


def errors_table_sql(contract):
    dest = contract["destination"]
    d = dest["type"]
    t = table_name(dest, dest["errors_table"])
    if d == "postgres":
        return (f"CREATE TABLE IF NOT EXISTS {t} (\n"
                "  run_id VARCHAR(40) NOT NULL,\n"
                "  line_number BIGINT NOT NULL,\n"
                "  record JSONB NOT NULL,\n"
                "  errors TEXT NOT NULL,\n"
                "  rejected_at TIMESTAMPTZ NOT NULL DEFAULT now()\n)")
    return (f"CREATE TABLE IF NOT EXISTS {t} (\n"
            "  run_id VARCHAR(40) NOT NULL,\n"
            "  line_number BIGINT NOT NULL,\n"
            "  record JSON NOT NULL,\n"
            "  errors TEXT NOT NULL,\n"
            "  rejected_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)\n"
            ") DEFAULT CHARSET=utf8mb4")


def insert_sql(contract, target=None):
    """Parameterised INSERT for one row (with the upsert clause)."""
    dest = contract["destination"]
    d = dest["type"]
    names = [c["name"] for c in scalar_columns(contract)]
    cols = ", ".join(q(d, n) for n in names)
    ph = ", ".join(["%s"] * len(names))
    sql = f"INSERT INTO {target or table_name(dest)} ({cols}) VALUES ({ph})"
    if dest.get("mode", "append") == "upsert" and target is None:
        key = key_columns(contract)
        rest = [n for n in names if n not in key]
        if d == "postgres":
            sets = ", ".join(f"{q(d, n)} = EXCLUDED.{q(d, n)}" for n in rest)
            sql += (f" ON CONFLICT ({', '.join(q(d, k) for k in key)}) "
                    + (f"DO UPDATE SET {sets}" if rest else "DO NOTHING"))
        else:
            sets = ", ".join(f"{q(d, n)} = new.{q(d, n)}" for n in rest or key)
            sql += f" AS new ON DUPLICATE KEY UPDATE {sets}"
    return sql


def plan(contract):
    """The SQL a load would run, in order, for display and review."""
    dest = contract["destination"]
    d, mode = dest["type"], dest.get("mode", "append")
    t = table_name(dest)
    names = [c["name"] for c in scalar_columns(contract)]
    cols = ", ".join(q(d, n) for n in names)
    arrays = array_columns(contract)
    children = [table_name(dest, child_table(contract, c)) for c in arrays]
    steps = []
    if mode == "replace":
        steps.extend(f"DROP TABLE IF EXISTS {ct}" for ct in children)
        steps.append(f"DROP TABLE IF EXISTS {t}")
    if dest.get("create_table", True) or mode == "replace":
        steps.append(create_table_sql(contract))
        steps.extend(child_table_sql(contract, c) for c in arrays)
    if dest.get("errors_table"):
        steps.append(errors_table_sql(contract))
    if mode == "truncate":
        # TRUNCATE commits implicitly in MySQL; DELETE keeps it atomic
        for target in (*children, t):
            steps.append(f"TRUNCATE {target}" if d == "postgres"
                         else f"DELETE FROM {target}")
    if d == "postgres" and mode in ("append", "truncate", "replace"):
        steps.append(f"COPY {t} ({cols}) FROM STDIN")
    elif d == "postgres":
        steps.append(f"CREATE TEMP TABLE csv_stage (LIKE {t} INCLUDING DEFAULTS) ON COMMIT DROP")
        steps.append(f"COPY csv_stage ({cols}) FROM STDIN")
        key = key_columns(contract)
        rest = [n for n in names if n not in key]
        sets = ", ".join(f"{q(d, n)} = EXCLUDED.{q(d, n)}" for n in rest)
        steps.append(f"INSERT INTO {t} ({cols}) SELECT {cols} FROM csv_stage "
                     f"ON CONFLICT ({', '.join(q(d, k) for k in key)}) "
                     + (f"DO UPDATE SET {sets}" if rest else "DO NOTHING"))
    else:
        steps.append(insert_sql(contract) + "   -- executemany, in batches")
    for c in arrays:
        if mode == "upsert":
            steps.append(child_delete_sql(contract, c)
                         + ("" if d == "postgres" else "   -- one per loaded row"))
        ct = table_name(dest, child_table(contract, c))
        kc = ", ".join(q(d, k) for k in [*key_columns(contract), "position", "value"])
        steps.append(f"COPY {ct} ({kc}) FROM STDIN   -- one row per item" if d == "postgres"
                     else child_insert_sql(contract, c) + "   -- one per item")
    if dest.get("errors_table"):
        et = table_name(dest, dest["errors_table"])
        steps.append(f"INSERT INTO {et} (run_id, line_number, record, errors) "
                     "VALUES (%s, %s, %s, %s)   -- one per rejected row")
    steps.append("COMMIT")
    return {"dialect": d, "table": t, "mode": mode, "steps": steps,
            "child_tables": children}


# ---------- Values ----------

def converter(col, cfg, dialect):
    """A function raw string -> Python value for the driver."""
    nulls = set(cfg.get("null_values", [""]))
    kind = col["type"]
    if kind in ("tinyint", "smallint", "int", "bigint"):
        conv = int
    elif kind == "decimal":
        sep = cfg.get("decimal_separator", ".")
        conv = lambda v: Decimal(v.replace(sep, ".") if sep != "." else v)  # noqa: E731
    elif kind == "bit":
        conv = (lambda v: v == "1") if dialect == "postgres" else int
    elif kind in ("date", "datetime2"):
        fmt = col.get("format", "%Y-%m-%d" if kind == "date" else "%Y-%m-%d %H:%M:%S")
        if kind == "date":
            conv = lambda v: datetime.strptime(v, fmt).date()  # noqa: E731
        else:
            conv = lambda v: datetime.strptime(v, fmt)  # noqa: E731
    else:
        conv = str
    return lambda v: None if v in nulls else conv(v)


# ---------- Connecting ----------

def resolve_url(dest, override=None):
    url = override or dest.get("url") or "env:CSV_DB_URL"
    if url.startswith("env:"):
        name = url[4:]
        url = os.environ.get(name)
        if not url:
            raise RuntimeError(f"destination url: environment variable {name} is not set")
    return url


def connect(dialect, url):
    if dialect == "postgres":
        import psycopg
        return psycopg.connect(url)
    import pymysql
    u = urlparse(url)
    return pymysql.connect(
        host=u.hostname or "localhost", port=u.port or 3306,
        user=unquote(u.username or ""), password=unquote(u.password or ""),
        database=u.path.lstrip("/"), charset="utf8mb4", autocommit=False)


# ---------- Loading ----------

def _batches(rows, size):
    batch = []
    for r in rows:
        batch.append(r)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def load(contract, valid_rows, error_rows=(), run_id="", url=None):
    """Load in one transaction. valid_rows: iterable of raw field lists.
    error_rows: iterable of (line, fields, [errors]). Returns counts."""
    from .validator import split_items
    dest = contract["destination"]
    d, mode = dest["type"], dest.get("mode", "append")
    cfg, columns = contract["file"], contract["columns"]
    size = dest.get("batch_size", 5000)
    t = table_name(dest)
    scalar_idx = [i for i, c in enumerate(columns) if c.get("type") != "array"]
    convs = [converter(columns[i], cfg, d) for i in scalar_idx]
    names = [columns[i]["name"] for i in scalar_idx]
    cols = ", ".join(q(d, n) for n in names)
    key = key_columns(contract)
    key_pos = [names.index(k) for k in key] if key else []

    # Array columns: (column, its index, item converter, collected rows)
    nulls = set(cfg.get("null_values", [""]))
    arrays = [(c, i, converter(c["items"], cfg, d), [])
              for i, c in enumerate(columns) if c.get("type") == "array"]
    keys_loaded = []

    def typed():
        for row in valid_rows:
            out = [conv(row[i]) for conv, i in zip(convs, scalar_idx)]
            if arrays:
                k = [out[p] for p in key_pos]
                keys_loaded.append(k)
                for col, i, conv, rows in arrays:
                    if row[i] in nulls:
                        continue
                    for pos, item in enumerate(split_items(row[i], col), 1):
                        rows.append([*k, pos, conv(item)])
            yield out

    conn = connect(d, resolve_url(dest, url))
    loaded = rejected = items = 0
    children = [table_name(dest, child_table(contract, c)) for c, *_ in arrays]
    try:
        with conn.cursor() as cur:
            if mode == "replace":
                for ct in children:
                    cur.execute(f"DROP TABLE IF EXISTS {ct}")
                cur.execute(f"DROP TABLE IF EXISTS {t}")
            if dest.get("create_table", True) or mode == "replace":
                cur.execute(create_table_sql(contract))
                for c, *_ in arrays:
                    cur.execute(child_table_sql(contract, c))
            if dest.get("errors_table"):
                cur.execute(errors_table_sql(contract))
            if mode == "truncate":
                for target in (*children, t):
                    cur.execute(f"TRUNCATE {target}" if d == "postgres"
                                else f"DELETE FROM {target}")

            if d == "postgres":
                target = t
                if mode == "upsert":
                    cur.execute(f"CREATE TEMP TABLE csv_stage (LIKE {t} INCLUDING DEFAULTS) "
                                "ON COMMIT DROP")
                    target = "csv_stage"
                with cur.copy(f"COPY {target} ({cols}) FROM STDIN") as cp:
                    for row in typed():
                        cp.write_row(row)
                        loaded += 1
                if mode == "upsert":
                    rest = [n for n in names if n not in key]
                    sets = ", ".join(f"{q(d, n)} = EXCLUDED.{q(d, n)}" for n in rest)
                    cur.execute(
                        f"INSERT INTO {t} ({cols}) SELECT {cols} FROM csv_stage "
                        f"ON CONFLICT ({', '.join(q(d, k) for k in key)}) "
                        + (f"DO UPDATE SET {sets}" if rest else "DO NOTHING"))
                    for c, *_ in arrays:
                        cur.execute(child_delete_sql(contract, c))
                kc = ", ".join(q(d, k) for k in [*key, "position", "value"])
                for (c, _, _, rows), ct in zip(arrays, children):
                    with cur.copy(f"COPY {ct} ({kc}) FROM STDIN") as cp:
                        for r in rows:
                            cp.write_row(r)
                    items += len(rows)
            else:
                sql = insert_sql(contract)
                for batch in _batches(typed(), size):
                    cur.executemany(sql, batch)
                    loaded += len(batch)
                for c, _, _, rows in arrays:
                    if mode == "upsert":
                        for batch in _batches(keys_loaded, size):
                            cur.executemany(child_delete_sql(contract, c), batch)
                    for batch in _batches(rows, size):
                        cur.executemany(child_insert_sql(contract, c), batch)
                    items += len(rows)

            if dest.get("errors_table"):
                et = table_name(dest, dest["errors_table"])
                sql = (f"INSERT INTO {et} (run_id, line_number, record, errors) "
                       "VALUES (%s, %s, %s, %s)")
                joiner = " ; " if cfg.get("delimiter") == "|" else " | "
                rows = ((run_id, line, json.dumps(fields, ensure_ascii=False),
                         joiner.join(errs)) for line, fields, errs in error_rows)
                for batch in _batches(rows, size):
                    cur.executemany(sql, batch)
                    rejected += len(batch)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    out = {"dialect": d, "table": t, "mode": mode,
           "loaded": loaded, "errors_loaded": rejected}
    if arrays:
        out["child_tables"] = children
        out["items_loaded"] = items
    return out


def read_valid(path, cfg):
    """Stream rows from a valid.csv written by the pipeline (skip header)."""
    from .engines.common import dialect as csv_dialect
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f, **csv_dialect(cfg))
        next(reader, None)
        yield from reader


def read_errors(path, cfg):
    from .engines.common import dialect as csv_dialect
    joiner = " ; " if cfg.get("delimiter") == "|" else " | "
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f, **csv_dialect(cfg))
        next(reader, None)
        for row in reader:
            yield int(row[0]), row[1:-1], row[-1].split(joiner)
