"""Check single values against a column of a JSON contract.

This is the validator from the blog post, split into small steps so the
pipeline can show *why* a value passed or failed. Every check appends a
step to a trace list; the first failing step's message is the error.
"""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

INT_RANGES = {
    "tinyint": (0, 255),
    "smallint": (-2**15, 2**15 - 1),
    "int": (-2**31, 2**31 - 1),
    "bigint": (-2**63, 2**63 - 1),
}
TEXT_TYPES = ("varchar", "nvarchar", "char", "nchar")
DATE_TYPES = ("date", "datetime2")
KNOWN_TYPES = (*INT_RANGES, "decimal", "bit", *DATE_TYPES, *TEXT_TYPES)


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

    if kind in INT_RANGES:
        if not _step(trace, "type", bool(re.fullmatch(r"[+-]?\d+", raw)),
                     f"must be a whole number ({kind})"):
            return f"{name}: '{raw}' is not an {kind}", trace
        lo, hi = INT_RANGES[kind]
        value = int(raw)
        if not _step(trace, "range", lo <= value <= hi, f"must be within the {kind} range"):
            return f"{name}: {value} is outside the {kind} range", trace

    elif kind == "decimal":
        sep = file_cfg.get("decimal_separator", ".")
        try:
            value = Decimal(raw.replace(sep, "."))
            ok = value.is_finite()
        except InvalidOperation:
            ok = False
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
            value = datetime.strptime(raw, fmt)
            ok = True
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
            return f"{name}: {value} is below the minimum {col['min']}", trace
    if "max" in col:
        if not _step(trace, "max", value <= col["max"], f"must be <= {col['max']}"):
            return f"{name}: {value} is above the maximum {col['max']}", trace
    return None, trace
