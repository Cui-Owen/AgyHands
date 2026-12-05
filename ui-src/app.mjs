// AgyHands MCP App (SEP-1865) — dual-engine pool monitor + AGY usage savings analytics.
// Bundled by build.mjs into a single self-contained ../ui/dashboard.html (no external URLs).
import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

const RANGES = [
  { label: "7d", days: 7 },
  { label: "30d", days: 30 },
  { label: "All", days: 365 },
];
const BASELINES = [20, 40, 80, 120];
const ROLES = ["worker", "explorer", "reviewer"];
const ENGINES = ["codex", "claude"];
const ENGINE_NAME = { codex: "Codex", claude: "Claude Code" };

const state = {
  payload: null,
  receivedAt: 0,
  days: 30,
  baselineK: 40,
  ledgerFilter: "all",
  busy: null, // "refresh" | "reset" | "toggle"
  error: null,
  connected: false,
  autoRefreshArmed: true,
};

const root = document.getElementById("app");
let app = null;

// ---------------------------------------------------------------- helpers
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function fmtNum(n, digits = 1) {
  const v = Number(n) || 0;
  const abs = Math.abs(v);
  if (abs >= 1e9) return (v / 1e9).toFixed(digits) + "B";
  if (abs >= 1e6) return (v / 1e6).toFixed(digits) + "M";
  if (abs >= 1e3) return (v / 1e3).toFixed(digits) + "k";
  return Number.isInteger(v) ? String(v) : v.toFixed(digits);
}
const fmtInt = (n) => (Number(n) || 0).toLocaleString();
const pct = (r) => `${Math.round((Number(r) || 0) * 100)}%`;

