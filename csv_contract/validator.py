"""Check single values against a column of a JSON contract.

This is the validator from the blog post, split into small steps so the
pipeline can show *why* a value passed or failed. Every check appends a
step to a trace list; the first failing step's message is the error.

The rules are written so other engines (Polars, DuckDB, Rust, C#) can
implement them exactly: ASCII digits only, no exponents in decimals,
and messages quote the raw text from the file.
"""

import re
from datetime import datetime
from decimal import Decimal

INT_RANGES = {
    "tinyint": (0, 255),
    "smallint": (-2**15, 2**15 - 1),
    "int": (-2**31, 2**31 - 1),
    "bigint": (-2**63, 2**63 - 1),
}
TEXT_TYPES = ("varchar", "nvarchar", "char", "nchar")
DATE_TYPES = ("date", "datetime2")
SCALAR_TYPES = (*INT_RANGES, "decimal", "bit", *DATE_TYPES, *TEXT_TYPES)
KNOWN_TYPES = (*SCALAR_TYPES, "array")
INT_RE = re.compile(r"[+-]?[0-9]+")
DECIMAL_RE = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)")


def date_shape(fmt):
    """A regex for the text shape a strptime format accepts.

    Engines other than Python parse dates with their own libraries,
    which differ at the edges (digits in %f, one-digit days). Every
    engine first checks this shape, so they all accept the same text.
    """
    parts = {"%Y": "[0-9]{4}", "%m": "[0-9]{1,2}", "%d": "[0-9]{1,2}",
             "%H": "[0-9]{1,2}", "%M": "[0-9]{1,2}", "%S": "[0-9]{1,2}",
             "%f": "[0-9]{1,6}", "%%": "%"}
    out, i = [], 0
    while i < len(fmt):
        tok = fmt[i:i + 2]
        if tok in parts:
            out.append(parts[tok])
            i += 2
        elif fmt[i] == "%":
            raise ValueError(f"format token {tok} is not supported by "
                             "the batch engines")
        else:
            out.append(re.escape(fmt[i]))
            i += 1
    return "".join(out)


_SHAPES = {}


def _date_shape(fmt):
    """Same text shape check the batch engines use (ASCII digits only)."""
    if fmt not in _SHAPES:
        try:
            _SHAPES[fmt] = re.compile(date_shape(fmt))
        except ValueError:  # token only Python understands: skip the shape
            _SHAPES[fmt] = re.compile(r"(?s).*")
    return _SHAPES[fmt]


def _step(trace, check, ok, detail=""):
    trace.append({"check": check, "ok": ok, "detail": detail})
    return ok


