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

let worker = null;
let workerReady = null;
let runSeq = 0;
const pending = new Map();

function startWorker() {
  if (workerReady) return workerReady;
  worker = new Worker("pyodide-worker.js", { type: "module" });
  workerReady = new Promise((resolve, reject) => {
    worker.onmessage = ({ data: m }) => {
      if (m.type === "ready") return resolve();
      const p = pending.get(m.id);
      if (!p) { if (m.type === "error") reject(new Error(m.error)); return; }
      if (m.type === "event") p.onEvent(m.event);
      else if (m.type === "result") { pending.delete(m.id); p.resolve(m.result); }
      else if (m.type === "error") { pending.delete(m.id); p.reject(new Error(m.error)); }
    };
    worker.onerror = (e) => reject(new Error(e.message || "worker failed"));
  });
  worker.postMessage({ type: "init", config: CONFIG });
  return workerReady;
}

async function readNdjson(res, onEvent) {
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "", result = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (value) buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      if (!line.trim()) continue;
      const ev = JSON.parse(line);
      if (ev.type === "result") result = ev.result; else onEvent(ev);
    }
    if (done) break;
  }
  if (!result) throw new Error("the run ended without a result");
  return result;
}

const SHORT = { python: "Python", stream: "Stream", polars: "Polars", duckdb: "DuckDB", rust: "Rust", csharp: "C#" };

const api = {
  async engines() {
    if (CONFIG.mode === "browser") return [{ id: "python", label: "Python, in memory", available: true }];
    return (await fetch("api/engines")).json();
  },
  async compare(body) {
    const res = await fetch("api/compare", { method: "POST", body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
  },
  async samples() {
    const res = await fetch(CONFIG.mode === "browser" ? "samples.json" : "api/samples");
    return res.json();
  },
  // Runs the pipeline and calls onEvent for every progress event.
  async run(body, onEvent) {
    if (CONFIG.mode !== "browser") {
      const res = await fetch("api/run-stream", { method: "POST", body: JSON.stringify(body) });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.error || res.statusText);
      }
      return readNdjson(res, onEvent);
    }
    if (!workerReady) onEvent({ type: "loading" });
    await startWorker();
    const data = body.csv_b64
      ? Uint8Array.from(atob(body.csv_b64), (c) => c.charCodeAt(0))
      : body.csv;
    const id = ++runSeq;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject, onEvent });
      worker.postMessage({ type: "run", id, contract: body.contract, data, source: body.source });
    });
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

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let flow = null;
let runToken = 0;

function drawFlow() { $("flow").innerHTML = renderFlow(flow || newFlow()); }

// Progress events arrive faster than the eye can follow on small files.
// In slow motion each step stays on screen for a moment; the counts and
// order are the real ones from the run.
function makePacer(token) {
  const queue = [];
  let busy = false, idle = Promise.resolve();
  let release = null;
  const slow = () => $("slowmo").checked;
  async function pump() {
    busy = true;
    while (queue.length && token === runToken) {
      const e = queue.shift();
      if (e.type === "loading") {
        flow.sub.contract = "loading Python…";
        flow.status.contract = "running";
      } else if (e.type === "rows") {
        flow.rows = e.rows; flow.valid = e.valid; flow.errors = e.errors;
        flow.sub.rows = `${fmt(e.rows)} checked · ${fmt(e.errors)} rejected`;
      } else if (e.type === "stage") {
        flowFromStages(flow, e);
      }
      drawFlow();
      if (slow() && e.type === "stage") await sleep(e.status === "running" ? 380 : 120);
    }
    busy = false;
    if (release && !queue.length) { release(); release = null; }
  }
  return {
    push(e) { queue.push(e); if (!busy) pump(); },
    drained() { return busy || queue.length ? new Promise((r) => { release = r; }) : Promise.resolve(); },
  };
}

