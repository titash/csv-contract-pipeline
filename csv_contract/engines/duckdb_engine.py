"""DuckDB engine: the whole contract becomes one SQL query.

Like the Polars engine it reads the file twice, natively: once as
physical lines (line numbers and field counts) and once as CSV values.
Files with quoted newlines or an escape character go to the streaming
engine.
"""

import csv
import io
import re
from pathlib import Path

import duckdb

from ..validator import DATE_TYPES, INT_RANGES, TEXT_TYPES
from . import stream
from .common import (date_shape, dialect, fmt_num, prepare,
                     quoted_lines_agree, write_errors)


def s(text):
    """SQL string literal."""
    return "'" + str(text).replace("'", "''") + "'"


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def msg(template, raw):
    """'name: '{}' ...' with {} replaced by the raw value, as SQL."""
    before, _, after = template.partition("{}")
    return f"({s(before)} || {raw} || {s(after)})"


ITEM = "\x01item\x01"  # stands for "name[i]" inside an array's item rules


def array_error(col, cfg):
    """Array cell: count, then the first failing item, then repeats."""
    name = col["name"]
    raw = ident(name)
    nulls = ", ".join(s(v) for v in cfg.get("null_values", [""]))
    items = f"string_split({raw}, {s(col['item_separator'])})"
    n = f"len({items})"
    whens = [(f"{raw} IN ({nulls})",
              "NULL" if col.get("nullable", True) else s(f"{name}: required"))]
    if "min_items" in col:
        whens.append((f"{n} < {col['min_items']}",
                      f"({s(name + ': has ')} || {n} || "
                      f"{s(' items, at least ' + str(col['min_items']) + ' required')})"))
    if "max_items" in col:
        whens.append((f"{n} > {col['max_items']}",
                      f"({s(name + ': has ')} || {n} || "
                      f"{s(' items, at most ' + str(col['max_items']) + ' allowed')})"))
    rule = column_error({"nullable": False, **col["items"], "name": ITEM}, cfg,
                        raw="__v")
    label = f"({s(name + '[')} || __i || ']')"
    first_bad = (f"list_filter(list_transform({items}, lambda __v, __i: "
                 f"replace({rule}, {s(ITEM)}, {label})), lambda __e: __e IS NOT NULL)[1]")
    whens.append((f"{first_bad} IS NOT NULL", first_bad))
    if col.get("unique_items"):
        dup = (f"list_filter({items}, lambda __v, __i: "
               f"list_position({items}, __v) < __i)[1]")
        whens.append((f"{dup} IS NOT NULL",
                      f"({s(name + ': duplicate item ' + chr(39))} || {dup} || {s(chr(39))})"))
    cases = " ".join(f"WHEN {c} THEN {v}" for c, v in whens)
    return f"CASE {cases} ELSE NULL END"


