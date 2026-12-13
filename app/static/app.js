"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ACTIVE = ["queued", "starting", "downloading", "verifying", "waiting", "hashing", "uploading", "creating"];
const RUNNING = ACTIVE.filter((x) => x !== "queued");
const lsGet = (k, d) => { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } };

function suggestName(repo, quant, adapter) {
  const raw = repo.split("/").pop();
  let base = raw.replace(/[-_.]?gguf$/i, "").toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[-._]+|[-._]+$/g, "") || "model";
  let tag = (quant || "latest").toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "latest";
  if (adapter) {
    let a = adapter.split("/").pop().replace(/\.gguf$/i, "");
    const prefix = raw.replace(/-GGUF$/, "");
    if (a.toLowerCase().startsWith(prefix.toLowerCase())) a = a.slice(prefix.length).replace(/^[-_.]/, "");
    a = a.toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 30);
    if (a) tag += "-" + a;
  }
  return base + ":" + tag;
}
const ollamaOn = () => !!(state.settings && state.settings.ollama_url);

const state = { addOllama: lsGet("addOllama", false), ollamaModels: null, ollamaError: null, info: null, selected: new Set(), extras: new Set(), settings: {}, disk: null, library: [], jobs: [], tab: "queue", openLib: new Set(), openJobs: new Set() };

// ------------------------------------------------------------------ helpers
function fmtBytes(n) {
  if (!n && n !== 0) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return (i >= 3 ? n.toFixed(n < 10 ? 2 : 1) : Math.round(n)) + " " + u[i];
}
function fmtNum(n) {
  if (n == null) return "–";
  if (n >= 1e9) return (n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + "B";
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
  return String(n);
}
function fmtTime(s) {
  if (!isFinite(s) || s <= 0) return "–";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${sec}s` : `${sec}s`;
}
function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "err" ? 8000 : 4000);
}
async function api(path, opts = {}) {
  const r = await fetch("/api/" + path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data;
  try { data = await r.json(); } catch { data = {}; }
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}
const bitsClass = (b) => (b ? "b" + b : "");

// ------------------------------------------------------------------ inspect
$("#inspect-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const url = $("#url").value.trim();
  if (!url) return $("#url").focus();
  const btn = $("#btn-inspect");
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>';
  try {
    const info = await api("inspect", { body: { url } });
    state.info = info;
    state.selected = new Set(info.preselect);
    state.extras = new Set(info.extras.filter((x) => x.kind === "info" && /readme/i.test(x.path)).map((x) => x.path));
    if (!state.selected.size && info.kind !== "gguf" && info.options.length) state.selected.add(info.options[0].id);
    renderInspect();
  } catch (err) {
    $("#inspect-result").innerHTML = `<p class="err" style="color:var(--err)">${esc(err.message)}</p>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "Inspect";
  }
});

function onDisk(repo) {
  const m = state.library.find((x) => x.repo.toLowerCase() === repo.toLowerCase());
  return m ? new Set(m.files.map((f) => f.path)) : new Set();
}

function fitBadge(size) {
  const mem = +state.settings.memory_gb || 0;
  if (!mem) return "";
  const need = size / 1e9 * 1.15 + 0.5; // weights + KV cache headroom (rough)
  if (need <= mem * 0.9) return '<span class="fit y" title="Should fit with room for context">● fits</span>';
  if (need <= mem * 1.05) return '<span class="fit t" title="Tight – small context only">● tight</span>';
  return '<span class="fit n" title="Larger than your memory – will spill to CPU/RAM or fail">● too big</span>';
}

