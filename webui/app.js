/* ResetX — interfaz web */
"use strict";

const $ = (id) => document.getElementById(id);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const norm = (s) => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let api = null;
let isAdmin = false;

// ─────────────────────────── arranque ───────────────────────────
window.addEventListener("pywebviewready", () => { api = window.pywebview.api; init(); });
setTimeout(() => { if (!api && window.pywebview) { api = window.pywebview.api; init(); } }, 800);

let booted = false;
async function init() {
  if (booted || !api) return;
  booted = true;
  initNav();
  initDashboard();
  initOptimizer();
  initHub();
  initMas();
  initModal();
  api.get_version().then((v) => ($("version").textContent = "ResetX " + v.version));
  checkAdmin();
  setTimeout(checkUpdates, 2500);
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[data-url]");
    if (link) { e.preventDefault(); api.open_url(link.dataset.url); }
  });
}

// ─────────────────────────── avisos ───────────────────────────
function toast(title, sub = "", kind = "info", ms = 4500, action = null) {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.innerHTML = `<div><b>${esc(title)}</b>${sub ? `<small>${esc(sub)}</small>` : ""}</div>`;
  const close = () => { el.classList.add("out"); setTimeout(() => el.remove(), 200); };
  if (action) {
    const b = document.createElement("button");
    b.className = "btn btn-primary btn-sm";
    b.textContent = action.label;
    b.addEventListener("click", () => { action.run(b); if (!action.keep) close(); });
    el.appendChild(b);
  }
  const x = document.createElement("button");
  x.className = "btn btn-ghost btn-sm";
  x.textContent = "✕";
  x.setAttribute("aria-label", "Cerrar aviso");
  x.addEventListener("click", close);
  el.appendChild(x);
  $("toasts").appendChild(el);
  if (ms) setTimeout(close, ms);
  return el;
}

// ─────────────────────────── navegación ───────────────────────────
let currentView = "dashboard";
function showView(view) {
  currentView = view;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
  api.set_view(view);
  if (view === "dashboard") scheduleTick(0);
}

function initNav() {
  document.querySelectorAll(".nav-item").forEach((btn) => btn.addEventListener("click", () => showView(btn.dataset.view)));
  document.addEventListener("visibilitychange", () => {
    api.set_view(document.hidden ? "hidden" : currentView);
    if (!document.hidden && currentView === "dashboard") scheduleTick(0);
  });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key.toLowerCase() === "k") {
      e.preventDefault();
      showView("hub");
      $("search").focus();
      $("search").select();
    }
  });
}

async function checkAdmin() {
  const r = await api.is_admin();
  isAdmin = r.admin;
  const pill = $("admin-pill");
  pill.classList.add(isAdmin ? "yes" : "no");
  $("admin-text").textContent = isAdmin ? "Administrador" : "Sin permisos de admin";
  if (!isAdmin) {
    pill.title = "Reiniciar ResetX como administrador";
    pill.addEventListener("click", () => api.restart_admin());
  }
  renderTweaks();
}

// ─────────────────────────── panel ───────────────────────────
const HIST = 60;
const series = { cpu: [], gpu: [], ram: [], net: [], disk: [] };
let tickTimer = null;

function initDashboard() {
  loadSpecs();
  loadPowerPlans();
  document.querySelectorAll("[data-quick]").forEach((b) =>
    b.addEventListener("click", () => runTweaks([b.dataset.quick], b.querySelector("b").textContent))
  );
  window.addEventListener("resize", () => Object.keys(series).forEach(drawTrace));
  scheduleTick(0);
}

function scheduleTick(ms) {
  clearTimeout(tickTimer);
  tickTimer = setTimeout(tick, ms);
}

async function tick() {
  if (currentView !== "dashboard" || document.hidden) return;
  try {
    const m = await api.get_metrics();
    if (m && m.cpu) renderMetrics(m);
  } catch {}
  scheduleTick(1000);
}

const fmtRate = (mbs) => (mbs >= 100 ? mbs.toFixed(0) + " MB/s" : mbs >= 1 ? mbs.toFixed(1) + " MB/s" : (mbs * 1024).toFixed(0) + " KB/s");
const num = (v, d = 0) => (typeof v === "number" ? v.toFixed(d) : null);

function setMeter(key, value, unit, foot, level) {
  const el = document.querySelector(`.meter[data-m="${key}"]`);
  el.querySelector(".v").innerHTML = value == null ? "—" : `${esc(value)}<small>${esc(unit)}</small>`;
  el.querySelector(".s").textContent = foot || "—";
  el.classList.toggle("warn", level === "warn");
  el.classList.toggle("bad", level === "bad");
}

const levelOf = (p) => (p > 92 ? "bad" : p > 80 ? "warn" : "");

function push(key, v) {
  const s = series[key];
  s.push(v ?? 0);
  if (s.length > HIST) s.shift();
  drawTrace(key);
}