def column_error(col, cfg, raw=None):
    name, kind = col["name"], col["type"]
    if kind == "array":
        return array_error(col, cfg)
    raw = ident(name) if raw is None else raw
    nulls = ", ".join(s(v) for v in cfg.get("null_values", [""]))
    whens = [(f"{raw} IN ({nulls})",
              "NULL" if col.get("nullable", True) else s(f"{name}: required"))]
    value = None

    if kind in INT_RANGES:
        lo, hi = INT_RANGES[kind]
        value = f"TRY_CAST({raw} AS HUGEINT)"
        digits = f"ltrim(ltrim({raw}, '+-'), '0')"
        whens.append((f"NOT regexp_full_match({raw}, '[+-]?[0-9]+')",
                      msg(f"{name}: '{{}}' is not an {kind}", raw)))
        whens.append((f"length({digits}) > 19 OR {value} < {lo} OR {value} > {hi}",
                      msg(f"{name}: {{}} is outside the {kind} range", raw)))
    elif kind == "decimal":
        sep = cfg.get("decimal_separator", ".")
        text = f"replace({raw}, {s(sep)}, '.')" if sep != "." else raw
        p, sc = col.get("precision", 18), col.get("scale", 0)
        body = f"ltrim({text}, '+-')"
        frac = f"(CASE WHEN contains({body}, '.') THEN split_part({body}, '.', 2) ELSE '' END)"
        sig = f"ltrim(split_part({body}, '.', 1) || {frac}, '0')"
        int_digits = f"(CASE WHEN {sig} = '' THEN 1 ELSE length({sig}) END - length({frac}))"
        value = f"TRY_CAST({text} AS DECIMAL(38, {sc}))"
        whens.append((f"NOT regexp_full_match({text}, '[+-]?([0-9]+\\.?[0-9]*|\\.[0-9]+)')",
                      msg(f"{name}: '{{}}' is not a decimal", raw)))
        whens.append((f"length({frac}) > {sc} OR {int_digits} > {p - sc}",
                      msg(f"{name}: {{}} does not fit decimal({p},{sc})", raw)))
    elif kind == "bit":
        value = f"TRY_CAST({raw} AS INTEGER)"
        whens.append((f"{raw} NOT IN ('0', '1')",
                      msg(f"{name}: '{{}}' is not a bit (0 or 1)", raw)))
    elif kind in DATE_TYPES:
        default = "%Y-%m-%d" if kind == "date" else "%Y-%m-%d %H:%M:%S"
        fmt = col.get("format", default)
        whens.append((f"NOT regexp_full_match({raw}, {s(date_shape(fmt))}) "
                      f"OR try_strptime({raw}, {s(fmt)}) IS NULL",
                      msg(f"{name}: '{{}}' does not match {fmt}", raw)))
    elif kind in TEXT_TYPES:
        if kind in ("varchar", "char"):
            whens.append((f"regexp_matches({raw}, '[^\\x00-\\x7F]')",
                          s(f"{name}: non-ASCII text in a {kind} column")))
        if "length" in col:
            whens.append((f"length({raw}) > {col['length']}",
                          s(f"{name}: longer than {col['length']} characters")))
        if "pattern" in col:
            whens.append((f"NOT regexp_full_match({raw}, {s(col['pattern'])})",
                          msg(f"{name}: '{{}}' does not match the expected pattern", raw)))

    if value is not None and "min" in col:
        whens.append((f"{value} < {col['min']}",
                      msg(f"{name}: {{}} is below the minimum {fmt_num(col['min'])}", raw)))
    if value is not None and "max" in col:
        whens.append((f"{value} > {col['max']}",
                      msg(f"{name}: {{}} is above the maximum {fmt_num(col['max'])}", raw)))
    cases = " ".join(f"WHEN {c} THEN {v}" for c, v in whens)
    return f"CASE {cases} ELSE NULL END"


