/* Mission Control (#/mission): one operational view of the fleet, from GET /api/mission-control.
   Every number is a recorded measurement; a value that was not measured is shown as "—". */
(function () {
  "use strict";
  const K = window.Codeskys;
  const { el, esc, svg, $, timeAgo, dateTime, duration, statusChip, fwLogo, toast } = K;

  const TABS = [
    ["overview", "Overview"], ["fleet", "Application fleet"], ["deployments", "Deployments"],
    ["dependencies", "Dependencies"], ["events", "Events"], ["infrastructure", "Infrastructure"],
  ];
  const REFRESH_MS = 10000;
  let timer = null, keyHandler = null;

  const mb = (b) => b == null ? "—" : b >= 1073741824 ? (b / 1073741824).toFixed(2) + " GB" : (b / 1048576).toFixed(b >= 104857600 ? 0 : 1) + " MB";
  const pct = (v) => v == null ? "—" : (Math.round(v * 10) / 10) + "%";
  const up = (s) => s == null ? "—" : s >= 86400 ? Math.floor(s / 86400) + "d " + Math.floor(s % 86400 / 3600) + "h" : s >= 3600 ? Math.floor(s / 3600) + "h " + Math.floor(s % 3600 / 60) + "m" : Math.floor(s / 60) + "m";
  const isAdmin = () => K.State.user && K.State.user.role === "admin";

  function stateTone(f) {
    const s = String(f.state || "");
    if (f.alert) return "bad";
    if (s.startsWith("running") && !s.includes("unhealthy")) return "live";
    if (s.startsWith("degraded") || s.startsWith("starting") || s.includes("unhealthy")) return "warn";
    if (s === "stopped" || s.startsWith("exited")) return "idle";
    return "idle";
  }
  function stateLabel(f) {
    const s = String(f.state || "unknown");
    if (f.alert) return "Alert";
    if (s.startsWith("running")) return s.includes("unhealthy") ? "Unhealthy" : "Running";
    if (s.startsWith("exited")) return "Stopped";
    return s.charAt(0).toUpperCase() + s.slice(1).split(":")[0];
  }
  function dot(tone, label) { return "<span class='mc-dot " + tone + "'><i></i>" + esc(label) + "</span>"; }
  function meter(used, limit) {
    if (used == null || !limit) return "<span class='muted'>—</span>";
    const p = Math.min(100, Math.round(100 * used / limit));
    return "<div class='mc-meter " + (p > 85 ? "bad" : p > 65 ? "warn" : "") + "' title='" + mb(used) + " of " + mb(limit) + "'><div style='width:" + p + "%'></div></div><span class='mc-num'>" + mb(used) + "</span>";
  }
  function spark(values, cls) {
    const pts = values.filter((v) => v != null);
    if (pts.length < 2) return "<div class='muted small mc-spark-empty'>Not enough samples yet</div>";
    const w = 240, h = 56, max = Math.max(...pts, 1e-9), step = w / (pts.length - 1);
    const d = pts.map((v, i) => (i ? "L" : "M") + (i * step).toFixed(1) + " " + (h - 3 - (v / max) * (h - 8)).toFixed(1)).join(" ");
    return "<svg class='mc-spark " + (cls || "") + "' viewBox='0 0 " + w + " " + h + "' preserveAspectRatio='none'><path d='" + d + " L" + w + " " + h + " L0 " + h + " Z' class='a'/><path d='" + d + "' class='l'/></svg>";
  }
  function download(name, text, type) {
    const a = el("a"); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name;
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }
  function csv(rows) {
    if (!rows.length) return "";
    const keys = Object.keys(rows[0]);
    const q = (v) => { const s = v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    return [keys.join(","), ...rows.map((r) => keys.map((k) => q(r[k])).join(","))].join("\n");
  }

  async function appAction(slug, action) {
    try { await Api.post("/api/projects/" + encodeURIComponent(slug) + "/app/" + action); toast("App " + action + " requested"); }
    catch (e) { toast(e.message, "error"); }
  }
  function rowMenu(anchor, f) {
    const items = [{ head: f.name, sub: f.slug }];
    if (f.url) items.push({ label: "Open live app", icon: "external", action: () => window.open(f.url, "_blank", "noopener") });
    items.push({ label: "Project overview", icon: "overview", action: () => K.go("#/projects/" + f.slug) },
      { label: "Compute & metrics", icon: "analytics", action: () => K.go("#/projects/" + f.slug + "/compute") },
      { label: "Deployments", icon: "deployments", action: () => K.go("#/projects/" + f.slug + "/deployments") },
      { label: "Observability", icon: "activity", action: () => K.go("#/projects/" + f.slug + "/observability") });
    if (f.deployment) {
      items.push({ sep: true },
        { label: "Restart app", icon: "refresh", action: () => appAction(f.slug, "restart") },
        { label: "Stop app", icon: "pause", danger: true, action: () => K.confirmModal({ title: "Stop " + f.name + "?", desc: "The app stops answering until it is started again.", confirmLabel: "Stop app", danger: true, onConfirm: () => appAction(f.slug, "stop") }) },
        { label: "Start app", icon: "play", action: () => appAction(f.slug, "start") });
    }
    K.dropdown(anchor, items);
  }

  // ---------------------------------------------------------------- workspaces
  function kpis(d) {
    const s = d.summary, box = el("div", "mc-kpis");
    const add = (label, value, foot, tone) => box.append(el("div", "mc-kpi " + (tone || ""), "<span>" + esc(label) + "</span><b>" + esc(value) + "</b><small>" + esc(foot) + "</small>"));
    add("Applications", s.running + " / " + s.projects, "running / total", s.running < s.projects ? "" : "live");
    add("Active deployments", String(s.active_deployments), s.queued + " queued", s.active_deployments ? "warn" : "");
    add("Success rate · 7d", s.success_rate_7d == null ? "—" : s.success_rate_7d + "%", s.deploys_7d + " deployments", s.success_rate_7d != null && s.success_rate_7d < 70 ? "bad" : "");
    add("Avg build · 7d", s.avg_build_ms_7d ? duration(s.avg_build_ms_7d) : "—", "successful builds");
    add("Open alerts", String(s.alerts), s.alerts ? "needs attention" : "all clear", s.alerts ? "bad" : "live");
    if (d.engine) {
      const e = d.engine;
      add("Build engine", e.state === "running" ? (e.kind === "local-docker" ? "Docker " + (e.version || "") : "Coolify") : "Unavailable",
        e.memory_mb ? (e.reserved_mb || 0) + " / " + e.memory_mb + " MB reserved" : (e.error || ""), e.state === "running" ? "live" : "bad");
    }
    return box;
  }

  function fleetTiles(d) {
    const card = el("section", "card mc-panel");
    card.append(el("div", "card-head", "<div><h3>Fleet health</h3><p>Latest container sample and HTTP check per app</p></div>"));
    if (!d.fleet.length) { card.append(el("div", "card-pad muted", "No applications yet. Deploy a project to see it here.")); return card; }
    const grid = el("div", "mc-tiles");
    d.fleet.forEach((f) => {
      const m = f.metrics || {}, c = f.check || {};
      const t = el("button", "mc-tile " + stateTone(f));
      t.innerHTML = "<div class='mc-tile-top'>" + fwLogo(f.framework) + "<b class='ellipsis'>" + esc(f.name) + "</b>" + dot(stateTone(f), stateLabel(f)) + "</div>" +
        "<dl><div><dt>CPU</dt><dd>" + pct(m.cpu_pct) + "</dd></div><div><dt>Memory</dt><dd>" + mb(m.mem_bytes) + "</dd></div>" +
        "<div><dt>Latency</dt><dd>" + (c.latency_ms == null ? "—" : c.latency_ms + " ms") + "</dd></div><div><dt>Uptime 24h</dt><dd>" + (f.uptime_24h == null ? "—" : f.uptime_24h + "%") + "</dd></div></dl>";
      t.onclick = () => K.go("#/projects/" + f.slug + "/compute");
      t.oncontextmenu = (e) => { e.preventDefault(); rowMenu(t, f); };
      grid.append(t);
    });
    card.append(grid);
    return card;
  }

  function queueCard(d) {
    const card = el("section", "card mc-panel");
    card.append(el("div", "card-head", "<div><h3>Deployment queue</h3><p>Building and waiting, oldest first</p></div>"));
    if (!d.active.length) { card.append(el("div", "card-pad muted", "Nothing is building. The queue is empty.")); return card; }
    const ul = el("ul", "mc-list");
    d.active.forEach((x, i) => {
      const li = el("li", "", "<span class='mc-pos'>" + (i + 1) + "</span><div class='grow'><b>" + esc(x.project_name) + " #" + x.number + "</b><div class='muted small'>" +
        esc(x.stage || x.status) + " · " + esc(x.trigger) + (x.commit ? " · <code>" + esc(x.commit) + "</code>" : "") + " · " + timeAgo(x.created_at) + "</div></div>" + statusChip(x.status));
      const cancel = K.btn("", { cls: "ghost sm", icon: "x", onClick: async (e) => { e.stopPropagation(); try { await Api.post("/api/deployments/" + x.id + "/cancel"); toast("Cancellation requested"); } catch (err) { toast(err.message, "error"); } } });
      cancel.title = "Cancel deployment"; li.append(cancel);
      li.onclick = () => K.go("#/projects/" + x.project + "/deployments/" + x.id);
      ul.append(li);
    });
    card.append(ul);
    return card;
  }

  function alertsCard(d, reload) {
    const card = el("section", "card mc-panel");
    card.append(el("div", "card-head", "<div><h3>Open alerts</h3><p>From uptime checks, resource limits and platform components</p></div>"));
    if (!d.alerts.length) { card.append(el("div", "card-pad muted", "No open alerts.")); return card; }
    const ul = el("ul", "mc-list");
    d.alerts.forEach((a) => {
      const li = el("li", "", "<span class='mc-sev " + (a.kind === "down" || a.kind === "component" ? "bad" : "warn") + "'>" + svg("alert", "sm") + "</span><div class='grow'><b>" +
        esc((a.project || "Platform") + " · " + a.kind + " (" + a.subject + ")") + "</b><div class='muted small ellipsis'>" + esc(a.detail || "") + " · opened " + timeAgo(a.opened_at) + "</div></div>");
      const ack = K.btn("Acknowledge", { cls: "ghost sm", onClick: async () => { try { await Api.post("/api/mission-control/alerts/" + a.id + "/acknowledge"); toast("Alert closed"); reload(); } catch (e) { toast(e.message, "error"); } } });
      li.append(ack); ul.append(li);
    });
    card.append(ul);
    return card;
  }

  function timelineCard(d) {
    const card = el("section", "card mc-panel");
    card.append(el("div", "card-head", "<div><h3>Deployment activity</h3><p>Last 48 hours, by hour started</p></div><div class='actions'><span class='legend'><span><i class='ok'></i>Ready</span><span><i class='bad'></i>Failed</span><span><i class='other'></i>Other</span></span></div>"));
    const now = new Date(), hours = [];
    for (let i = 47; i >= 0; i--) { const t = new Date(now.getTime() - i * 3600000); hours.push(t.toISOString().slice(0, 13)); }
    const vals = hours.map((h) => { const b = d.timeline[h] || {}; const ready = b.ready || 0, failed = b.failed || 0; const total = Object.values(b).reduce((a, c) => a + c, 0); return { h, ready, failed, other: total - ready - failed }; });
    const max = Math.max(1, ...vals.map((v) => v.ready + v.failed + v.other)), W = 480, H = 90, bw = W / 48;
    let s = "<svg class='mc-bars' viewBox='0 0 " + W + " " + H + "' preserveAspectRatio='none'>";
    vals.forEach((v, i) => {
      let y = H;
      [["ok", v.ready], ["other", v.other], ["bad", v.failed]].forEach(([c, n]) => { if (!n) return; const bh = n / max * (H - 6); y -= bh; s += "<rect class='" + c + "' x='" + (i * bw + 1).toFixed(1) + "' y='" + y.toFixed(1) + "' width='" + (bw - 2).toFixed(1) + "' height='" + bh.toFixed(1) + "' rx='1'><title>" + v.h.replace("T", " ") + ":00 UTC: " + n + "</title></rect>"; });
    });
    s += "</svg><div class='mc-axis'><span>48h ago</span><span>24h</span><span>now</span></div>";
    card.append(el("div", "card-pad", s));
    return card;
  }

  function fleetTable(d) {
    const card = el("section", "card mc-panel");
    const head = el("div", "card-head", "<div><h3>Application fleet</h3><p>" + d.fleet.length + " applications · right-click a row for actions</p></div><div class='actions'></div>");
    const filter = el("input", "input mc-filter"); filter.placeholder = "Filter by name, framework or state  ( / )"; filter.id = "mc-filter";
    const stateSel = el("select", "input mc-select");
    [["", "All states"], ["live", "Running"], ["warn", "Degraded"], ["bad", "Alerting"], ["idle", "Stopped / other"]].forEach(([v, t]) => { const o = el("option"); o.value = v; o.textContent = t; stateSel.append(o); });
    const exp = K.btn("CSV", { cls: "ghost sm", icon: "download", onClick: () => download("codeskys-fleet.csv", csv(d.fleet.map((f) => ({ slug: f.slug, name: f.name, framework: f.framework, state: f.state, url: f.url, cpu_pct: f.metrics && f.metrics.cpu_pct, mem_bytes: f.metrics && f.metrics.mem_bytes, mem_limit: f.metrics && f.metrics.mem_limit, pids: f.metrics && f.metrics.pids, restarts: f.metrics && f.metrics.restarts, latency_ms: f.check && f.check.latency_ms, uptime_24h: f.uptime_24h, sampled_at: f.metrics && f.metrics.ts }))), "text/csv") });
    $(".actions", head).append(filter, stateSel, exp);
    card.append(head);
    const wrap = el("div", "mc-table-wrap");
    const table = el("table", "table mc-table");
    const cols = [["name", "Application"], ["state", "State"], ["cpu", "CPU"], ["mem", "Memory"], ["pids", "PIDs"], ["restarts", "Restarts"], ["uptime", "Container uptime"], ["latency", "Latency"], ["avail", "Uptime 24h"], ["", ""]];
    let sortKey = "name", dir = 1;
    const val = (f, k) => ({ name: f.name.toLowerCase(), state: stateTone(f), cpu: f.metrics ? f.metrics.cpu_pct : -1, mem: f.metrics ? f.metrics.mem_bytes : -1, pids: f.metrics ? f.metrics.pids : -1, restarts: f.metrics ? f.metrics.restarts : -1, uptime: f.metrics ? f.metrics.uptime_s : -1, latency: f.check ? f.check.latency_ms : -1, avail: f.uptime_24h == null ? -1 : f.uptime_24h })[k];
    const thead = el("thead"), tr = el("tr");
    cols.forEach(([k, label]) => { const th = el("th", k ? "sortable" : "", esc(label)); if (k) th.onclick = () => { dir = sortKey === k ? -dir : 1; sortKey = k; paint(); }; tr.append(th); });
    thead.append(tr); table.append(thead);
    const tbody = el("tbody"); table.append(tbody);
    function paint() {
      const q = filter.value.trim().toLowerCase(), tone = stateSel.value;
      const rows = d.fleet.filter((f) => (!q || (f.name + " " + f.slug + " " + f.framework + " " + f.state).toLowerCase().includes(q)) && (!tone || stateTone(f) === tone))
        .sort((a, b) => { const x = val(a, sortKey), y = val(b, sortKey); return (x > y ? 1 : x < y ? -1 : 0) * dir; });
      K.clear(tbody);
      $$(".sortable", thead).forEach((th, i) => th.classList.toggle("on", cols[i][0] === sortKey));
      if (!rows.length) { tbody.append(el("tr", "", "<td colspan='10' class='muted'>No application matches the filter.</td>")); return; }
      rows.forEach((f) => {
        const m = f.metrics || {}, c = f.check || {};
        const row = el("tr", "", "<td><div class='row' style='gap:10px'>" + fwLogo(f.framework) + "<div style='min-width:0'><b class='ellipsis'>" + esc(f.name) + "</b><div class='muted small ellipsis'>" + esc(f.url || f.slug) + "</div></div></div></td>" +
          "<td>" + dot(stateTone(f), stateLabel(f)) + "</td><td class='mc-num'>" + pct(m.cpu_pct) + (m.cpu_limit ? " <span class='muted'>/ " + m.cpu_limit + " CPU</span>" : "") + "</td>" +
          "<td class='mc-memcell'>" + meter(m.mem_bytes, m.mem_limit) + "</td><td class='mc-num'>" + (m.pids == null ? "—" : m.pids) + "</td><td class='mc-num'>" + (m.restarts == null ? "—" : m.restarts) + "</td>" +
          "<td class='mc-num'>" + up(m.uptime_s) + "</td><td class='mc-num'>" + (c.latency_ms == null ? "—" : c.latency_ms + " ms") + "</td><td class='mc-num'>" + (f.uptime_24h == null ? "—" : f.uptime_24h + "% <span class='muted'>(" + f.checks_24h + ")</span>") + "</td><td></td>");
        const more = K.btn("", { cls: "ghost sm", icon: "dots" }); more.title = "Actions";
        more.onclick = (e) => { e.stopPropagation(); rowMenu(more, f); };
        row.lastChild.append(more);
        row.oncontextmenu = (e) => { e.preventDefault(); rowMenu(more, f); };
        row.ondblclick = () => K.go("#/projects/" + f.slug);
        tbody.append(row);
      });
    }
    filter.oninput = paint; stateSel.onchange = paint;
    paint();
    wrap.append(table); card.append(wrap);
    return card;
  }
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  function deploymentsWorkspace(d) {
    const wrap = el("div", "stack");
    wrap.append(queueCard(d));
    const card = el("section", "card mc-panel");
    const head = el("div", "card-head", "<div><h3>Recent deployments</h3><p>Newest first · duration measured from start to result</p></div><div class='actions'></div>");
    const seg = el("div", "seg"); let pick = "";
    [["", "All"], ["ready", "Ready"], ["failed", "Failed"], ["building", "Building"], ["cancelled", "Cancelled"]].forEach(([v, t]) => {
      const b = el("button", v === pick ? "on" : "", esc(t)); b.onclick = () => { pick = v; $$("button", seg).forEach((x) => x.classList.toggle("on", x === b)); paint(); }; seg.append(b);
    });
    const exp = K.btn("CSV", { cls: "ghost sm", icon: "download", onClick: () => download("codeskys-deployments.csv", csv(d.recent), "text/csv") });
    $(".actions", head).append(seg, exp); card.append(head);
    const ul = el("ul", "mc-list mc-deps"); card.append(ul);
    function paint() {
      K.clear(ul);
      const rows = d.recent.filter((x) => !pick || x.status === pick);
      if (!rows.length) { ul.append(el("li", "muted", "No deployments for this filter.")); return; }
      rows.forEach((x) => {
        const li = el("li", "", statusChip(x.status) + "<div class='grow'><b>" + esc(x.project_name) + " #" + x.number + "</b> <span class='muted small'>" + esc(x.target) + " · " + esc(x.trigger) +
          (x.commit ? " · <code>" + esc(x.commit) + "</code>" : "") + "</span><div class='muted small ellipsis'>" + esc(x.error || x.message || "") + "</div></div>" +
          "<span class='mc-num muted small'>" + duration(x.duration_ms) + "</span><span class='muted small mc-when' title='" + esc(dateTime(x.created_at)) + "'>" + timeAgo(x.created_at) + "</span>");
        li.onclick = () => K.go("#/projects/" + x.project + "/deployments/" + x.id);
        ul.append(li);
      });
    }
    paint(); wrap.append(card);
    return wrap;
  }

  // Interactive dependency map: each application with the services its deployment uses.
  function dependenciesWorkspace(d) {
    const card = el("section", "card mc-panel");
    card.append(el("div", "card-head", "<div><h3>Service dependencies</h3><p>Compose services, databases, buckets, functions and volumes recorded per application · click a node to open it</p></div>"));
    const apps = d.fleet;
    if (!apps.length) { card.append(el("div", "card-pad muted", "No applications yet.")); return card; }
    const rowH = 64, W = 900, H = Math.max(140, apps.reduce((n, f) => n + Math.max(1, f.dependencies.length), 0) * rowH + 30);
    let y = 24, nodes = "", links = "";
    const ICON = { database: "DB", bucket: "S3", function: "λ", volume: "VOL", service: "SVC" };
    apps.forEach((f) => {
      const deps = f.dependencies, span = Math.max(1, deps.length) * rowH, cy = y + span / 2 - 22;
      nodes += "<g class='mc-node app " + stateTone(f) + "' data-go='#/projects/" + esc(f.slug) + "' tabindex='0'><rect x='20' y='" + cy + "' width='250' height='44' rx='10'/><circle cx='42' cy='" + (cy + 22) + "' r='5'/><text x='56' y='" + (cy + 19) + "' class='t'>" + esc(f.name.slice(0, 26)) + "</text><text x='56' y='" + (cy + 34) + "' class='s'>" + esc(f.framework + (f.url ? " · " + f.url.replace(/^https?:\/\//, "") : "")) + "</text></g>";
      if (!deps.length) {
        nodes += "<text x='330' y='" + (cy + 27) + "' class='s none'>no attached services</text>";
      }
      deps.forEach((x, i) => {
        const ny = y + i * rowH + 10;
        links += "<path class='mc-link' d='M270 " + (cy + 22) + " C 420 " + (cy + 22) + ", 440 " + (ny + 22) + ", 560 " + (ny + 22) + "'/>";
        const go = x.kind === "database" ? "database" : x.kind === "bucket" ? "storage" : x.kind === "function" ? "functions" : x.kind === "volume" ? "storage" : "compute";
        nodes += "<g class='mc-node dep " + x.kind + "' data-go='#/projects/" + esc(f.slug) + "/" + go + "' tabindex='0'><rect x='560' y='" + ny + "' width='300' height='44' rx='10'/><text x='578' y='" + (ny + 27) + "' class='k'>" + ICON[x.kind] + "</text><text x='620' y='" + (ny + 19) + "' class='t'>" + esc(String(x.name).slice(0, 30)) + "</text><text x='620' y='" + (ny + 34) + "' class='s'>" + esc(x.kind + " · " + (x.engine || x.runtime || x.image || x.mount || x.status || "")) + "</text></g>";
      });
      y += span;
    });
    const box = el("div", "mc-map", "<svg viewBox='0 0 " + W + " " + H + "' preserveAspectRatio='xMinYMin meet'>" + links + nodes + "</svg>");
    box.addEventListener("click", (e) => { const g = e.target.closest("[data-go]"); if (g) K.go(g.dataset.go); });
    box.addEventListener("keydown", (e) => { const g = e.target.closest("[data-go]"); if (g && e.key === "Enter") K.go(g.dataset.go); });
    card.append(box);
    return card;
  }

  function eventsWorkspace(d) {
    const card = el("section", "card mc-panel");
    const head = el("div", "card-head", "<div><h3>Operational events</h3><p>Deployments, alerts" + (isAdmin() ? " and security events" : "") + ", newest first</p></div><div class='actions'></div>");
    const q = el("input", "input mc-filter"); q.placeholder = "Search events  ( / )"; q.id = "mc-filter";
    const kind = el("select", "input mc-select");
    [["", "All kinds"], ["deploy", "Deployments"], ["alert", "Alerts"], ["security", "Security"]].forEach(([v, t]) => { const o = el("option"); o.value = v; o.textContent = t; kind.append(o); });
    const range = el("select", "input mc-select");
    [["0", "Any time"], ["1", "Last hour"], ["24", "Last 24 hours"], ["168", "Last 7 days"]].forEach(([v, t]) => { const o = el("option"); o.value = v; o.textContent = t; range.append(o); });
    const exp = K.btn("CSV", { cls: "ghost sm", icon: "download", onClick: () => download("codeskys-events.csv", csv(filtered()), "text/csv") });
    $(".actions", head).append(q, kind, range, exp); card.append(head);
    const ul = el("ol", "mc-timeline"); card.append(ul);
    function filtered() {
      const s = q.value.trim().toLowerCase(), k = kind.value, hrs = +range.value;
      return d.events.filter((e) => (!k || e.kind.startsWith(k)) && (!s || (e.title + " " + (e.detail || "") + " " + (e.project || "")).toLowerCase().includes(s)) &&
        (!hrs || Date.now() - new Date(e.ts).getTime() <= hrs * 3600000));
    }
    function paint() {
      K.clear(ul);
      const rows = filtered();
      if (!rows.length) { ul.append(el("li", "muted", "No events match.")); return; }
      rows.forEach((e) => {
        const tone = /failed|alert|security\.login\.(failed|blocked)/.test(e.kind) ? "bad" : /ready/.test(e.kind) ? "live" : /security/.test(e.kind) ? "warn" : "idle";
        const li = el("li", tone, "<i></i><div class='grow'><b>" + esc(e.title) + "</b><div class='muted small ellipsis'>" + esc(e.detail || "") + "</div></div><time class='muted small' title='" + esc(dateTime(e.ts)) + "'>" + timeAgo(e.ts) + "</time>");
        if (e.project) { li.style.cursor = "pointer"; li.onclick = () => K.go("#/projects/" + e.project); }
        ul.append(li);
      });
    }
    q.oninput = paint; kind.onchange = paint; range.onchange = paint; paint();
    return card;
  }

  function infrastructureWorkspace(d) {
    const wrap = el("div", "stack");
    if (!d.host) { wrap.append(el("div", "card card-pad muted", "Infrastructure details are available to administrators.")); return wrap; }
    const h = d.host, e = d.engine || {};
    const grid = el("div", "mc-infra");
    const mem = h.memory, disk = h.disk;
    const gauge = (title, used, total, foot) => {
      const p = used != null && total ? Math.round(100 * used / total) : null;
      return el("div", "card card-pad mc-gauge", "<div class='row small' style='justify-content:space-between'><b>" + esc(title) + "</b><span class='muted'>" + esc(foot) + "</span></div><div class='mc-gauge-val'>" + (p == null ? "—" : p + "%") + "</div><div class='mc-meter big " + (p > 85 ? "bad" : p > 65 ? "warn" : "") + "'><div style='width:" + (p || 0) + "%'></div></div>");
    };
    grid.append(
      gauge("Host CPU", h.cpu_percent, 100, h.cpu_cores + " logical cores"),
      gauge("Host memory", mem && mem.used_bytes, mem && mem.total_bytes, mem ? mb(mem.used_bytes) + " of " + mb(mem.total_bytes) : "not measured"),
      gauge("Instance disk", disk && disk.used_bytes, disk && disk.total_bytes, disk ? mb(disk.free_bytes) + " free" : "not measured"),
      gauge("Docker VM memory reserved", e.reserved_mb, e.memory_mb, e.memory_mb ? (e.reserved_mb || 0) + " of " + e.memory_mb + " MB · " + (e.cpus || "?") + " CPUs" : (e.error || "engine unavailable")));
    wrap.append(grid);
    const hist = d.host_history || [];
    const charts = el("div", "mc-infra two");
    const cpuVals = hist.map((x) => x.cpu_percent), memVals = hist.map((x) => x.mem_used_bytes);
    charts.append(el("div", "card card-pad", "<b class='small'>Host CPU · last 6 hours</b><div class='muted small'>" + hist.length + " samples</div>" + spark(cpuVals)),
      el("div", "card card-pad", "<b class='small'>Host memory used · last 6 hours</b><div class='muted small'>peak " + mb(Math.max(0, ...memVals.filter((v) => v != null))) + "</div>" + spark(memVals, "violet")));
    wrap.append(charts);
    const eng = el("section", "card mc-panel");
    eng.append(el("div", "card-head", "<div><h3>Build engine and queue</h3><p>Where builds run, and the durable job queue</p></div>"));
    const kv = (k, v) => "<div class='kv'><div class='k'>" + esc(k) + "</div><div class='v'>" + v + "</div></div>";
    eng.append(el("div", "card-pad mc-kvs", kv("Engine", esc(e.kind === "local-docker" ? "Local Docker (Docker Desktop, WSL2)" : e.kind || "—")) + kv("State", dot(e.state === "running" ? "live" : "bad", e.state || "unknown")) +
      kv("Version", esc(e.version || "—")) + kv("Containers running", esc(e.containers_running == null ? "—" : e.containers_running)) +
      kv("Jobs waiting / running", esc((d.jobs || []).map((j) => j.kind + " " + j.state + ": " + j.n).join(", ") || "none"))));
    wrap.append(eng);
    const sec = el("section", "card mc-panel");
    sec.append(el("div", "card-head", "<div><h3>Security events · 7 days</h3><p>Failed and blocked sign-ins, rate limits and access changes from the audit log</p></div>"));
    if (!d.security.length) sec.append(el("div", "card-pad muted", "No security events in the last 7 days."));
    else {
      const t = el("table", "table"); t.innerHTML = "<thead><tr><th>When</th><th>Event</th><th>Target</th><th>Address</th></tr></thead>";
      const b = el("tbody"); d.security.forEach((s) => b.append(el("tr", "", "<td class='muted'>" + timeAgo(s.ts) + "</td><td>" + esc(s.action) + "</td><td>" + esc(s.target || "") + "</td><td class='muted'>" + esc(s.ip || "") + "</td>")));
      t.append(b); const w = el("div", "mc-table-wrap"); w.append(t); sec.append(w);
    }
    wrap.append(sec);
    return wrap;
  }

  // ---------------------------------------------------------------- page
  K.route("mission", async (_a, params) => {
    K.setNav("mission");
    K.setCrumbs([{ label: "Mission Control" }]);
    const tabs = TABS.filter(([id]) => id !== "infrastructure" || isAdmin());
    let tab = tabs.some(([id]) => id === params.tab) ? params.tab : "overview";
    let scope = params.scope === "mine" ? "mine" : "";
    const root = el("div", "mc");
    const stamp = el("span", "muted small mc-stamp", "Loading…");
    const live = el("label", "mc-live", "<input type='checkbox' checked> Live");
    const refresh = K.btn("Refresh", { cls: "ghost", icon: "refresh", onClick: () => load() });
    const exportBtn = K.btn("Export", { cls: "ghost", icon: "download", onClick: () => last && download("codeskys-mission-control-" + last.generated_at.replace(/[:]/g, "") + ".json", JSON.stringify(last, null, 2), "application/json") });
    const actions = [stamp, live, refresh, exportBtn];
    if (isAdmin()) {
      const sc = el("div", "seg");
      [["", "Platform"], ["mine", "My projects"]].forEach(([v, t]) => { const b = el("button", v === scope ? "on" : "", t); b.onclick = () => { scope = v; $$("button", sc).forEach((x) => x.classList.toggle("on", x === b)); load(); }; sc.append(b); });
      actions.unshift(sc);
    }
    const head = K.pageHead("Mission Control", "Live state of your applications, deployments and infrastructure.", actions);
    const tabBar = el("div", "mc-tabs");
    tabs.forEach(([id, label], i) => {
      const b = el("button", id === tab ? "on" : "", esc(label) + "<kbd>" + (i + 1) + "</kbd>");
      b.onclick = () => { tab = id; history.replaceState(null, "", "#/mission?tab=" + id + (scope ? "&scope=" + scope : "")); $$("button", tabBar).forEach((x) => x.classList.toggle("on", x === b)); paint(); };
      tabBar.append(b);
    });
    const body = el("div", "mc-body");
    root.append(head, el("div", "mc-kpi-slot"), tabBar, body);
    K.setView(K.viewWide(root));
    let last = null;
    function paint() {
      if (!last) return;
      const slot = $(".mc-kpi-slot", root); K.clear(slot); slot.append(kpis(last));
      const keepFilter = document.activeElement && document.activeElement.id === "mc-filter" ? document.activeElement.value : null;
      K.clear(body);
      if (tab === "overview") {
        const g = el("div", "mc-grid"); const l = el("div", "stack"), r = el("div", "stack");
        l.append(fleetTiles(last), timelineCard(last)); r.append(queueCard(last), alertsCard(last, load));
        g.append(l, r); body.append(g);
      } else if (tab === "fleet") body.append(fleetTable(last));
      else if (tab === "deployments") body.append(deploymentsWorkspace(last));
      else if (tab === "dependencies") body.append(dependenciesWorkspace(last));
      else if (tab === "events") body.append(eventsWorkspace(last));
      else body.append(infrastructureWorkspace(last));
      if (keepFilter != null) { const f = $("#mc-filter", body); if (f) { f.value = keepFilter; f.dispatchEvent(new Event("input")); f.focus(); } }
    }
    async function load() {
      if (!location.hash.startsWith("#/mission")) return stop();
      try {
        last = await Api.get("/api/mission-control" + (scope ? "?scope=" + scope : ""));
        stamp.textContent = "Updated " + new Date(last.generated_at).toLocaleTimeString();
        const typing = document.activeElement && ["INPUT", "SELECT"].includes(document.activeElement.tagName) && body.contains(document.activeElement);
        if (!typing) paint(); else { const slot = $(".mc-kpi-slot", root); K.clear(slot); slot.append(kpis(last)); }
      } catch (e) { stamp.textContent = "Update failed: " + e.message; }
    }
    function stop() { if (timer) clearInterval(timer); timer = null; if (keyHandler) document.removeEventListener("keydown", keyHandler); keyHandler = null; }
    stop();
    timer = setInterval(() => { if ($("input", live).checked && document.visibilityState === "visible") load(); }, REFRESH_MS);
    keyHandler = (e) => {
      if (!location.hash.startsWith("#/mission")) return stop();
      if (e.target.matches("input, textarea, select") || e.metaKey || e.ctrlKey || e.altKey) return;
      const n = parseInt(e.key, 10);
      if (n >= 1 && n <= tabs.length) { e.preventDefault(); $$("button", tabBar)[n - 1].click(); }
      else if (e.key === "r") { e.preventDefault(); load(); }
      else if (e.key === "/") { const f = $("#mc-filter", body); if (f) { e.preventDefault(); f.focus(); } }
    };
    document.addEventListener("keydown", keyHandler);
    await load();
  });
})();