function renderMetrics(m) {
  const cpu = m.cpu, gpu = m.gpu || {}, ram = m.ram, net = m.net, io = m.disk_io;
  setMeter("cpu", num(cpu.percent), "%",
    [cpu.ghz && cpu.ghz.toFixed(2) + " GHz", cpu.temp_c && cpu.temp_c + " °C", cpu.power_w && Math.round(cpu.power_w) + " W"].filter(Boolean).join(" · ") || "Temperatura: requiere admin",
    levelOf(cpu.percent));
  push("cpu", cpu.percent);

  setMeter("gpu", num(gpu.percent), "%",
    [gpu.temp_c != null && gpu.temp_c + " °C", gpu.power_w && Math.round(gpu.power_w) + " W",
     gpu.vram_used_gb != null && gpu.vram_used_gb + (gpu.vram_total_gb ? "/" + gpu.vram_total_gb : "") + " GB"].filter(Boolean).join(" · "),
    levelOf(gpu.percent));
  push("gpu", gpu.percent);

  setMeter("ram", num(ram.percent), "%", `${ram.used_gb} / ${ram.total_gb} GB`, levelOf(ram.percent));
  push("ram", ram.percent);

  const down = net.down_mbs, up = net.up_mbs;
  const netMain = fmtRate(down).split(" ");
  setMeter("net", netMain[0], netMain[1], `↓ ${fmtRate(down)}  ↑ ${fmtRate(up)}`);
  push("net", down + up);

  const rw = io.read_mbs + io.write_mbs;
  const ioMain = fmtRate(rw).split(" ");
  setMeter("disk", ioMain[0], ioMain[1], `Lee ${fmtRate(io.read_mbs)} · Escribe ${fmtRate(io.write_mbs)}`);
  push("disk", rw);

  const score = m.score;
  $("health-score").textContent = score;
  $("health").dataset.level = score >= 80 ? "ok" : score >= 60 ? "warn" : "bad";
  $("health-label").textContent = score >= 90 ? "Todo en orden" : score >= 80 ? "Bien" : score >= 60 ? "Algo cargado" : "Necesita atención";
  const d = Math.floor(m.uptime_s / 86400), h = Math.floor((m.uptime_s % 86400) / 3600), mi = Math.floor((m.uptime_s % 3600) / 60);
  $("uptime").textContent = "Encendido " + (d ? `${d} d ${h} h` : h ? `${h} h ${mi} min` : `${mi} min`) + (d >= 7 ? " · conviene reiniciar" : "");

  renderProcesses(m.processes || []);
  renderDrives(m.drives || []);
}

