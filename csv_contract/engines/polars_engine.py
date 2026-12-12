"""Polars engine: every rule becomes a vectorised expression.

Two native reads of the file:
  1. lines:  each physical line as one string, to get line numbers and
             count fields (quoted delimiters removed first)
  2. values: the CSV parsed by Polars with every column as a string

With no quoted newlines, record i of the values read is data line i, so
the two line up. Files with quoted newlines or an escape character are
handed to the streaming engine, which handles them exactly.
"""

import csv
import io
import re
from pathlib import Path

import polars as pl

from ..validator import INT_RANGES, TEXT_TYPES, DATE_TYPES
from .common import (date_shape, dialect, fmt_num, prepare,
                     quoted_lines_agree, write_errors)
from . import stream

INT_PAT = r"^[+-]?[0-9]+$"
DEC_PAT = r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)$"


def _lit(s):
    return pl.lit(s, dtype=pl.String)


ITEM = "\x00item\x00"  # stands for "name[i]" inside an array's item rules


def array_error(col, cfg):
    """Array cell: count, then the first failing item, then repeats."""
    name = col["name"]
    raw = pl.col(name)
    nulls = cfg.get("null_values", [""])
    items = raw.str.split(col["item_separator"], literal=True)
    n = items.list.len()
    chain = pl.when(raw.is_in(nulls)).then(
        pl.lit(None, pl.String) if col.get("nullable", True)
        else _lit(f"{name}: required"))
    if "min_items" in col:
        chain = chain.when(n < col["min_items"]).then(pl.format(
            f"{name}: has {{}} items, at least {col['min_items']} required", n))
    if "max_items" in col:
        chain = chain.when(n > col["max_items"]).then(pl.format(
            f"{name}: has {{}} items, at most {col['max_items']} allowed", n))
    # Item rules with a placeholder name, then "name[i]" filled in
    rule = column_error({"nullable": False, **col["items"], "name": ITEM}, cfg,
                        raw=pl.element(), alias=False)
    label = pl.format(f"{name}[{{}}]", pl.int_range(1, pl.len() + 1))
    first_bad = items.list.eval(
        rule.str.replace(ITEM, label, literal=True).drop_nulls().first()
    ).list.first()
    chain = chain.when(first_bad.is_not_null()).then(first_bad)
    if col.get("unique_items"):
        dup = items.list.eval(
            pl.element().filter(~pl.element().is_first_distinct()).first()
        ).list.first()
        chain = chain.when(dup.is_not_null()).then(
            pl.format(f"{name}: duplicate item '{{}}'", dup))
    return chain.otherwise(pl.lit(None, pl.String)).alias(f"__e_{name}")


def column_error(col, cfg, raw=None, alias=True):
    """One expression: the first failing rule's message, or null."""
    name, kind = col["name"], col["type"]
    if kind == "array":
        return array_error(col, cfg)
    raw = pl.col(name) if raw is None else raw
    nulls = cfg.get("null_values", [""])
    q = lambda tmpl: pl.format(tmpl, raw)  # noqa: E731  'raw' in a message

    chain = pl.when(raw.is_in(nulls)).then(
        pl.lit(None, pl.String) if col.get("nullable", True)
        else _lit(f"{name}: required"))
    value = None

    if kind in INT_RANGES:
        lo, hi = INT_RANGES[kind]
        digits = raw.str.strip_chars_start("+-").str.strip_chars_start("0")
        value = raw.cast(pl.Int128, strict=False)
        chain = chain.when(~raw.str.contains(INT_PAT)).then(
            q(f"{name}: '{{}}' is not an {kind}"))
        chain = chain.when((digits.str.len_chars() > 19) | (value < lo)
                           | (value > hi)).then(
            q(f"{name}: {{}} is outside the {kind} range"))
    elif kind == "decimal":
        sep = cfg.get("decimal_separator", ".")
        text = raw.str.replace_all(sep, ".", literal=True) if sep != "." else raw
        p, s = col.get("precision", 18), col.get("scale", 0)
        body = text.str.strip_chars_start("+-")
        int_part = body.str.split_exact(".", 1).struct.field("field_0")
        frac = body.str.split_exact(".", 1).struct.field("field_1").fill_null("")
        scale = frac.str.len_chars()
        sig = pl.concat_str([int_part, frac]).str.strip_chars_start("0")
        sig_len = pl.when(sig == "").then(1).otherwise(sig.str.len_chars())
        int_digits = sig_len.cast(pl.Int64) - scale.cast(pl.Int64)
        norm = pl.when(text.str.ends_with(".")).then(text + "0").otherwise(text)
        norm = pl.when(norm.str.contains(r"^[+-]?\.")).then(
            norm.str.replace(".", "0.", literal=True)).otherwise(norm)
        value = norm.cast(pl.Decimal(38, s), strict=False)
        chain = chain.when(~text.str.contains(DEC_PAT)).then(
            q(f"{name}: '{{}}' is not a decimal"))
        chain = chain.when((scale > s) | (int_digits > p - s)).then(
            q(f"{name}: {{}} does not fit decimal({p},{s})"))
    elif kind == "bit":
        value = raw.cast(pl.Int64, strict=False)
        chain = chain.when(~raw.is_in(["0", "1"])).then(
            q(f"{name}: '{{}}' is not a bit (0 or 1)"))
    elif kind in DATE_TYPES:
        default = "%Y-%m-%d" if kind == "date" else "%Y-%m-%d %H:%M:%S"
        fmt = col.get("format", default)
        chrono = fmt.replace(".%f", "%.f").replace("%f", "%.f")
        parsed = raw.str.strptime(pl.Datetime("us"), chrono, strict=False)
        bad = ~raw.str.contains("^" + date_shape(fmt) + "$") | parsed.is_null()
        chain = chain.when(bad).then(
            q(f"{name}: '{{}}' does not match {fmt}"))
    elif kind in TEXT_TYPES:
        if kind in ("varchar", "char"):
            chain = chain.when(raw.str.contains(r"[^\x00-\x7F]")).then(
                _lit(f"{name}: non-ASCII text in a {kind} column"))
        if "length" in col:
            chain = chain.when(raw.str.len_chars() > col["length"]).then(
                _lit(f"{name}: longer than {col['length']} characters"))
        if "pattern" in col:
            pat = "^(?:" + col["pattern"] + ")$"
            chain = chain.when(~raw.str.contains(pat)).then(
                q(f"{name}: '{{}}' does not match the expected pattern"))

    if value is not None and "min" in col:
        chain = chain.when(value < col["min"]).then(
            q(f"{name}: {{}} is below the minimum {fmt_num(col['min'])}"))
    if value is not None and "max" in col:
        chain = chain.when(value > col["max"]).then(
            q(f"{name}: {{}} is above the maximum {fmt_num(col['max'])}"))
    expr = chain.otherwise(pl.lit(None, pl.String))
    return expr.alias(f"__e_{name}") if alias else expr


