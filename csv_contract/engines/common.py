"""Pieces every batch engine shares: contract, encoding, header, output."""

import codecs
import csv
import os
import re
import shutil
import tempfile
from pathlib import Path

from ..contract import load_contract
from ..validator import date_shape  # noqa: F401  (re-exported for engines)


class FileError(Exception):
    """The file as a whole is rejected (encoding or header)."""


def dialect(cfg):
    return dict(
        delimiter=cfg.get("delimiter", ","),
        quotechar=cfg.get("text_qualifier") or '"',
        escapechar=cfg.get("escape_char"),
        doublequote=cfg.get("escape_char") is None,
        lineterminator=cfg.get("line_terminator", "\n"),
    )


def joiner(cfg):
    return " ; " if cfg.get("delimiter", ",") == "|" else " | "


def fmt_num(value):
    """Format a contract number the way Python's f-string does."""
    return f"{value}"


def prepare(contract_path, csv_path, workdir=None):
    """Load the contract, make sure the file is UTF-8, check the header.

    Returns (contract, utf8_path, first_data_line). first_data_line is
    the 1-based physical line where data rows start.
    """
    contract = load_contract(Path(contract_path).read_text("utf-8"))
    cfg = contract["file"]
    names = [c["name"] for c in contract["columns"]]
    path = Path(csv_path)

    enc = codecs.lookup(cfg.get("encoding", "utf-8")).name
    with open(path, "rb") as f:
        has_bom = f.read(3) == codecs.BOM_UTF8
    if enc != "utf-8" or has_bom:
        # Vectorised engines read UTF-8 only: transcode once, streaming.
        src_enc = "utf-8-sig" if enc == "utf-8" else enc
        fd, tmp = tempfile.mkstemp(suffix=".csv", dir=workdir)
        try:
            with open(path, encoding=src_enc, newline="") as fin, \
                 os.fdopen(fd, "w", encoding="utf-8", newline="") as fout:
                shutil.copyfileobj(fin, fout, 1 << 20)
        except UnicodeDecodeError as exc:
            os.unlink(tmp)
            raise FileError(f"cannot decode as {enc}: {exc}") from exc
        path = Path(tmp)
    else:
        # Check the whole file decodes, without holding it in memory.
        dec = codecs.getincrementaldecoder("utf-8")()
        with open(path, "rb") as f:
            try:
                while chunk := f.read(1 << 20):
                    dec.decode(chunk)
                dec.decode(b"", final=True)
            except UnicodeDecodeError as exc:
                raise FileError(f"cannot decode as utf-8: {exc}") from exc

    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f, **dialect(cfg))
        for _ in range(cfg.get("skip_rows", 0)):
            next(reader, None)
        if cfg.get("has_header", True):
            header = next(reader, [])
            if header != names:
                raise FileError(f"header {header} does not match {names}")
        first_data_line = reader.line_num + 1
    return contract, path, first_data_line


def write_errors(path, cfg, names, rows):
    """rows: iterable of (line, fields, [errors]) in line order."""
    sep = joiner(cfg)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, **dialect(cfg))
        w.writerow(["line_number", *names, "errors"])
        for line, fields, errors in rows:
            w.writerow([line, *fields, sep.join(errors)])


def quoted_lines_agree(rows, d, batched=False):
    """rows: (line_text, *fields). True if Python's csv module splits
    every line into the same fields the engine found."""
    import io
    batches = rows if batched else [rows]
    for batch in batches:
        for line, *fields in batch:
            parsed = next(csv.reader(io.StringIO(line), **d), [])
            if parsed != fields:
                return False
    return True