function drawTrace(key) {
  const cv = document.querySelector(`.meter[data-m="${key}"] canvas`);
  if (!cv || !cv.clientWidth) return;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.round(cv.clientWidth * dpr), h = Math.round(cv.clientHeight * dpr);
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = "rgba(147,161,189,.07)";
  ctx.lineWidth = 1;
  for (let gx = w; gx > 0; gx -= w / 6) { ctx.beginPath(); ctx.moveTo(Math.round(gx) + .5, 0); ctx.lineTo(Math.round(gx) + .5, h); ctx.stroke(); }
  for (let gy = 1; gy < 4; gy++) { const y = Math.round((h * gy) / 4) + .5; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }

  const s = series[key];
  if (s.length < 2) return;
  const pct = key === "cpu" || key === "gpu" || key === "ram";
  const max = pct ? 100 : Math.max(1, ...s) * 1.15;
  const step = w / (HIST - 1);
  const x0 = w - (s.length - 1) * step;
  const pad = 3 * dpr;
  ctx.beginPath();
  s.forEach((v, i) => {
    const x = x0 + i * step, y = h - pad - (Math.min(v, max) / max) * (h - pad * 2);
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.strokeStyle = "#22d3ee";
  ctx.lineWidth = 1.6 * dpr;
  ctx.lineJoin = "round";
  ctx.stroke();
  ctx.lineTo(w, h);
  ctx.lineTo(x0, h);
  ctx.closePath();
  const g = ctx.createLinearGradient(0, 0, 0, h);
  g.addColorStop(0, "rgba(34,211,238,.22)");
  g.addColorStop(1, "rgba(34,211,238,0)");
  ctx.fillStyle = g;
  ctx.fill();
}

let lastProcs = "";
function renderProcesses(procs) {
  const json = JSON.stringify(procs);
  if (json === lastProcs) return;
  lastProcs = json;
  const maxRam = Math.max(1, ...procs.map((p) => p.ram_mb));
  $("procs").innerHTML = procs.length
    ? procs.map((p) => `<tr>
        <td><div class="pname">${esc(p.name)}${p.count > 1 ? `<em>×${p.count}</em>` : ""}</div><span class="bar" style="width:${Math.round((p.ram_mb / maxRam) * 100)}%"></span></td>
        <td class="${p.cpu >= 5 ? "hot" : ""}">${p.cpu.toFixed(1)} %</td>
        <td>${p.ram_mb >= 1024 ? (p.ram_mb / 1024).toFixed(1) + " GB" : p.ram_mb + " MB"}</td></tr>`).join("")
    : `<tr><td colspan="3" class="hint">Midiendo…</td></tr>`;
}

let lastDrives = "";
function renderDrives(drives) {
  const json = JSON.stringify(drives);
  if (json === lastDrives) return;
  lastDrives = json;
  $("drives").innerHTML = drives.map((d) => `
    <div class="drive ${d.percent > 92 ? "bad" : d.percent > 85 ? "warn" : ""}">
      <div class="drive-top"><b>${esc(d.letter)}<span>${esc(d.label || d.kind)}</span></b><small>${d.free_gb} GB libres</small></div>
      <div class="progress"><div class="progress-fill" style="width:${d.percent}%"></div></div>
      <div class="drive-bottom"><span>${d.used_gb} / ${d.total_gb} GB</span><span>${Math.round(d.percent)} %</span></div>
    </div>`).join("");
}

async function loadSpecs(attempt = 0) {
  let r;
  try { r = await api.get_specs(); } catch { return; }
  const s = (r && r.specs) || {};
  if (s.loading) {
    ["hw-cpu", "hw-gpu", "hw-ram", "hw-board"].forEach((id) => { $(id).textContent = "Leyendo…"; $(id).classList.add("loading"); });
    if (attempt < 30) setTimeout(() => loadSpecs(attempt + 1), 1000);
    return;
  }
  ["hw-cpu", "hw-gpu", "hw-ram", "hw-board"].forEach((id) => $(id).classList.remove("loading"));
  if (s.error) {
    $("pc-sub").textContent = "No se pudo leer el hardware";
    return;
  }
  const cpu = s.cpu || {}, gpu = s.gpu || {}, ram = s.ram || {}, os = s.os || {};
  $("hw-cpu").textContent = cpu.name || "—";
  $("hw-cpu-sub").textContent = [cpu.cores && cpu.cores + " núcleos", cpu.threads && cpu.threads + " hilos", cpu.base_ghz && cpu.base_ghz + " GHz base"].filter(Boolean).join(" · ");
  $("hw-gpu").textContent = gpu.name || "—";
  $("hw-gpu-sub").textContent = [gpu.vram_gb && gpu.vram_gb + " GB VRAM", gpu.driver && "driver " + gpu.driver].filter(Boolean).join(" · ");
  $("hw-ram").textContent = ram.total_gb ? `${ram.total_gb} GB ${ram.type || ""}`.trim() : "—";
  $("hw-ram-sub").textContent = [ram.mhz && ram.mhz + " MHz", ram.layout, ram.xmp && (typeof ram.xmp === "string" ? ram.xmp : "XMP activo")].filter(Boolean).join(" · ");
  $("hw-board").textContent = s.board || "—";
  $("hw-os").textContent = [os.name, os.version].filter(Boolean).join(" ");
  $("pc-sub").textContent = [os.name, os.version, os.build && "build " + os.build].filter(Boolean).join(" · ");
  if (s.cached && attempt === 0) setTimeout(() => loadSpecs(1), 12000);
}

async function loadPowerPlans() {
  const r = await api.get_power_plans();
  if (!r.ok) return;
  const wrap = $("power-plans");
  wrap.innerHTML = "";
  r.plans.forEach((p) => {
    const b = document.createElement("button");
    b.className = "plan-btn" + (p.guid === r.active ? " active" : "");
    b.textContent = p.name;
    b.addEventListener("click", async () => {
      if (p.guid === r.active) return;
      const res = await api.set_power_plan(p.guid);
      if (!res.ok) toast("No se pudo cambiar el plan de energía", res.error || "", "error");
      loadPowerPlans();
    });
    wrap.appendChild(b);
  });
}

// ─────────────────────────── optimizar ───────────────────────────
const opt = { tweaks: [], cats: [], presets: [], cat: "all", sel: new Set(), state: {}, startupLoaded: false };

function initOptimizer() {
  loadTweaks();
  $("opt-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-tab]");
    if (!b) return;
    $("opt-tabs").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    $("tab-tweaks").hidden = b.dataset.tab !== "tweaks";
    $("tab-startup").hidden = b.dataset.tab !== "startup";
    updateOptDock();
    if (b.dataset.tab === "startup") loadStartup();
  });
  $("btn-admin-banner").addEventListener("click", () => api.restart_admin());
  $("btn-opt-clear").addEventListener("click", () => { opt.sel.clear(); renderTweaks(); });
  $("btn-apply").addEventListener("click", () => {
    const ids = [...opt.sel];
    if (ids.length) runTweaks(ids, `Aplicando ${ids.length} ajuste${ids.length > 1 ? "s" : ""}`);
  });
  $("tweak-list").addEventListener("click", (e) => {
    const row = e.target.closest(".tw");
    if (!row) return;
    const t = opt.tweaks.find((x) => x.id === row.dataset.id);
    if (e.target.closest("[data-revert]")) {
      runTweaks([t.id], "Revirtiendo " + t.label, true);
      return;
    }
    if (t.applied) return;
    opt.sel.has(t.id) ? opt.sel.delete(t.id) : opt.sel.add(t.id);
    renderTweaks();
  });
  $("tweak-cats").addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (!c) return;
    opt.cat = c.dataset.cat;
    renderTweaks();
  });
  $("presets").addEventListener("click", (e) => {
    const p = e.target.closest(".preset");
    if (!p) return;
    const preset = opt.presets.find((x) => x.id === p.dataset.id);
    const pending = preset.ids.filter((id) => !(opt.tweaks.find((t) => t.id === id) || {}).applied);
    const allSel = pending.every((id) => opt.sel.has(id));
    pending.forEach((id) => (allSel ? opt.sel.delete(id) : opt.sel.add(id)));
    if (!pending.length) toast(`El preset ${preset.label} ya está aplicado`, "", "ok");
    renderTweaks();
  });
}

