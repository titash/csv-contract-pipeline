"use strict";
// SSIS-style data flow: components joined by arrows, row counts on the
// arrows, the running component highlighted, and an outcomes summary.
// Pure SVG with a viewBox, so it scales to the panel and never scrolls.

const FLOW_NODES = [
  // id, stage it follows, title, x, y
  ["contract", "contract", "Contract check", 10, 16],
  ["decode", "decode", "Flat File Source", 190, 16],
  ["parse", "parse", "Parse records", 370, 16],
  ["header", "header", "Header check", 550, 16],
  ["rows", "rows", "Validate rows", 10, 181],
  ["route", "route", "Conditional split", 230, 181],
  ["valid", "route", "Valid rows", 520, 136],
  ["errors", "route", "Error rows", 520, 226],
];
const W = 150, H = 66;

const OUTCOMES = {
  notrun: { label: "Not run", color: "#2f6fd6" },
  running: { label: "In progress", color: "#2f6fd6" },
  ok: { label: "Passed", color: "#1f8a4c" },
  warning: { label: "Warning", color: "#c27c00" },
  failed: { label: "Failed", color: "#c2362f" },
  skipped: { label: "Skipped", color: "#c27c00" },
};

function flowIcon(status, x, y) {
  const c = OUTCOMES[status].color;
  switch (status) {
    case "ok":
      return `<circle cx="${x}" cy="${y}" r="7" fill="${c}"/><path d="M${x - 3.5} ${y} l2.4 2.6 l4.6 -5" stroke="#fff" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/>`;
    case "failed":
      return `<circle cx="${x}" cy="${y}" r="7" fill="${c}"/><path d="M${x - 3} ${y - 3} l6 6 M${x + 3} ${y - 3} l-6 6" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/>`;
    case "warning":
      return `<circle cx="${x}" cy="${y}" r="7" fill="${c}"/><path d="M${x} ${y - 4} v5" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/><circle cx="${x}" cy="${y + 3.6}" r="1" fill="#fff"/>`;
    case "skipped":
      return `<path d="M${x} ${y - 7.5} L${x + 8} ${y + 6.5} H${x - 8} Z" fill="${c}" stroke-linejoin="round"/><path d="M${x} ${y - 3} v4.5" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/><circle cx="${x}" cy="${y + 4}" r="0.95" fill="#fff"/>`;
    case "running":
      return `<circle cx="${x}" cy="${y}" r="6" fill="none" stroke="#c9d7f3" stroke-width="2.4"/><path d="M${x} ${y - 6} a6 6 0 0 1 6 6" fill="none" stroke="${c}" stroke-width="2.4" stroke-linecap="round"><animateTransform attributeName="transform" type="rotate" from="0 ${x} ${y}" to="360 ${x} ${y}" dur="0.8s" repeatCount="indefinite"/></path>`;
    default: // not run: blue diamond with "!"
      return `<path d="M${x} ${y - 8} L${x + 8} ${y} L${x} ${y + 8} L${x - 8} ${y} Z" fill="${c}"/><path d="M${x} ${y - 3.6} v4" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/><circle cx="${x}" cy="${y + 3.4}" r="0.95" fill="#fff"/>`;
  }
}

function fmt(n) { return n == null ? "" : Number(n).toLocaleString("en-US"); }

function clip(text, max = 24) {
  text = String(text ?? "");
  return text.length > max ? text.slice(0, max - 1) + "…" : text;
}

