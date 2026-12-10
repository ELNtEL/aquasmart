/* ===== AquaSmart dashboard logic =====
 * Polls the agent.py REST API every 2 s:
 *   GET  /api/status, /api/tanks, /api/latest, /api/history, /api/alerts
 *   POST /api/alerts/<id>/ack
 */

// Same origin when served by agent.py; falls back to localhost if the file is opened directly.
const API = location.protocol.startsWith("http") ? "" : "http://localhost:5000";
const REFRESH_MS = 2000;

const $ = (id) => document.getElementById(id);
const state = {
  tank: "tank1",
  minutes: 60,
  alertFilter: "all",
  knownAlertIds: null,   // ids seen so far, used to show toasts for new alerts
  lowLevel: 20,
};

const ALERT_TYPES = {
  low_level:  { label: "Niveau bas",     icon: "🔻" },
  rapid_drop: { label: "Baisse rapide",  icon: "📉" },
  tray_wet:   { label: "Bac humide",     icon: "💦" },
  stale:      { label: "Pas de données", icon: "📡" },
};

// ---------- helpers ----------
async function api(path, options) {
  const res = await fetch(API + path, options);
  if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}`);
  return res.json();
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const fmtDate = (ts) => new Date(ts * 1000).toLocaleString("fr-FR");
const fmtAgo = (s) => s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function setDot(id, ok) { $(id).className = "dot " + (ok ? "ok" : "bad"); }

function toast(title, msg) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = `<b>${escapeHtml(title)}</b>${escapeHtml(msg)}`;
  $("toasts").appendChild(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 300); }, 5000);
}

// ---------- charts ----------
Chart.defaults.font.family = "Inter, system-ui, sans-serif";
Chart.defaults.color = cssVar("--muted");

function gradient(ctx, color) {
  const g = ctx.createLinearGradient(0, 0, 0, 300);
  g.addColorStop(0, color + "55");
  g.addColorStop(1, color + "00");
  return g;
}

const levelCtx = $("levelChart").getContext("2d");
const levelChart = new Chart(levelCtx, {
  type: "line",
  data: {
    labels: [],
    datasets: [
      { label: "Niveau (%)", data: [], borderColor: "#3b82f6", backgroundColor: gradient(levelCtx, "#3b82f6"),
        fill: true, yAxisID: "y", pointRadius: 0, borderWidth: 2.5, tension: 0.3 },
      { label: "Distance (cm)", data: [], borderColor: "#f59e0b", yAxisID: "y1",
        pointRadius: 0, borderWidth: 2, borderDash: [6, 4], tension: 0.3 },
      { label: "Seuil bas", data: [], borderColor: "rgba(239,68,68,.6)", yAxisID: "y",
        pointRadius: 0, borderWidth: 1, borderDash: [3, 3] },
    ],
  },
  options: {
    animation: false, maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    plugins: { legend: { display: false }, tooltip: { backgroundColor: "#0b1220", padding: 10 } },
    scales: {
      x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } },
      y: { min: 0, max: 100, grid: { color: "rgba(138,151,178,.12)" }, ticks: { callback: (v) => v + " %" } },
      y1: { position: "right", grid: { drawOnChartArea: false }, ticks: { callback: (v) => v + " cm" } },
    },
  },
});

const wetCtx = $("wetChart").getContext("2d");
const wetChart = new Chart(wetCtx, {
  type: "line",
  data: { labels: [], datasets: [{ label: "Mouillé", data: [], borderColor: "#22d3ee",
    backgroundColor: gradient(wetCtx, "#22d3ee"), fill: true, stepped: true, pointRadius: 0, borderWidth: 2 }] },
  options: {
    animation: false, maintainAspectRatio: false,
    plugins: { legend: { display: false } },
    scales: {
      x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } },
      y: { min: 0, max: 1, ticks: { stepSize: 1, callback: (v) => (v ? "Mouillé" : "Sec") }, grid: { color: "rgba(138,151,178,.12)" } },
    },
  },
});

// ---------- renderers ----------
function renderLatest(d) {
  $("onlinePill").className = "pill " + (d.online ? "pill-ok" : "pill-bad");
  $("onlinePill").innerHTML = `<span class="pulse"></span>${d.online ? "En ligne" : "Hors ligne"}`;
  setDot("dotDevice", d.online);
  if (!d.reading) { $("lastSeen").textContent = "Aucune mesure reçue pour ce réservoir"; return; }

  const r = d.reading;
  $("lastSeen").textContent = `Dernière mesure il y a ${fmtAgo(d.age_s)} · ${fmtTime(r.ts)}`;

  // tank
  $("levelValue").textContent = r.level_pct.toFixed(1);
  $("water").style.height = r.level_pct + "%";
  $("water").classList.toggle("low", r.level_pct < state.lowLevel);

  // distance
  $("distanceValue").textContent = r.distance_cm.toFixed(1);

  // water probe
  const wet = !!r.wet;
  $("wetValue").textContent = wet ? "Mouillé" : "Sec";
  $("wetValue").style.color = wet ? cssVar("--red") : cssVar("--green");
  $("wetIcon").textContent = wet ? "💦" : "✅";
  $("wetIcon").className = "kpi-icon " + (wet ? "red" : "green");
  $("wetCard").classList.toggle("danger", wet);
  $("wetSub").textContent = wet ? "Eau détectée sous le réservoir" : "Sonde sous le réservoir";

  // wifi
  const rssi = r.rssi;
  $("rssiValue").textContent = rssi ?? "–";
  const bars = rssi == null ? 0 : rssi > -55 ? 4 : rssi > -65 ? 3 : rssi > -75 ? 2 : 1;
  [...$("signalBars").children].forEach((b, i) => b.classList.toggle("on", i < bars));
}

function renderHistory(h) {
  const labels = h.map((p) => fmtTime(p.ts));
  const levels = h.map((p) => p.level_pct);
  levelChart.data.labels = labels;
  levelChart.data.datasets[0].data = levels;
  levelChart.data.datasets[1].data = h.map((p) => p.distance_cm);
  levelChart.data.datasets[2].data = h.map(() => state.lowLevel);
  levelChart.update();
  wetChart.data.labels = labels;
  wetChart.data.datasets[0].data = h.map((p) => p.wet);
  wetChart.update();

  // stats
  if (levels.length) {
    const min = Math.min(...levels), max = Math.max(...levels);
    const avg = levels.reduce((a, b) => a + b, 0) / levels.length;
    $("statMin").textContent = min.toFixed(1) + " %";
    $("statMax").textContent = max.toFixed(1) + " %";
    $("statAvg").textContent = avg.toFixed(1) + " %";
    $("statCount").textContent = levels.length;

    // trend: compare last value with value ~1 min earlier
    const last = h[h.length - 1];
    const ref = h.find((p) => p.ts >= last.ts - 60) || h[0];
    const diff = last.level_pct - ref.level_pct;
    const t = $("levelTrend");
    t.textContent = Math.abs(diff) < 0.5 ? "→ stable" : `${diff > 0 ? "▲" : "▼"} ${Math.abs(diff).toFixed(1)} pts/min`;
    t.className = "trend " + (Math.abs(diff) < 0.5 ? "" : diff > 0 ? "up" : "down");
  } else {
    ["statMin", "statMax", "statAvg", "statCount"].forEach((id) => ($(id).textContent = "–"));
  }
}

function renderAlerts(alerts) {
  const active = alerts.filter((a) => !a.resolved_at);
  $("activeAlerts").textContent = active.length;
  $("activeAlerts").style.color = active.length ? cssVar("--red") : "";
  $("navAlertBadge").textContent = active.length;
  $("navAlertBadge").classList.toggle("hidden", !active.length);
  $("lastAlert").textContent = alerts.length
    ? `Dernière: ${ALERT_TYPES[alerts[0].type]?.label || alerts[0].type} · ${fmtTime(alerts[0].created_at)}`
    : "Aucune alerte";

  // toast for alerts we haven't seen before
  if (state.knownAlertIds) {
    alerts.filter((a) => !state.knownAlertIds.has(a.id)).forEach((a) =>
      toast(`${ALERT_TYPES[a.type]?.icon || "⚠️"} ${ALERT_TYPES[a.type]?.label || a.type}`, a.message));
  }
  state.knownAlertIds = new Set(alerts.map((a) => a.id));

  let rows = alerts;
  if (state.alertFilter === "active") rows = active;
  if (state.alertFilter === "unack") rows = alerts.filter((a) => !a.acknowledged_at);

  $("alertRows").innerHTML = rows.length ? rows.map((a) => {
    const t = ALERT_TYPES[a.type] || { label: a.type, icon: "⚠️" };
    const st = a.resolved_at
      ? `<span class="state-resolved">✔ Résolue</span>`
      : `<span class="state-active">● Active</span>`;
    const ack = a.acknowledged_at
      ? `<span class="muted">Acquittée ${fmtTime(a.acknowledged_at)}</span>`
      : `<button class="btn btn-sm btn-primary" data-ack="${a.id}">Acquitter</button>`;
    return `<tr>
      <td>${fmtDate(a.created_at)}</td>
      <td><span class="tag tag-${escapeHtml(a.type)}">${t.icon} ${t.label}</span></td>
      <td>${escapeHtml(a.message)}</td>
      <td>${st}</td>
      <td>${ack}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="5" class="empty">Aucune alerte 🎉</td></tr>`;
}

function renderStatus(s) {
  setDot("dotMqtt", s.mqtt_connected);
  setDot("dotInflux", s.influxdb);
  state.lowLevel = s.config.low_level_pct;
  const labels = {
    empty_distance_cm: ["Distance à vide", "cm"], full_distance_cm: ["Distance plein", "cm"],
    low_level_pct: ["Seuil niveau bas", "%"], rapid_drop_pct: ["Baisse rapide", "pts"],
    rapid_drop_window_s: ["Fenêtre baisse", "s"], wet_consecutive: ["Bac humide après", "mesures"],
    stale_after_s: ["Hors ligne après", "s"],
  };
  const items = [
    ["Broker MQTT", s.mqtt_broker + (s.mqtt_connected ? " ✔" : " ✖")],
    ["Stockage", s.influxdb ? "InfluxDB + SQLite" : "SQLite seul"],
    ...Object.entries(s.config).map(([k, v]) => [labels[k]?.[0] || k, `${v} ${labels[k]?.[1] || ""}`]),
  ];
  $("configGrid").innerHTML = items.map(([k, v]) =>
    `<div class="config-item"><div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(v)}</div></div>`).join("");
}

// ---------- refresh loop ----------
async function refresh() {
  const t = encodeURIComponent(state.tank);
  try {
    const [status, latest, history, alerts] = await Promise.all([
      api("/api/status"),
      api(`/api/latest?tank=${t}`),
      api(`/api/history?tank=${t}&minutes=${state.minutes}`),
      api(`/api/alerts?tank=${t}`),
    ]);
    renderStatus(status);
    renderLatest(latest);
    renderHistory(history);
    renderAlerts(alerts);
  } catch (e) {
    console.error(e);
    $("onlinePill").className = "pill pill-bad";
    $("onlinePill").innerHTML = `<span class="pulse"></span>API injoignable`;
    ["dotMqtt", "dotInflux", "dotDevice"].forEach((id) => setDot(id, false));
  }
}

async function loadTanks() {
  try {
    const tanks = await api("/api/tanks");
    if (tanks.length) {
      $("tankSelect").innerHTML = tanks.map((t) => `<option>${escapeHtml(t)}</option>`).join("");
      state.tank = tanks.includes(state.tank) ? state.tank : tanks[0];
      $("tankSelect").value = state.tank;
      $("tankTitle").textContent = state.tank;
    }
  } catch (e) { console.error(e); }
}

// ---------- events ----------
$("tankSelect").addEventListener("change", (e) => {
  state.tank = e.target.value;
  $("tankTitle").textContent = state.tank;
  state.knownAlertIds = null;
  refresh();
});

$("rangeSelect").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  [...$("rangeSelect").children].forEach((x) => x.classList.toggle("active", x === b));
  state.minutes = +b.dataset.min;
  refresh();
});

$("alertFilter").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  [...$("alertFilter").children].forEach((x) => x.classList.toggle("active", x === b));
  state.alertFilter = b.dataset.f;
  refresh();
});

$("alertRows").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-ack]"); if (!b) return;
  b.disabled = true;
  await api(`/api/alerts/${b.dataset.ack}/ack`, { method: "POST" });
  refresh();
});

$("themeToggle").addEventListener("click", () => {
  const html = document.documentElement;
  const next = html.dataset.theme === "dark" ? "light" : "dark";
  html.dataset.theme = next;
  localStorage.setItem("aquasmart-theme", next);
  Chart.defaults.color = cssVar("--muted");
  levelChart.update(); wetChart.update();
});

// highlight the nav item for the section in view
const navObserver = new IntersectionObserver((entries) => {
  entries.forEach((en) => {
    if (en.isIntersecting) document.querySelectorAll(".nav-item").forEach((n) =>
      n.classList.toggle("active", n.dataset.section === en.target.id));
  });
}, { rootMargin: "-40% 0px -55% 0px" });
["overview", "charts", "alerts", "system"].forEach((id) => navObserver.observe($(id)));

// ---------- start ----------
const savedTheme = localStorage.getItem("aquasmart-theme");
if (savedTheme) document.documentElement.dataset.theme = savedTheme;
Chart.defaults.color = cssVar("--muted");
loadTanks().finally(refresh);
setInterval(refresh, REFRESH_MS);
