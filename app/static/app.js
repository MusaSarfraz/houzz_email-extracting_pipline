"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (n) => (n ?? 0).toLocaleString();
const plural = (n, one, many = one + "s") => `${num(n)} ${n === 1 ? one : many}`;

const state = { meta: null, jobs: [], files: [], openLogs: new Set(), fileFilter: "All", showBackups: false, openPreview: null };
const HOUZZ_KINDS = ["houzz", "preflight", "merge", "daily"];
const STATUS_LABEL = { running: "Running", stopping: "Stopping", done: "Done", failed: "Failed", stopped: "Stopped", interrupted: "Interrupted" };

// ---------------------------------------------------------------- api
async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  let r;
  try { r = await fetch(path, init); }
  catch { throw new Error("Lead Desk isn't responding. Check that its window is still open."); }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    let d = body.detail;
    if (Array.isArray(d)) d = d.map((x) => `${(x.loc || []).slice(-1)[0]}: ${x.msg}`).join("; ");
    throw new Error(d || `Request failed (${r.status}).`);
  }
  return body;
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 8000 : 4000);
}

// ---------------------------------------------------------------- tabs
function showTab(name) {
  $$(".step").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $$(".tab").forEach((s) => (s.hidden = s.id !== "tab-" + name));
  try { localStorage.setItem("leaddesk.tab", name); } catch {}
  if (name === "files") loadFiles();
}
$$(".step").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------------------------------------------------------------- houzz form
const chosenStates = new Set();
function renderStates() {
  const f = $("#state-filter").value.trim().toLowerCase();
  $("#state-list").innerHTML = state.meta.states
    .filter((s) => !f || s.toLowerCase().includes(f))
    .map((s) => `<label class="check"><input type="checkbox" value="${esc(s)}" ${chosenStates.has(s) ? "checked" : ""}> <span>${esc(s)}</span></label>`)
    .join("") || `<small>No state matches “${esc(f)}”.</small>`;
  $("#state-chips").innerHTML = [...chosenStates]
    .map((s) => `<span class="chip">${esc(s)}<button type="button" data-rm="${esc(s)}" aria-label="Remove ${esc(s)}">×</button></span>`)
    .join("");
}
$("#state-filter").addEventListener("input", renderStates);
$("#state-filter").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  const first = $("#state-list input");
  if (first && !first.checked) { chosenStates.add(first.value); $("#state-filter").value = ""; renderStates(); }
});
$("#state-list").addEventListener("change", (e) => {
  const v = e.target.value;
  e.target.checked ? chosenStates.add(v) : chosenStates.delete(v);
  renderStates();
});
$("#state-chips").addEventListener("click", (e) => {
  const v = e.target.dataset.rm;
  if (v) { chosenStates.delete(v); renderStates(); }
});

function renderCategories() {
  $("#cat-count").textContent = state.meta.categories.length;
  $("#cat-list").innerHTML = state.meta.categories
    .map((c) => `<label class="check"><input type="checkbox" value="${esc(c)}" checked> <span>${esc(c)}</span></label>`).join("");
}
$("#cat-all").addEventListener("change", (e) => {
  $("#cat-list").hidden = e.target.checked;
  if (!e.target.checked) $$("#cat-list input").forEach((i) => (i.checked = true));
});

$("#houzz-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!chosenStates.size) return toast("Choose at least one state.", true);
  const categories = $("#cat-all").checked ? [] : $$("#cat-list input:checked").map((i) => i.value);
  if (!$("#cat-all").checked && !categories.length) return toast("Choose at least one category, or tick All categories.", true);
  const btn = $("#houzz-go");
  btn.disabled = true;
  try {
    await api("/api/houzz/scrape", { json: {
      states: [...chosenStates], categories,
      max_cities: +$("#max-cities").value || 0,
      pages_per_city: +$("#pages-per-city").value || 1,
      max_listings: +$("#max-listings").value || 0,
      block_abort: +$("#block-abort").value || 0,
      headful: $("#headful").checked,
    } });
    toast("Scrape started.");
    await refresh();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; }
});

$("#preflight").addEventListener("click", async () => {
  try { await api("/api/houzz/preflight", { method: "POST" }); toast("Setup check started. It takes about a minute."); await refresh(); }
  catch (err) { toast(err.message, true); }
});