def validate_file(contract_path, csv_path, out_dir):
    contract, path, first_line = prepare(contract_path, csv_path, out_dir)
    cfg, columns = contract["file"], contract["columns"]
    names = [c["name"] for c in columns]
    n = len(columns)
    d = dialect(cfg)
    delim, quote = d["delimiter"], d["quotechar"]
    if cfg.get("escape_char"):
        return stream.validate_file(contract_path, csv_path, out_dir)

    con = duckdb.connect()
    con.execute("SET preserve_insertion_order = true")
    src = s(str(path))
    skip = first_line - 1

    # 1. physical lines: numbers and field counts (quoted parts removed)
    q = re.escape(quote)
    con.execute(f"""
        CREATE TEMP TABLE lines AS
        SELECT row_number() OVER () + {skip} AS line, coalesce(l, '') AS l
        FROM read_csv({src}, columns = {{'l': 'VARCHAR'}}, delim = '\\x01',
                      quote = '', escape = '', header = false, skip = {skip},
                      auto_detect = false, strict_mode = false)
    """)
    odd = con.execute(f"""
        SELECT count(*) FROM lines
        WHERE (length(l) - length(replace(l, {s(quote)}, ''))) % 2 = 1
    """).fetchone()[0]
    if odd:
        con.close()
        return stream.validate_file(contract_path, csv_path, out_dir)

    cols = ", ".join(f"{s(c)}: 'VARCHAR'" for c in names)
    fields = (f"length(regexp_replace(l, {s(q + '[^' + q + ']*' + q)}, '', 'g')) - "
              f"length(replace(regexp_replace(l, {s(q + '[^' + q + ']*' + q)}, '', 'g'), "
              f"{s(delim)}, '')) + 1")
    errs = ", ".join(column_error(c, cfg) for c in columns)
    con.execute(f"""
        CREATE TEMP TABLE checked AS
        WITH lines_nb AS (
            SELECT line, l, {fields} AS fields,
                   row_number() OVER (ORDER BY line) AS rn
            FROM lines WHERE l <> ''
        ),
        vals AS (
            SELECT row_number() OVER () AS rn,
                   {", ".join(f"coalesce({ident(c)}, '') AS {ident(c)}" for c in names)}
            FROM read_csv({src}, columns = {{{cols}}}, delim = {s(delim)},
                          quote = {s(quote)}, escape = {s(quote)}, header = false,
                          skip = {skip}, auto_detect = false, null_padding = true,
                          strict_mode = false)
        )
        SELECT lines_nb.line, lines_nb.l, lines_nb.fields <> {n} AS ragged,
               {", ".join(f"vals.{ident(c)}" for c in names)},
               list_filter([{errs}], lambda x: x IS NOT NULL) AS errs
        FROM lines_nb JOIN vals USING (rn)
    """)
    total_lines = con.execute("SELECT count(*) FROM lines WHERE l <> ''").fetchone()[0]
    total = con.execute("SELECT count(*) FROM checked").fetchone()[0]
    if total != total_lines:
        con.close()
        return stream.validate_file(contract_path, csv_path, out_dir)

    cur = con.execute(f"""
        SELECT l, {", ".join(ident(c) for c in names)} FROM checked
        WHERE NOT ragged AND contains(l, {s(quote)})""")
    if not quoted_lines_agree(iter(lambda: cur.fetchmany(10000), []), d, batched=True):
        con.close()
        return stream.validate_file(contract_path, csv_path, out_dir)

    for c in columns:
        if not c.get("unique"):
            continue
        col = ident(c["name"])
        clean = "(NOT ragged AND len(errs) = 0)"
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE checked AS
            SELECT * REPLACE (
                CASE WHEN {clean} AND line <> first_clean THEN
                    list_append(errs, {s(c['name'] + ": duplicate value '")} || {col}
                                || {s("' (first on line ")} || first_clean || ')')
                ELSE errs END AS errs)
            FROM (SELECT *, min(CASE WHEN {clean} THEN line END)
                            OVER (PARTITION BY {col}) AS first_clean
                  FROM checked)
        """)
        con.execute("ALTER TABLE checked DROP COLUMN first_clean")

    out = Path(out_dir)
    out_cols = ", ".join(f"NULLIF({ident(c)}, '') AS {ident(c)}" for c in names)
    con.execute(f"""
        COPY (SELECT {out_cols} FROM checked
              WHERE NOT ragged AND len(errs) = 0 ORDER BY line)
        TO {s(str(out / 'valid.csv'))}
        (HEADER, DELIMITER {s(delim)}, QUOTE {s(quote)}, ESCAPE {s(quote)},
         NEW_LINE {s(d['lineterminator'])})
    """)
    valid = con.execute(
        "SELECT count(*) FROM checked WHERE NOT ragged AND len(errs) = 0").fetchone()[0]

    cur = con.execute(f"""
        SELECT line, l, ragged, errs, {", ".join(ident(c) for c in names)}
        FROM checked WHERE ragged OR len(errs) > 0 ORDER BY line
    """)

    def rows():
        while batch := cur.fetchmany(10000):
            for line, l, ragged, e, *vals in batch:
                if ragged:
                    flds = next(csv.reader(io.StringIO(l), **d))
                    yield line, flds, [f"expected {n} fields, got {len(flds)}"]
                else:
                    yield line, vals, e

    write_errors(out / "errors.csv", cfg, names, rows())
    con.close()
    return {"rows": total, "valid": valid, "errors": total - valid}