async function loadTweaks() {
  const r = await api.get_tweaks();
  opt.tweaks = r.tweaks;
  opt.cats = r.categories;
  opt.presets = r.presets;
  isAdmin = r.isAdmin;
  $("presets").innerHTML = opt.presets.map((p) => `<button class="preset" data-id="${p.id}"><b>${esc(p.label)}</b><small>${esc(p.desc)}</small><em data-preset-count="${p.id}"></em></button>`).join("");
  renderTweaks();
}

function renderTweaks() {
  if (!opt.tweaks.length) return;
  $("admin-banner").hidden = isAdmin;
  const counts = {};
  opt.tweaks.forEach((t) => (counts[t.cat] = (counts[t.cat] || 0) + 1));
  $("tweak-cats").innerHTML = [{ id: "all", nombre: "Todos" }, ...opt.cats].map((c) =>
    `<button class="chip ${opt.cat === c.id ? "active" : ""}" data-cat="${c.id}">${esc(c.nombre)}<span class="n">${c.id === "all" ? opt.tweaks.length : counts[c.id] || 0}</span></button>`).join("");

  opt.presets.forEach((p) => {
    const applied = p.ids.filter((id) => (opt.tweaks.find((t) => t.id === id) || {}).applied).length;
    const el = document.querySelector(`[data-preset-count="${p.id}"]`);
    if (el) el.textContent = `${p.ids.length} ajustes${applied ? ` · ${applied} ya activos` : ""}`;
    const pending = p.ids.filter((id) => !(opt.tweaks.find((t) => t.id === id) || {}).applied);
    const card = document.querySelector(`.preset[data-id="${p.id}"]`);
    if (card) card.classList.toggle("active", pending.length > 0 && pending.every((id) => opt.sel.has(id)));
  });

  const cats = opt.cat === "all" ? opt.cats : opt.cats.filter((c) => c.id === opt.cat);
  let html = "";
  cats.forEach((c) => {
    const items = opt.tweaks.filter((t) => t.cat === c.id);
    if (!items.length) return;
    html += `<div class="tw-group">${esc(c.nombre)}</div>`;
    items.forEach((t) => {
      const st = opt.state[t.id];
      const tags = [
        t.applied ? '<span class="tag on">Activo</span>' : "",
        t.admin && !isAdmin ? '<span class="tag admin">Admin</span>' : "",
        t.restart ? '<span class="tag restart">Reinicio</span>' : "",
        t.risk === "medium" ? '<span class="tag medium">Con matices</span>' : t.risk === "high" ? '<span class="tag high">Riesgo</span>' : "",
      ].join("");
      const stateIcon = st ? `<span class="tw-state ${st}">${st === "ok" ? "✓" : st === "error" ? "✕" : st === "running" ? "…" : "!"}</span>` : "";
      html += `<div class="tw ${opt.sel.has(t.id) ? "sel" : ""} ${t.applied ? "on" : ""}" data-id="${t.id}">
        <span class="box"></span>
        <div><div class="tw-title">${esc(t.label)} ${tags}</div><div class="tw-desc">${esc(t.desc)}</div></div>
        <div class="tw-side">${stateIcon}${t.applied && t.revertable ? '<button class="btn btn-ghost btn-sm" data-revert>Revertir</button>' : ""}</div>
      </div>`;
    });
  });
  $("tweak-list").innerHTML = html;
  updateOptDock();
}

function updateOptDock() {
  const n = opt.sel.size;
  $("opt-dock").hidden = !n || $("tab-tweaks").hidden;
  $("opt-dock-text").textContent = `${n} ajuste${n !== 1 ? "s" : ""} seleccionado${n !== 1 ? "s" : ""}`;
  const chosen = opt.tweaks.filter((t) => opt.sel.has(t.id));
  const needAdmin = !isAdmin && chosen.filter((t) => t.admin).length;
  const restart = chosen.some((t) => t.restart);
  $("opt-dock-sub").textContent = [needAdmin && `${needAdmin} se saltarán sin permisos de admin`, restart && "algunos se aplican tras reiniciar"].filter(Boolean).join(" · ");
  $("btn-apply").textContent = n ? `Aplicar ${n}` : "Aplicar";
}

