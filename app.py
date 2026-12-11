"""Local web GUI for the CSV contract pipeline. Standard library only.

    python app.py            # then open http://localhost:8000
    python app.py --port 9000 --out out
    python app.py --public   # for a public URL: nothing written to disk

Every run is also written to the --out folder (landing / valid /
quarantine / runs), the same layout the CLI uses, unless --public is
set. Settings can also come from the environment: CSV_HOST, CSV_PORT,
CSV_OUT and CSV_PUBLIC=1 (used by the Docker image).
"""

import argparse
import base64
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from csv_contract import publish
from csv_contract.gui_engines import available, compare, run_engine

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
SAMPLES = ROOT / "samples"
CONTRACTS = ROOT / "contracts"
MAX_BODY = 20 * 1024 * 1024
PUBLIC_MAX_BODY = 1 * 1024 * 1024


def load_samples():
    """Each samples/*.json entry pairs a contract with a CSV file."""
    index = json.loads((SAMPLES / "index.json").read_text(encoding="utf-8"))
    out = []
    for item in index:
        out.append({
            "id": item["id"],
            "title": item["title"],
            "about": item["about"],
            "source": item["csv"],
            "contract": (CONTRACTS / item["contract"]).read_text("utf-8"),
            "csv": (SAMPLES / item["csv"]).read_text("utf-8"),
        })
    return out


class Handler(BaseHTTPRequestHandler):
    out_dir = "out"
    public = False
    server_version = "csv-contract-pipeline"
    sys_version = ""

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self._send(200, '{"ok": true}')
        if path == "/api/engines":
            return self._send(200, json.dumps(available()))
        if path == "/api/samples":
            return self._send(200, json.dumps(load_samples()))
        if path == "/":
            path = "/index.html"
        target = (WEB / path.lstrip("/")).resolve()
        if WEB not in target.parents or not target.is_file():
            return self._send(404, '{"error": "not found"}')
        ctype = mimetypes.guess_type(target.name)[0] or "text/plain"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return self._send(200, target.read_bytes(), ctype)

    def do_POST(self):
        if self.path not in ("/api/run", "/api/run-stream", "/api/compare"):
            return self._send(404, '{"error": "not found"}')
        length = int(self.headers.get("Content-Length", 0))
        limit = PUBLIC_MAX_BODY if self.public else MAX_BODY
        if length > limit:
            mb = limit // (1024 * 1024)
            return self._send(413, json.dumps(
                {"error": f"file too large for the GUI (limit {mb} MB)"}))
        try:
            req = json.loads(self.rfile.read(length))
            if "csv_b64" in req:  # uploaded file: raw bytes, decoded by contract
                data = base64.b64decode(req["csv_b64"])
            else:  # editor text: already decoded
                data = req["csv"]
            source = Path(req.get("source") or "input.csv").name
            contract = req["contract"]
            engine = req.get("engine") or "python"
            if engine not in {e["id"] for e in available() if e["available"]}:
                raise ValueError(f"engine {engine!r} is not available here")
        except (ValueError, KeyError, TypeError) as exc:
            return self._send(400, json.dumps({"error": str(exc)}))

        if self.path == "/api/compare":
            return self._send(200, json.dumps(compare(contract, data, source)))

        if self.path == "/api/run":
            result = run_engine(engine, contract, data, source=source)
            if not self.public:
                result["outputs"] = publish(result, self.out_dir, data)
            return self._send(200, json.dumps(result))

        # /api/run-stream: newline-delimited JSON progress, then the result
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(event):
            self.wfile.write(json.dumps(event).encode("utf-8") + b"\n")
            self.wfile.flush()

        result = run_engine(engine, contract, data, source=source,
                            progress=emit)
        if not self.public:
            result["outputs"] = publish(result, self.out_dir, data)
        emit({"type": "result", "result": result})
        self.close_connection = True

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    env = os.environ.get
    ap.add_argument("--host", default=env("CSV_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(env("CSV_PORT", "8000")))
    ap.add_argument("--out", default=env("CSV_OUT", "out"),
                    help="where runs are written")
    ap.add_argument("--public", action="store_true",
                    default=env("CSV_PUBLIC", "") in ("1", "true", "yes"),
                    help="write nothing to disk and cap uploads at 1 MB")
    args = ap.parse_args()
    Handler.out_dir = args.out
    Handler.public = args.public
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    mode = " (public mode: nothing is written to disk)" if args.public else ""
    print(f"CSV contract pipeline GUI on http://{args.host}:{args.port}{mode}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