// ---------------------------------------------------------------- send list
function renderSendSources() {
  const sel = $("#send-source");
  const prev = sel.value;
  const scrapes = state.files.filter((f) => f.kind === "Houzz leads");
  const hasMaster = state.files.some((f) => f.kind === "Master list");
  sel.innerHTML =
    (hasMaster ? `<option value="">The master list (every merged scrape)</option>` : "") +
    scrapes.map((f) => `<option value="${esc(f.path)}">${esc(f.name)} (${plural(f.rows, "row")})</option>`).join("");
  if (!sel.options.length) sel.innerHTML = `<option value="" disabled selected>Scrape a state first</option>`;
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
  $("#send-go").disabled = $("#send-count").disabled = !scrapes.length && !hasMaster;
  $("#send-note").textContent = state.meta?.sent_today
    ? "Today's send list already exists. Building another keeps the earlier one as a numbered copy."
    : "";
}
async function sendList(dry) {
  try {
    await api("/api/houzz/send-list", { json: { path: $("#send-source").value, limit: +$("#send-limit").value || 0, dry_run: dry } });
    toast(dry ? "Counting new leads…" : "Building today's send list…");
    await refresh();
  } catch (err) { toast(err.message, true); }
}
$("#send-form").addEventListener("submit", (e) => { e.preventDefault(); sendList(false); });
$("#send-count").addEventListener("click", () => sendList(true));

// ---------------------------------------------------------------- emails form
$$('input[name="src"]').forEach((r) => r.addEventListener("change", () => {
  const up = $('input[name="src"]:checked').value === "upload";
  $("#src-upload").hidden = !up;
  $("#src-existing").hidden = up;
}));
const drop = $("#drop");
function setDropName() {
  const f = $("#email-file").files[0];
  drop.classList.toggle("has", !!f);
  $("#drop-text").textContent = f ? `${f.name} (${(f.size / 1024).toFixed(0)} KB)` : "Drop a CSV here or choose one. It needs a website column; a company name column is optional.";
}
$("#email-file").addEventListener("change", setDropName);
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => {
  if (e.dataTransfer.files.length) { $("#email-file").files = e.dataTransfer.files; setDropName(); }
});

const EMAIL_SOURCE_ORDER = ["Send list", "Houzz leads", "Uploaded", "Master list"];
function renderEmailSources(selectPath) {
  const sel = $("#email-source");
  const prev = selectPath || sel.value;
  const files = state.files.filter((f) => EMAIL_SOURCE_ORDER.includes(f.kind));
  const groups = EMAIL_SOURCE_ORDER.map((k) => {
    const fs = files.filter((f) => f.kind === k);
    return fs.length ? `<optgroup label="${esc(k)}">${fs.map((f) => `<option value="${esc(f.path)}">${esc(f.name)} (${plural(f.rows, "row")})</option>`).join("")}</optgroup>` : "";
  }).join("");
  sel.innerHTML = groups || `<option value="" disabled selected>No company files yet. Upload one, or build a send list.</option>`;
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

$("#email-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData();
  if ($('input[name="src"]:checked').value === "upload") {
    const f = $("#email-file").files[0];
    if (!f) return toast("Choose a CSV to upload.", true);
    fd.append("file", f);
  } else {
    if (!$("#email-source").value) return toast("Choose a company file.", true);
    fd.append("path", $("#email-source").value);
  }
  fd.append("concurrency", $("#concurrency").value || "24");
  fd.append("sites", $("#sites").value || "0");
  fd.append("stealth", $("#stealth").checked ? "true" : "false");
  const btn = $("#email-go");
  btn.disabled = true;
  try {
    await api("/api/emails/find", { method: "POST", body: fd });
    toast("Email search started.");
    $("#email-file").value = ""; setDropName();
    await refresh();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; }
});