async function runTweaks(ids, title, revert = false) {
  const r = revert ? await api.start_revert(ids) : await api.start_tweaks(ids);
  if (!r.ok) { toast("No se pudo iniciar", r.error || "", "error"); return; }
  ids.forEach((id) => (opt.state[id] = "running"));
  openJobModal("tweak", title, async (job) => {
    (job.results || []).forEach((res) => (opt.state[res.id] = res.status));
    if (!revert) ids.forEach((id) => opt.sel.delete(id));
    const t = await api.get_tweaks();
    opt.tweaks = t.tweaks;
    renderTweaks();
    if (ids.includes("power_plan") || ids.includes("hibernate_off")) loadPowerPlans();
  });
}

async function loadStartup() {
  const r = await api.get_startup_items();
  const items = r.items || [];
  const on = items.filter((i) => i.enabled).length;
  $("startup-count").textContent = `${on} de ${items.length} activos`;
  const wrap = $("startup-list");
  wrap.innerHTML = items.length ? "" : '<p class="hint">No hay programas configurados para arrancar con Windows.</p>';
  items.forEach((it) => {
    const row = document.createElement("div");
    row.className = "su";
    row.innerHTML = `<div><b>${esc(it.name)}</b><small title="${esc(it.command)}">${esc(it.command)}</small></div>
      <span class="scope">${esc(it.scope)}</span>
      <button class="switch ${it.enabled ? "on" : ""}" role="switch" aria-checked="${it.enabled}" aria-label="Arrancar ${esc(it.name)} con Windows"></button>`;
    const sw = row.querySelector(".switch");
    sw.addEventListener("click", async () => {
      sw.disabled = true;
      const res = await api.set_startup_item(it.id, !it.enabled);
      sw.disabled = false;
      if (!res.ok) { toast(`No se pudo cambiar ${it.name}`, res.error, "error"); return; }
      it.enabled = !it.enabled;
      sw.classList.toggle("on", it.enabled);
      sw.setAttribute("aria-checked", it.enabled);
      const count = items.filter((i) => i.enabled).length;
      $("startup-count").textContent = `${count} de ${items.length} activos`;
    });
    wrap.appendChild(row);
  });
}

// ─────────────────────────── aplicaciones ───────────────────────────
const hub = { apps: [], byId: {}, cats: [], cards: {}, statuses: {}, loaded: false, cat: "all", filter: "all", term: "", sel: new Set() };

const ICONS = {
  upd: '<svg viewBox="0 0 24 24"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>',
  del: '<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
  web: '<svg viewBox="0 0 24 24"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>',
};

async function initHub() {
  const r = await api.get_hub();
  hub.cats = r.categories;
  hub.apps = r.apps;
  hub.apps.forEach((a) => (hub.byId[a.id] = a));
  if (!r.wingetAvailable) $("hub-sub").textContent = "winget no está disponible: instala 'Instalador de aplicación' desde Microsoft Store para poder instalar apps.";
  buildCards();
  renderChips();
  applyFilter();

  let t = null;
  $("search").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => { hub.term = norm(e.target.value.trim()); applyFilter(); renderChips(); }, 80);
  });
  $("search").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.target.value = ""; hub.term = ""; applyFilter(); renderChips(); } });
  $("hub-filter").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    hub.filter = b.dataset.f;
    $("hub-filter").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
    applyFilter();
  });
  $("cat-chips").addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (!c) return;
    hub.cat = c.dataset.cat;
    if (hub.term) { $("search").value = ""; hub.term = ""; }
    renderChips();
    applyFilter();
  });
  $("btn-clear-sel").addEventListener("click", () => { [...hub.sel].forEach((id) => toggleSel(id, false)); updateActionBar(); });
  $("btn-install-sel").addEventListener("click", () => installApps([...hub.sel], `Instalando ${hub.sel.size} aplicacion${hub.sel.size > 1 ? "es" : ""}`));
  $("btn-update-all").addEventListener("click", updateAll);
  pollStatuses();
}

function buildCards() {
  const grid = $("apps-grid");
  const frag = document.createDocumentFragment();
  hub.apps.forEach((a) => {
    const el = document.createElement("div");
    el.className = "app";
    el.dataset.id = a.id;
    el.innerHTML = `<div class="app-icon"><img src="icons/${encodeURIComponent(a.id)}.png" alt="" loading="lazy" decoding="async"></div>
      <div class="app-main"><div class="app-name">${esc(a.nombre)}</div><div class="app-desc" title="${esc(a.desc)}">${esc(a.desc)}</div><div class="app-state"></div></div>
      <div class="app-side"></div>`;
    el.querySelector("img").addEventListener("error", (e) => { e.target.parentNode.textContent = a.nombre.charAt(0).toUpperCase(); }, { once: true });
    a._search = norm(a.nombre + " " + a.desc + " " + a.id);
    hub.cards[a.id] = el;
    paintCard(a);
    frag.appendChild(el);
  });
  grid.appendChild(frag);
  grid.addEventListener("click", onCardClick);
}