// Small, safe markdown renderer for model cards (input is escaped first).
function mdToHtml(md) {
  const inline = (t) => esc(t)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/(^|\s)(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  const out = [];
  const lines = md.split("\n");
  for (let n = 0; n < lines.length; n++) {
    const l = lines[n];
    if (/^```/.test(l)) {
      const code = [];
      while (++n < lines.length && !/^```/.test(lines[n])) code.push(lines[n]);
      out.push(`<pre>${esc(code.join("\n"))}</pre>`);
    } else if (/^#{1,6}\s/.test(l)) {
      const lvl = Math.min(6, l.match(/^#+/)[0].length + 2);
      out.push(`<h${lvl}>${inline(l.replace(/^#+\s*/, ""))}</h${lvl}>`);
    } else if (/^\s*\|/.test(l)) {
      const rows = [];
      for (; n < lines.length && /^\s*\|/.test(lines[n]); n++) rows.push(lines[n]);
      n--;
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r));
      out.push(`<div class="table-wrap"><table class="md">${body.map((r, k) => `<tr>${cells(r).map((c) => k === 0 ? `<th>${inline(c)}</th>` : `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</table></div>`);
    } else if (/^\s*([-*+]|\d+\.)\s/.test(l)) {
      const items = [];
      for (; n < lines.length && /^\s*([-*+]|\d+\.)\s/.test(lines[n]); n++) items.push(lines[n].replace(/^\s*([-*+]|\d+\.)\s/, ""));
      n--;
      out.push(`<ul>${items.map((x) => `<li>${inline(x)}</li>`).join("")}</ul>`);
    } else if (/^>\s?/.test(l)) {
      out.push(`<blockquote>${inline(l.replace(/^>\s?/, ""))}</blockquote>`);
    } else if (l.trim()) {
      const para = [l];
      while (n + 1 < lines.length && lines[n + 1].trim() && !/^(#|```|\s*\||\s*([-*+]|\d+\.)\s|>)/.test(lines[n + 1])) para.push(lines[++n]);
      out.push(`<p>${inline(para.join(" "))}</p>`);
    }
  }
  return out.join("");
}

function aboutBlock(i) {
  const a = i.about || {};
  const c = i.compat || {};
  const base = a.base && a.base.summary ? a.base : null;
  const summary = a.summary
    ? `<p class="about-text">${esc(a.summary)}</p>`
    : (base ? "" : '<p class="muted about-text">The model card has no description.</p>');
  const baseTxt = base
    ? `<p class="about-text">${a.summary ? "<b>Original model:</b> " : ""}${esc(base.summary)} <span class="muted">– from the <a href="${esc(base.url)}" target="_blank" rel="noopener">${esc(base.repo)}</a> model card</span></p>`
    : "";
  const works = (c.works_with || []).length
    ? `<div class="works"><span class="muted">Works with:</span> ${c.works_with.map((w) => `<span class="chip ok-chip">${esc(w)}</span>`).join("")}</div>` : "";
  const notes = (c.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
  const facts = [
    c.architecture && `architecture <b>${esc(c.architecture)}</b>`,
    (i.languages || []).length && `languages <b>${esc(i.languages.join(", "))}</b>`,
  ].filter(Boolean).join(" · ");
  return `<div class="about">
    <div class="about-title">About this model</div>
    ${summary}${baseTxt}
    ${works}
    ${notes ? `<ul class="notes">${notes}</ul>` : ""}
    ${facts ? `<p class="muted facts">${facts}</p>` : ""}
    ${a.card ? `<details class="mcard"><summary>${base ? "Full model card (this repo)" : "Full model card"}</summary><div class="md-body">${mdToHtml(a.card)}</div></details>` : ""}
  </div>`;
}

function renderInspect() {
  const i = state.info;
  if (!i) return ($("#inspect-result").innerHTML = "");
  const have = onDisk(i.repo);
  const mem = +state.settings.memory_gb || 0;
  const badges = [
    i.params && `<span class="badge"><b>${fmtNum(i.params)}</b> params</span>`,
    i.architecture && `<span class="badge">arch <b>${esc(i.architecture)}</b></span>`,
    i.context_length && `<span class="badge">ctx <b>${fmtNum(i.context_length)}</b></span>`,
    i.precision && `<span class="badge accent">${esc(i.precision)}</span>`,
    i.pipeline && `<span class="badge">${esc(i.pipeline)}</span>`,
    i.license && `<span class="badge">license <b>${esc(i.license)}</b></span>`,
    i.downloads != null && `<span class="badge">↓ <b>${fmtNum(i.downloads)}</b>/mo</span>`,
    i.likes != null && `<span class="badge">♥ <b>${fmtNum(i.likes)}</b></span>`,
    i.gated && `<span class="badge warn">gated – needs token</span>`,
    i.private && `<span class="badge warn">private</span>`,
    i.revision !== "main" && `<span class="badge warn">revision ${esc(i.revision)}</span>`,
  ].filter(Boolean).join("");

  const rows = i.options.map((o) => {
    const sel = state.selected.has(o.id);
    const got = o.files.length && o.files.every((f) => have.has(f.path));
    return `<tr class="opt ${sel ? "sel" : ""}" data-id="${esc(o.id)}">
      <td><input type="checkbox" ${sel ? "checked" : ""} tabindex="-1"></td>
      <td class="q">${esc(o.label)}</td>
      <td>${o.bits ? `<span class="bits ${bitsClass(o.bits)}">${o.bits}-bit</span>` : `<span class="muted">${esc(o.format)}</span>`}</td>
      <td class="num">${fmtBytes(o.size)}</td>
      <td class="num hide-sm">${o.files.length}${o.split ? ' <span class="muted">files</span>' : ""}</td>
      <td class="hide-sm muted">${esc(o.note || "")}</td>
      ${mem ? `<td>${fitBadge(o.size)}</td>` : ""}
      <td>${got ? '<span class="ondisk">✓ on disk</span>' : ""}</td>
    </tr>`;
  }).join("");

  const extras = i.extras.length ? `<div class="extras">${i.extras.map((x) => `
      <label class="check"><input type="checkbox" class="extra" value="${esc(x.path)}" ${state.extras.has(x.path) ? "checked" : ""}>
      ${esc(x.label)} <span class="muted">${fmtBytes(x.size)}</span></label>`).join("")}</div>` : "";

  const findBtn = i.kind !== "gguf"
    ? `<div style="margin-top:14px"><button class="ghost small" id="btn-find-q">Find GGUF (quantized) versions of this model</button><div class="quantized-list" id="qlist"></div></div>`
    : (i.base_model ? `<p class="hint">Quantized from <a href="#" data-load="${esc(i.base_model)}">${esc(i.base_model)}</a></p>` : "");

  $("#inspect-result").innerHTML = `
    <div class="model-head">
      <div>
        <h2><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.repo)}</a></h2>
        <span class="muted">${i.file_count} files · ${fmtBytes(i.total_size)} total in repo${i.kind === "gguf" ? ` · ${i.options.length} sizes` : ""}</span>
        <div class="badges">${badges}</div>
      </div>
    </div>
    ${aboutBlock(i)}
    ${i.kind === "gguf" ? `<p class="hint">Pick one or more sizes. Lower bits = smaller and faster, but less accurate. <b>Q4_K_M</b> is the usual sweet spot; Q5/Q6 if you have room.</p>` : `<p class="hint">This repo isn't GGUF, so its precision (${esc(i.precision || "as published")}) is fixed. Look for a GGUF version below if you want to pick a size.</p>`}
    <div class="table-wrap"><table class="opts">
      <thead><tr><th>${i.kind === "gguf" && i.options.length > 1 ? '<label class="sel-all" title="Select all sizes"><input type="checkbox" id="sel-all"><span>All</span></label>' : ""}</th><th>Size / quant</th><th>Bits</th><th class="num">Download</th><th class="num hide-sm">Files</th><th class="hide-sm">Notes</th>${mem ? `<th>${mem} GB</th>` : ""}<th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    ${extras}
    ${i.kind === "gguf" ? `<label class="check ollama-opt"><input type="checkbox" id="add-ollama" ${state.addOllama && ollamaOn() ? "checked" : ""} ${ollamaOn() ? "" : "disabled"}>
      Add to Ollama when finished <span class="muted">${ollamaOn() ? `– each size becomes its own Ollama model, e.g. <code>${esc(suggestName(i.repo, (i.options[0] || {}).label))}</code>` : "– set the Ollama address in Settings (⚙) to use this"}</span></label>` : ""}
    ${findBtn}
    <div class="dl-bar">
      <div class="sum" id="sel-sum"></div>
      <button class="primary" id="btn-download">Download selected</button>
    </div>`;
  updateSum();

  if ($("#sel-all")) $("#sel-all").addEventListener("change", (e) => {
    const on = e.target.checked;
    i.options.forEach((o) => (on ? state.selected.add(o.id) : state.selected.delete(o.id)));
    $$("tr.opt").forEach((tr) => { tr.classList.toggle("sel", on); $("input", tr).checked = on; });
    updateSum();
  });
  $$("tr.opt").forEach((tr) => tr.addEventListener("click", () => {
    const id = tr.dataset.id;
    state.selected.has(id) ? state.selected.delete(id) : state.selected.add(id);
    tr.classList.toggle("sel");
    $("input", tr).checked = state.selected.has(id);
    updateSum();
  }));
  $$("input.extra").forEach((cb) => cb.addEventListener("change", () => {
    cb.checked ? state.extras.add(cb.value) : state.extras.delete(cb.value);
    updateSum();
  }));
  $("#btn-download").addEventListener("click", startDownload);
  if ($("#add-ollama")) $("#add-ollama").addEventListener("change", (e) => { state.addOllama = e.target.checked; lsSet("addOllama", state.addOllama); });
  const fb = $("#btn-find-q");
  if (fb) fb.addEventListener("click", findQuantized);
  $$("[data-load]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); loadRepo(a.dataset.load); }));
}

function selectionItems() {
  const i = state.info;
  const extras = i.extras.filter((x) => state.extras.has(x.path)).map(({ path, size, sha256 }) => ({ path, size, sha256 }));
  const items = i.options.filter((o) => state.selected.has(o.id)).map((o) => ({
    label: o.label,
    files: o.files.map(({ path, size, sha256 }) => ({ path, size, sha256 })),
  }));
  if (extras.length) {
    if (items.length) items[0].files.push(...extras.filter((x) => !items[0].files.some((f) => f.path === x.path)));
    else items.push({ label: "extras", files: extras });
  }
  return items;
}

function syncSelectAll() {
  const box = $("#sel-all");
  if (!box || !state.info) return;
  const n = state.info.options.filter((o) => state.selected.has(o.id)).length;
  box.checked = n > 0 && n === state.info.options.length;
  box.indeterminate = n > 0 && n < state.info.options.length;
}

function updateSum() {
  syncSelectAll();
  const items = selectionItems();
  const have = onDisk(state.info.repo);
  const size = items.flatMap((x) => x.files).filter((f) => !have.has(f.path)).reduce((a, f) => a + f.size, 0);
  const free = state.disk ? state.disk.free : null;
  const warn = free != null && size > free ? ` <span style="color:var(--err)">– only ${fmtBytes(free)} free!</span>` : (free != null ? ` <span class="muted">of ${fmtBytes(free)} free</span>` : "");
  const allThere = items.length && size === 0 && items.flatMap((x) => x.files).every((f) => have.has(f.path));
  $("#sel-sum").innerHTML = !items.length ? '<span class="muted">Nothing selected</span>'
    : allThere ? '<span class="ondisk">✓ Everything selected is already on disk</span>'
    : `<b>${fmtBytes(size)}</b> to download${warn}`;
  $("#btn-download").disabled = !items.length || allThere;
}

async function startDownload() {
  const i = state.info;
  const items = selectionItems();
  if (!items.length) return;
  if (i.kind === "gguf" && state.addOllama && ollamaOn()) {
    items.forEach((it) => { if (it.label !== "extras") it.ollama = { name: suggestName(i.repo, it.label) }; });
  }
  try {
    const jobs = await api("download", { body: { repo: i.repo, revision: i.revision, sha: i.sha, url: i.url, items } });
    toast(`Queued ${jobs.length} download${jobs.length > 1 ? "s" : ""} from ${i.repo}`, "ok");
    state.selected.clear();
    $$("tr.opt").forEach((tr) => { tr.classList.remove("sel"); $("input", tr).checked = false; });
    updateSum();
    switchTab("queue");
    poll(true);
  } catch (err) { toast(err.message, "err"); }
}

async function findQuantized() {
  const btn = $("#btn-find-q");
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> Searching…';
  try {
    const list = await api("quantized", { body: { repo: state.info.repo } });
    $("#qlist").innerHTML = list.length
      ? list.map((m) => `<button class="ghost" data-load="${esc(m.id)}"><span>${esc(m.id)}</span><span class="muted">↓ ${fmtNum(m.downloads)}</span></button>`).join("")
      : '<p class="muted">No GGUF versions found.</p>';
    $$("#qlist [data-load]").forEach((b) => b.addEventListener("click", () => loadRepo(b.dataset.load)));
    btn.remove();
  } catch (err) {
    toast(err.message, "err");
    btn.disabled = false;
    btn.textContent = "Find GGUF (quantized) versions of this model";
  }
}

function loadRepo(id) {
  $("#url").value = "https://huggingface.co/" + id;
  $("#inspect-form").requestSubmit();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

// ------------------------------------------------------------------ jobs
function renderJobs() {
  const jobs = state.jobs;
  const active = jobs.filter((j) => ACTIVE.includes(j.status));
  $("#queue-count").textContent = active.length || "";
  const speed = jobs.reduce((a, j) => a + (j.speed || 0), 0);
  $("#queue-summary").textContent = active.length ? `${active.length} active · ${fmtBytes(speed)}/s` : jobs.length ? "All quiet" : "";
  $("#btn-clear").classList.toggle("hidden", !jobs.some((j) => ["done", "cancelled"].includes(j.status)));
  if (!jobs.length) {
    $("#jobs").innerHTML = '<div class="empty">No downloads yet. Paste a link above to get started.</div>';
    return;
  }
  $("#jobs").innerHTML = jobs.map((j) => {
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : (j.status === "done" ? 100 : 0);
    const eta = j.speed > 0 ? (j.total - j.done) / j.speed : NaN;
    const btns = [];
    if (ACTIVE.includes(j.status)) btns.push(["pause", "Pause"]);
    if (["paused", "error", "cancelled"].includes(j.status)) btns.push(["resume", j.status === "paused" ? "Resume" : "Retry"]);
    if (!["done", "cancelled"].includes(j.status)) btns.push(["cancel", "Cancel", "danger"]);
    if (!RUNNING.includes(j.status)) btns.push(["remove", "Remove"]);
    const doneFiles = j.files.filter((f) => f.status === "done").length;
    const dur = j.finished && j.started ? j.finished - j.started : 0;
    return `<div class="job ${j.status}" data-id="${j.id}">
      <div class="job-top">
        <div class="job-title">
          <div class="name">${esc(j.repo)}<span class="q">${esc(j.label)}</span>${j.kind === "ollama" ? `<span class="to-ollama">→ Ollama <b>${esc(j.ollama_name)}</b></span>` : ""}</div>
          <div class="msg">${esc(j.message || "")}</div>
        </div>
        <span class="pill ${j.status}">${j.status}</span>
        <div class="job-btns">${btns.map(([a, t, c]) => `<button class="small ghost ${c || ""}" data-act="${a}">${t}</button>`).join("")}</div>
      </div>
      <div class="progress"><div style="width:${pct.toFixed(1)}%"></div></div>
      <div class="job-stats">
        <span><b>${pct.toFixed(1)}%</b></span>
        <span><b>${fmtBytes(j.done)}</b> / ${fmtBytes(j.total)}</span>
        ${["downloading", "uploading"].includes(j.status) ? `<span><b>${fmtBytes(j.speed)}/s</b></span><span>ETA <b>${fmtTime(eta)}</b></span>` : ""}
        ${j.status === "paused" && j.done && j.kind !== "ollama" ? `<span>partial files kept – Resume continues from ${fmtBytes(j.done)}</span>` : ""}
        ${j.status === "done" && dur ? `<span>took <b>${fmtTime(dur)}</b> · avg ${fmtBytes(j.total / dur)}/s</span>` : ""}
        <span>${doneFiles}/${j.files.length} files</span>
      </div>
      ${j.error ? `<div class="err">${esc(j.error)}</div>` : ""}
      <details class="files" ${state.openJobs.has(j.id) ? "open" : ""}><summary>Files · ${j.kind === "ollama" ? "sent from" : "saved to"} <span class="path">${esc(j.dest)}</span></summary><ul>
        ${j.files.map((f) => `<li><span>${esc(f.path)}</span><span>${f.status === "done" ? `<span class="ok">✓${f.verified ? " sha256" : f.skipped ? (j.kind === "ollama" ? " already in Ollama" : " already there") : ""}</span>` : `${fmtBytes(f.done)} / ${fmtBytes(f.size)}`}</span></li>`).join("")}
      </ul></details>
    </div>`;
  }).join("");
}

$("#jobs").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const id = b.closest(".job").dataset.id;
  const act = b.dataset.act;
  const job = state.jobs.find((x) => x.id === id) || {};
  if (act === "cancel" && job.kind !== "ollama" && !confirm("Cancel this download and delete the partial files?")) return;
  try { await api(`jobs/${id}/${act}`, { body: {} }); poll(true); } catch (err) { toast(err.message, "err"); }
});
$("#jobs").addEventListener("toggle", (e) => {
  const job = e.target.closest(".job");
  if (!job) return;
  e.target.open ? state.openJobs.add(job.dataset.id) : state.openJobs.delete(job.dataset.id);
}, true);
$("#btn-clear").addEventListener("click", async () => { await api("jobs/clear", { body: {} }); poll(true); });

// ------------------------------------------------------------------ library
function fmtChips(m) {
  const ext = new Set(m.files.map((f) => (f.path.match(/\.(safetensors|gguf|bin|pth|onnx|npz)$/i) || [])[1]).filter(Boolean).map((x) => x.toLowerCase()));
  return [...ext];
}
function ollamaBox(m) {
  if (!m.groups || !m.groups.length) return "";
  const live = state.ollamaModels;
  const norm = (n) => (n.includes(":") ? n : n + ":latest");
  const rows = m.groups.map((g) => {
    const names = g.ollama_names || [];
    const inOllama = live ? names.filter((n) => live.includes(norm(n))) : names;
    const stateTxt = inOllama.length
      ? `<span class="ok">✓ in Ollama as ${inOllama.map((n) => `<code>${esc(n)}</code>`).join(", ")}</span>`
      : names.length && live ? '<span class="muted">was added, no longer in Ollama</span>' : '<span class="muted">not in Ollama</span>';
    return `<div class="ol-row"><span class="chip">${esc(g.quant)}</span><span class="num">${fmtBytes(g.size)}</span>${g.files.length > 1 ? `<span class="muted">${g.files.length} parts</span>` : ""}
      <span class="ol-state">${stateTxt}</span>
      <button class="small ghost" data-ol="${esc(g.quant)}">Add to Ollama…</button></div>`;
  }).join("");
  return `<div class="ol-box"><div class="ol-title">Use with Ollama ${state.ollamaError ? `<span class="muted" title="${esc(state.ollamaError)}">· Ollama not reachable</span>` : !ollamaOn() ? '<span class="muted">· set the Ollama address in Settings for one-click import, or use the manual steps</span>' : ""}</div>${rows}</div>`;
}

function renderLibrary() {
  const f = $("#lib-filter").value.trim().toLowerCase();
  const list = state.library.filter((m) => !f || m.repo.toLowerCase().includes(f));
  const total = state.library.reduce((a, m) => a + m.size, 0);
  $("#lib-count").textContent = state.library.length || "";
  if (!state.library.length) {
    $("#library").innerHTML = '<div class="empty">Nothing downloaded yet.</div>';
    return;
  }
  $("#library").innerHTML = `<p class="muted" style="margin:0 0 10px">${state.library.length} models · ${fmtBytes(total)}</p>` + list.map((m) => {
    const [owner, name] = m.repo.split("/");
    const open = state.openLib.has(m.repo);
    return `<div class="lib" data-repo="${esc(m.repo)}">
      <div class="lib-head">
        <div class="name"><small>${esc(owner)} /</small> ${esc(name)}</div>
        <div class="chips">${(m.quants.length ? m.quants : fmtChips(m)).map((q) => `<span class="chip">${esc(q)}</span>`).join("")}</div>
        <span class="num">${fmtBytes(m.size)}</span>
        ${m.partial ? `<span class="muted" title="Unfinished .part files">+${fmtBytes(m.partial)} partial</span>` : ""}
      </div>
      <div class="lib-body ${open ? "" : "hidden"}">
        ${ollamaBox(m)}
        ${m.files.map((x) => `<div class="lib-file"><span class="p">${esc(x.path)}</span><span class="num">${fmtBytes(x.size)}</span>
            <button class="small ghost danger" data-del="${esc(x.path)}">Delete</button></div>`).join("")}
        <div class="lib-actions">
          <span class="path">${esc(m.path)}</span>
          <span style="flex:1"></span>
          <button class="small ghost" data-copy="${esc(m.path)}">Copy path</button>
          <a class="small" href="${esc(m.url)}" target="_blank" rel="noopener"><button class="small ghost">Open on Hugging Face</button></a>
          <button class="small ghost" data-more="${esc(m.repo)}">Get other sizes</button>
          <button class="small ghost danger" data-delall="1">Delete model</button>
        </div>
      </div>
    </div>`;
  }).join("");
}

$("#library").addEventListener("click", async (e) => {
  const lib = e.target.closest(".lib");
  if (!lib) return;
  const repo = lib.dataset.repo;
  const b = e.target.closest("button");
  if (!b) {
    if (e.target.closest(".lib-head")) {
      state.openLib.has(repo) ? state.openLib.delete(repo) : state.openLib.add(repo);
      $(".lib-body", lib).classList.toggle("hidden");
    }
    return;
  }
  if (b.dataset.ol) {
    openOllamaDialog(state.library.find((x) => x.repo === repo), b.dataset.ol);
  } else if (b.dataset.copy) {
    try { await navigator.clipboard.writeText(b.dataset.copy); toast("Path copied", "ok"); }
    catch { prompt("Path:", b.dataset.copy); }
  } else if (b.dataset.more) {
    loadRepo(b.dataset.more);
  } else if (b.dataset.del || b.dataset.delall) {
    const what = b.dataset.del ? b.dataset.del : "the whole model folder";
    if (!confirm(`Delete ${what} from ${repo}? This can't be undone.`)) return;
    try {
      await api("library", { method: "DELETE", body: { repo, path: b.dataset.del || null } });
      toast("Deleted", "ok");
      loadLibrary();
    } catch (err) { toast(err.message, "err"); }
  }
});
$("#lib-filter").addEventListener("input", renderLibrary);
$("#btn-lib-refresh").addEventListener("click", loadLibrary);

async function loadOllamaModels() {
  if (!ollamaOn()) { state.ollamaModels = null; state.ollamaError = null; return; }
  try {
    const r = await api("ollama_models");
    state.ollamaModels = r.error ? null : r.models;
    state.ollamaError = r.error || null;
  } catch (err) { state.ollamaModels = null; state.ollamaError = err.message; }
}

async function loadLibrary() {
  try {
    const [r] = await Promise.all([api("library"), loadOllamaModels()]);
    state.library = r.models;
    if (r.disk) { state.disk = r.disk; renderDisk(); }
    renderLibrary();
    if (state.info) renderInspectKeepSelection();
  } catch (err) { toast(err.message, "err"); }
}
function renderInspectKeepSelection() {
  // re-render only the "on disk" markers without losing scroll / selection
  const have = onDisk(state.info.repo);
  $$("tr.opt").forEach((tr) => {
    const o = state.info.options.find((x) => x.id === tr.dataset.id);
    const got = o && o.files.every((f) => have.has(f.path));
    tr.lastElementChild.innerHTML = got ? '<span class="ondisk">✓ on disk</span>' : "";
  });
  if ($("#sel-sum")) updateSum();
}

// ------------------------------------------------------------------ Ollama dialog
const od = { model: null, group: null, dirty: false };
function openOllamaDialog(m, quant) {
  const g = m.groups.find((x) => x.quant === quant);
  if (!g) return;
  Object.assign(od, { model: m, group: g, dirty: false });
  $("#od-title").textContent = `${m.repo} · ${quant}`;
  $("#od-size").textContent = `${fmtBytes(g.size)}${g.files.length > 1 ? ` in ${g.files.length} parts` : ""}`;
  $("#od-name").value = suggestName(m.repo, quant);
  $("#od-mmproj-row").classList.toggle("hidden", !m.mmproj.length);
  $("#od-mmproj").innerHTML = '<option value="">No</option>' + m.mmproj.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
  $("#od-lora-row").classList.toggle("hidden", !m.loras.length);
  $("#od-lora").innerHTML = '<option value="">None</option>' + m.loras.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
  $("#od-ctx").value = "";
  $("#od-system").value = "";
  $("#od-manual").classList.add("hidden");
  $("#od-send").disabled = !ollamaOn();
  $("#od-hint").innerHTML = ollamaOn()
    ? `Uploads the file${g.files.length > 1 ? "s" : ""} to Ollama at <code>${esc(state.settings.ollama_url)}</code> and creates the model. Ollama keeps its own copy, so this uses another ${fmtBytes(g.size)} on Ollama's disk.`
    : "Set the Ollama address in Settings (⚙) for one-click import – or use <b>Manual steps</b>.";
  $("#ollama-dlg").showModal();
}
$("#od-name").addEventListener("input", () => { od.dirty = true; });
$("#od-lora").addEventListener("change", () => { if (!od.dirty) $("#od-name").value = suggestName(od.model.repo, od.group.quant, $("#od-lora").value); });
function odBody() {
  return {
    repo: od.model.repo, quant: od.group.quant, name: $("#od-name").value.trim(),
    mmproj: $("#od-mmproj").value || null, adapter: $("#od-lora").value || null,
    num_ctx: +$("#od-ctx").value || null, system: $("#od-system").value.trim() || null,
  };
}
$("#od-send").addEventListener("click", async (e) => {
  e.preventDefault();
  try {
    const r = await api("ollama_send", { body: odBody() });
    $("#ollama-dlg").close();
    toast(`Sending to Ollama as ${r.name}`, "ok");
    switchTab("queue");
    poll(true);
  } catch (err) { toast(err.message, "err"); }
});
$("#od-manual-btn").addEventListener("click", async (e) => {
  e.preventDefault();
  try {
    const r = await api("modelfile", { body: odBody() });
    $("#od-modelfile").textContent = r.modelfile;
    $("#od-mf-path").textContent = r.modelfile_path;
    $("#od-cmd").textContent = r.command;
    $("#od-mount").textContent = r.mount_hint;
    $("#od-manual").classList.remove("hidden");
    $("#od-manual").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) { toast(err.message, "err"); }
});
$("#od-copy").addEventListener("click", async (e) => {
  e.preventDefault();
  try { await navigator.clipboard.writeText($("#od-cmd").textContent); toast("Command copied", "ok"); }
  catch { prompt("Command:", $("#od-cmd").textContent); }
});

// ------------------------------------------------------------------ tabs
function switchTab(t) {
  state.tab = t;
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
  $$(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== "tab-" + t));
  if (t === "library") loadLibrary();
}
$$(".tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

// ------------------------------------------------------------------ settings
function renderDisk() {
  const d = state.disk;
  if (!d) return;
  $("#disk-text").textContent = `${fmtBytes(d.free)} free of ${fmtBytes(d.total)}` + (d.label ? ` · ${d.label}` : "");
  $("#disk").title = d.note || "Free space in the models folder";
  $("#disk-bar").style.width = ((d.used / d.total) * 100).toFixed(1) + "%";
}
$("#btn-settings").addEventListener("click", () => {
  const s = state.settings;
  $("#s-token").value = "";
  $("#s-token").placeholder = s.hf_token_set ? `saved (${s.hf_token_hint || "set"}) – type to replace` : "hf_…";
  $("#s-concurrent").value = s.max_concurrent;
  $("#s-speed").value = s.speed_limit_mbps;
  $("#s-memory").value = s.memory_gb || "";
  $("#s-verify").checked = s.verify_sha256;
  $("#s-resume").checked = s.auto_resume;
  $("#s-ollama-url").value = s.ollama_url || "";
  $("#s-ollama-path").value = s.ollama_models_path || "/models";
  $("#ollama-status").textContent = "";
  $("#s-dir").textContent = s.models_dir;
  $("#token-status").textContent = s.hf_token_set ? "A token is saved. Type a single - and Save to remove it." : "No token saved. Public models work without one.";
  $("#settings").showModal();
});
$("#settings-form").addEventListener("submit", async (e) => {
  if (e.submitter && e.submitter.value !== "save") return;
  const body = {
    max_concurrent: +$("#s-concurrent").value || 1,
    speed_limit_mbps: +$("#s-speed").value || 0,
    memory_gb: +$("#s-memory").value || 0,
    verify_sha256: $("#s-verify").checked,
    auto_resume: $("#s-resume").checked,
    ollama_url: $("#s-ollama-url").value.trim(),
    ollama_models_path: $("#s-ollama-path").value.trim() || "/models",
  };
  const tok = $("#s-token").value.trim();
  if (tok) body.hf_token = tok === "-" ? "" : tok;
  try {
    state.settings = await api("settings", { body });
    toast("Settings saved", "ok");
    if (state.info) renderInspect();
    loadLibrary();
  } catch (err) { toast(err.message, "err"); }
});
$("#btn-ollama-test").addEventListener("click", async () => {
  const url = $("#s-ollama-url").value.trim();
  if (!url) { $("#ollama-status").textContent = "Type the address of your Ollama container first."; return; }
  $("#ollama-status").innerHTML = '<span class="spinner"></span> Connecting…';
  try {
    const r = await api("ollama_test", { body: { url } });
    $("#s-ollama-url").value = r.url;
    state.settings.ollama_url = r.url;
    $("#ollama-status").innerHTML = `<span class="ok">✓ Connected to Ollama ${esc(r.version)} – ${r.models} model${r.models === 1 ? "" : "s"} installed</span>`;
  } catch (err) { $("#ollama-status").innerHTML = `<span style="color:var(--err)">${esc(err.message)}</span>`; }
});
$("#btn-token-check").addEventListener("click", async () => {
  const tok = $("#s-token").value.trim();
  try {
    if (tok) state.settings = await api("settings", { body: { hf_token: tok } });
    const r = await api("token_check", { body: {} });
    $("#token-status").innerHTML = r.ok ? `<span class="ok">✓ Token works – logged in as <b>${esc(r.name)}</b>${r.type ? ` (${esc(r.type)})` : ""}</span>` : `<span style="color:var(--err)">${esc(r.error)}</span>`;
  } catch (err) { $("#token-status").textContent = err.message; }
});

// ------------------------------------------------------------------ polling
let pollTimer = null, lastDoneIds = null;
async function poll(now) {
  clearTimeout(pollTimer);
  try {
    const s = await api("status");
    state.settings = s.settings;
    state.disk = s.disk;
    $("#app-version").textContent = "v" + s.version;
    state.jobs = s.jobs;
    renderDisk();
    renderJobs();
    const doneIds = s.jobs.filter((j) => j.status === "done").map((j) => j.id).join(",");
    if (lastDoneIds !== null && doneIds !== lastDoneIds) {
      const fresh = s.jobs.filter((j) => j.status === "done" && !lastDoneIds.includes(j.id));
      fresh.forEach((j) => toast(j.kind === "ollama" ? `Added to Ollama as ${j.ollama_name}` : `Finished ${j.repo} ${j.label}`, "ok"));
      loadLibrary();
    }
    lastDoneIds = doneIds;
  } catch (err) { /* server restarting – keep trying */ }
  const busy = state.jobs.some((j) => ACTIVE.includes(j.status));
  pollTimer = setTimeout(poll, document.hidden ? 5000 : busy ? 1000 : 3000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(true); });

// deep link: /?url=...
const qs = new URLSearchParams(location.search);
poll(true).then(loadLibrary).then(() => {
  if (qs.get("url")) { $("#url").value = qs.get("url"); $("#inspect-form").requestSubmit(); }
});