// ---------------------------------------------------------------- consolidate
const consDrop = $("#cons-drop");
const CONS_DROP_TEXT = "Drop .txt, .csv or .xlsx files here, or choose them. A plain list with one email per line works.";
function setConsName() {
  const fs = [...$("#cons-files").files];
  consDrop.classList.toggle("has", fs.length > 0);
  $("#cons-drop-text").textContent = fs.length
    ? fs.map((f) => `${f.name} (${(f.size / 1024).toFixed(0)} KB)`).join(", ")
    : CONS_DROP_TEXT;
}
$("#cons-files").addEventListener("change", setConsName);
["dragenter", "dragover"].forEach((t) => consDrop.addEventListener(t, (e) => { e.preventDefault(); consDrop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => consDrop.addEventListener(t, (e) => { e.preventDefault(); consDrop.classList.remove("over"); }));
consDrop.addEventListener("drop", (e) => {
  if (e.dataTransfer.files.length) { $("#cons-files").files = e.dataTransfer.files; setConsName(); }
});

function checklist(box, files, name, empty, preselect) {
  const el = $(box);
  const was = new Set($$(`input[name="${name}"]:checked`, el).map((i) => i.value));
  const first = !el.dataset.ready;
  el.innerHTML = files.length
    ? files.map((f) => {
        const on = first ? preselect(f) : was.has(f.path);
        return `<label class="check"><input type="checkbox" name="${name}" value="${esc(f.path)}" ${on ? "checked" : ""}> <span>${esc(f.name)} <small>(${esc(f.kind)}, ${plural(f.rows, "row")})</small></span></label>`;
      }).join("")
    : `<small class="note">${esc(empty)}</small>`;
  if (files.length) el.dataset.ready = "1";
}
function renderConsSources() {
  const ours = state.files.filter((f) => ["Emails, final", "Emails, cleaned"].includes(f.kind));
  const newestFinal = ours.find((f) => f.kind === "Emails, final");
  checklist("#cons-ours", ours, "cons-ours", "No email results yet. Run Find emails first, or upload everything below.",
    (f) => newestFinal && f.path === newestFinal.path);
  checklist("#cons-leads", state.files.filter((f) => ["Houzz leads", "Master list", "Send list"].includes(f.kind)),
    "cons-leads", "No company files yet.", () => false);
  checklist("#cons-exclude", state.files.filter((f) => f.kind === "Send-ready"),
    "cons-exclude", "No earlier send-ready lists yet.", () => false);
}

$("#cons-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData();
  const ours = $$('input[name="cons-ours"]:checked').map((i) => i.value);
  const ups = [...$("#cons-files").files];
  if (!ours.length && !ups.length) return toast("Tick one of our email files or upload a list.", true);
  ours.forEach((p) => fd.append("paths", p));
  ups.forEach((f) => fd.append("files", f));
  $$('input[name="cons-leads"]:checked').forEach((i) => fd.append("leads", i.value));
  $$('input[name="cons-exclude"]:checked').forEach((i) => fd.append("exclude", i.value));
  fd.append("max_per_company", $("#cons-max").value || "0");
  fd.append("allow_foreign", $("#cons-foreign").checked ? "true" : "false");
  fd.append("check_dns", $("#cons-dns").checked ? "true" : "false");
  const btn = $("#cons-go");
  btn.disabled = true;
  try {
    await api("/api/emails/consolidate", { method: "POST", body: fd });
    toast("Consolidating. The send-ready list appears on the right when it's done.");
    $("#cons-files").value = ""; setConsName();
    await refresh();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; }
});

function useForEmails(path) {
  $('input[name="src"][value="existing"]').checked = true;
  $("#src-upload").hidden = true; $("#src-existing").hidden = false;
  renderEmailSources(path);
  showTab("emails");
  $("#email-source").focus();
}

// ---------------------------------------------------------------- runs
function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}
function dur(a, b) {
  const s = Math.max(0, Math.round((b || Date.now() / 1000) - a));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`;
}

function stat(v, label) { return `<div class="stat"><b>${v}</b><span>${esc(label)}</span></div>`; }

function runBody(j) {
  const live = j.live || {};
  const active = j.status === "running" || j.status === "stopping";
  let html = "";
  if (j.kind === "emails") {
    const p = live.progress || {};
    const total = p.total ?? j.meta?.sites ?? 0;
    const pct = total ? Math.min(100, (100 * (p.done || 0)) / total) : 0;
    if (active) html += `<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct.toFixed(0)}"><i style="--w:${Math.max(pct, 2)}%"></i></div>`;
    if (p.done != null || active)
      html += `<div class="stats">${stat(`${num(p.done)} / ${num(total)}`, "sites checked")}${stat(num(p.with_email), "had emails")}${stat(num(p.emails), "emails found")}${stat(num(p.names), "with a name")}${p.with_social != null ? stat(num(p.with_social), "had social links") : ""}</div>`;
    if (p.skipped) html += `<p class="state-line">${num(p.skipped)} sites were already done in an earlier run and were skipped.</p>`;
  } else if (j.kind === "houzz") {
    if (active) html += `<div class="bar" aria-label="Scrape in progress"><i></i></div>`;
    const total = (live.files || []).reduce((a, f) => a + (f.rows || 0), 0);
    html += `<div class="stats">${stat(num(total), total === 1 ? "company collected" : "companies collected")}${active ? stat(dur(j.started), "running") : ""}</div>`;
    for (const s of live.states || []) {
      const st = s.status;
      if (!st) continue;
      if (st.aborted_on_blocks)
        html += `<p class="state-line warn">${esc(s.state)}: stopped after Houzz showed repeated challenge pages. Resume later, or tick “Show the browser window” and solve one by hand.</p>`;
      else
        html += `<p class="state-line">${esc(s.state)}: ${num(st.rows)} companies, ${st.blank_website_pct}% without a website.</p>`;
    }
  } else if (active) {
    html += `<div class="bar"><i></i></div>`;
  }
  if (live.activity) html += `<p class="activity">${esc(live.activity)}</p>`;
  else if (j.error && j.status === "failed") html += `<p class="activity err">${esc(j.error)}</p>`;
  return html;
}