const isDirect = (a) => (a.install_mode === "direct" && a.download_url) || a.install_mode === "office_c2r";

function paintCard(a) {
  const el = hub.cards[a.id];
  const st = hub.statuses[a.id];
  const installed = st && st.installed, upd = st && st.update_available;
  const selectable = (!a.unavailable || isDirect(a)) && (!installed || upd);
  el.classList.toggle("locked", !selectable);
  el.classList.toggle("sel", hub.sel.has(a.id));
  const state = el.querySelector(".app-state");
  state.title = "";
  if (upd) {
    state.className = "app-state upd";
    state.innerHTML = `Nueva versión<span class="ver">${esc(st.available_version)}</span>`;
    state.title = `Instalada ${st.version} → disponible ${st.available_version}`;
  }
  else if (installed) { state.className = "app-state ok"; state.innerHTML = `Instalada<span class="ver">${esc(st.version)}</span>`; }
  else if (a.unavailable && !isDirect(a)) { state.className = "app-state"; state.textContent = "No disponible en winget · descarga desde la web"; }
  else if (isDirect(a)) { state.className = "app-state ext"; state.textContent = a.install_mode === "office_c2r" ? "Instalador oficial de Microsoft" : "Descarga directa del fabricante"; }
  else if (!hub.loaded) { state.className = "app-state"; state.textContent = "Comprobando…"; }
  else { state.className = "app-state"; state.textContent = a.size ? `No instalada · ${a.size}` : "No instalada"; }

  let side = "";
  if (upd) side += `<button class="icon-btn upd" data-act="upd" title="Actualizar">${ICONS.upd}</button>`;
  if (installed) side += `<button class="icon-btn del" data-act="del" title="Desinstalar">${ICONS.del}</button>`;
  if (!installed && a.download_page) side += `<button class="icon-btn" data-act="web" title="Abrir la web oficial">${ICONS.web}</button>`;
  if (selectable) side += '<span class="box"></span>';
  el.querySelector(".app-side").innerHTML = side;
}

function onCardClick(e) {
  const el = e.target.closest(".app");
  if (!el) return;
  const a = hub.byId[el.dataset.id];
  const act = e.target.closest("[data-act]");
  if (act) {
    e.stopPropagation();
    if (act.dataset.act === "upd") installApps([a.id], "Actualizando " + a.nombre, true);
    else if (act.dataset.act === "del") uninstallApp(a);
    else if (act.dataset.act === "web") api.open_app_download(a.id);
    return;
  }
  if (el.classList.contains("locked")) {
    if (a.unavailable && !isDirect(a)) api.open_app_download(a.id);
    return;
  }
  toggleSel(a.id, !hub.sel.has(a.id));
  updateActionBar();
}

function toggleSel(id, on) {
  on ? hub.sel.add(id) : hub.sel.delete(id);
  hub.cards[id].classList.toggle("sel", on);
}

function applyFilter() {
  let shown = 0;
  hub.apps.forEach((a) => {
    const st = hub.statuses[a.id] || {};
    let ok = hub.term ? a._search.includes(hub.term) : hub.cat === "all" || a.cat === hub.cat;
    if (ok && hub.filter === "installed") ok = !!st.installed;
    if (ok && hub.filter === "updates") ok = !!st.update_available;
    hub.cards[a.id].hidden = !ok;
    if (ok) shown++;
  });
  $("hub-empty").hidden = shown > 0;
  $("hub-empty").textContent = hub.filter === "updates" && !hub.term ? "Todas tus aplicaciones del catálogo están al día." : "Ninguna aplicación coincide. Prueba con otro nombre o quita los filtros.";
}

function renderChips() {
  const count = {}, upd = {};
  hub.apps.forEach((a) => {
    count[a.cat] = (count[a.cat] || 0) + 1;
    if ((hub.statuses[a.id] || {}).update_available) upd[a.cat] = (upd[a.cat] || 0) + 1;
  });
  const active = hub.term ? null : hub.cat;
  $("cat-chips").innerHTML = [{ id: "all", nombre: "Todas", emoji: "" }, ...hub.cats].map((c) => {
    const n = c.id === "all" ? hub.apps.length : count[c.id] || 0;
    const u = c.id === "all" ? Object.values(upd).reduce((x, y) => x + y, 0) : upd[c.id] || 0;
    return `<button class="chip ${active === c.id ? "active" : ""}" data-cat="${c.id}">${c.emoji ? c.emoji + " " : ""}${esc(c.nombre)}<span class="n">${n}</span>${u ? `<span class="up">${u}↑</span>` : ""}</button>`;
  }).join("");
}