def check_value(raw, col, file_cfg):
    """Validate one raw string against one column.

    Returns (error, trace): error is a message or None, trace is the
    list of checks that ran, in order.
    """
    trace = []
    name, kind = col["name"], col["type"]

    is_null = raw in file_cfg.get("null_values", [""])
    if is_null:
        if col.get("nullable", True):
            _step(trace, "null", True, f"'{raw}' is a null value, allowed")
            return None, trace
        _step(trace, "null", False, "must have a value (NOT NULL)")
        return f"{name}: required", trace
    _step(trace, "null", True, "has a value")

    if kind == "array":
        return _check_array(raw, col, file_cfg, trace)

    if kind in INT_RANGES:
        if not _step(trace, "type", bool(INT_RE.fullmatch(raw)),
                     f"must be a whole number ({kind})"):
            return f"{name}: '{raw}' is not an {kind}", trace
        lo, hi = INT_RANGES[kind]
        value = int(raw)
        if not _step(trace, "range", lo <= value <= hi, f"must be within the {kind} range"):
            return f"{name}: {raw} is outside the {kind} range", trace

    elif kind == "decimal":
        sep = file_cfg.get("decimal_separator", ".")
        text = raw.replace(sep, ".") if sep != "." else raw
        ok = bool(DECIMAL_RE.fullmatch(text))
        if ok:
            value = Decimal(text)
        if not _step(trace, "type", ok, "must be a decimal number"):
            return f"{name}: '{raw}' is not a decimal", trace
        p, s = col.get("precision", 18), col.get("scale", 0)
        _, digits, exp = value.as_tuple()
        scale = max(-exp, 0)
        fits = scale <= s and len(digits) - scale <= p - s
        if not _step(trace, "precision", fits, f"must fit decimal({p},{s})"):
            return f"{name}: {raw} does not fit decimal({p},{s})", trace

    elif kind == "bit":
        if not _step(trace, "type", raw in ("0", "1"), "must be 0 or 1"):
            return f"{name}: '{raw}' is not a bit (0 or 1)", trace
        value = int(raw)

    elif kind in DATE_TYPES:
        default = "%Y-%m-%d" if kind == "date" else "%Y-%m-%d %H:%M:%S"
        fmt = col.get("format", default)
        try:
            ok = bool(_date_shape(fmt).fullmatch(raw))
            value = datetime.strptime(raw, fmt) if ok else None
        except ValueError:
            ok = False
        if not _step(trace, "format", ok, f"must be a real date in {fmt}"):
            return f"{name}: '{raw}' does not match {fmt}", trace

    elif kind in TEXT_TYPES:
        value = raw
        if kind in ("varchar", "char"):
            if not _step(trace, "ascii", raw.isascii(), "must be ASCII text"):
                return f"{name}: non-ASCII text in a {kind} column", trace
        if "length" in col:
            ok = len(raw) <= col["length"]
            if not _step(trace, "length", ok, f"must be at most {col['length']} characters"):
                return f"{name}: longer than {col['length']} characters", trace
        if "pattern" in col:
            ok = bool(re.fullmatch(col["pattern"], raw))
            if not _step(trace, "pattern", ok, f"must match {col['pattern']}"):
                msg = f"{name}: '{raw}' does not match the expected pattern"
                return msg, trace

    else:
        _step(trace, "type", False, f"unknown type '{kind}'")
        return f"{name}: unknown type '{kind}' in contract", trace

    if "min" in col:
        if not _step(trace, "min", value >= col["min"], f"must be >= {col['min']}"):
            return f"{name}: {raw} is below the minimum {col['min']}", trace
    if "max" in col:
        if not _step(trace, "max", value <= col["max"], f"must be <= {col['max']}"):
            return f"{name}: {raw} is above the maximum {col['max']}", trace
    return None, trace


def split_items(raw, col):
    """The items of an array cell, in order (empty items kept)."""
    return raw.split(col["item_separator"])


def item_column(col, index):
    """The column rules for item `index` (1-based) of an array column.
    Items are required unless the contract says items.nullable."""
    return {"nullable": False, **col["items"], "name": f"{col['name']}[{index}]"}


def _check_array(raw, col, file_cfg, trace):
    """An array cell: split on item_separator, then count, then every
    item against the item rules, then uniqueness. First failure wins."""
    name = col["name"]
    items = split_items(raw, col)
    n = len(items)
    _step(trace, "split", True,
          f"{n} item(s) split on {col['item_separator']!r}")
    if "min_items" in col:
        ok = n >= col["min_items"]
        if not _step(trace, "min_items", ok, f"at least {col['min_items']} items"):
            return f"{name}: has {n} items, at least {col['min_items']} required", trace
    if "max_items" in col:
        ok = n <= col["max_items"]
        if not _step(trace, "max_items", ok, f"at most {col['max_items']} items"):
            return f"{name}: has {n} items, at most {col['max_items']} allowed", trace
    for i, item in enumerate(items, 1):
        error, steps = check_value(item, item_column(col, i), file_cfg)
        if error:
            _step(trace, "item", False, f"#{i} {steps[-1]['detail']}")
            return error, trace
    _step(trace, "items", True, f"all {n} item(s) pass the item rules")
    if col.get("unique_items"):
        seen = set()
        for item in items:
            if item in seen:
                _step(trace, "unique_items", False, "items must not repeat")
                return f"{name}: duplicate item '{item}'", trace
            seen.add(item)
        _step(trace, "unique_items", True, "no repeated items")
    return None, trace
