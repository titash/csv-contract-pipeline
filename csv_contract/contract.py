"""Load a JSON contract and check that the contract itself makes sense.

A typo such as "tpye" should fail before any data is read, not at
3 a.m. halfway through a file. This is a small stdlib-only check; the
roadmap has a step to replace it with a published JSON Schema.
"""

import json
import re

from .validator import DATE_TYPES, INT_RANGES, KNOWN_TYPES, TEXT_TYPES

FILE_KEYS = {
    "encoding": str, "delimiter": str, "text_qualifier": (str, type(None)),
    "escape_char": (str, type(None)), "has_header": bool,
    "line_terminator": str, "null_values": list,
    "decimal_separator": str, "skip_rows": int,
}
COLUMN_KEYS = {
    "name": str, "type": str, "nullable": bool, "unique": bool,
    "length": int, "precision": int, "scale": int, "format": str,
    "pattern": str, "min": (int, float), "max": (int, float),
}


class ContractError(ValueError):
    """The contract is not usable. .problems lists every issue found."""

    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def _check_keys(obj, allowed, where, problems):
    for key, value in obj.items():
        if key not in allowed:
            problems.append(f"{where}: unknown key '{key}'")
        elif not isinstance(value, allowed[key]) or (
                allowed[key] is int and isinstance(value, bool)):
            problems.append(f"{where}: '{key}' has the wrong type")


def check_contract(contract):
    """Return a list of problems; an empty list means the contract is OK."""
    problems = []
    if not isinstance(contract, dict):
        return ["contract must be a JSON object"]
    for key in ("contract", "version", "file", "columns"):
        if key not in contract:
            problems.append(f"missing top-level key '{key}'")
    if "destination" in contract:
        from .destination import check_destination
        problems.extend(check_destination(contract["destination"]))
    file_cfg = contract.get("file", {})
    if isinstance(file_cfg, dict):
        _check_keys(file_cfg, FILE_KEYS, "file", problems)
        if len(file_cfg.get("delimiter", ",")) != 1:
            problems.append("file: 'delimiter' must be one character")
    else:
        problems.append("'file' must be an object")

    columns = contract.get("columns", [])
    if not isinstance(columns, list) or not columns:
        problems.append("'columns' must be a non-empty list")
        return problems
    seen = set()
    for i, col in enumerate(columns):
        where = f"columns[{i}]"
        if not isinstance(col, dict):
            problems.append(f"{where}: must be an object")
            continue
        where = f"column '{col.get('name', i)}'"
        _check_keys(col, COLUMN_KEYS, where, problems)
        for key in ("name", "type"):
            if key not in col:
                problems.append(f"{where}: missing '{key}'")
        if col.get("name") in seen:
            problems.append(f"{where}: duplicate column name")
        seen.add(col.get("name"))
        kind = col.get("type")
        if kind is None:
            continue
        if kind not in KNOWN_TYPES:
            problems.append(f"{where}: unknown type '{kind}'")
        if "pattern" in col:
            try:
                re.compile(col["pattern"])
            except (re.error, TypeError) as exc:
                problems.append(f"{where}: bad regex pattern ({exc})")
        if kind == "decimal" and col.get("scale", 0) > col.get("precision", 18):
            problems.append(f"{where}: scale is larger than precision")
        numeric = kind in INT_RANGES or kind == "decimal" or kind == "bit"
        if ("min" in col or "max" in col) and not numeric:
            problems.append(f"{where}: min/max only apply to numbers")
        if "length" in col and kind not in TEXT_TYPES:
            problems.append(f"{where}: length only applies to text types")
        if "format" in col and kind not in DATE_TYPES:
            problems.append(f"{where}: format only applies to date types")
    return problems


def load_contract(text):
    """Parse contract JSON text and raise ContractError if it is unusable."""
    try:
        contract = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError([f"contract is not valid JSON: {exc}"]) from exc
    problems = check_contract(contract)
    if problems:
        raise ContractError(problems)
    return contract