async function pollStatuses(retries = 60) {
  const r = await api.get_app_statuses();
  if (!r.loaded) {
    if (retries > 0) setTimeout(() => pollStatuses(retries - 1), 1000);
    return;
  }
  hub.loaded = true;
  hub.statuses = r.statuses;
  hub.apps.forEach((a) => {
    const st = hub.statuses[a.id];
    if (st && st.installed && !st.update_available) toggleSel(a.id, false);
    paintCard(a);
  });
  renderChips();
  applyFilter();
  updateActionBar();
  const outdated = hub.apps.filter((a) => (hub.statuses[a.id] || {}).update_available).length;
  $("hub-badge").hidden = !outdated;
  $("hub-badge").textContent = outdated;
  $("btn-update-all").disabled = !outdated;
  $("btn-update-all").textContent = outdated ? `Actualizar todo (${outdated})` : "Todo al día";
}

function updateActionBar() {
  const n = hub.sel.size;
  $("action-bar").hidden = n === 0;
  $("action-bar-text").textContent = `${n} aplicacion${n !== 1 ? "es" : ""} seleccionada${n !== 1 ? "s" : ""}`;
  $("btn-install-sel").textContent = `Instalar ${n}`;
  $("sel-chips").innerHTML = [...hub.sel].map((id) => `<span class="sel-chip">${esc(hub.byId[id].nombre)}</span>`).join("");
}

async function updateAll() {
  const r = await api.get_outdated_apps();
  if (!r.loaded) { toast("Todavía se está leyendo qué tienes instalado", "Vuelve a intentarlo en unos segundos.", "warn"); return; }
  if (!r.count) { toast("Todo al día", "No hay actualizaciones pendientes en el catálogo.", "ok"); return; }
  installApps(r.apps.map((a) => a.id), `Actualizando ${r.count} aplicacion${r.count > 1 ? "es" : ""}`, true);
}

async function installApps(ids, title, upgrade = false) {
  if (!ids.length) return;
  const r = upgrade ? await api.start_upgrade(ids) : await api.start_install(ids);
  if (!r.ok) { toast("No se pudo iniciar", r.error || "", "error"); return; }
  openJobModal("install", title, afterInstall);
}

async function uninstallApp(a) {
  const r = await api.start_uninstall(a.id);
  if (!r.ok) { toast("No se pudo desinstalar", r.error || "", "error"); return; }
  openJobModal("install", "Desinstalando " + a.nombre, afterInstall);
}

async function afterInstall(job) {
  (job.results || []).forEach((res) => { if (res.ok && hub.sel.has(res.id)) toggleSel(res.id, false); });
  updateActionBar();
  for (const wait of [1500, 3500, 6000]) {
    await sleep(wait);
    await pollStatuses(5);
  }
}

// ─────────────────────────── modal de progreso ───────────────────────────
const job = { kind: null, timer: null, since: 0, onDone: null, running: false };

function initModal() {
  $("modal-cancel").addEventListener("click", () => api.cancel_install());
  $("modal-close").addEventListener("click", () => { if (!job.running) $("install-modal").hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !job.running) $("install-modal").hidden = true; });
}

function logLine(el, msg) {
  const span = document.createElement("span");
  const m = msg.trimStart();
  span.className = /\[OK\]|✅|✓/.test(m) ? "ok" : /\[ERROR\]|❌|✕/.test(m) ? "err" : /\[WARN\]|⚠/.test(m) ? "warn" : /^(▶|\[\+\])/.test(m) ? "head" : "";
  span.textContent = msg + "\n";
  el.appendChild(span);
}

function openJobModal(kind, title, onDone) {
  Object.assign(job, { kind, since: 0, onDone, running: true });
  $("modal-title").textContent = title;
  $("modal-sub").textContent = "Preparando…";
  $("modal-fill").style.width = "0%";
  $("modal-log").innerHTML = "";
  $("modal-results").hidden = true;
  $("modal-close").disabled = true;
  $("modal-cancel").hidden = kind !== "install";
  $("modal-cancel").disabled = false;
  $("install-modal").hidden = false;
  clearInterval(job.timer);
  job.timer = setInterval(pollJob, 450);
}

async function pollJob() {
  const j = job.kind === "install" ? await api.get_install_job(job.since) : await api.get_tweak_job(job.since);
  const log = $("modal-log");
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  j.logs.forEach((l) => logLine(log, l));
  job.since = j.log_total;
  if (stick) log.scrollTop = log.scrollHeight;
  const pct = j.total ? Math.round((j.current / j.total) * 100) : 0;
  $("modal-fill").style.width = (j.done ? 100 : pct) + "%";
  if (!j.done) {
    $("modal-sub").textContent = j.label ? `${j.label} · ${Math.min(j.current + 1, j.total)} de ${j.total}` : "Preparando…";
    return;
  }
  clearInterval(job.timer);
  job.running = false;
  $("modal-close").disabled = false;
  $("modal-cancel").hidden = true;
  showResults(j.results || []);
  if (job.onDone) job.onDone(j);
}

