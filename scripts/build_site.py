"""Build the static, browser-only GUI for GitHub Pages.

    python scripts/build_site.py            # writes _site/
    python scripts/build_site.py --pyodide http://localhost:9000/pyodide/

The page runs the csv_contract package in the visitor's browser with
Pyodide, so there is no server and nothing is uploaded anywhere.
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import load_samples  # noqa: E402

PYODIDE_VERSION = "314.0.8"
PYODIDE_CDN = f"https://cdn.jsdelivr.net/npm/pyodide@{PYODIDE_VERSION}/"


def build(out, pyodide_url):
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "web", out)

    py_dir = out / "py" / "csv_contract"
    py_dir.mkdir(parents=True)
    py_files = []
    for src in sorted((ROOT / "csv_contract").glob("*.py")):
        if src.name == "__main__.py":
            continue
        shutil.copy(src, py_dir / src.name)
        py_files.append(src.name)

    (out / "samples.json").write_text(
        json.dumps(load_samples(), ensure_ascii=False), encoding="utf-8")
    config = {"mode": "browser", "pyodide": pyodide_url, "pyFiles": py_files}
    (out / "config.js").write_text(
        f"window.CSV_CONFIG = {json.dumps(config)};\n", encoding="utf-8")
    (out / ".nojekyll").write_text("")
    print(f"built {out} ({len(py_files)} Python files, Pyodide {pyodide_url})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="_site")
    ap.add_argument("--pyodide", default=PYODIDE_CDN,
                    help="base URL of the Pyodide distribution")
    args = ap.parse_args()
    build(args.out, args.pyodide)