def validate_file(contract_path, csv_path, out_dir):
    contract, path, first_line = prepare(contract_path, csv_path, out_dir)
    cfg, columns = contract["file"], contract["columns"]
    names = [c["name"] for c in columns]
    n = len(columns)
    d = dialect(cfg)
    delim, quote = d["delimiter"], d["quotechar"]

    # 1. physical lines -> line numbers and field counts
    lines = pl.read_csv(
        path, has_header=False, separator="\x00", quote_char=None,
        schema={"l": pl.String}, empty_string_is_null=False,
        skip_lines=first_line - 1,
    ).with_row_index("line", offset=first_line)
    odd_quotes = lines.select(
        (pl.col("l").str.count_matches(quote, literal=True) % 2 == 1).any()
    ).item()
    if odd_quotes or cfg.get("escape_char"):
        return stream.validate_file(contract_path, csv_path, out_dir)

    unquoted = pl.col("l").str.replace_all(
        re.escape(quote) + "[^" + re.escape(quote) + "]*" + re.escape(quote), "")
    lines = lines.with_columns(
        fields=unquoted.str.count_matches(delim, literal=True) + 1)

    # 2. values, one string column per contract column
    try:
        values = pl.read_csv(
            path, has_header=False, separator=delim, quote_char=quote,
            skip_lines=first_line - 1, schema={c: pl.String for c in names},
            truncate_ragged_lines=True, empty_string_is_null=False,
            missing_columns="insert",
        )
    except pl.exceptions.PolarsError:  # malformed quoting
        return stream.validate_file(contract_path, csv_path, out_dir)
    if values.height != lines.height:  # should not happen without quoted \n
        return stream.validate_file(contract_path, csv_path, out_dir)
    df = pl.concat([lines, values.with_columns(pl.col(names).fill_null(""))],
                   how="horizontal").filter(pl.col("l") != "")

    # Quoting edge cases ("a"b) differ between CSV parsers. Check every
    # line that contains a quote against Python's csv module, and use the
    # exact streaming engine if any of them disagree.
    if not quoted_lines_agree(
            df.filter(pl.col("l").str.contains(quote, literal=True)
                      & (pl.col("fields") == n)).select("l", *names).iter_rows(), d):
        return stream.validate_file(contract_path, csv_path, out_dir)

    # 3. rules
    err_cols = [f"__e_{c['name']}" for c in columns]
    df = df.with_columns([column_error(c, cfg) for c in columns])
    df = df.with_columns(
        __ragged=pl.col("fields") != n,
        __errs=pl.concat_list(err_cols).list.drop_nulls(),
    )
    clean = (~pl.col("__ragged")) & (pl.col("__errs").list.len() == 0)

    # 4. unique: among otherwise clean rows, later repeats are duplicates
    for c in columns:
        if not c.get("unique"):
            continue
        name = c["name"]
        first_clean = (pl.when(clean).then(pl.col("line")).min().over(name))
        dup = pl.when(clean & (pl.col("line") != first_clean)).then(
            pl.format(f"{name}: duplicate value '{{}}' (first on line {{}})",
                      pl.col(name), first_clean))
        df = df.with_columns(__dup=dup).with_columns(
            __errs=pl.concat_list(["__errs", pl.col("__dup")]).list.drop_nulls())
    df = df.with_columns(__bad=pl.col("__ragged") | (pl.col("__errs").list.len() > 0))

    # 5. outputs
    out = Path(out_dir)
    valid = df.filter(~pl.col("__bad")).select(names)
    valid.write_csv(out / "valid.csv", separator=delim, quote_char=quote,
                    line_terminator=d["lineterminator"], quote_style="necessary")

    bad = df.filter(pl.col("__bad")).select(
        "line", "l", "fields", "__ragged", pl.col("__errs"), *names)

    def rows():
        for r in bad.iter_rows(named=True):
            if r["__ragged"]:
                fields = next(csv.reader(io.StringIO(r["l"]), **d))
                yield r["line"], fields, [f"expected {n} fields, got {len(fields)}"]
            else:
                yield r["line"], [r[c] for c in names], r["__errs"]

    write_errors(out / "errors.csv", cfg, names, rows())
    total = df.height
    return {"rows": total, "valid": valid.height, "errors": total - valid.height}