function runOutputs(j) {
  const files = (j.live?.files || []).filter((f) => f.exists);
  if (!files.length) return "";
  return `<ul class="outs">${files.map((f) => {
    let next = "";
    if (j.status === "done" || j.status === "stopped" || j.status === "interrupted") {
      if (j.kind === "houzz")
        next = `<button class="act" data-merge="${esc(f.path)}">Add to master list</button><button class="act" data-sendfrom="${esc(f.path)}">Build send list</button>`;
      if (j.kind === "daily") next = `<button class="act next" data-use="${esc(f.path)}">Find emails for these</button>`;
    }
    return `<li><span class="fname">${esc(f.name)}</span><span class="rows">${f.rows != null ? plural(f.rows, "row") : ""}</span>
      <a class="act" href="/api/files/download?path=${encodeURIComponent(f.path)}" download>Download</a>${next}</li>`;
  }).join("")}</ul>`;
}

function runCard(j) {
  const active = j.status === "running" || j.status === "stopping";
  const canResume = ["stopped", "failed", "interrupted"].includes(j.status) && ["houzz", "emails"].includes(j.kind);
  const logOpen = state.openLogs.has(j.id);
  const when = active ? `started ${ago(j.started)}` : j.finished ? `${ago(j.finished)}, took ${dur(j.started, j.finished)}` : "";
  return `<article class="run ${active ? "live" : ""} ${esc(j.status)}" data-id="${esc(j.id)}">
    <div class="run-head">
      <h3 class="run-title">${esc(j.title)}</h3>
      <span class="tag ${esc(j.status)}">${STATUS_LABEL[j.status] || esc(j.status)}</span>
      <span class="when">${esc(when)}</span>
    </div>
    ${runBody(j)}
    ${runOutputs(j)}
    <div class="run-actions">
      ${active ? `<button class="act danger" data-stop ${j.status === "stopping" ? "disabled" : ""}>Stop</button>` : ""}
      ${canResume ? `<button class="act next" data-resume>Resume</button>` : ""}
      <button class="act" data-log aria-expanded="${logOpen}">${logOpen ? "Hide log" : "Show log"}</button>
      ${!active ? `<button class="act" data-remove title="Removes this entry and its log. Files are kept.">Remove from list</button>` : ""}
    </div>
    ${logOpen ? `<pre class="log" data-logbox>Loading…</pre>` : ""}
  </article>`;
}

const EMPTY = {
  houzz: "No scrapes yet. Choose a state on the left and start one. Each state's companies land in its own file, and an interrupted scrape picks up where it stopped.",
  emails: "No email searches yet. Pick a send list or upload a CSV of companies with their websites.",
  consolidate: "Nothing consolidated yet. Tick our results, add the other extractor's files, and build a send-ready list.",
};