function requestBody() {
  const body = { contract: $("contract-text").value, source: state.source, engine: $("engine").value || "python" };
  if (state.upload) body.csv_b64 = state.upload.b64; else body.csv = state.text;
  return body;
}

async function compareEngines() {
  const btn = $("compare");
  btn.disabled = true; btn.textContent = "Comparing…";
  $("engines-tab").classList.remove("hidden");
  $("engines-tab").click();
  $("engines-table").innerHTML = "<p class='empty'>Running every engine…</p>";
  try {
    const rows = await api.compare(requestBody());
    const ms = (sec) => sec == null ? "" : sec < 1 ? `${Math.round(sec * 1000)} ms` : `${sec.toFixed(2)} s`;
    $("engines-table").innerHTML = table(["engine", "result", "rows", "valid", "rejected", "time", "peak memory", "matches"], rows.map((r) => {
      if (!r.available) return `<tr class="muted"><td>${esc(r.label)}</td><td colspan="7">not available: ${esc(r.note)}</td></tr>`;
      const match = r.matches_reference === true ? "<span class='pill ok'>yes</span>"
        : r.matches_reference === false ? `<span class='pill bad' title="${esc(r.note)}">no</span>` : "–";
      const status = { passed: "passed", passed_with_errors: "passed, errors split", failed: "failed" }[r.status] || r.status;
      const note = r.status === "failed" && r.note ? `<div class="hint">${esc(r.note)}</div>` : "";
      return `<tr><td>${esc(r.label)}</td><td>${esc(status)}${note}</td><td class="n">${fmt(r.rows)}</td><td class="n">${fmt(r.valid)}</td><td class="n">${fmt(r.errors)}</td>` +
        `<td class="n">${ms(r.seconds)}</td><td class="n">${r.peak_mb == null ? "in server" : r.peak_mb + " MB"}</td><td>${match}</td></tr>`;
    }));
  } catch (err) {
    $("engines-table").innerHTML = `<p class="banner failed">Compare failed: ${esc(err.message)}</p>`;
  } finally {
    btn.disabled = false; btn.textContent = "Compare engines";
  }
}