// flow: {status: {id: status}, sub: {id: text}, ms: {id: ms}, rows, valid, errors}
function renderFlow(flow) {
  const st = (id) => flow.status[id] || "notrun";
  const box = ([id, , title, x, y]) => {
    const s = st(id);
    const running = s === "running";
    const stroke = running ? OUTCOMES.running.color : s === "notrun" ? "#cfd5df" : OUTCOMES[s].color;
    const fill = { ok: "#f1f9f4", failed: "#fdf0ef", warning: "#fff7e8", skipped: "#fff9ee", running: "#eef3fd" }[s] || "#fbfcfd";
    const ms = flow.ms[id] != null ? `<text x="${x + W - 8}" y="${y + H - 9}" class="f-ms" text-anchor="end">${flow.ms[id]} ms</text>` : "";
    return `<g class="f-node f-${s}">
      <rect x="${x}" y="${y}" width="${W}" height="${H}" rx="8" fill="${fill}" stroke="${stroke}" stroke-width="${running ? 2 : 1.3}" ${running ? 'stroke-dasharray="6 4"' : ""}>
        ${running ? '<animate attributeName="stroke-dashoffset" from="20" to="0" dur="0.6s" repeatCount="indefinite"/>' : ""}
      </rect>
      ${flowIcon(s, x + 16, y + 18)}
      <text x="${x + 30}" y="${y + 22}" class="f-title">${esc(clip(id === "rows" && flow.engine ? `Rows · ${flow.engine}` : title, 19))}</text>
      <text x="${x + 10}" y="${y + 41}" class="f-sub">${esc(clip(flow.sub[id] || OUTCOMES[s].label, 25))}</text>
      ${ms}
    </g>`;
  };
  const arrow = (d, label, lx, ly, kind = "", anchor = "middle") => {
    const cls = kind ? ` f-${kind}` : "";
    const lbl = label === "" || label == null ? "" :
      `<text x="${lx}" y="${ly}" class="f-count${cls}" text-anchor="${anchor}">${esc(label)}</text>`;
    return `<path d="${d}" class="f-arrow${cls}" marker-end="url(#f-head${kind ? "-" + kind : ""})"/>${lbl}`;
  };
  const done = (id) => ["ok", "warning", "skipped"].includes(st(id));
  const rowsLabel = flow.rows != null && (st("rows") !== "notrun") ? `${fmt(flow.rows)} rows` : "";
  const arrows = [
    arrow(`M${10 + W} ${16 + H / 2} H${190 - 2}`, "", 0, 0),
    arrow(`M${190 + W} ${16 + H / 2} H${370 - 2}`, "", 0, 0),
    arrow(`M${370 + W} ${16 + H / 2} H${550 - 2}`, "", 0, 0),
    arrow(`M${550 + W / 2} ${16 + H} V${116} H${10 + W / 2} V${181 - 2}`,
      done("header") ? rowsLabel : "", 300, 110),
    arrow(`M${10 + W} ${181 + H / 2} H${230 - 2}`, rowsLabel, 10 + W + 35, 181 + H / 2 - 6),
    arrow(`M${230 + W} ${181 + H / 2 - 8} C${460} ${206}, ${450} ${136 + H / 2}, ${520 - 2} ${136 + H / 2}`,
      done("route") || st("rows") !== "notrun" ? `${fmt(flow.valid ?? 0)} valid` : "", 452, 160, "ok", "end"),
    arrow(`M${230 + W} ${181 + H / 2 + 8} C${460} ${222}, ${450} ${226 + H / 2}, ${520 - 2} ${226 + H / 2}`,
      done("route") || st("rows") !== "notrun" ? `${fmt(flow.errors ?? 0)} errors` : "", 452, 282, "bad", "end"),
  ];
  const svg = `<svg viewBox="0 0 700 300" class="flow-svg" role="img" aria-label="Data flow">
    <defs>
      <marker id="f-head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="#8a93a3"/></marker>
      <marker id="f-head-ok" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="#1f8a4c"/></marker>
      <marker id="f-head-bad" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="#c2362f"/></marker>
    </defs>
    ${arrows.join("")}
    ${FLOW_NODES.map(box).join("")}
  </svg>`;

  const counts = {};
  FLOW_NODES.forEach(([id]) => { const s = st(id); counts[s] = (counts[s] || 0) + 1; });
  const order = ["notrun", "running", "ok", "warning", "failed", "skipped"];
  const outcomes = order.filter((k) => counts[k]).map((k) =>
    `<span class="oc"><svg viewBox="-9 -9 18 18" width="16" height="16">${flowIcon(k, 0, 0)}</svg>${counts[k]} ${OUTCOMES[k].label}</span>`).join("");
  return `${svg}<div class="outcomes"><b>Outcomes</b>${outcomes}</div>`;
}

// Turn pipeline stage results into flow node statuses and subtitles.
function flowFromStages(flow, stage) {
  const id = stage.name;
  flow.status[id] = stage.status;
  if (stage.ms != null) flow.ms[id] = stage.ms;
  const d = stage.detail || [];
  const sub = {
    contract: () => d[0] && d[0].replace(/ v[\d.]+,/, ","),
    decode: () => (d[0] || "").replace(" decoded as ", " · "),
    parse: () => (d[0] || "").replace(", skipped 0 row(s)", "").replace(", qualifier", " ·"),
    header: () => stage.status === "failed" ? "header does not match" : stage.status === "skipped" ? "no header row" : "matches contract",
    rows: () => `${fmt(flow.rows)} checked · ${fmt(flow.errors)} rejected`,
    route: () => "valid / errors split",
  }[id];
  if (stage.status === "running" && id === "rows" && flow.engine) flow.sub.rows = `running ${flow.engine}…`;
  if (stage.status !== "running" && sub) flow.sub[id] = sub();
  if (stage.status === "failed") flow.sub[id] = flow.sub[id] || "failed";
  if (id === "route" && stage.status !== "running") {
    flow.status.valid = "ok";
    flow.sub.valid = `${fmt(flow.valid)} rows written`;
    flow.status.errors = flow.errors ? "ok" : "skipped";
    flow.sub.errors = flow.errors ? `quarantine · ${fmt(flow.errors)} rows` : "no error rows";
  }
}

function newFlow() {
  return { status: {}, sub: {}, ms: {}, rows: null, valid: null, errors: null, engine: null };
}
