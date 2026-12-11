"""Local web GUI for the CSV contract pipeline. Standard library only.

    python app.py            # then open http://localhost:8000
    python app.py --port 9000 --out out

Every run is also written to the --out folder (landing / valid /
quarantine / runs), the same layout the CLI uses.
"""

import argparse
import base64
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from csv_contract import publish, run

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
SAMPLES = ROOT / "samples"
CONTRACTS = ROOT / "contracts"
MAX_BODY = 20 * 1024 * 1024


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
        if self.path != "/api/run":
            return self._send(404, '{"error": "not found"}')
        length = int(self.headers.get("Content-Length", 0))
        if length > MAX_BODY:
            return self._send(413, '{"error": "file too large for the GUI"}')
        try:
            req = json.loads(self.rfile.read(length))
            if "csv_b64" in req:  # uploaded file: raw bytes, decoded by contract
                data = base64.b64decode(req["csv_b64"])
            else:  # editor text: already decoded
                data = req["csv"]
            source = Path(req.get("source") or "input.csv").name
            result = run(req["contract"], data, source=source)
        except (ValueError, KeyError, TypeError) as exc:
            return self._send(400, json.dumps({"error": str(exc)}))
        result["outputs"] = publish(result, self.out_dir, data)
        return self._send(200, json.dumps(result))

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--out", default="out", help="where runs are written")
    args = ap.parse_args()
    Handler.out_dir = args.out
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"CSV contract pipeline GUI on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