async function runPipeline() {
  const btn = $("run");
  btn.disabled = true; btn.textContent = "Running…";
  const token = ++runToken;
  flow = newFlow();
  const engine = $("engine").value || "python";
  if (engine !== "python") flow.engine = SHORT[engine];
  drawFlow();
  const pacer = makePacer(token);
  const body = requestBody();
  try {
    const data = await api.run(body, (e) => pacer.push(e));
    await pacer.drained();
    if (token !== runToken) return;
    // Steps after a failure never ran
    state.result = data;
    renderResult(data);
  } catch (err) {
    await pacer.drained();
    state.result = null;
    $("stages").innerHTML = `<li class="banner failed">Request failed: ${esc(err.message)}</li>`;
    $("flow").innerHTML = `<p class="banner failed">Request failed: ${esc(err.message)}</p>`;
  } finally {
    if (token === runToken) { btn.disabled = false; btn.textContent = "Run pipeline"; }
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
  flow = flow || newFlow();
  const s0 = r.summary;
  flow.rows = s0.rows; flow.valid = s0.valid; flow.errors = s0.errors;
  r.stages.forEach((st) => flowFromStages(flow, st));
  drawFlow();
  const failed = r.status === "failed";
  const s = r.summary;
  $("summary").classList.toggle("hidden", failed);
  $("s-rows").textContent = s.rows;
  $("s-valid").textContent = s.valid;
  $("s-errors").textContent = s.errors;
  $("s-rate").textContent = (s.error_rate * 100).toFixed(1) + "%";
  $("n-errors").textContent = failed ? "" : s.errors;
  $("n-valid").textContent = failed ? "" : s.valid;

  const eng = r.engine;
  $("engine-line").classList.toggle("hidden", !eng);
  if (eng) {
    const t = eng.seconds == null ? "" : ` in ${eng.seconds < 1 ? Math.round(eng.seconds * 1000) + " ms" : eng.seconds.toFixed(2) + " s"}`;
    const mem = eng.peak_mb ? `, peak memory ${eng.peak_mb} MB` : "";
    const match = !eng.ran ? esc(eng.note || "")
      : eng.error ? `<span class="pill bad">failed</span> ${esc(eng.error)}`
      : eng.matches_reference ? "<span class='pill ok'>matches the Python reference</span>"
      : `<span class='pill bad'>differs from the Python reference</span> ${esc(eng.comparison || "")}`;
    $("engine-line").innerHTML = eng.ran
      ? `Rows checked by <b>${esc(eng.label)}</b>${t + mem}. ${match}`
      : `<b>${esc(eng.label)}</b> did not run: ${match}.`;
  }
  $("trace-hint").textContent = eng && eng.ran
    ? `The trace comes from the Python reference, which runs alongside ${eng.label} to explain each decision. The engine itself returns only valid.csv and errors.csv.`
    : "Every check that ran on every cell, in order. The first failing check is the reason a value was rejected.";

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
  renderDestination(r);
  $("dl-errors").disabled = failed || !r.error_rows.length;
  $("dl-valid").disabled = failed;
  const o = r.outputs || {};
  $("outputs").innerHTML = CONFIG.mode === "browser"
    ? "Runs entirely in your browser with Pyodide. Nothing is uploaded."
    : Object.entries(o).map(([k, v]) => `${esc(k)}: <code>${esc(v)}</code>`).join("<br>");
  if (state.mode === "grid") renderGrid();
}

function renderDestination(r) {
  const d = r.destination;
  const tab = $("dest-tab");
  tab.classList.toggle("hidden", !d);
  if (!d) {
    if (tab.classList.contains("active")) document.querySelector('[data-tab="errors-pane"]').click();
    return;
  }
  const valid = r.summary ? r.summary.valid : 0, errs = r.summary ? r.summary.errors : 0;
  $("dest-about").innerHTML =
    `<b>${esc(d.dialect)}</b> · table <code>${esc(d.table)}</code> · mode <b>${esc(d.mode)}</b>. ` +
    `A load would write ${fmt(valid)} valid rows${errs ? ` and ${fmt(errs)} rejected rows to the errors table` : ""}, in one transaction. ` +
    (d.child_tables && d.child_tables.length
      ? `Array columns go to child tables, one row per item: ${d.child_tables.map((t) => `<code>${esc(t)}</code>`).join(", ")}. `
      : "") +
    `This page only shows the SQL. Run the load with <code>python -m csv_contract CONTRACT CSV --load</code> or Docker (see the README).`;
  $("dest-steps").innerHTML = d.steps.map((s) => `<li><pre>${esc(s)}</pre></li>`).join("");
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
  if ($("engines-tab").classList.contains("active")) document.querySelector('[data-tab="errors-pane"]').click();
  $("engines-tab").classList.add("hidden");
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
  const setView = (v) => {
    $("view-flow").classList.toggle("active", v === "flow");
    $("view-stages").classList.toggle("active", v === "stages");
    $("flow").classList.toggle("hidden", v !== "flow");
    $("stages").classList.toggle("hidden", v !== "stages");
  };
  $("view-flow").onclick = () => setView("flow");
  $("view-stages").onclick = () => setView("stages");
  drawFlow();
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
  $("compare").onclick = compareEngines;
  const engines = await api.engines().catch(() => [{ id: "python", label: "Python, in memory", available: true }]);
  $("engine").innerHTML = engines.map((e) => `<option value="${e.id}" ${e.available ? "" : "disabled"}>${esc(e.label)}${e.available ? "" : " (not installed)"}</option>`).join("");
  document.querySelectorAll(".server-only").forEach((el) => el.classList.toggle("hidden", engines.length < 2));
  $("engine").onchange = runPipeline;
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
