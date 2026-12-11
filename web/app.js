"use strict";

const STAGES = [
  ["contract", "Contract", "Is the contract itself valid?"],
  ["decode", "Decode", "Bytes to text with the contract encoding"],
  ["parse", "Parse", "Split records with delimiter and qualifier"],
  ["header", "Header", "Header matches the contract columns"],
  ["rows", "Rows", "Field count, column rules, uniqueness"],
  ["route", "Route", "Valid rows out, errors to quarantine"],
];

const $ = (id) => document.getElementById(id);
const CONFIG = window.CSV_CONFIG || { mode: "server" };

// ---------- Backend: the Python server, or Python in the browser ----------
// In "browser" mode (the GitHub Pages build) the same csv_contract
// package runs in Pyodide, so nothing leaves the visitor's machine.

let pyodideReady = null;

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = src; s.onload = resolve; s.onerror = () => reject(new Error(`could not load ${src}`));
    document.head.appendChild(s);
  });
}

function startPyodide() {
  if (pyodideReady) return pyodideReady;
  pyodideReady = (async () => {
    $("stages").innerHTML = `<li class="banner">Loading Python in your browser (about 10 MB, cached after the first visit)…</li>`;
    await loadScript(CONFIG.pyodide + "pyodide.js");
    const py = await loadPyodide({ indexURL: CONFIG.pyodide });
    py.FS.mkdirTree("/app/csv_contract");
    for (const name of CONFIG.pyFiles) {
      const code = await (await fetch(`py/csv_contract/${name}`)).text();
      py.FS.writeFile(`/app/csv_contract/${name}`, code);
    }
    py.runPython(`
import sys, json
sys.path.insert(0, "/app")
from csv_contract import run as _run

def run_json(contract, data, source):
    if not isinstance(data, str):
        data = bytes(data.to_py())
    return json.dumps(_run(contract, data, source))
`);
    return py.globals.get("run_json");
  })();
  return pyodideReady;
}

