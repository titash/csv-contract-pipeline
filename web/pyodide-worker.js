// Runs the csv_contract package in Pyodide off the main thread, so the
// page can draw progress while Python works.
let runJson = null;

async function init(config) {
  // Pyodide only runs in module workers
  const base = new URL(config.pyodide, self.location.href).href;
  const { loadPyodide } = await import(base + "pyodide.mjs");
  const py = await loadPyodide({ indexURL: base });
  py.FS.mkdirTree("/app/csv_contract");
  for (const name of config.pyFiles) {
    const code = await (await fetch(`py/csv_contract/${name}`)).text();
    py.FS.writeFile(`/app/csv_contract/${name}`, code);
  }
  py.runPython(`
import sys, json
sys.path.insert(0, "/app")
from csv_contract import run as _run

def run_json(contract, data, source, progress):
    if not isinstance(data, str):
        data = bytes(data.to_py())
    return json.dumps(_run(contract, data, source,
                           progress=lambda e: progress(json.dumps(e))))
`);
  runJson = py.globals.get("run_json");
}

let ready = null;
self.onmessage = async ({ data: msg }) => {
  try {
    if (msg.type === "init") { ready = ready || init(msg.config); await ready; self.postMessage({ type: "ready" }); return; }
    await ready;
    const out = runJson(msg.contract, msg.data, msg.source,
      (e) => self.postMessage({ type: "event", id: msg.id, event: JSON.parse(e) }));
    self.postMessage({ type: "result", id: msg.id, result: JSON.parse(out) });
  } catch (err) {
    self.postMessage({ type: "error", id: msg.id, error: String(err && err.message || err) });
  }
};