function showResults(results) {
  if (!results.length) { $("modal-sub").textContent = "Cancelado"; return; }
  const rows = results.map((r) => {
    if (job.kind === "install") {
      const a = hub.byId[r.id] || { nombre: r.id };
      const status = r.ok ? "ok" : "error";
      const note = r.ok ? (r.verified === false ? "Instalada (winget aún no la detecta)" : "Correcto") : (r.download_page ? "Falló · usa el botón de web en la tarjeta" : "Falló · revisa el registro");
      return { status, name: a.nombre, note };
    }
    const t = opt.tweaks.find((x) => x.id === r.id) || { label: r.id };
    return { status: r.status, name: t.label, note: r.message || (r.status === "ok" ? "Hecho" : "") };
  });
  const ok = rows.filter((r) => r.status === "ok").length;
  const bad = rows.length - ok;
  $("modal-sub").textContent = bad ? `${ok} correctos, ${bad} con problemas` : `Completado: ${ok} correcto${ok !== 1 ? "s" : ""}`;
  $("modal-results").innerHTML = rows.map((r) =>
    `<div class="result ${r.status}"><i>${r.status === "ok" ? "✓" : r.status === "error" ? "✕" : "!"}</i><span>${esc(r.name)}</span><small>${esc(r.note)}</small></div>`).join("");
  $("modal-results").hidden = false;
  if (job.kind === "tweak" && results.some((r) => r.status === "ok" && /Explorador/.test(r.message || ""))) {
    toast("Algunos cambios se ven tras reiniciar el Explorador", "", "info", 9000, {
      label: "Reiniciar Explorador",
      run: () => api.restart_explorer(),
    });
  }
}

// ─────────────────────────── activación (MAS) ───────────────────────────
function initMas() {
  loadMas();
  $("btn-mas-refresh").addEventListener("click", loadMasStatus);
  $("btn-mas-windows").addEventListener("click", () => launchMas("activate_windows", "Activar Windows"));
  $("btn-mas-office").addEventListener("click", () => launchMas("activate_office", "Activar Office"));
  $("btn-mas-copy").addEventListener("click", () => {
    navigator.clipboard.writeText($("mas-cmd-text").textContent).then(() => toast("Comando copiado", "Pégalo en PowerShell como administrador.", "ok", 2500));
  });
}

async function loadMas() {
  try {
    const info = await api.get_mas_info();
    if (info.commands && info.commands.online) $("mas-cmd-text").textContent = info.commands.online;
    $("mas-auto-hint").textContent = info.admin ? "" : "Windows pedirá permisos de administrador (UAC) al abrir el script.";
    const methods = (info.methods || []).filter((m) => !["activate_windows", "activate_office"].includes(m.id));
    const wrap = $("mas-methods");
    wrap.innerHTML = "";
    methods.forEach((m) => {
      const card = document.createElement("div");
      card.className = "mas-card";
      card.innerHTML = `<h4>${esc(m.title)}</h4><p>${esc(m.desc)}</p>`;
      const btn = document.createElement("button");
      btn.className = "btn btn-secondary btn-sm";
      btn.textContent = "Ejecutar";
      btn.addEventListener("click", () => launchMas(m.id, m.title));
      card.appendChild(btn);
      wrap.appendChild(card);
    });
    $("mas-notes").innerHTML = (info.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
    loadMasStatus();
  } catch (e) {
    $("mas-status-headline").textContent = "No se pudo cargar la información de MAS";
    $("mas-status-sub").textContent = String(e);
  }
}

async function loadMasStatus() {
  $("mas-status-headline").textContent = "Comprobando licencia…";
  try {
    const st = await api.get_mas_status();
    $("mas-status-card").className = "mas-status-card" + (st.licensed ? " ok" : st.trial ? " warn" : st.ok ? " bad" : "");
    $("mas-status-icon").textContent = st.licensed ? "✓" : st.trial ? "…" : "!";
    $("mas-status-headline").textContent = st.headline || st.text || "—";
    $("mas-status-sub").textContent = st.sub || "";
  } catch {
    $("mas-status-headline").textContent = "No se pudo comprobar el estado de la licencia";
    $("mas-status-sub").textContent = "";
  }
}

async function launchMas(method, title) {
  const log = $("mas-log");
  logLine(log, "[+] " + title);
  const r = await api.launch_mas(method);
  if (!r.ok) { logLine(log, "[ERROR] " + (r.error || "No se pudo lanzar")); return; }
  let since = 0;
  const poll = setInterval(async () => {
    const j = await api.get_mas_job();
    for (; since < j.logs.length; since++) logLine(log, j.logs[since]);
    log.scrollTop = log.scrollHeight;
    if (j.done) {
      clearInterval(poll);
      if (j.error) logLine(log, "[ERROR] " + j.error);
      setTimeout(loadMasStatus, 2000);
    }
  }, 500);
}

// ─────────────────────────── actualizaciones de ResetX ───────────────────────────
async function checkUpdates() {
  try {
    const r = await api.check_update();
    if (!r.update || !r.update.available) return;
    toast(`ResetX ${r.update.version} disponible`, "Se instala en segundo plano y se vuelve a abrir.", "info", 0, {
      label: "Actualizar",
      keep: true,
      run: async (b) => { b.disabled = true; b.textContent = "Descargando…"; await api.start_app_update(r.update.url); },
    });
  } catch {}
}