function renderRuns() {
  for (const [box, kinds, key] of [["#runs-houzz", HOUZZ_KINDS, "houzz"], ["#runs-emails", ["emails"], "emails"], ["#runs-consolidate", ["consolidate"], "consolidate"]]) {
    const el = $(box);
    const list = state.jobs.filter((j) => kinds.includes(j.kind));
    // keep scroll positions of open logs across re-renders
    const scrolls = {};
    $$(".run", el).forEach((r) => { const l = $("[data-logbox]", r); if (l) scrolls[r.dataset.id] = [l.scrollTop, l.scrollHeight - l.scrollTop - l.clientHeight < 8, l.textContent]; });
    el.innerHTML = `<div class="runs-title"><h2>Runs</h2></div>` +
      (list.length ? list.map(runCard).join("") : `<p class="empty">${EMPTY[key]}</p>`);
    $$(".run", el).forEach((r) => {
      const l = $("[data-logbox]", r), s = scrolls[r.dataset.id];
      if (l && s) { l.textContent = s[2]; l.scrollTop = s[1] ? l.scrollHeight : s[0]; }
    });
  }
  loadLogs();
}

async function loadLogs() {
  for (const id of state.openLogs) {
    const box = $(`.run[data-id="${CSS.escape(id)}"] [data-logbox]`);
    if (!box) continue;
    try {
      const { log } = await api(`/api/jobs/${encodeURIComponent(id)}/log`);
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 8 || box.textContent === "Loading…";
      box.textContent = log || "Nothing printed yet.";
      if (atBottom) box.scrollTop = box.scrollHeight;
    } catch {}
  }
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const card = b.closest(".run");
  const id = card?.dataset.id;
  try {
    if (b.hasAttribute("data-log")) {
      state.openLogs.has(id) ? state.openLogs.delete(id) : state.openLogs.add(id);
      renderRuns();
    } else if (b.hasAttribute("data-stop")) {
      b.disabled = true;
      await api(`/api/jobs/${id}/stop`, { method: "POST" });
      toast("Stopping…"); await refresh();
    } else if (b.hasAttribute("data-resume")) {
      await api(`/api/jobs/${id}/resume`, { method: "POST" });
      toast("Resumed. Work already saved is skipped."); await refresh();
    } else if (b.hasAttribute("data-remove")) {
      await api(`/api/jobs/${id}`, { method: "DELETE" });
      state.openLogs.delete(id); await refresh();
    } else if (b.dataset.merge) {
      await api("/api/houzz/merge", { json: { path: b.dataset.merge } });
      toast("Adding to the master list…"); await refresh();
    } else if (b.dataset.sendfrom) {
      await loadFiles();
      $("#send-source").value = b.dataset.sendfrom;
      $("#send-source").scrollIntoView({ behavior: "smooth", block: "center" });
      $("#send-source").focus();
    } else if (b.dataset.use) {
      await loadFiles(); useForEmails(b.dataset.use);
    }
  } catch (err) { toast(err.message, true); }
});