const api = {
  async samples() {
    const res = await fetch(CONFIG.mode === "browser" ? "samples.json" : "api/samples");
    return res.json();
  },
  async run(body) {
    if (CONFIG.mode !== "browser") {
      const res = await fetch("api/run", { method: "POST", body: JSON.stringify(body) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
      return data;
    }
    const runJson = await startPyodide();
    const data = body.csv_b64
      ? Uint8Array.from(atob(body.csv_b64), (c) => c.charCodeAt(0))
      : body.csv;
    return JSON.parse(runJson(body.contract, data, body.source));
  },
};
const state = {
  samples: [],
  text: "",
  upload: null, // {name, b64} while the uploaded bytes are untouched
  mode: "grid",
  source: "input.csv",
  result: null,
};

// ---------- CSV dialect, parse and serialize (mirrors Python's csv module) ----------

function dialect() {
  let f = {};
  try { f = JSON.parse($("contract-text").value).file || {}; } catch (e) { /* keep defaults */ }
  return {
    delimiter: typeof f.delimiter === "string" && f.delimiter.length === 1 ? f.delimiter : ",",
    quote: f.text_qualifier || '"',
    escape: f.escape_char || null,
    eol: f.line_terminator || "\n",
  };
}

// Returns [{fields: [...], line: n}] where line is the physical line the
// record ends on, which is what Python's reader.line_num reports.
function parseCsv(text, d) {
  const out = [];
  let fields = [], field = "", inQuotes = false, line = 1, i = 0, started = false;
  const endRecord = () => {
    if (started || fields.length) { fields.push(field); out.push({ fields, line }); }
    else out.push({ fields: [], line });
    fields = []; field = ""; started = false;
  };
  while (i < text.length) {
    const ch = text[i];
    if (inQuotes) {
      if (d.escape && ch === d.escape) { field += text[i + 1] ?? ""; i += 2; continue; }
      if (ch === d.quote) {
        if (!d.escape && text[i + 1] === d.quote) { field += d.quote; i += 2; continue; }
        inQuotes = false; i++; continue;
      }
      if (ch === "\n") line++;
      field += ch; i++; continue;
    }
    if (d.escape && ch === d.escape) { field += text[i + 1] ?? ""; started = true; i += 2; continue; }
    if (ch === d.quote && field === "") { inQuotes = true; started = true; i++; continue; }
    if (ch === d.delimiter) { fields.push(field); field = ""; started = true; i++; continue; }
    if (ch === "\r" || ch === "\n") {
      endRecord();
      if (ch === "\r" && text[i + 1] === "\n") i++;
      i++; line++; continue;
    }
    field += ch; started = true; i++;
  }
  if (started || field || fields.length) endRecord();
  return out;
}

function serializeCsv(records, d) {
  const needs = (v) => v.includes(d.delimiter) || v.includes(d.quote) || /[\r\n]/.test(v);
  const enc = (v) => {
    if (!needs(v)) return v;
    const inner = d.escape ? v.split(d.quote).join(d.escape + d.quote) : v.split(d.quote).join(d.quote + d.quote);
    return d.quote + inner + d.quote;
  };
  return records.map((r) => r.map(enc).join(d.delimiter)).join(d.eol) + (records.length ? d.eol : "");
}

// ---------- CSV editor ----------

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function records() {
  return parseCsv(state.text, dialect()).filter((r) => r.fields.length);
}

function contractInfo() {
  try {
    const c = JSON.parse($("contract-text").value);
    return { skip: c.file?.skip_rows || 0, header: c.file?.has_header !== false };
  } catch (e) { return { skip: 0, header: true }; }
}

function renderGrid() {
  const recs = records();
  const width = Math.max(1, ...recs.map((r) => r.fields.length));
  const info = contractInfo();
  const byLine = new Map();
  (state.result?.trace || []).forEach((t) => byLine.set(t.line, t));
  let html = "<table class='grid'><tbody>";
  recs.forEach((rec, r) => {
    const role = r < info.skip ? "skip" : (info.header && r === info.skip ? "header" : "data");
    const t = byLine.get(rec.line);
    const cls = t ? (t.valid ? "row-ok" : "row-bad") : "";
    const title = t && !t.valid ? ` title="${esc(t.errors.join("\n"))}"` : "";
    const tag = role === "header" ? "th" : "td";
    const label = role === "skip" ? "skip" : (role === "header" ? "hdr" : rec.line);
    html += `<tr class="${cls} ${role === "skip" ? "skip" : ""}" data-r="${r}"${title}><td class="num">${label}</td>`;
    if (role === "skip") {
      const raw = serializeCsv([rec.fields], dialect()).replace(/[\r\n]+$/, "");
      html += `<td contenteditable data-skip="1" colspan="${width}">${esc(raw)}</td>`;
      html += `<td class="num"><button class="del" title="Delete row" data-del="${r}">&times;</button></td></tr>`;
      return;
    }
    for (let c = 0; c < width; c++) {
      const v = rec.fields[c];
      const bad = t && t.cells[c]?.error ? " cell-bad" : "";
      if (v === undefined) {
        html += `<${tag} contenteditable data-c="${c}" class="missing" style="background:#f1f2f5"></${tag}>`;
      } else {
        const long = tag === "td" && v.split(/\s+/).some((w) => w.length > 12) ? " long" : "";
        html += `<${tag} contenteditable data-c="${c}" class="${(bad + long).trim()}">${esc(v)}</${tag}>`;
      }
    }
    html += `<td class="num"><button class="del" title="Delete row" data-del="${r}">&times;</button></td></tr>`;
  });
  html += "</tbody></table>";
  $("grid-wrap").innerHTML = html;
}

function gridEdited(e) {
  const skip = e.target.closest("[data-skip]");
  if (skip) {
    const r = +skip.parentElement.dataset.r;
    const recs = records().map((x) => x.fields);
    recs[r] = parseCsv(skip.textContent, dialect())[0]?.fields || [""];
    setText(serializeCsv(recs, dialect()), false);
    return;
  }
  const cell = e.target.closest("[data-c]");
  if (!cell) return;
  const r = +cell.parentElement.dataset.r, c = +cell.dataset.c;
  const recs = records().map((x) => x.fields);
  while (recs[r].length <= c) recs[r].push("");
  recs[r][c] = cell.textContent;
  cell.classList.remove("missing");
  cell.style.background = "";
  setText(serializeCsv(recs, dialect()), false);
}

function setText(text, rerender = true) {
  state.text = text;
  if (state.upload) dropUpload();
  $("csv-text").value = text;
  if (rerender && state.mode === "grid") renderGrid();
}

function dropUpload() {
  state.upload = null;
  $("upload-note").classList.add("hidden");
}

function setMode(mode) {
  state.mode = mode;
  $("mode-grid").classList.toggle("active", mode === "grid");
  $("mode-text").classList.toggle("active", mode === "text");
  $("grid-wrap").classList.toggle("hidden", mode !== "grid");
  $("csv-text").classList.toggle("hidden", mode !== "text");
  $("add-row").classList.toggle("hidden", mode !== "grid");
  if (mode === "grid") renderGrid();
}

// ---------- Running the pipeline ----------

async function runPipeline() {
  const btn = $("run");
  btn.disabled = true; btn.textContent = "Running…";
  const body = { contract: $("contract-text").value, source: state.source };
  if (state.upload) body.csv_b64 = state.upload.b64; else body.csv = state.text;
  try {
    const data = await api.run(body);
    state.result = data;
    renderResult(data);
  } catch (err) {
    state.result = null;
    $("stages").innerHTML = `<li class="banner failed">Request failed: ${esc(err.message)}</li>`;
  } finally {
    btn.disabled = false; btn.textContent = "Run pipeline";
  }
}

function renderStages(result) {
  const got = new Map(result.stages.map((s) => [s.name, s]));
  $("stages").innerHTML = STAGES.map(([key, label, help], i) => {
    const s = got.get(key);
    const status = s ? s.status : "pending";
    const detail = s ? s.detail.map((d) => `<div>${esc(d)}</div>`).join("") : `<div>${esc(help)}</div>`;
    const ms = s ? `<span class="ms">${s.ms} ms</span>` : "";
    return `<li class="stage ${status}" title="${esc(help)}"><div class="name"><span class="dot"></span>${i + 1}. ${label}${ms}</div><div class="detail">${detail}</div></li>`;
  }).join("");
}

function table(head, rows) {
  if (!rows.length) return "<p class='empty'>No rows.</p>";
  return `<div class="table-wrap"><table><thead><tr>${head.map((h, i) => `<th class="${i === 0 ? "num" : ""}">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

function renderResult(r) {
  renderStages(r);
  const failed = r.status === "failed";
  const s = r.summary;
  $("summary").classList.toggle("hidden", failed);
  $("s-rows").textContent = s.rows;
  $("s-valid").textContent = s.valid;
  $("s-errors").textContent = s.errors;
  $("s-rate").textContent = (s.error_rate * 100).toFixed(1) + "%";
  $("n-errors").textContent = failed ? "" : s.errors;
  $("n-valid").textContent = failed ? "" : s.valid;

  const reasons = Object.entries(s.reasons || {});
  const max = Math.max(1, ...reasons.map(([, n]) => n));
  $("reasons").classList.toggle("hidden", !reasons.length || failed);
  $("reasons").innerHTML = reasons.map(([k, n]) =>
    `<div class="reason"><span>${esc(k)}</span><span class="bar"><i style="width:${(n / max) * 100}%"></i></span><span class="n">${n}</span></div>`).join("");

  if (failed) {
    const stage = r.stages.find((x) => x.status === "failed");
    const msg = `<p class="empty">The run stopped at <b>${esc(stage.name)}</b>. Nothing was loaded and no rows were routed. Fix the ${stage.name === "contract" ? "contract" : "file"} and run again.</p>`;
    $("errors-table").innerHTML = msg;
    $("valid-table").innerHTML = msg;
    $("trace").innerHTML = msg;
  } else {
    const sep = `<span class="sep">${esc(dialect().delimiter)}</span>`;
    const byLine = new Map(r.trace.map((t) => [t.line, t]));
    $("errors-table").innerHTML = table(["line", "errors", "record"], r.error_rows.map((e) => {
      const cells = byLine.get(e.line)?.cells || [];
      const rec = e.row.map((v, i) => {
        const shown = v === "" ? "∅" : esc(v);
        return cells[i]?.error ? `<mark title="${esc(cells[i].error)}">${shown}</mark>` : shown;
      }).join(sep);
      return `<tr><td class="num">${e.line}</td><td class="errs"><ul class="err-list">${e.errors.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></td>` +
        `<td class="rec">${rec}</td></tr>`;
    }));
    $("valid-table").innerHTML = table(["#", ...r.columns], r.valid_rows.map((row, n) =>
      `<tr><td class="num">${n + 1}</td>${row.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`));
    renderTrace(r);
  }
  $("dl-errors").disabled = failed || !r.error_rows.length;
  $("dl-valid").disabled = failed;
  const o = r.outputs || {};
  $("outputs").innerHTML = CONFIG.mode === "browser"
    ? "Runs entirely in your browser with Pyodide. Nothing is uploaded."
    : Object.entries(o).map(([k, v]) => `${esc(k)}: <code>${esc(v)}</code>`).join("<br>");
  if (state.mode === "grid") renderGrid();
}

function renderTrace(r) {
  let firstBad = true;
  $("trace").innerHTML = r.trace.map((t) => {
    const open = !t.valid && firstBad ? " open" : "";
    if (!t.valid) firstBad = false;
    const pill = t.valid ? "<span class='pill ok'>valid</span>" : "<span class='pill bad'>rejected</span>";
    let body;
    if (!t.cells.length) {
      body = `<div class="cell-line"><span>row</span><span></span><div class="chips"><span class="chip bad">${esc(t.errors[0])}</span></div></div>`;
    } else {
      body = t.cells.map((c) =>
        `<div class="cell-line"><span>${esc(c.column)}</span><span class="raw">${c.raw === "" ? "<i>(empty)</i>" : esc(c.raw)}</span>` +
        `<div class="chips">${c.steps.map((st) => `<span class="chip ${st.ok ? "" : "bad"}" title="${esc(st.detail)}">${st.ok ? "✓" : "✗"} ${esc(st.check)}${st.ok ? "" : " · " + esc(st.detail)}</span>`).join("")}</div></div>`).join("");
    }
    return `<details class="trace-row"${open}><summary><b>line ${t.line}</b>${pill}<span class="row-text">${esc(t.row.join(" · "))}</span></summary><div class="trace-body">${body}</div></details>`;
  }).join("") || "<p class='empty'>No rows.</p>";
}

function download(name, text) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------- Wiring ----------

function loadSample(id) {
  const s = state.samples.find((x) => x.id === id);
  if (!s) return;
  $("contract-text").value = s.contract;
  state.source = s.source;
  state.result = null;
  dropUpload();
  setText(s.csv);
  $("about").textContent = s.about;
  runPipeline();
}

function bindTabs(container) {
  container.addEventListener("click", (e) => {
    const tab = e.target.closest(".tab");
    if (!tab) return;
    container.querySelectorAll(".tab").forEach((t) => {
      t.classList.toggle("active", t === tab);
      $(t.dataset.tab).classList.toggle("active", t === tab);
    });
  });
}

async function init() {
  document.querySelectorAll(".tabs").forEach(bindTabs);
  $("mode-grid").onclick = () => setMode("grid");
  $("mode-text").onclick = () => setMode("text");
  $("csv-text").addEventListener("input", (e) => { state.text = e.target.value; if (state.upload) dropUpload(); });
  $("grid-wrap").addEventListener("input", gridEdited);
  $("grid-wrap").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && e.target.closest("[data-c],[data-skip]")) e.preventDefault();
  });
  $("grid-wrap").addEventListener("click", (e) => {
    const del = e.target.closest("[data-del]");
    if (!del) return;
    const recs = records().map((x) => x.fields);
    recs.splice(+del.dataset.del, 1);
    setText(serializeCsv(recs, dialect()));
  });
  $("add-row").onclick = () => {
    const recs = records().map((x) => x.fields);
    const width = Math.max(1, ...recs.map((r) => r.length));
    recs.push(Array(width).fill(""));
    setText(serializeCsv(recs, dialect()));
    const wrap = $("grid-wrap");
    wrap.scrollTop = wrap.scrollHeight;
  };
  $("contract-text").addEventListener("change", () => { if (state.mode === "grid") renderGrid(); });
  $("upload").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const buf = new Uint8Array(await file.arrayBuffer());
    let bin = "";
    for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
    state.source = file.name;
    setText(new TextDecoder("utf-8").decode(buf));
    state.upload = { name: file.name, b64: btoa(bin) };
    $("upload-note").textContent = `${file.name}: the raw bytes are sent and decoded with the contract's encoding. Edit the file to send the editor text instead.`;
    $("upload-note").classList.remove("hidden");
    $("about").textContent = `Uploaded ${file.name}`;
    e.target.value = "";
  };
  $("run").onclick = runPipeline;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runPipeline(); }
  });
  $("dl-errors").onclick = () => state.result && download(state.source.replace(/\.[^.]+$/, "") + ".errors.csv", state.result.errors_csv);
  $("dl-valid").onclick = () => state.result && download(state.source.replace(/\.[^.]+$/, "") + ".valid.csv", state.result.valid_csv);

  state.samples = await api.samples();
  $("sample").innerHTML = state.samples.map((s) => `<option value="${s.id}">${esc(s.title)}</option>`).join("");
  $("sample").onchange = (e) => loadSample(e.target.value);
  renderStages({ stages: [] });
  loadSample(state.samples[0].id);
}

init();