function fmtDuration(ms) {
  const s = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function fmtCountdown(sec) {
  const s = Math.max(0, Math.ceil(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

function fmtAgo(iso) {
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

function fmtDate(isoDate) {
  const d = new Date(`${isoDate}T00:00:00Z`);
  return Number.isNaN(d.getTime())
    ? isoDate
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
}

const ICONS = {
  refresh:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/><path d="M13.5 2.5v3h-3"/></svg>',
  reset:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.5"/><path d="M8 5v3l2 1.5"/></svg>',
  check:
    '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.2 5 8.5l4.5-5"/></svg>',
  clock:
    '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="6" cy="6" r="4.5"/><path d="M6 3.5V6l1.6 1"/></svg>',
  cross:
    '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m3 3 6 6M9 3 3 9"/></svg>',
  tasks:
    '<svg class="kpi-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4h10M3 8h10M3 12h6"/></svg>',
  turns:
    '<svg class="kpi-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 8a5.5 5.5 0 0 1 9.4-3.9L13.5 6"/><path d="M13.5 2.5V6H10"/><path d="M13.5 8a5.5 5.5 0 0 1-9.4 3.9L2.5 10"/><path d="M2.5 13.5V10H6"/></svg>',
  tokens:
    '<svg class="kpi-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><ellipse cx="8" cy="4.5" rx="5" ry="2"/><path d="M3 4.5v7c0 1.1 2.2 2 5 2s5-.9 5-2v-7"/><path d="M3 8c0 1.1 2.2 2 5 2s5-.9 5-2"/></svg>',
  failover:
    '<svg class="kpi-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5h9l-2.5-2.5M14 11H5l2.5 2.5"/></svg>',
  ledger:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>',
};

function statusBadge(state) {
  const icon = state === "ready" ? ICONS.check : state === "cooldown" ? ICONS.clock : ICONS.cross;
  return `<span class="badge ${esc(state)}">${icon}${esc(String(state).toUpperCase())}</span>`;
}

function runBadge(status) {
  const s = ["completed", "failed", "blocked"].includes(status) ? status : "blocked";
  const icon = s === "completed" ? ICONS.check : s === "failed" ? ICONS.cross : ICONS.clock;
  return `<span class="badge ${s}">${icon}${esc(String(status || "unknown").toUpperCase())}</span>`;
}

// ---------------------------------------------------------------- host bridge
function applyHostContext(ctx) {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
  const inset = ctx.safeAreaInsets;
  if (inset) {
    root.style.paddingTop = `${14 + (inset.top || 0)}px`;
    root.style.paddingBottom = `${14 + (inset.bottom || 0)}px`;
    root.style.paddingLeft = `${14 + (inset.left || 0)}px`;
    root.style.paddingRight = `${14 + (inset.right || 0)}px`;
  }
}

function acceptPayload(structured) {
  if (!structured || typeof structured !== "object" || !structured.stats || !structured.pool) return false;
  state.payload = structured;
  state.receivedAt = Date.now();
  state.error = null;
  state.autoRefreshArmed = true;
  const f = structured.filters || {};
  if (Number.isInteger(f.days)) state.days = f.days;
  if (Number.isInteger(f.baseline_ctx_k)) state.baselineK = f.baseline_ctx_k;
  render();
  return true;
}

async function callTool(name, args, busy) {
  if (!app || !state.connected) {
    state.error = "Not connected to an MCP host.";
    render();
    return;
  }
  state.busy = busy;
  render();
  try {
    const res = await app.callServerTool({ name, arguments: args });
    if (res?.isError) {
      const msg = (res.content || []).map((c) => c?.text || "").join(" ").trim();
      throw new Error(msg || `${name} failed`);
    }
    if (!acceptPayload(res?.structuredContent)) throw new Error("Unexpected response from AgyHands server");
  } catch (err) {
    state.error = err?.message || String(err);
  } finally {
    state.busy = null;
    render();
  }
}

const refresh = () =>
  callTool("app_get_dashboard_data", { days: state.days, baseline_ctx_k: state.baselineK, backend: "all" }, "refresh");

const managePool = (action, busy) =>
  callTool("app_manage_pool", { action, days: state.days, baseline_ctx_k: state.baselineK }, busy);

// ---------------------------------------------------------------- sections
function renderHeader() {
  const p = state.payload;
  const busy = !!state.busy;
  const rangeBtns = RANGES.map(
    (r) => `<button type="button" data-action="range" data-days="${r.days}" aria-pressed="${state.days === r.days}" ${busy ? "disabled" : ""}>${r.label}</button>`,
  ).join("");
  const baseBtns = BASELINES.map(
    (k) => `<button type="button" data-action="baseline" data-k="${k}" aria-pressed="${state.baselineK === k}" ${busy ? "disabled" : ""}>${k}k</button>`,
  ).join("");
  const sub = p
    ? `Updated ${esc(new Date(state.receivedAt).toLocaleTimeString())} · ${esc(p.settings_summary?.default_backend || "auto")} routing`
    : "Antigravity Brain · Codex &amp; Claude Hands";
  return `
  <header class="hdr">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">AH</div>
      <div style="min-width:0">
        <div class="brand-title">AgyHands<span class="ver">v${esc(p?.version || "1.1.0")}</span></div>
        <div class="brand-sub">${sub}</div>
      </div>
    </div>
    <div class="controls">
      <div class="ctl-group"><span class="ctl-label">Range</span><div class="seg" role="group" aria-label="Range">${rangeBtns}</div></div>
      <div class="ctl-group"><span class="ctl-label" title="Assumed Antigravity Brain context per turn">C<sub>0</sub></span><div class="seg" role="group" aria-label="Baseline context">${baseBtns}</div></div>
      <button type="button" class="btn ${state.busy === "refresh" ? "spin" : ""}" data-action="refresh" ${busy ? "disabled" : ""}>${ICONS.refresh}Refresh</button>
    </div>
  </header>`;
}

function renderKpis(stats) {
  const k = stats.kpis;
  const win = stats.days ? (stats.days >= 365 ? "all retained history" : `last ${stats.days} days`) : "all time";
  const passRate = k.verify_pass_rate == null ? "no verify runs" : `${pct(k.verify_pass_rate)} verify pass`;
  const cards = [
    {
      icon: ICONS.tasks,
      label: "Tasks Offloaded",
      value: fmtInt(k.total_tasks),
      sub: `${fmtInt(k.completed_tasks)} completed · ${fmtInt(k.failed_tasks)} failed · ${passRate}`,
    },
    {
      icon: ICONS.turns,
      label: "AGY Turns Saved",
      value: `~${fmtNum(k.total_saved_turns)}`,
      sub: `Brain turns avoided · ${win}`,
    },
    {
      icon: ICONS.tokens,
      label: "AGY Tokens Saved",
      value: `~${fmtNum(k.total_saved_input_tokens)}<small>${pct(k.avg_saving_ratio)}</small>`,
      sub: `input tokens vs direct execution · C₀=${Math.round(stats.baseline_ctx_tokens / 1000)}k`,
    },
    {
      icon: ICONS.failover,
      label: "Quota Failovers",
      value: fmtInt(k.failover_saves),
      sub: `${fmtInt(k.failover_events)} failover events · ${fmtNum(k.external_tokens_total)} engine tokens`,
    },
  ];
  return `<section class="kpis" aria-label="Key metrics">${cards
    .map(
      (c) => `<div class="card kpi"><div class="kpi-l">${c.icon}${c.label}</div><div class="kpi-v num">${c.value}</div><div class="kpi-s">${c.sub}</div></div>`,
    )
    .join("")}</section>`;
}

function renderPool(p) {
  const pool = p.pool || {};
  const busy = !!state.busy;
  const elapsed = (Date.now() - state.receivedAt) / 1000;
  let cooling = 0;
  const engines = ENGINES.map((b) => {
    const info = pool.backends?.[b] || { accounts: [] };
    const accs = (info.accounts || [])
      .map((a) => {
        const remaining = Math.max(0, (a.cooldown_remaining_seconds || 0) - elapsed);
        const st = a.state === "cooldown" && remaining <= 0 ? "ready" : a.state;
        if (st === "cooldown") cooling += 1;
        const cd =
          st === "cooldown"
            ? `<span class="muted num" data-cd-until="${state.receivedAt + (a.cooldown_remaining_seconds || 0) * 1000}">${fmtCountdown(remaining)}</span>`
            : "";
        const auth = a.auth_detected ? "signed in" : "not signed in";
        const reason = st === "cooldown" && a.cooldown_reason ? ` · ${esc(a.cooldown_reason)}` : "";
        return `<div class="acc" title="${esc(a.codex_home || a.config_dir || "")}">
          <div class="acc-main"><div class="acc-label">${esc(a.label || a.id)}</div><div class="acc-meta">${esc(a.id)} · ${auth}${reason}</div></div>
          ${cd}<span data-badge>${statusBadge(st)}</span>
        </div>`;
      })
      .join("");
    const cli = info.cli_available ? "CLI ready" : "CLI not found";
    return `<div class="engine">
      <div class="engine-h"><span class="dot ${b}"></span><span class="engine-name">${ENGINE_NAME[b]}</span><span class="engine-cli">${cli}${info.failover_on_quota ? " · failover on" : ""}</span></div>
      ${accs || '<div class="empty-mini">No accounts configured.</div>'}
    </div>`;
  }).join("");

  const cross = !!pool.cross_backend_fallback;
  const roleRows = ROLES.map((role) => {
    const cell = (b) => {
      const r = p.roles?.[b]?.[role];
      if (!r) return '<td class="muted">—</td>';
      if (r.error) return `<td class="muted" title="${esc(r.error)}">unavailable</td>`;
      return `<td><div class="mdl">${esc(r.model)}</div><div class="eff">${esc(r.reasoning_effort)} effort</div><span class="sb">${esc(r.sandbox)}</span></td>`;
    };
    return `<tr><td class="role-name">${role}</td>${cell("codex")}${cell("claude")}</tr>`;
  }).join("");

  return `<section class="card" aria-label="Dual-engine pool">
    <div class="card-h"><div class="card-t">Dual-Engine Pool &amp; Roles</div><div class="card-note">order: ${esc((pool.auto_order || []).join(" → "))}</div></div>
    <div class="engines">${engines}</div>
    <div class="pool-actions">
      <button type="button" class="btn ${state.busy === "reset" ? "spin" : ""}" data-action="reset" ${busy ? "disabled" : ""}>${ICONS.reset}Reset Cooldowns${cooling ? ` (${cooling})` : ""}</button>
      <button type="button" class="switch" role="switch" aria-checked="${cross}" data-action="toggle" ${busy ? "disabled" : ""}>
        <span class="track"><span class="knob"></span></span>Cross-backend fallback ${cross ? "on" : "off"}
      </button>
    </div>
    <table class="roles">
      <thead><tr><th>Role</th><th><span class="eng"><span class="dot codex"></span>Codex</span></th><th><span class="eng"><span class="dot claude"></span>Claude</span></th></tr></thead>
      <tbody>${roleRows}</tbody>
    </table>
  </section>`;
}

function renderCharts(stats) {
  const b = stats.by_backend || {};
  return `<section class="card" aria-label="Usage charts">
    <div class="card-h">
      <div class="card-t">Daily Offloads</div>
      <div class="legend"><span><span class="dot codex"></span>Codex</span><span><span class="dot claude"></span>Claude</span></div>
    </div>
    <div class="charts">
      <div class="chart-wrap" id="bar-chart"><div class="tip" hidden></div></div>
      <div class="donut-wrap chart-wrap" id="donut-chart"><div class="tip" hidden></div></div>
    </div>
    <div class="card-note" style="margin-top:10px">Avg duration · Codex ${fmtDuration(b.codex?.avg_ms)} · Claude ${fmtDuration(b.claude?.avg_ms)}${
      stats.kpis.claude_cost_usd ? ` · Claude cost $${Number(stats.kpis.claude_cost_usd).toFixed(2)}` : ""
    }</div>
  </section>`;
}

function renderLedger(stats) {
  const runs = (stats.recent_runs || []).filter((r) => state.ledgerFilter === "all" || r.backend === state.ledgerFilter);
  const filters = ["all", "codex", "claude"]
    .map(
      (f) => `<button type="button" data-action="ledger-filter" data-f="${f}" aria-pressed="${state.ledgerFilter === f}">${f === "all" ? "All" : ENGINE_NAME[f].split(" ")[0]}</button>`,
    )
    .join("");
  let body;
  if (!runs.length) {
    const none = !(stats.recent_runs || []).length;
    body = `<div class="empty">${ICONS.ledger}<div class="empty-t">${none ? "No runs recorded yet" : "No runs for this engine"}</div>
      <div>${none ? "Dispatch work with <code>worker_run_task</code> or <code>worker_run_batch</code>; every offloaded task lands here with its estimated AGY savings." : "Try another filter or widen the range."}</div></div>`;
  } else {
    const rows = runs
      .map(
        (r) => `<tr>
        <td class="muted" title="${esc(r.ts)}">${esc(fmtAgo(r.ts))}</td>
        <td><span class="eng"><span class="dot ${r.backend === "claude" ? "claude" : "codex"}"></span>${esc(r.backend)}</span></td>
        <td class="col-opt">${esc(r.account_label || r.account)}</td>
        <td class="col-opt">${esc(r.agent)}</td>
        <td>${runBadge(r.status)}${r.failover_count ? ` <span class="muted" title="failed over from ${esc(r.failover_from)}">↻${esc(r.failover_count)}</span>` : ""}</td>
        <td class="r num col-opt">${esc(r.num_turns ?? 1)}</td>
        <td class="r num">${fmtNum(r.saved_input_tokens)}</td>
        <td class="r num col-opt">${fmtDuration(r.elapsed_ms)}</td>
        <td class="task" title="${esc(r.task_preview)}">${esc(r.task_preview)}</td>
      </tr>`,
      )
      .join("");
    body = `<div class="tbl-wrap"><table class="ledger">
      <thead><tr><th>When</th><th>Engine</th><th class="col-opt">Account</th><th class="col-opt">Role</th><th>Status</th><th class="r col-opt">Turns</th><th class="r">Saved</th><th class="r col-opt">Time</th><th>Task</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }
  return `<section class="card" aria-label="Execution ledger">
    <div class="card-h"><div class="card-t">Execution Ledger</div><div class="seg" role="group" aria-label="Ledger filter">${filters}</div></div>
    ${body}
  </section>`;
}

// ---------------------------------------------------------------- charts (inline SVG)
function bucketSeries(series) {
  const size = Math.max(1, Math.ceil(series.length / 60));
  if (size === 1) return { rows: series, size };
  const rows = [];
  for (let i = 0; i < series.length; i += size) {
    const chunk = series.slice(i, i + size);
    rows.push({
      date: chunk[0].date,
      end: chunk[chunk.length - 1].date,
      codex: chunk.reduce((s, r) => s + r.codex, 0),
      claude: chunk.reduce((s, r) => s + r.claude, 0),
      saved_input_tokens: chunk.reduce((s, r) => s + r.saved_input_tokens, 0),
    });
  }
  return { rows, size };
}

function topRoundedRect(x, y, w, h, r) {
  if (h <= 0 || w <= 0) return "";
  const rr = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + rr}Q${x},${y} ${x + rr},${y}H${x + w - rr}Q${x + w},${y} ${x + w},${y + rr}V${y + h}Z`;
}

function niceMax(v) {
  if (v <= 4) return Math.max(2, Math.ceil(v / 2) * 2); // even, so the mid tick is an integer
  const mag = 10 ** Math.floor(Math.log10(v));
  const n = v / mag;
  return (n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
}

function showTip(wrap, html, x, y) {
  const tip = wrap.querySelector(".tip");
  if (!tip) return;
  tip.innerHTML = html;
  tip.hidden = false;
  const w = tip.offsetWidth;
  const maxX = wrap.clientWidth - w - 2;
  tip.style.left = `${Math.max(0, Math.min(maxX, x - w / 2))}px`;
  tip.style.top = `${Math.max(0, y - tip.offsetHeight - 8)}px`;
}
const hideTip = (wrap) => {
  const tip = wrap.querySelector(".tip");
  if (tip) tip.hidden = true;
};

function drawBarChart() {
  const wrap = document.getElementById("bar-chart");
  if (!wrap || !state.payload) return;
  const { rows, size } = bucketSeries(state.payload.stats.daily_series || []);
  const W = Math.max(220, wrap.clientWidth);
  const H = W >= 480 ? 230 : 170;
  const pad = { l: 28, r: 4, t: 8, b: 22 };
  const iw = W - pad.l - pad.r;
  const ih = H - pad.t - pad.b;
  const max = niceMax(Math.max(0, ...rows.map((r) => r.codex + r.claude)));
  const n = Math.max(1, rows.length);
  const slot = iw / n;
  const gap = slot > 6 ? Math.min(6, slot * 0.28) : slot > 3 ? 1 : 0;
  const bw = Math.max(1, slot - gap);
  const y = (v) => pad.t + ih - (v / max) * ih;

  let grid = "";
  for (const t of [0, max / 2, max]) {
    grid += `<line class="${t === 0 ? "base-l" : "grid-l"}" x1="${pad.l}" x2="${W - pad.r}" y1="${y(t)}" y2="${y(t)}"/>`;
    grid += `<text class="axis-t" x="${pad.l - 6}" y="${y(t) + 3}" text-anchor="end">${fmtNum(t, 0)}</text>`;
  }
  let bars = "";
  rows.forEach((r, i) => {
    const x = pad.l + i * slot + gap / 2;
    const codexH = (r.codex / max) * ih;
    const claudeH = (r.claude / max) * ih;
    const base = pad.t + ih;
    const sep = codexH > 0 && claudeH > 0 ? 2 : 0; // 2px surface gap between stacked segments
    const codexTop = r.claude > 0 ? "rect" : "round";
    if (codexH > 0) {
      bars +=
        codexTop === "round"
          ? `<path d="${topRoundedRect(x, base - codexH, bw, codexH, 4)}" fill="var(--ah-codex)"/>`
          : `<rect x="${x}" y="${base - codexH}" width="${bw}" height="${codexH}" fill="var(--ah-codex)"/>`;
    }
    if (claudeH > 0) {
      const h = Math.max(1, claudeH - sep);
      bars += `<path d="${topRoundedRect(x, base - codexH - sep - h, bw, h, 4)}" fill="var(--ah-claude)"/>`;
    }
    bars += `<rect class="bar-hit" data-i="${i}" x="${pad.l + i * slot}" y="${pad.t}" width="${slot}" height="${ih}"/>`;
  });
  const labelIdx = n <= 1 ? [0] : [0, Math.floor((n - 1) / 2), n - 1];
  const xLabels = [...new Set(labelIdx)]
    .map((i) => {
      const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
      const x = i === 0 ? pad.l : i === n - 1 ? W - pad.r : pad.l + i * slot + slot / 2;
      return `<text class="axis-t" x="${x}" y="${H - 6}" text-anchor="${anchor}">${esc(fmtDate(rows[i]?.date || ""))}</text>`;
    })
    .join("");
  const svg = `<svg width="${W}" height="${H}" role="img" aria-label="Daily offloaded tasks, Codex versus Claude">${grid}${bars}${xLabels}</svg>`;
  const tip = wrap.querySelector(".tip")?.outerHTML || '<div class="tip" hidden></div>';
  wrap.innerHTML = svg + tip;

  wrap.querySelectorAll(".bar-hit").forEach((el) => {
    el.addEventListener("mousemove", (ev) => {
      const r = rows[Number(el.dataset.i)];
      const rect = wrap.getBoundingClientRect();
      const label = size > 1 ? `${fmtDate(r.date)} – ${fmtDate(r.end)}` : fmtDate(r.date);
      showTip(
        wrap,
        `<div class="tip-h">${esc(label)}</div>
         <div class="row"><span class="dot codex"></span>Codex<b>${r.codex}</b></div>
         <div class="row"><span class="dot claude"></span>Claude<b>${r.claude}</b></div>
         <div class="row">Tokens saved<b>~${fmtNum(r.saved_input_tokens)}</b></div>`,
        ev.clientX - rect.left,
        ev.clientY - rect.top,
      );
    });
    el.addEventListener("mouseleave", () => hideTip(wrap));
  });
}

function drawDonut() {
  const wrap = document.getElementById("donut-chart");
  if (!wrap || !state.payload) return;
  const b = state.payload.stats.by_backend || {};
  const vals = ENGINES.map((e) => ({ key: e, v: b[e]?.tasks || 0 }));
  const total = vals.reduce((s, x) => s + x.v, 0);
  const S = 132;
  const R = 52;
  const SW = 14;
  const C = 2 * Math.PI * R;
  let arcs = `<circle cx="${S / 2}" cy="${S / 2}" r="${R}" fill="none" stroke="var(--ah-bg3)" stroke-width="${SW}"/>`;
  if (total > 0) {
    let off = 0;
    const live = vals.filter((x) => x.v > 0);
    const gapLen = live.length > 1 ? 3 : 0; // surface gap between segments
    for (const x of live) {
      const len = (x.v / total) * C;
      arcs += `<circle class="seg-arc" data-k="${x.key}" cx="${S / 2}" cy="${S / 2}" r="${R}" fill="none" stroke="var(--ah-${x.key})" stroke-width="${SW}"
        stroke-dasharray="${Math.max(0.5, len - gapLen)} ${C}" stroke-dashoffset="${-off}" transform="rotate(-90 ${S / 2} ${S / 2})"/>`;
      off += len;
    }
  }
  const center = `<text class="donut-c1 num" x="${S / 2}" y="${S / 2 + 4}" text-anchor="middle">${fmtInt(total)}</text>
    <text class="donut-c2" x="${S / 2}" y="${S / 2 + 20}" text-anchor="middle">tasks</text>`;
  const legend = vals
    .map((x) => `<div><span class="dot ${x.key}"></span>${ENGINE_NAME[x.key]}<b class="num">${x.v} · ${total ? Math.round((x.v / total) * 100) : 0}%</b></div>`)
    .join("");
  const tip = wrap.querySelector(".tip")?.outerHTML || '<div class="tip" hidden></div>';
  wrap.innerHTML = `<svg width="${S}" height="${S}" role="img" aria-label="Backend split">${arcs}${center}</svg><div class="donut-legend">${legend}</div>${tip}`;
  wrap.querySelectorAll(".seg-arc").forEach((el) => {
    el.addEventListener("mousemove", (ev) => {
      const k = el.dataset.k;
      const info = b[k] || {};
      const rect = wrap.getBoundingClientRect();
      showTip(
        wrap,
        `<div class="tip-h"><span class="dot ${k}"></span> ${ENGINE_NAME[k]}</div>
         <div class="row">Tasks<b>${info.tasks || 0}</b></div>
         <div class="row">Completed<b>${info.completed || 0}</b></div>
         <div class="row">Engine tokens<b>${fmtNum(info.tokens)}</b></div>`,
        ev.clientX - rect.left,
        ev.clientY - rect.top,
      );
    });
    el.addEventListener("mouseleave", () => hideTip(wrap));
  });
}

// ---------------------------------------------------------------- render loop
function render() {
  const p = state.payload;
  let html = renderHeader();
  if (state.error) html += `<div class="banner err" role="alert">${esc(state.error)}</div>`;
  if (!p) {
    html += state.connected
      ? '<div class="banner">Loading AgyHands dashboard…</div>'
      : '<div class="banner">Connecting to Antigravity…</div>';
    html += '<div class="skel"></div><div class="skel" style="height:220px"></div>';
    root.innerHTML = html;
    return;
  }
  const stats = p.stats;
  html += renderKpis(stats);
  html += `<div class="grid2">${renderPool(p)}${renderCharts(stats)}</div>`;
  html += renderLedger(stats);
  html += `<div class="foot">Savings are estimates: direct = n·C₀ + n(n−1)/2·${fmtNum(stats.delta_per_turn, 0)} vs offload = (2·C₀ + 1k)/batch · ledger ${esc(p.settings_summary?.ledger_file || "")}</div>`;
  root.innerHTML = html;
  drawBarChart();
  drawDonut();
}

root.addEventListener("click", (ev) => {
  const el = ev.target.closest("[data-action]");
  if (!el || el.disabled) return;
  const action = el.dataset.action;
  if (action === "range") {
    state.days = Number(el.dataset.days);
    refresh();
  } else if (action === "baseline") {
    state.baselineK = Number(el.dataset.k);
    refresh();
  } else if (action === "refresh") {
    refresh();
  } else if (action === "reset") {
    managePool("reset_cooldown", "reset");
  } else if (action === "toggle") {
    managePool("toggle_cross_fallback", "toggle");
  } else if (action === "ledger-filter") {
    state.ledgerFilter = el.dataset.f;
    render();
  }
});

// Live cooldown countdowns; flip to READY at zero and refresh once.
setInterval(() => {
  let expired = false;
  document.querySelectorAll("[data-cd-until]").forEach((el) => {
    const remaining = (Number(el.dataset.cdUntil) - Date.now()) / 1000;
    if (remaining <= 0) {
      const badge = el.parentElement?.querySelector("[data-badge]");
      if (badge) badge.innerHTML = statusBadge("ready");
      el.remove();
      expired = true;
    } else {
      el.textContent = fmtCountdown(remaining);
    }
  });
  if (expired && state.autoRefreshArmed && !state.busy) {
    state.autoRefreshArmed = false;
    refresh();
  }
}, 1000);

let resizeTimer = 0;
new ResizeObserver(() => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    drawBarChart();
  }, 60);
}).observe(root);

// ---------------------------------------------------------------- boot
async function main() {
  render();
  app = new App({ name: "AgyHands Dashboard", version: "1.1.0" }, {}, { autoResize: true });

  // Register every handler BEFORE connect() so no early notification is missed.
  app.ontoolinput = (params) => {
    const a = params?.arguments || {};
    if (Number.isInteger(a.days)) state.days = a.days;
    if (Number.isInteger(a.baseline_ctx_k)) state.baselineK = a.baseline_ctx_k;
    render();
  };
  app.ontoolresult = (params) => {
    if (!acceptPayload(params?.structuredContent) && params?.isError) {
      state.error = (params.content || []).map((c) => c?.text || "").join(" ") || "Tool call failed";
      render();
    }
  };
  app.onhostcontextchanged = (ctx) => {
    applyHostContext(ctx);
    if (state.payload) {
      drawBarChart();
      drawDonut();
    }
  };
  app.onteardown = async () => ({});

  try {
    await app.connect();
  } catch (err) {
    state.error = `Unable to connect to MCP host: ${err?.message || err}`;
    render();
    return;
  }
  state.connected = true;
  applyHostContext(app.getHostContext());
  render();

  // Opened from a global/aux-pane entrypoint without a tool result: fetch data ourselves.
  setTimeout(() => {
    if (!state.payload && !state.busy) refresh();
  }, 350);
}

main();