// ---------------------------------------------------------------- files
const KIND_ORDER = ["All", "Send list", "Houzz leads", "Send-ready", "Emails, final", "Emails, rejected", "Emails, cleaned", "Emails, raw", "Master list", "Sent ledger", "Uploaded", "Other"];
function size(n) { return n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB"; }

function renderFiles() {
  const present = new Set(state.files.map((f) => f.kind));
  const kinds = KIND_ORDER.filter((k) => k === "All" || present.has(k));
  if (!kinds.includes(state.fileFilter)) state.fileFilter = "All";
  const backups = state.files.filter((f) => f.kind === "Backup").length;
  $("#file-filters").innerHTML = kinds.map((k) => `<button data-kind="${esc(k)}" aria-pressed="${k === state.fileFilter}">${esc(k)}</button>`).join("") +
    (backups ? `<button data-backups aria-pressed="${state.showBackups}">Scrape backups (${backups})</button>` : "");
  const rows = state.files.filter((f) => (f.kind !== "Backup" || state.showBackups) && (state.fileFilter === "All" || f.kind === state.fileFilter || (f.kind === "Backup" && state.showBackups)));
  const tb = $("#file-rows");
  if (!rows.length) { tb.innerHTML = `<tr><td colspan="6" class="empty-cell">No files yet. Scrape a state or find emails, and the results appear here.</td></tr>`; return; }
  tb.innerHTML = rows.map((f) => {
    const company = ["Send list", "Houzz leads", "Uploaded", "Master list"].includes(f.kind);
    const open = state.openPreview === f.path;
    return `<tr data-path="${esc(f.path)}">
      <td class="name">${esc(f.name)}</td><td>${esc(f.kind)}</td>
      <td class="num rowsc">${f.rows != null ? num(f.rows) : "?"}</td><td class="num">${size(f.size)}</td>
      <td>${ago(f.modified)}</td>
      <td class="acts">
        <button class="act" data-preview aria-expanded="${open}">${open ? "Hide" : "Preview"}</button>
        <a class="act" href="/api/files/download?path=${encodeURIComponent(f.path)}" download>Download</a>
        ${company ? `<button class="act" data-use="${esc(f.path)}">Find emails</button>` : ""}
        <button class="act danger" data-delete>Delete</button>
      </td></tr>${open ? `<tr class="preview"><td colspan="6"><div class="preview-table" data-previewbox>Loading…</div></td></tr>` : ""}`;
  }).join("");
  if (state.openPreview) loadPreview(state.openPreview);
}

async function loadPreview(path) {
  const box = $(`tr[data-path="${CSS.escape(path)}"] + tr [data-previewbox]`);
  if (!box) return;
  try {
    const p = await api(`/api/files/preview?path=${encodeURIComponent(path)}`);
    box.innerHTML = p.rows.length
      ? `<table><thead><tr>${p.header.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${p.rows.map((r) => `<tr>${r.map((c) => `<td title="${esc(c)}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`
      : `<p class="note" style="padding:12px">This file has a header but no rows yet.</p>`;
  } catch (err) { box.textContent = err.message; }
}

$("#file-filters").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.hasAttribute("data-backups")) state.showBackups = !state.showBackups;
  else state.fileFilter = b.dataset.kind;
  renderFiles();
});
$("#file-rows").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  const tr = e.target.closest("tr[data-path]");
  if (!b || !tr) return;
  const path = tr.dataset.path;
  if (b.hasAttribute("data-preview")) {
    state.openPreview = state.openPreview === path ? null : path;
    renderFiles();
  } else if (b.hasAttribute("data-delete")) {
    if (!confirm(`Delete ${path.split("/").pop()}? This can't be undone.`)) return;
    try { await api(`/api/files?path=${encodeURIComponent(path)}`, { method: "DELETE" }); toast("File deleted."); await loadFiles(); }
    catch (err) { toast(err.message, true); }
  }
});

// ---------------------------------------------------------------- polling
async function loadFiles() {
  try {
    state.files = await api("/api/files");
    renderSendSources();
    renderEmailSources();
    renderConsSources();
    if (!$("#tab-files").hidden) renderFiles();
  } catch {}
}

let lastSig = "", lastJson = "";
async function refresh() {
  try {
    const jobs = await api("/api/jobs");
    // When a job finishes, its files changed: reload the file list too.
    const sig = jobs.map((j) => j.id + j.status).join();
    const finished = sig !== lastSig;
    lastSig = sig;
    const json = JSON.stringify(jobs);
    state.jobs = jobs;
    if (json !== lastJson) { lastJson = json; renderRuns(); } else loadLogs();
    if (finished) { await loadFiles(); state.meta = { ...state.meta, ...(await api("/api/meta")) }; renderSendSources(); }
  } catch (err) { toast(err.message, true); }
}

async function init() {
  state.meta = await api("/api/meta");
  renderStates();
  renderCategories();
  const st = $("#stealth");
  st.checked = st.disabled = false;
  if (state.meta.scrapling) st.checked = true;
  else { st.disabled = true; $("#stealth-note").textContent = "Needs the optional Scrapling package (see the README). Without it, blocked sites are skipped."; }
  if (!state.meta.playwright) toast("Playwright isn't installed, so Houzz scrapes can't run. Start Lead Desk with start.bat or start.sh to install it.", true);
  await loadFiles();
  await refresh();
  let tab = "houzz";
  try { tab = localStorage.getItem("leaddesk.tab") || tab; } catch {}
  showTab(tab);
  setInterval(refresh, 2000);
  setInterval(() => { if (!$("#tab-files").hidden) loadFiles(); }, 6000);
}
init().catch((err) => toast(err.message, true));
