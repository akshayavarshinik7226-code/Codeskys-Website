/* Infrastructure consoles of a project: Edge network, Web security, Database studio, Pipelines, Build runners, Domain
   management, Identity & analysis, Functions and Deploy previews. Built on kova/infra.py and the existing project APIs.
   Every value drawn comes from the server; a capability this server does not have is shown as "not configured" with
   what it needs, never as a working service with placeholder numbers. */
(function () {
  "use strict";
  const K = window.Codeskys;
  const { el, esc, svg, timeAgo, dateTime, duration, toast } = K;
  const NS = "http://www.w3.org/2000/svg";

  // ------------------------------------------------------------------ formatting
  const bytes = (b) => b == null ? "—" : b >= 1073741824 ? (b / 1073741824).toFixed(2) + " GB" : b >= 1048576 ? (b / 1048576).toFixed(1) + " MB" : b >= 1024 ? (b / 1024).toFixed(1) + " KB" : Math.round(b) + " B";
  const num = (n) => n == null ? "—" : Number(n).toLocaleString();
  const ms = (v) => v == null ? "—" : v >= 1000 ? (v / 1000).toFixed(2) + " s" : (v >= 10 ? Math.round(v) : Number(v).toFixed(1)) + " ms";
  const pct = (v, d) => v == null ? "—" : (v * 100).toFixed(d == null ? 1 : d) + "%";
  const hhmm = (iso) => { const d = new Date(iso); return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0"); };
  const mday = (iso) => { const d = new Date(iso); return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); };
  const clockTime = (iso) => iso ? new Date(iso).toLocaleTimeString(undefined, { hour12: false }) : "";
  const sc = (code) => "<span class='ix-sc s" + String(code)[0] + "'>" + code + "</span>";
  const COLORS = ["var(--c1)", "var(--c2)", "var(--c3)", "var(--c4)", "var(--c5)", "var(--c6)"];

  // ------------------------------------------------------------------ building blocks
  function ixRoot() { return el("div", "ix"); }
  function ibtn(label, icon, onClick, cls) {
    const b = el("button", "ix-btn " + (cls || ""), (icon ? svg(icon, "sm") : "") + (label ? "<span>" + esc(label) + "</span>" : ""));
    b.type = "button"; if (onClick) b.onclick = onClick; if (!label && icon) b.setAttribute("aria-label", icon);
    return b;
  }
  function linkBtn(label, icon, href, cls) { const a = el("a", "ix-btn " + (cls || ""), (icon ? svg(icon, "sm") : "") + esc(label)); a.href = href; return a; }
  function pill(text, cls, dot) { return "<span class='ix-pill " + (cls || "") + "'>" + (dot ? "<i class='ix-dot " + cls + (dot === "pulse" ? " pulse" : "") + "'></i>" : "") + esc(text) + "</span>"; }
  function head({ icon, title, sub, pills = [], tools = [] }) {
    const h = el("div", "ix-head");
    h.innerHTML = "<span class='ix-ico'>" + svg(icon || "cube") + "</span><h2>" + esc(title) + "</h2>" + pills.join("") + (sub ? "<span class='ix-sub'>" + esc(sub) + "</span>" : "");
    const t = el("div", "ix-tools"); tools.filter(Boolean).forEach((x) => t.append(x)); h.append(t);
    return h;
  }
  function seg(options, value, onChange) {
    const s = el("div", "ix-seg");
    options.forEach(([v, l]) => { const b = el("button", v === value ? "on" : "", esc(l)); b.type = "button";
      b.onclick = () => { s.querySelectorAll("button").forEach((x) => x.classList.remove("on")); b.classList.add("on"); onChange(v); }; s.append(b); });
    return s;
  }
  function kpis(items) {
    const k = el("div", "ix-kpis"); k.style.setProperty("--n", items.length);
    items.forEach((it) => {
      const c = el("div", "ix-kpi " + (it.tone || ""), "<span>" + esc(it.label) + "</span><b>" + esc(it.value) + (it.unit ? "<em>" + esc(it.unit) + "</em>" : "") + "</b><small>" + esc(it.foot || "") + "</small>");
      if (it.title) c.title = it.title;
      if (it.spark && it.spark.length > 1) c.insertAdjacentHTML("beforeend", sparkline(it.spark, it.sparkColor));
      k.append(c);
    });
    return k;
  }
  function sparkline(vals, color) {
    const max = Math.max(...vals, 1e-9), min = Math.min(...vals, 0), w = 64, h = 22, n = vals.length;
    const pts = vals.map((v, i) => [(i / (n - 1)) * w, h - 2 - ((v - min) / (max - min || 1)) * (h - 4)]);
    const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1)).join("");
    const c = color || "var(--c1)";
    return "<svg class='spark' viewBox='0 0 " + w + " " + h + "' preserveAspectRatio='none'><path d='" + d + "L" + w + "," + h + "L0," + h + "Z' fill='" + c + "' opacity='.14'/><path d='" + d + "' fill='none' stroke='" + c + "' stroke-width='1.4'/></svg>";
  }
  function panel(title, opts = {}) {
    const p = el("section", "ix-panel " + (opts.cls || ""));
    const h = el("header", "ix-ph", "<h3>" + esc(title) + "</h3>" + (opts.meta ? "<span class='ix-meta'>" + esc(opts.meta) + "</span>" : ""));
    const act = el("div", "ix-act"); (opts.actions || []).filter(Boolean).forEach((a) => act.append(a)); h.append(act);
    const b = el("div", "ix-pb" + (opts.flush ? " flush" : ""));
    [].concat(opts.body || []).filter(Boolean).forEach((x) => b.append(x));
    p.append(h, b); p.body = b; p.actions = act; p.metaEl = h.querySelector(".ix-meta");
    return p;
  }
  function na(title, reason, hint, icon) {
    return el("div", "ix-na", svg(icon || "info") + "<div><b>" + esc(title) + "</b><p>" + esc(reason) + "</p>" + (hint ? "<p>" + hint + "</p>" : "") + "</div>");
  }
  function grid(...cells) { const g = el("div", "ix-grid"); cells.forEach(([span, node]) => { node.classList.add("c-" + span); g.append(node); }); return g; }
  function table(cols, rows, opts = {}) {
    const w = el("div", "ix-tw"); if (opts.max) w.style.setProperty("--ix-tmax", opts.max + "px");
    const t = el("table", "ix-table");
    t.innerHTML = "<thead><tr>" + cols.map((c) => "<th class='" + (c.cls || "") + "'>" + esc(c.label) + "</th>").join("") + "</tr></thead>";
    const tb = el("tbody");
    if (!rows.length) { const tr = el("tr"); const td = el("td", "ix-empty", esc(opts.empty || "Nothing recorded yet.")); td.colSpan = cols.length; tr.append(td); tb.append(tr); }
    rows.forEach((r, i) => {
      const tr = el("tr", opts.onRow ? "click" : "");
      tr.innerHTML = cols.map((c) => "<td class='" + (c.cls || "") + "'>" + (c.html ? c.html(r, i) : esc(r[c.key] == null ? "—" : r[c.key])) + "</td>").join("");
      if (opts.onRow) tr.onclick = (e) => { if (e.target.closest("a,button")) return; tb.querySelectorAll("tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); opts.onRow(r, tr); };
      tb.append(tr);
    });
    t.append(tb); w.append(t); return w;
  }
  function kvList(pairs) { const k = el("div", "ix-kv"); pairs.forEach(([a, b]) => k.append(el("div", "", esc(a)), el("div", "", b))); return k; }
  function checks(items) {
    const c = el("div", "ix-checks");
    items.forEach(([state, label, detail, value]) => c.append(el("div", "ix-check " + state,
      svg(state === "ok" ? "check" : state === "bad" ? "x" : state === "warn" ? "alert" : "info") + "<div>" + esc(label) + (detail ? "<small>" + esc(detail) + "</small>" : "") + "</div><span>" + esc(value || "") + "</span>")));
    return c;
  }

  // ------------------------------------------------------------------ tooltip + charts
  let tipEl = null;
  function tip(html, x, y) {
    if (!tipEl) { tipEl = el("div", "ix-tip"); document.body.append(tipEl); }
    if (html == null) { tipEl.style.display = "none"; return; }
    tipEl.innerHTML = html; tipEl.style.display = "block";
    const r = tipEl.getBoundingClientRect();
    tipEl.style.left = Math.min(window.innerWidth - r.width - 8, x + 14) + "px";
    tipEl.style.top = Math.max(8, Math.min(window.innerHeight - r.height - 8, y - r.height / 2)) + "px";
  }
  window.addEventListener("hashchange", () => tip(null));
  function sv(tag, attrs, parent) { const n = document.createElementNS(NS, tag); Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, v)); if (parent) parent.append(n); return n; }
  function onWidth(node, draw) {
    let last = 0;
    const ro = new ResizeObserver(() => { const w = node.clientWidth; if (w && Math.abs(w - last) > 2) { last = w; draw(w); } });
    ro.observe(node);
  }
  /* Time-series chart. series: [{ name, values, color, type: "area"|"line"|"bar", stack }]; stacked areas/bars share a
     baseline; hover shows every series at that time. */
  function tsChart({ times, series, height = 180, fmtY = num, stacked = false, empty = "No data in this period." }) {
    const box = el("div", "ix-chart");
    const total = series.reduce((s, x) => s + x.values.filter((v) => v != null).length, 0);
    if (!times.length || !total) { box.append(el("div", "ix-empty", esc(empty))); return box; }
    onWidth(box, (W) => {
      box.innerHTML = "";
      const H = height, L = 46, R = 8, T = 8, B = 22, n = times.length, iw = W - L - R, ih = H - T - B;
      const stackTop = times.map((_, i) => series.reduce((s, x) => s + (x.stack !== false && stacked ? (x.values[i] || 0) : 0), 0));
      const maxV = Math.max(1e-9, ...(stacked ? stackTop : []), ...series.flatMap((x) => x.values.filter((v) => v != null)));
      const nice = niceMax(maxV);
      const ts = times.map((t) => new Date(t).getTime()), t0 = ts[0], tspan = Math.max(1, ts[n - 1] - t0);
      const X = (i) => L + (n === 1 ? iw / 2 : ((ts[i] - t0) / tspan) * iw), Y = (v) => T + ih - (v / nice) * ih;   // a true time axis
      const steps = ts.slice(1).map((t, i) => t - ts[i]).sort((a, b) => a - b), gapAt = (steps[Math.floor(steps.length / 2)] || 0) * 5;
      const s = sv("svg", { viewBox: "0 0 " + W + " " + H, height: H }, null);
      for (let g = 0; g <= 4; g++) { const v = nice * g / 4, y = Y(v); sv("line", { class: "grid", x1: L, x2: W - R, y1: y, y2: y }, s); const t = sv("text", { class: "ax", x: L - 6, y: y + 3, "text-anchor": "end" }, s); t.textContent = fmtY(v); }
      const span = new Date(times[n - 1]) - new Date(times[0]);
      const lbl = span > 2 * 86400000 ? mday : hhmm;
      const ticks = Math.min(6, n);
      for (let k = 0; k < ticks; k++) { const tt = t0 + tspan * k / Math.max(1, ticks - 1); const t = sv("text", { class: "ax", x: L + (n === 1 ? iw / 2 : iw * k / Math.max(1, ticks - 1)), y: H - 6, "text-anchor": k === 0 ? "start" : k === ticks - 1 ? "end" : "middle" }, s); t.textContent = lbl(new Date(tt).toISOString()); }
      const base = times.map(() => 0);
      const bw = Math.max(1, iw / n * 0.72);
      series.forEach((x) => {
        const color = x.color;
        if (x.type === "bar") {
          x.values.forEach((v, i) => { if (!v) return; const y0 = stacked ? base[i] : 0; sv("rect", { x: X(i) - bw / 2, y: Y(y0 + v), width: bw, height: Math.max(1, Y(y0) - Y(y0 + v)), fill: color, rx: 1.5, opacity: .9 }, s); if (stacked) base[i] += v; });
          return;
        }
        const pts = x.values.map((v, i) => v == null ? null : [X(i), Y((stacked && x.stack !== false ? base[i] : 0) + v), i]);
        const segs = []; let cur = [];
        // A missing value or a pause in sampling (over 5x the usual spacing) breaks the line instead of bridging it.
        pts.forEach((p, i) => { if (p && cur.length && gapAt && ts[i] - ts[cur[cur.length - 1][2]] > gapAt) { segs.push(cur); cur = []; } if (p) cur.push(p); else if (cur.length) { segs.push(cur); cur = []; } }); if (cur.length) segs.push(cur);
        segs.forEach((sg) => {
          const d = sg.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1)).join("");
          if (x.type !== "line") {
            const idx = sg.map((p) => p[2]);
            const bottom = idx.slice().reverse().map((i) => "L" + X(i).toFixed(1) + "," + Y(stacked && x.stack !== false ? base[i] : 0).toFixed(1)).join("");
            sv("path", { d: d + bottom + "Z", fill: color, opacity: .16 }, s);
          }
          sv("path", { d, fill: "none", stroke: color, "stroke-width": 1.6, "stroke-linejoin": "round", "stroke-dasharray": x.dash || "" }, s);
          if (sg.length === 1) sv("circle", { cx: sg[0][0], cy: sg[0][1], r: 2.5, fill: color }, s);
        });
        if (stacked && x.stack !== false) x.values.forEach((v, i) => { base[i] += v || 0; });
      });
      const xh = sv("line", { class: "xh", y1: T, y2: T + ih, x1: -10, x2: -10 }, s);
      const hit = sv("rect", { x: L, y: T, width: iw, height: ih, fill: "transparent" }, s);
      hit.addEventListener("mousemove", (e) => {
        const r = s.getBoundingClientRect(); const px = (e.clientX - r.left) * (W / r.width);
        const at = t0 + (px - L) / iw * tspan; let i = 0; ts.forEach((t, j) => { if (Math.abs(t - at) < Math.abs(ts[i] - at)) i = j; });
        xh.setAttribute("x1", X(i)); xh.setAttribute("x2", X(i));
        tip("<div class='t'>" + esc(dateTime(times[i])) + "</div>" + series.map((x) => "<div class='r'><i style='background:" + x.color + "'></i>" + esc(x.name) + "<b>" + esc(x.values[i] == null ? "—" : (x.fmt || fmtY)(x.values[i])) + "</b></div>").join(""), e.clientX, e.clientY);
      });
      hit.addEventListener("mouseleave", () => { xh.setAttribute("x1", -10); xh.setAttribute("x2", -10); tip(null); });
      box.append(s);
    });
    return box;
  }
  function niceMax(v) { const p = Math.pow(10, Math.floor(Math.log10(v))); const m = v / p; return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p; }
  function legend(series) { return el("div", "ix-legend", series.map((x) => "<span><i style='background:" + x.color + "'></i>" + esc(x.name) + "</span>").join("")); }
  function donut(segs, center, sub) {
    const w = el("div", "ix-donut"); const total = segs.reduce((s, x) => s + x.value, 0);
    const R = 46, C = 2 * Math.PI * R; let off = 0;
    const s = sv("svg", { viewBox: "0 0 120 120" });
    sv("circle", { cx: 60, cy: 60, r: R, fill: "none", stroke: "var(--surface-3)", "stroke-width": 12 }, s);
    segs.forEach((x, i) => {
      if (!x.value || !total) return;
      const len = C * x.value / total;
      const c = sv("circle", { cx: 60, cy: 60, r: R, fill: "none", stroke: x.color || COLORS[i % 6], "stroke-width": 12, "stroke-dasharray": Math.max(0, len - 1.2) + " " + C, "stroke-dashoffset": -off, transform: "rotate(-90 60 60)" }, s);
      c.style.cursor = "default";
      c.addEventListener("mousemove", (e) => tip("<div class='r'><i style='background:" + (x.color || COLORS[i % 6]) + "'></i>" + esc(x.label) + "<b>" + num(x.value) + " · " + pct(x.value / total) + "</b></div>", e.clientX, e.clientY));
      c.addEventListener("mouseleave", () => tip(null));
      off += len;
    });
    const t1 = sv("text", { x: 60, y: 60, "text-anchor": "middle", "font-size": 17, "font-weight": 700, fill: "var(--ink)" }, s); t1.textContent = center != null ? center : num(total);
    const t2 = sv("text", { x: 60, y: 76, "text-anchor": "middle", "font-size": 9.5, fill: "var(--muted)" }, s); t2.textContent = sub || "total";
    w.append(s);
    const l = el("div", "ix-dl");
    segs.forEach((x, i) => l.append(el("div", "", "<i style='background:" + (x.color || COLORS[i % 6]) + "'></i><span>" + esc(x.label) + "</span><b>" + num(x.value) + "</b>")));
    if (!total) l.append(el("div", "dim", "No data in this period."));
    w.append(l); return w;
  }
  function hbars(items, fmt) {
    const w = el("div", "ix-hbars"); const max = Math.max(1, ...items.map((x) => x.value));
    items.forEach((x, i) => w.append(el("div", "hb", "<span title='" + esc(x.label) + "'>" + esc(x.label) + "</span><div class='ix-bar'><i style='width:" + (100 * x.value / max).toFixed(1) + "%;background:" + (x.color || COLORS[i % 6]) + "'></i></div><b>" + esc((fmt || num)(x.value)) + "</b>")));
    if (!items.length) w.append(el("div", "ix-empty", "No data in this period."));
    return w;
  }

  // ------------------------------------------------------------------ world map (dot matrix, static/js/worldmap.js)
  const ZONES = [[/india|\bist\b/i, 21, 78.9, "India"], [/gmt standard|british|\bbst\b/i, 51.5, -0.1, "United Kingdom"], [/pacific|\bpst\b|\bpdt\b/i, 37.4, -122, "US West"],
    [/eastern|\best\b|\bedt\b/i, 40.7, -74, "US East"], [/central europe|w\. europe|romance|\bcet\b|\bcest\b/i, 50.1, 8.7, "Central Europe"],
    [/singapore|malay/i, 1.35, 103.8, "Singapore"], [/tokyo|\bjst\b/i, 35.7, 139.7, "Japan"], [/aus eastern|\baest\b/i, -33.9, 151.2, "Australia East"],
    [/central standard|\bcst\b|\bcdt\b/i, 41.9, -87.6, "US Central"], [/arabian|gulf|\bgst\b/i, 25.2, 55.3, "Gulf"], [/china|\bcst\b/i, 31.2, 121.5, "China East"]];
  function originPlace(origin) {
    const z = ZONES.find(([rx]) => rx.test(origin.timezone || ""));
    return z ? { lat: z[1], lon: z[2], region: z[3] } : null;
  }
  function worldMap({ nodes = [], card, legendItems = [] }) {
    const W = window.CODESKYS_WORLD; const wrap = el("div", "ix-map");
    if (!W) { wrap.append(el("div", "ix-empty", "Map data missing.")); return wrap; }
    const cell = 10, vw = W.w * cell, vh = W.h * cell;
    const s = sv("svg", { viewBox: "0 0 " + vw + " " + vh, role: "img", "aria-label": "World map" });
    const land = sv("g", { class: "land" }, s);
    W.rows.forEach((row, r) => { for (let c = 0; c < row.length; c++) if (row[c] === "1") sv("circle", { cx: c * cell + cell / 2, cy: r * cell + cell / 2, r: 2.9 }, land); });
    const P = (lat, lon) => [((lon + 180) / 360) * vw, ((W.lat0 - lat) / (W.h * W.step)) * vh];
    nodes.forEach((n) => {
      const [x, y] = P(n.lat, n.lon);
      if (n.kind === "origin") {
        sv("circle", { class: "node-ring", cx: x, cy: y, r: 12 }, s); sv("circle", { class: "node", cx: x, cy: y, r: 8 }, s);
        const t = sv("text", { x: x + 16, y: y + 7, "font-size": 22, "font-weight": 700, fill: "var(--ink)" }, s); t.textContent = n.label;
      }
      const hit = sv("circle", { cx: x, cy: y, r: 14, fill: "transparent" }, s);
      hit.addEventListener("mousemove", (e) => tip(n.tip, e.clientX, e.clientY)); hit.addEventListener("mouseleave", () => tip(null));
    });
    wrap.append(s);
    if (legendItems.length) wrap.append(el("div", "ix-map-legend", legendItems.map(([cls, t]) => "<div><i class='ix-dot " + cls + "'></i>" + esc(t) + "</div>").join("")));
    if (card) wrap.append(card);
    return wrap;
  }

  // ------------------------------------------------------------------ terminal, code, editor
  function terminal(lines, opts = {}) {
    const box = el("div", "");
    const bar = el("div", "ix-term-bar", "<span class='dots'><i></i><i></i><i></i></span><span class='ix-mono' style='color:#7d8bb5;font-size:11.5px'>" + esc(opts.title || "output") + "</span>");
    const q = el("input"); q.placeholder = "Filter lines"; q.type = "search"; bar.append(q);
    const t = el("div", "ix-term"); if (opts.max) t.style.setProperty("--ix-tmax", opts.max + "px");
    function draw(list) {
      const term = q.value.trim().toLowerCase();
      const shown = list.filter((l) => !term || (l.line || "").toLowerCase().includes(term));
      t.innerHTML = shown.length ? shown.map((l, i) => "<div class='ln " + esc(l.level || "") + "'><span class='n'>" + (i + 1) + "</span><span class='ts'>" + esc(l.ts ? clockTime(l.ts) : "") + "</span><span class='m'>" + (l.stage ? "<span class='stg'>[" + esc(l.stage) + "]</span> " : "") + esc(l.line || "") + "</span></div>").join("") : "<div class='ln'><span></span><span></span><span class='m' style='color:#5f6d96'>" + esc(opts.empty || "No output.") + "</span></div>";
      if (opts.follow !== false) t.scrollTop = t.scrollHeight;
    }
    let data = lines; q.oninput = () => draw(data); draw(data);
    box.append(bar, t); box.update = (l) => { data = l; draw(l); };
    return box;
  }
  const KW = { sql: /\b(select|from|where|and|or|not|in|is|null|as|join|left|right|inner|outer|cross|on|group|by|order|having|limit|offset|union|all|distinct|case|when|then|else|end|with|recursive|explain|query|plan|pragma|asc|desc|like|between|exists|count|sum|avg|min|max|insert|update|delete|create|drop|table|index|view|values|into|set)\b/gi,
    python: /\b(def|return|import|from|as|if|elif|else|for|while|in|not|and|or|is|None|True|False|class|try|except|finally|with|lambda|async|await|yield|raise|pass|break|continue)\b/g,
    js: /\b(const|let|var|function|return|if|else|for|while|async|await|export|exports|module|require|new|class|try|catch|finally|throw|null|undefined|true|false|this|of|in|typeof)\b/g,
    yaml: /^(\s*-?\s*)([\w.-]+)(?=:)/gm };
  function highlight(text, lang) {
    let s = esc(text);
    const marks = [];
    const keep = (html) => { marks.push(html); return "\u0000" + String.fromCharCode(0xE000 + marks.length - 1) + "\u0000"; };   // no digits: numbers are highlighted later
    if (lang === "yaml") {
      s = s.replace(/(#[^\n]*)/g, (m) => keep("<span class='tk-c'>" + m + "</span>"));
      s = s.replace(/(&quot;[^\n]*?&quot;|'[^'\n]*')/g, (m) => keep("<span class='tk-s'>" + m + "</span>"));
      s = s.replace(KW.yaml, (m, a, k) => a + keep("<span class='tk-f'>" + k + "</span>"));
      s = s.replace(/\b(\d+(\.\d+)?|true|false|null)\b/g, (m) => keep("<span class='tk-n'>" + m + "</span>"));
    } else {
      const cm = lang === "sql" ? /(--[^\n]*|\/\*[\s\S]*?\*\/)/g : lang === "python" ? /(#[^\n]*)/g : /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)/g;
      s = s.replace(cm, (m) => keep("<span class='tk-c'>" + m + "</span>"));
      s = s.replace(/(&quot;(?:[^&\n]|&(?!quot;))*?&quot;|&#39;(?:[^&\n]|&(?!#39;))*?&#39;|'[^'\n]*'|`[^`]*`)/g, (m) => keep("<span class='tk-s'>" + m + "</span>"));
      s = s.replace(/\b(\d+(\.\d+)?)\b/g, (m) => keep("<span class='tk-n'>" + m + "</span>"));
      s = s.replace(KW[lang] || KW.js, (m) => keep("<span class='tk-k'>" + m + "</span>"));
      s = s.replace(/\b([A-Za-z_]\w*)(?=\()/g, (m) => keep("<span class='tk-f'>" + m + "</span>"));
    }
    for (let i = 0; i < 3; i++) s = s.replace(/\u0000([-])\u0000/g, (_, c) => marks[c.charCodeAt(0) - 0xE000]);
    return s;
  }
  function codeView(text, lang, max) {
    const c = el("div", "ix-code-view"); if (max) c.style.setProperty("--ix-tmax", max + "px");
    c.innerHTML = highlight(text || "", lang).split("\n").map((l) => "<div>" + (l || " ") + "</div>").join("");
    return c;
  }
  function editor(value, lang, { onRun, readOnly, height } = {}) {
    const e = el("div", "ix-editor"); if (height) e.style.height = height + "px";
    const gut = el("div", "gut"); const ed = el("div", "ed"); const pre = el("pre"); const ta = el("textarea");
    ta.spellcheck = false; ta.value = value || ""; ta.readOnly = !!readOnly; ta.setAttribute("aria-label", "Editor");
    const paint = () => { pre.innerHTML = highlight(ta.value, lang) + "\n"; gut.textContent = ta.value.split("\n").map((_, i) => i + 1).join("\n"); pre.style.transform = "translate(" + -ta.scrollLeft + "px," + -ta.scrollTop + "px)"; gut.scrollTop = ta.scrollTop; };
    ta.addEventListener("input", paint); ta.addEventListener("scroll", paint);
    ta.addEventListener("keydown", (ev) => {
      if (ev.key === "Tab") { ev.preventDefault(); const s = ta.selectionStart; ta.setRangeText("  ", s, ta.selectionEnd, "end"); paint(); }
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey) && onRun) { ev.preventDefault(); onRun(); }
    });
    ed.append(pre, ta); e.append(gut, ed); paint();
    e.value = () => ta.value; e.setValue = (v) => { ta.value = v; paint(); }; e.focus = () => ta.focus();
    return e;
  }
  function split(a, b, { dir = "h", size = 260, min = 120, key } = {}) {
    const s = el("div", "ix-split " + dir); const g = el("div", "ix-gutter");
    let cur = size;
    try { const saved = key && +localStorage.getItem("ix-split-" + key); if (saved) cur = saved; } catch (e) { /* storage blocked */ }
    s.style.setProperty("--ix-a", cur + "px");
    g.addEventListener("pointerdown", (e) => {
      g.setPointerCapture(e.pointerId); g.classList.add("drag");
      const start = dir === "h" ? e.clientX : e.clientY, from = cur;
      const move = (ev) => { cur = Math.max(min, from + ((dir === "h" ? ev.clientX : ev.clientY) - start)); s.style.setProperty("--ix-a", cur + "px"); };
      const up = () => { g.classList.remove("drag"); g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up); try { if (key) localStorage.setItem("ix-split-" + key, cur); } catch (err) { /* ignore */ } };
      g.addEventListener("pointermove", move); g.addEventListener("pointerup", up);
    });
    s.append(a, g, b); return s;
  }
  function drawer(title, sections) {
    const bg = el("div", "ix-drawer-bg"); const d = el("aside", "ix-drawer"); d.setAttribute("role", "dialog"); d.setAttribute("aria-label", title);
    const h = el("header", "", "<h3>" + esc(title) + "</h3>"); const x = ibtn("", "x", close); h.append(x);
    const body = el("div", "body");
    sections.forEach(([t, content]) => { const s = el("div", "sect", t ? "<h4>" + esc(t) + "</h4>" : ""); if (typeof content === "string") s.insertAdjacentHTML("beforeend", content); else s.append(content); body.append(s); });
    d.append(h, body);
    function close() { bg.remove(); d.remove(); document.removeEventListener("keydown", key); window.removeEventListener("hashchange", close); }
    const key = (e) => { if (e.key === "Escape") close(); };
    bg.onclick = close; document.addEventListener("keydown", key); window.addEventListener("hashchange", close);
    document.body.append(bg, d); x.focus();
    return close;
  }
  function pre(text) { const p = el("pre"); p.textContent = text; return p; }
  function gantt(rows, { start, end } = {}) {
    // rows: [{ label, segs: [{ from, to, cls, title }], right }]
    const w = el("div", "ix-gantt");
    const all = rows.flatMap((r) => r.segs.flatMap((s) => [new Date(s.from).getTime(), new Date(s.to || Date.now()).getTime()]));
    if (!all.length) { w.append(el("div", "ix-empty", "No timed runs yet.")); return w; }
    const t0 = start ? new Date(start).getTime() : Math.min(...all), t1 = end ? new Date(end).getTime() : Math.max(...all), spanT = Math.max(1, t1 - t0);
    w.append(el("div", "axis", "<span></span><div><span>" + esc(mday(new Date(t0).toISOString()) + " " + clockTime(new Date(t0).toISOString())) + "</span><span>" + esc(clockTime(new Date(t1).toISOString())) + "</span></div><span></span>"));
    rows.forEach((r) => {
      const g = el("div", "gr", "<span title='" + esc(r.label) + "'>" + esc(r.label) + "</span>"); const tr = el("div", "track");
      r.segs.forEach((s) => {
        const a = new Date(s.from).getTime(), b = new Date(s.to || Date.now()).getTime();
        const seg1 = el("div", "seg " + (s.cls || "")); seg1.style.left = (100 * (a - t0) / spanT).toFixed(2) + "%"; seg1.style.width = Math.max(.4, 100 * (b - a) / spanT).toFixed(2) + "%";
        seg1.addEventListener("mousemove", (e) => tip("<div class='t'>" + esc(s.title || r.label) + "</div><div class='r'>Start<b>" + esc(clockTime(s.from)) + "</b></div><div class='r'>Duration<b>" + esc(duration(b - a)) + "</b></div>", e.clientX, e.clientY));
        seg1.addEventListener("mouseleave", () => tip(null)); tr.append(seg1);
      });
      g.append(tr, el("b", "", esc(r.right || ""))); w.append(g);
    });
    return w;
  }
  /* Directed graph laid out by column (stage). nodes: [{ id, label, col, cls, meta, sub }], edges: [[from, to, cls]] */
  function dag(nodes, edges, { onNode, stages } = {}) {
    const box = el("div", "ix-dag"); const NW = 176, NH = 58, GX = 46, GY = 16, PX = 16, PY = 30;
    const cols = {}; nodes.forEach((n) => (cols[n.col] = cols[n.col] || []).push(n));
    const colKeys = Object.keys(cols).map(Number).sort((a, b) => a - b);
    const pos = {}; let maxRows = 0;
    colKeys.forEach((c, ci) => { cols[c].forEach((n, ri) => { pos[n.id] = [PX + ci * (NW + GX), PY + ri * (NH + GY)]; }); maxRows = Math.max(maxRows, cols[c].length); });
    const W = PX * 2 + colKeys.length * NW + (colKeys.length - 1) * GX, H = PY + maxRows * (NH + GY) + 8;
    box.style.height = Math.max(150, H + 20) + "px";
    const inner = el("div"); inner.style.cssText = "position:relative;width:" + W + "px;height:" + H + "px";
    const es = sv("svg", { class: "edges", width: W, height: H });
    edges.forEach(([a, b, cls]) => { if (!pos[a] || !pos[b]) return; const [x1, y1] = pos[a], [x2, y2] = pos[b];
      const sx = x1 + NW, sy = y1 + NH / 2, tx = x2, ty = y2 + NH / 2, mx = (sx + tx) / 2;
      sv("path", { d: "M" + sx + "," + sy + " C" + mx + "," + sy + " " + mx + "," + ty + " " + tx + "," + ty, class: cls || "" }, es); });
    inner.append(es);
    (stages || []).forEach((st, i) => { const s = el("div", "stage", esc(st)); s.style.left = (PX + i * (NW + GX)) + "px"; s.style.top = "6px"; inner.append(s); });
    nodes.forEach((n) => {
      const d = el("div", "ix-node " + (n.cls || ""), "<div class='nt'>" + (n.dot ? "<i class='ix-dot " + n.dot + "'></i>" : "") + "<b>" + esc(n.label) + "</b></div><div class='nm'><span>" + esc(n.meta || "") + "</span><span>" + esc(n.sub || "") + "</span></div>");
      d.style.left = pos[n.id][0] + "px"; d.style.top = pos[n.id][1] + "px"; d.tabIndex = 0;
      if (onNode) { d.onclick = () => { inner.querySelectorAll(".ix-node.on").forEach((x) => x.classList.remove("on")); d.classList.add("on"); onNode(n); }; d.onkeydown = (e) => { if (e.key === "Enter") d.onclick(); }; }
      inner.append(d);
    });
    box.append(inner); return box;
  }
  function erDiagram(tables) {
    const box = el("div", "ix-er"); const TW = 210, GX = 56, GY = 24, P = 16;
    const list = tables.filter((t) => t.type === "table");
    if (!list.length) { box.append(el("div", "ix-empty", "No tables in this database.")); return box; }
    // Referenced tables to the left: column = longest chain of foreign keys.
    const depth = {}; const byName = Object.fromEntries(list.map((t) => [t.name, t]));
    const d = (t, seen = new Set()) => { if (depth[t.name] != null) return depth[t.name]; if (seen.has(t.name)) return 0; seen.add(t.name);
      const refs = t.foreign_keys.map((f) => byName[f.table]).filter((x) => x && x !== t); return (depth[t.name] = refs.length ? 1 + Math.max(...refs.map((r) => d(r, seen))) : 0); };
    list.forEach((t) => d(t));
    const cols = {}; list.forEach((t) => (cols[depth[t.name]] = cols[depth[t.name]] || []).push(t));
    const pos = {}; let H = 0;
    Object.keys(cols).sort((a, b) => a - b).forEach((c, ci) => { let y = P; cols[c].forEach((t) => { const h = 28 + Math.min(t.columns.length, 14) * 19 + (t.columns.length > 14 ? 19 : 0); pos[t.name] = [P + ci * (TW + GX), y, h]; y += h + GY; }); H = Math.max(H, y); });
    const W = P * 2 + Object.keys(cols).length * (TW + GX);
    const inner = el("div"); inner.style.cssText = "position:relative;width:" + W + "px;height:" + H + "px";
    const es = sv("svg", { class: "edges", width: W, height: H }); inner.append(es);
    const colY = (t, name) => { const i = t.columns.findIndex((c) => c.name === name); return 28 + Math.max(0, Math.min(i, 14)) * 19 + 9; };
    list.forEach((t) => t.foreign_keys.forEach((f) => { const a = pos[t.name], b = pos[f.table], tt = byName[f.table]; if (!a || !b || !tt) return;
      const sx = a[0], sy = a[1] + colY(t, f.from), tx = b[0] + TW, ty = b[1] + colY(tt, f.to || (tt.columns.find((c) => c.pk) || {}).name), mx = (sx + tx) / 2;
      const pth = sv("path", { d: "M" + sx + "," + sy + " C" + mx + "," + sy + " " + mx + "," + ty + " " + tx + "," + ty }, es);
      sv("title", {}, pth).textContent = t.name + "." + f.from + " → " + f.table + "." + (f.to || "id"); }));
    list.forEach((t) => {
      const fks = new Set(t.foreign_keys.map((f) => f.from));
      const b = el("div", "tb", "<header><span>" + esc(t.name) + "</span><small>" + num(t.rows) + " rows</small></header>" +
        t.columns.slice(0, 14).map((c) => "<div class='c'><i class='" + (fks.has(c.name) ? "fk" : "") + "'>" + (c.pk ? "PK" : fks.has(c.name) ? "FK" : "") + "</i>" + esc(c.name) + "<span>" + esc((c.type || "").toLowerCase()) + "</span></div>").join("") +
        (t.columns.length > 14 ? "<div class='c dim'>+ " + (t.columns.length - 14) + " more</div>" : ""));
      b.style.left = pos[t.name][0] + "px"; b.style.top = pos[t.name][1] + "px"; inner.append(b);
    });
    box.append(inner); return box;
  }

  // ------------------------------------------------------------------ shared page plumbing
  function routePage(path, key, builder) {
    K.route("projects/:slug/" + path, (a, params) => K.projectShell(a.slug, key, async (p, body) => {
      const root = ixRoot(); body.append(root);
      const skel = el("div", "ix-skel"); root.append(skel);
      try { await builder(p, root, params, skel); }
      catch (e) { root.innerHTML = ""; root.append(na("This page could not be loaded", e.message || "Unexpected error.", null, "alert")); }
      finally { skel.remove(); }
    }));
  }
  function live(route, every, fn) {
    // Re-run fn every `every` ms while the same page stays open.
    const here = location.hash.split("?")[0];
    const t = setInterval(() => { if (location.hash.split("?")[0] !== here) return clearInterval(t); fn(); }, every);
  }
  function rangeParam(params) { return ["1h", "24h", "7d"].includes(params.range) ? params.range : "24h"; }
  function setParam(k, v) { const [path, q] = location.hash.split("?"); const sp = new URLSearchParams(q || ""); sp.set(k, v); location.hash = path + "?" + sp.toString(); }
  const RANGE_OPTS = [["1h", "1H"], ["24h", "24H"], ["7d", "7D"]];
  const can = (p) => p.my_role !== "viewer";

  // ================================================================== EDGE NETWORK
  routePage("edge", "edge", async (p, root, params) => {
    const range = rangeParam(params);
    const d = await Api.get("/api/projects/" + p.slug + "/edge?range=" + range);
    const t = d.totals, sv1 = d.serving;
    const modeTxt = { codeskys: ["Served by the Codeskys edge", "ok"], direct: ["App container · direct port", "info"], none: ["Not deployed", "warn"] }[sv1.mode];
    const place = originPlace(d.origin);
    root.append(head({ icon: "globe", title: "Edge network", sub: (d.origin.public_url || "") + " · " + (d.origin.timezone || ""),
      pills: [pill(modeTxt[0], modeTxt[1], sv1.mode === "codeskys" ? "pulse" : true), pill(d.origin.https ? "HTTPS" : "HTTP only", d.origin.https ? "ok" : "warn")],
      tools: [seg(RANGE_OPTS, range, (v) => setParam("range", v)), ibtn("Refresh", "refresh", () => K.render()),
        sv1.mode === "codeskys" && can(p) ? ibtn("Purge cache", "trash", async () => { try { const r = await Api.post("/api/projects/" + p.slug + "/cache/purge"); toast(r.files + " cached files removed"); } catch (e) { toast(e.message, "error"); } }) : null] }));
    const ok = t.requests ? t.ok / t.requests : null, errRate = t.requests ? (t.errors_4xx + t.errors_5xx) / t.requests : null;
    root.append(kpis([
      { label: "Requests", value: num(t.requests), foot: "peak " + (t.rps_peak || 0).toFixed(2) + " req/s", spark: d.series.map((x) => x.requests) },
      { label: "Bandwidth out", value: bytes(t.bytes), foot: pct(t.compressed_share) + " compressed", spark: d.series.map((x) => x.bytes), sparkColor: "var(--c2)" },
      { label: "Server time p95", value: ms(t.p95_ms), foot: "p50 " + ms(t.p50_ms) + " · p99 " + ms(t.p99_ms), spark: d.series.map((x) => x.p95_ms || 0), sparkColor: "var(--c3)" },
      { label: "Success", value: pct(ok), foot: num(t.ok) + " 2xx · " + num(t.redirects) + " 3xx", tone: ok == null ? "" : ok > .98 ? "ok" : ok > .9 ? "warn" : "bad" },
      { label: "Error rate", value: pct(errRate, 2), foot: num(t.errors_4xx) + " 4xx · " + num(t.errors_5xx) + " 5xx", tone: t.errors_5xx ? "bad" : t.errors_4xx ? "warn" : "", spark: d.series.map((x) => x.errors_4xx + x.errors_5xx), sparkColor: "var(--c4)" },
      { label: "Clients", value: num(t.clients), foot: "masked /24 networks" },
      { label: "Uptime probes", value: d.probes.checks ? pct(d.probes.up / d.probes.checks) : "—", foot: d.probes.checks ? num(d.probes.checks) + " checks · p50 " + ms(d.probes.p50_ms) : "no probe in this period" },
    ]));

    // map + regional latency
    const card = el("div", "ix-map-card");
    card.innerHTML = "<div class='kv'><span>Origin</span><b>" + esc(place ? place.region : "location unknown") + "</b></div>" +
      "<div class='kv'><span>Server clock</span><b>" + esc(d.origin.timezone || "—") + "</b></div>" +
      "<div class='kv'><span>Engine</span><b>" + esc(sv1.provider || "—") + "</b></div>" +
      "<div class='kv'><span>Edge PoPs</span><b>0 · single origin</b></div>" +
      "<div class='kv'><span>Client geolocation</span><b>not installed</b></div>";
    const map = worldMap({ nodes: place ? [{ kind: "origin", lat: place.lat, lon: place.lon, label: "Origin", tip: "<div class='t'>Origin · " + esc(place.region) + "</div><div class='r'>Requests<b>" + num(t.requests) + "</b></div><div class='r'>Server p95<b>" + ms(t.p95_ms) + "</b></div><div class='r'>Probe p50<b>" + ms(d.probes.p50_ms) + "</b></div>" }] : [],
      card, legendItems: [["ok", "Origin server (live)"], ["", "Edge locations: none configured"], ["info", "Visitor regions need a GeoIP database"]] });
    const mapP = panel("Global traffic map", { meta: place ? "origin placed from the server time zone (" + (d.origin.timezone || "") + ")" : "origin location unknown", flush: true, body: map });
    const REG = [["Origin · " + (place ? place.region : "this server"), true], ["North America"], ["South America"], ["Europe"], ["Africa"], ["Middle East"], ["Asia Pacific"], ["Oceania"]];
    const latP = panel("Regional latency", { meta: "measured locations only", flush: true, body: table(
      [{ label: "Region" }, { label: "p50", cls: "num" }, { label: "p95", cls: "num" }, { label: "State" }],
      REG.map(([name, origin]) => ({ name, origin })),
      { } ) });
    latP.body.querySelectorAll("tbody tr").forEach((tr, i) => {
      const o = REG[i][1];
      tr.innerHTML = "<td>" + (o ? "<i class='ix-dot ok'></i> " : "<i class='ix-dot'></i> ") + esc(REG[i][0]) + "</td><td class='num'>" + (o ? ms(d.probes.p50_ms) : "—") + "</td><td class='num'>" + (o ? ms(d.probes.p95_ms) : "—") + "</td><td class='dim'>" + (o ? (d.probes.checks ? "measured" : "no probes yet") : "no probe") + "</td>";
    });
    root.append(grid([8, mapP], [4, latP]));

    if (sv1.mode !== "codeskys") root.append(na(sv1.mode === "direct" ? "This app is reached directly, not through the Codeskys edge" : "No production deployment",
      sv1.mode === "direct" ? "Container apps are published on their own port, so Codeskys does not see their requests. Request analytics, cache and routing rules apply to uploaded static sites and HTTP functions." : "Deploy the project to start recording edge traffic.",
      sv1.http_functions ? sv1.http_functions + " HTTP function(s) of this project are still recorded below." : null, "info"));

    // traffic + latency charts
    const times = d.series.map((x) => x.t);
    const ok2 = d.series.map((x) => x.requests - x.errors_4xx - x.errors_5xx);
    const trafficSeries = [{ name: "2xx / 3xx", values: ok2, color: "var(--c1)", type: "bar" }, { name: "4xx", values: d.series.map((x) => x.errors_4xx), color: "var(--c3)", type: "bar" }, { name: "5xx", values: d.series.map((x) => x.errors_5xx), color: "var(--c4)", type: "bar" }];
    const trafP = panel("Requests", { meta: d.series.length + " buckets", actions: [legend(trafficSeries)], body: tsChart({ times, series: trafficSeries, stacked: true, height: 190 }) });
    const latSeries = [{ name: "p50", values: d.series.map((x) => x.p50_ms), color: "var(--c2)", type: "line" }, { name: "p95", values: d.series.map((x) => x.p95_ms), color: "var(--c3)", type: "line" }];
    const latC = panel("Server response time", { meta: "time spent in Codeskys per request", actions: [legend(latSeries)], body: tsChart({ times, series: latSeries, height: 190, fmtY: (v) => ms(v) }) });
    root.append(grid([7, trafP], [5, latC]));
    const bwSeries = [{ name: "Bytes out", values: d.series.map((x) => x.bytes), color: "var(--c2)", type: "area" }];
    const bwP = panel("Bandwidth", { body: tsChart({ times, series: bwSeries, height: 150, fmtY: bytes }) });
    const codes = panel("Status codes", { body: donut(d.status_codes.map((c) => ({ label: String(c.code), value: c.count, color: c.code >= 500 ? "var(--c4)" : c.code >= 400 ? "var(--c3)" : c.code >= 300 ? "var(--c6)" : "var(--c1)" })), num(t.requests), "requests") });
    const sub = (t1) => el("div", "dim", "<div style='font-size:10.5px;letter-spacing:.07em;text-transform:uppercase;font-weight:650;margin:2px 0 6px'>" + esc(t1) + "</div>");
    const encP = panel("Cache & compression", { body: [sub("Cache-Control"), hbars(Object.entries(d.cache).map(([k, v]) => ({ label: k, value: v }))),
      sub("Content-Encoding"), hbars(Object.entries(d.encodings).map(([k, v]) => ({ label: k, value: v, color: "var(--c2)" }))), sub("Content type"), hbars(Object.entries(d.content_types).slice(0, 4).map(([k, v]) => ({ label: k, value: v, color: "var(--c5)" })))] });
    root.append(grid([5, bwP], [3, codes], [4, encP]));

    // top paths + clients + content types
    const paths = panel("Top paths", { meta: d.top_paths.length + " paths", flush: true, body: table(
      [{ label: "Path", html: (r) => "<span class='ix-mono ell' style='display:inline-block' title='" + esc(r.path) + "'>" + esc(r.path) + "</span>" }, { label: "Requests", cls: "num", html: (r) => num(r.requests) },
        { label: "Share", html: (r) => "<div class='ix-bar'><i style='width:" + (100 * r.requests / Math.max(1, t.requests)).toFixed(1) + "%'></i></div>" }, { label: "Bytes", cls: "num", html: (r) => bytes(r.bytes) },
        { label: "Avg", cls: "num", html: (r) => ms(r.avg_ms) }, { label: "Errors", cls: "num", html: (r) => r.errors ? "<span style='color:var(--bad)'>" + num(r.errors) + "</span>" : "0" }], d.top_paths, { max: 320, empty: "No requests in this period." }) });
    const clientsP = panel("Clients", { body: [donut(Object.entries(d.scopes).map(([k, v], i) => ({ label: k, value: v, color: COLORS[i] })), num(t.clients), "networks"),
      el("div", "", "<div style='height:10px'></div>"), hbars(Object.entries(d.agents).map(([k, v]) => ({ label: k, value: v })))] });
    root.append(grid([8, paths], [4, clientsP]));

    // routing rules + certificates
    const rd = d.rules.redirects;
    const routing = panel("Routing rules", { meta: "_redirects of the live site", flush: true, body: rd.length ? table([{ label: "From", html: (r) => "<span class='ix-mono'>" + esc(r.from) + "</span>" }, { label: "To", html: (r) => "<span class='ix-mono'>" + esc(r.to) + "</span>" }, { label: "Status", html: (r) => sc(r.status) }, { label: "Force", html: (r) => r.force ? "yes" : "—" }], rd, { max: 240 })
      : na("No routing rules", sv1.mode === "codeskys" ? "The live site has no _redirects file. Add one to the upload to rewrite or redirect paths." : "Routing rules apply to sites served by the Codeskys edge.", "Format: <code>/old /new 301</code>, <code>/app/* /index.html 200</code>", "info") });
    const certs = panel("Hostnames & TLS", { flush: true, body: table([{ label: "Hostname", html: (r) => "<span class='ix-mono'>" + esc(r.hostname) + "</span>" }, { label: "Status", html: (r) => r.status === "active" ? pill("active", "ok", true) : pill(r.status, "warn", true) },
      { label: "Certificate", html: (r) => r.is_system ? "<span class='dim'>platform</span>" : r.expires_at ? "expires " + esc(mday(r.expires_at)) : r.error ? "<span style='color:var(--bad)'>" + esc(r.error) + "</span>" : "<span class='dim'>not checked yet</span>" }], d.certificates, { empty: "No hostnames." }) });
    root.append(grid([7, routing], [5, certs]));

    // live request log
    const logP = panel("Request log", { meta: "latest " + d.recent.length + " · client addresses masked", flush: true, actions: [ibtn("Live", "play", null)] });
    const draw = (rows) => {
      logP.body.innerHTML = "";
      logP.body.append(table([{ label: "Time", cls: "mono dim", html: (r) => esc(clockTime(r.ts)) }, { label: "Method", cls: "mono", key: "method" }, { label: "Path", html: (r) => "<span class='ix-mono ell' style='display:inline-block;max-width:280px' title='" + esc(r.path + (r.query ? "?" + r.query : "")) + "'>" + esc(r.path) + (r.query ? "<span class='dim'>?" + esc(r.query) + "</span>" : "") + "</span>" },
        { label: "Status", html: (r) => sc(r.status) }, { label: "Time", cls: "num", html: (r) => ms(r.ms) }, { label: "Size", cls: "num", html: (r) => bytes(r.bytes) }, { label: "Enc", cls: "mono dim", key: "encoding" },
        { label: "Cache", cls: "mono dim", html: (r) => esc(r.cache || "—") }, { label: "Client", cls: "mono", key: "client" }, { label: "Agent", cls: "dim", key: "ua_class" },
        { label: "Flags", html: (r) => r.signals ? r.signals.split(",").map((s) => "<span class='ix-sev " + (["traversal", "sqli", "cmd"].includes(s) ? "high" : ["xss", "probe"].includes(s) ? "medium" : "low") + "'>" + esc(s) + "</span>").join(" ") : "" }],
        rows, { max: 420, empty: "No requests recorded in this period.", onRow: (r) => drawer("Request · " + r.method + " " + r.path, [["Summary", kvList([["Time", esc(dateTime(r.ts))], ["Status", sc(r.status)], ["Server time", ms(r.ms)], ["Response size", bytes(r.bytes)], ["Content type", esc(r.content_type || "—")], ["Encoding", esc(r.encoding)], ["Cache", esc(r.cache || "—")], ["Host", esc(r.host)]])],
          ["Request", pre(r.method + " " + r.path + (r.query ? "?" + r.query : ""))], ["Client", kvList([["Network", esc(r.client)], ["Scope", esc(r.scope)], ["Agent class", esc(r.ua_class)], ["Referrer", esc(r.referer || "—")]])],
          ["Detection", r.signals ? r.signals : "No rule matched."]]) }));
    };
    draw(d.recent); root.append(logP);
    let on = false; const lb = logP.actions.querySelector("button");
    lb.onclick = () => { on = !on; lb.classList.toggle("pri", on); lb.querySelector("span").textContent = on ? "Live · 5 s" : "Live"; };
    live(null, 5000, async () => { if (!on) return; try { const n = await Api.get("/api/projects/" + p.slug + "/edge?range=" + range); draw(n.recent); } catch (e) { /* keep last */ } });
  });

  // ================================================================== WEB SECURITY
  const RULE_TEXT = { traversal: "../ sequences in the path or query", sqli: "UNION SELECT, OR 1=1, SLEEP(), information_schema …", cmd: "; | && followed by a shell command, $( ) or backticks",
    xss: "<script, javascript:, onerror= / onload=", probe: ".env, .git/, wp-admin, phpmyadmin, *.sql, *.bak …", scanner: "sqlmap, nikto, nuclei, gobuster … in User-Agent" };
  routePage("security", "security", async (p, root, params) => {
    const range = rangeParam(params);
    const d = await Api.get("/api/projects/" + p.slug + "/security?range=" + range);
    const t = d.totals, ps = d.posture;
    root.append(head({ icon: "shield", title: "Web security", sub: "detection on the Codeskys edge · " + range,
      pills: [pill(t.high ? t.high + " high-severity events" : "No high-severity events", t.high ? "bad" : "ok", true), pill("WAF: detect only", "warn")],
      tools: [seg(RANGE_OPTS, range, (v) => setParam("range", v)), ibtn("Refresh", "refresh", () => K.render()), linkBtn("Run review", "scan", "#/projects/" + p.slug + "/reviews")] }));
    const tot = t.high + t.medium + t.low;
    root.append(kpis([
      { label: "Security events", value: num(tot), foot: "of " + num(t.requests) + " requests", tone: tot ? "warn" : "ok", spark: d.series.map((x) => x.high + x.medium + x.low), sparkColor: "var(--c4)" },
      { label: "High", value: num(t.high), foot: "traversal · SQLi · command", tone: t.high ? "bad" : "" },
      { label: "Medium", value: num(t.medium), foot: "probes · script injection", tone: t.medium ? "warn" : "" },
      { label: "Low", value: num(t.low), foot: "scanner user agents" },
      { label: "Flagged clients", value: num(t.clients_flagged), foot: "masked networks" },
      { label: "4xx responses", value: num(t.errors_4xx), foot: t.requests ? pct(t.errors_4xx / t.requests) + " of requests" : "—" },
      { label: "Bursts", value: num(d.bursts.length), foot: "> " + d.burst_threshold + " req/min from one client", tone: d.bursts.length ? "warn" : "" },
    ]));
    const times = d.series.map((x) => x.t);
    const ss = [{ name: "High", values: d.series.map((x) => x.high), color: "var(--c4)", type: "bar" }, { name: "Medium", values: d.series.map((x) => x.medium), color: "var(--c3)", type: "bar" }, { name: "Low", values: d.series.map((x) => x.low), color: "var(--c6)", type: "bar" }];
    const tl = panel("Threat timeline", { actions: [legend(ss)], body: tsChart({ times, series: ss, stacked: true, height: 200, empty: "No security events in this period." }) });
    const sevP = panel("Severity", { body: donut([{ label: "High", value: t.high, color: "var(--c4)" }, { label: "Medium", value: t.medium, color: "var(--c3)" }, { label: "Low", value: t.low, color: "var(--c6)" }], num(tot), "events") });
    const fw = panel("Firewall", { flush: true, body: [na("No WAF on this server", "Requests are inspected and logged, not blocked.", null, "alert"),
      kvList([["Mode", "detect · log"], ["Blocking", "<span style='color:var(--warn)'>not available</span>"], ["Rate limiting", "<span class='dim'>not available</span>"], ["Burst threshold", d.burst_threshold + " req/min"]])] });
    root.append(grid([6, tl], [3, sevP], [3, fw]));
    if (d.serving.mode !== "codeskys") root.append(na(d.serving.mode === "direct" ? "Requests to this app do not pass through Codeskys" : "No production deployment",
      d.serving.mode === "direct" ? "Container apps are reached on their own port, so request inspection covers only uploaded sites and HTTP functions." : "Deploy the project to start inspecting requests.", null, "info"));

    const rules = panel("Detection rules", { meta: Object.keys(RULE_TEXT).length + " managed rules", flush: true, body: table([
      { label: "Rule", html: (r) => "<b>" + esc(r.title) + "</b><div class='dim' style='font-size:11.5px;white-space:normal'>" + esc(RULE_TEXT[r.rule] || "") + "</div>" },
      { label: "Severity", html: (r) => "<span class='ix-sev " + r.severity + "'>" + r.severity + "</span>" }, { label: "Action", html: () => "<span class='ix-code'>log</span>" },
      { label: "Matches", cls: "num", html: (r) => num(r.count) }, { label: "Last match", cls: "dim", html: (r) => r.last ? esc(timeAgo(r.last)) : "—" }], d.rules) });
    const clientsP = panel("Top clients", { flush: true, body: table([{ label: "Client", cls: "mono", key: "client" }, { label: "Scope", cls: "dim", key: "scope" }, { label: "Requests", cls: "num", html: (r) => num(r.n) },
      { label: "Errors", cls: "num", html: (r) => num(r.errors) }, { label: "Flagged", html: (r) => { const c = d.clients.find((x) => x.client === r.client); return c ? "<span class='ix-sev medium'>" + c.events + "</span>" : "—"; } }], d.top_clients, { max: 300, empty: "No requests in this period." }) });
    const hits = el("div", "ix-pb"); hits.append(el("div", "dim", "<div style='font-size:10.5px;letter-spacing:.07em;text-transform:uppercase;font-weight:650;margin-bottom:8px'>Matches per rule</div>"), hbars(d.rules.map((r) => ({ label: r.rule, value: r.count, color: r.severity === "high" ? "var(--c4)" : r.severity === "medium" ? "var(--c3)" : "var(--c6)" }))));
    clientsP.append(hits);
    root.append(grid([7, rules], [5, clientsP]));

    const evP = panel("Request inspection", { meta: d.events.length + " flagged requests", flush: true });
    const sevSel = el("select", "input"); sevSel.style.cssText = "height:28px;width:auto;font-size:12px"; sevSel.innerHTML = "<option value=''>All severities</option><option>high</option><option>medium</option><option>low</option>";
    const q = el("input", "input"); q.type = "search"; q.placeholder = "Filter path, client, rule"; q.style.cssText = "height:28px;width:220px;font-size:12px";
    evP.actions.append(q, sevSel);
    const drawEv = () => {
      const term = q.value.trim().toLowerCase();
      const rows = d.events.filter((e) => (!sevSel.value || e.severity === sevSel.value) && (!term || (e.path + " " + e.query + " " + e.client + " " + e.signals.join(" ")).toLowerCase().includes(term)));
      evP.body.innerHTML = "";
      evP.body.append(table([{ label: "Time", cls: "mono dim", html: (r) => esc(mday(r.ts) + " " + clockTime(r.ts)) }, { label: "Severity", html: (r) => "<span class='ix-sev " + r.severity + "'>" + r.severity + "</span>" },
        { label: "Rules", html: (r) => r.signals.map((s) => "<span class='ix-code'>" + esc(s) + "</span>").join(" ") }, { label: "Method", cls: "mono", key: "method" },
        { label: "Request", html: (r) => "<span class='ix-mono ell' style='display:inline-block;max-width:300px'>" + esc(r.path + (r.query ? "?" + r.query : "")) + "</span>" }, { label: "Status", html: (r) => sc(r.status) },
        { label: "Client", cls: "mono", key: "client" }, { label: "Action", html: () => "<span class='ix-code'>logged</span>" }], rows,
        { max: 440, empty: d.serving.mode === "codeskys" ? "No request matched a detection rule in this period." : "No inspected traffic.", onRow: (r) => drawer("Security event", [
          ["Verdict", "<span class='ix-sev " + r.severity + "'>" + r.severity + "</span> &nbsp;Logged and served (detect mode)"],
          ["Matched rules", el("div", "", r.signals.map((s) => "<div style='margin:3px 0'><span class='ix-code'>" + esc(s) + "</span> <span class='dim'>" + esc(RULE_TEXT[s] || "") + "</span></div>").join(""))],
          ["Request line", pre(r.method + " " + r.path + (r.query ? "?" + r.query : ""))], ["Decoded", pre(safeDecode(r.path + (r.query ? "?" + r.query : "")))],
          ["Context", kvList([["Time", esc(dateTime(r.ts))], ["Status", sc(r.status)], ["Server time", ms(r.ms)], ["Client", esc(r.client) + " · " + esc(r.scope)], ["Agent", esc(r.ua_class)]])], ["User-Agent", pre(r.ua || "(none)")]]) }));
    };
    q.oninput = drawEv; sevSel.onchange = drawEv; drawEv(); root.append(evP);

    const hdr = panel("Response security headers", { meta: d.headers.length ? "applied to every response of the live site" : "", flush: true, body: d.headers.length ? table([{ label: "Header", cls: "mono", key: "name" }, { label: "Value", html: (r) => "<span class='ix-mono wrap'>" + esc(r.value) + "</span>", cls: "wrap" }, { label: "Effect", cls: "wrap dim", key: "why" }], d.headers.concat(d.custom_headers.map((c) => ({ name: c.name, value: c.value, why: "site _headers · " + c.pattern }))))
      : na("Headers are set by the app itself", "Codeskys adds these headers only to sites it serves. A container app sends its own headers.", null, "info") });
    const sec = ps.review_findings;
    const postureP = panel("Security posture", { flush: true, body: checks([
      [ps.https ? "ok" : "warn", "HTTPS on the public address", ps.https ? "TLS terminates at the Codeskys proxy" : "This server runs on plain HTTP (local)", ps.https ? "on" : "off"],
      [ps.owner_mfa ? "ok" : "warn", "Owner two-step sign-in", ps.owner || "", ps.owner_mfa ? "enabled" : "off"],
      [ps.webhook_secret ? "ok" : "na", "Deploy hook signing secret", "verifies Git push webhooks", ps.webhook_secret ? "set" : "not set"],
      ["ok", "Secret environment variables", "encrypted at rest, masked in logs", ps.secret_env_vars + " of " + ps.env_vars],
      [Object.keys(ps.members).length ? "ok" : "na", "Project members", Object.entries(ps.members).map(([k, v]) => v + " " + k).join(" · ") || "owner only", String(Object.values(ps.members).reduce((a, b) => a + b, 0) + 1)],
      [ps.review ? (sec.length ? "warn" : "ok") : "na", "Source security review", ps.review ? "review #" + ps.review.id + " · " + timeAgo(ps.review.at) : "no review run yet", ps.review ? sec.length + " findings" : "—"],
      ["na", "Preview password protection", "not available on this server", "—"], ["na", "Dependency vulnerability feed", "no offline advisory database", "—"]]) });
    root.append(grid([7, hdr], [5, postureP]));
    if (sec.length) root.append(panel("Review findings · security", { flush: true, body: table([{ label: "Severity", html: (r) => "<span class='ix-sev " + (r.severity === "critical" ? "high" : r.severity) + "'>" + esc(r.severity) + "</span>" }, { label: "Finding", cls: "wrap", html: (r) => "<b>" + esc(r.title) + "</b><div class='dim'>" + esc(r.detail || "") + "</div>" }, { label: "Fix", cls: "wrap dim", html: (r) => esc(r.fix || "") }], sec) }));
  });
  function safeDecode(s) { try { return decodeURIComponent(decodeURIComponent(s)); } catch (e) { try { return decodeURIComponent(s); } catch (e2) { return s; } } }

  // ================================================================== DATABASE STUDIO
  routePage("database", "database", async (p, root) => {
    const d = await Api.get("/api/projects/" + p.slug + "/studio");
    const anyManaged = Object.values(d.engines || {}).some((e) => e.available);
    root.append(head({ icon: "cube", title: "Database studio", sub: d.deployment ? "source of deployment #" + d.deployment.number + " · SQLite " + d.sqlite_version : "SQLite " + d.sqlite_version,
      pills: [pill(d.files.length + " SQLite file" + (d.files.length === 1 ? "" : "s"), d.files.length ? "ok" : "", d.files.length ? true : false), pill(d.managed.length + " managed", d.managed.length ? "info" : ""), pill(anyManaged ? "Managed service online" : "Managed service not configured", anyManaged ? "ok" : "warn", true)],
      tools: [ibtn("Refresh", "refresh", () => K.render())] }));

    let current = d.files[0] ? d.files[0].path : null, schema = null;
    const tree = el("div", "ix-tree");
    const right = el("div", ""); right.style.cssText = "display:flex;flex-direction:column;min-width:0";
    const info = el("div", "");
    const editorBox = el("div", ""); const results = el("div", "");
    const rtabs = el("div", "ix-tabs"); let rtab = "results", lastResult = null;
    [["results", "Results"], ["plan", "Query plan"], ["er", "Schema diagram"], ["ddl", "DDL"]].forEach(([k, l]) => { const b = el("button", k === rtab ? "on" : "", esc(l)); b.type = "button"; b.onclick = () => { rtab = k; rtabs.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); drawResults(); }; rtabs.append(b); });
    const status = el("div", "ix-mono dim"); status.style.cssText = "font-size:11.5px;padding:6px 12px;border-top:1px solid var(--line);display:flex;gap:16px";
    const history = []; try { JSON.parse(localStorage.getItem("ix-sql-" + p.slug) || "[]").forEach((x) => history.push(x)); } catch (e) { /* storage blocked */ }
    const ed = editor("SELECT name, type FROM sqlite_master\nWHERE type IN ('table', 'view')\nORDER BY name;", "sql", { onRun: run, height: 210 });
    const runB = ibtn("Run", "play", run, "pri"); runB.title = "Run (Ctrl+Enter)";
    const fmtB = ibtn("Format", "book", () => ed.setValue(formatSql(ed.value())));
    const histSel = el("select", "input"); histSel.style.cssText = "height:28px;width:130px;font-size:12px";
    const fillHist = () => { histSel.innerHTML = "<option value=''>History (" + history.length + ")</option>" + history.map((h, i) => "<option value='" + i + "'>" + esc(h.slice(0, 60)) + "</option>").join(""); };
    histSel.onchange = () => { if (histSel.value !== "") ed.setValue(history[+histSel.value]); histSel.value = ""; }; fillHist();
    const edHead = el("header", "ix-ph", "<h3>Query</h3><span class='ix-meta' title='" + d.limits.rows + " rows · " + d.limits.seconds + " s limit'>read-only</span>"); const edAct = el("div", "ix-act"); edAct.append(histSel, fmtB, runB); edHead.append(edAct);
    editorBox.append(edHead, ed);
    const resWrap = el("div", ""); resWrap.style.cssText = "display:flex;flex-direction:column;min-height:0;overflow:hidden";
    resWrap.append(rtabs, results, status);
    const center = el("section", "ix-panel ix-studio-pane");
    center.append(split(editorBox, resWrap, { dir: "v", size: 252, min: 120, key: "sql" }));
    center.firstChild.style.height = "100%"; center.firstChild.style.flex = "1";

    const left = panel("Explorer", { flush: true, body: tree }); left.classList.add("ix-studio-pane"); left.body.style.overflow = "auto";
    const infoP = panel("Database", { flush: true, body: info }); infoP.classList.add("ix-studio-pane"); infoP.body.style.overflow = "auto";
    const mid = split(left, center, { dir: "h", size: 270, min: 200, key: "studio" });
    const layout = el("div", "ix-grid"); mid.classList.add("c-9"); infoP.classList.add("c-3"); layout.append(mid, infoP); root.append(layout);
    if (!can(p) || !d.can_query) ed.querySelector("textarea").readOnly = true;

    function drawTree() {
      tree.innerHTML = "";
      tree.append(el("div", "tg", "SQLite in deployed source"));
      if (!d.files.length) tree.append(el("div", "ix-empty", esc(d.reason || "No SQLite database files (.db, .sqlite, .sqlite3) in the stored source.")));
      d.files.forEach((f) => {
        const n = el("div", "tn" + (f.path === current ? " on" : ""), svg("cube", "sm") + "<span class='ix-mono'>" + esc(f.path) + "</span><small>" + bytes(f.bytes) + "</small>");
        n.onclick = () => { current = f.path; loadSchema(); }; tree.append(n);
        if (f.path === current && schema) schema.tables.forEach((t) => {
          const tn = el("div", "tn", svg(t.type === "view" ? "eye" : "folder", "sm") + esc(t.name) + "<small>" + (t.rows == null ? "" : num(t.rows)) + "</small>"); tn.style.paddingLeft = "24px";
          const cols = el("div", "cols hidden");
          const fk = new Set(t.foreign_keys.map((x) => x.from));
          t.columns.forEach((c) => cols.append(el("div", "tn", (c.pk ? "<span class='pk'>PK</span>" : fk.has(c.name) ? "<span class='fk'>FK</span>" : "<span style='width:14px;display:inline-block'></span>") + esc(c.name) + "<small>" + esc((c.type || "").toLowerCase()) + "</small>")));
          tn.onclick = () => { cols.classList.toggle("hidden"); ed.setValue("SELECT *\nFROM \"" + t.name.replace(/"/g, '""') + "\"\nLIMIT 100;"); };
          tn.ondblclick = run;
          tree.append(tn, cols);
        });
      });
      tree.append(el("div", "tg", "Managed databases"));
      if (!d.managed.length) tree.append(el("div", "", "<div class='tn' style='cursor:default'>" + svg("lock", "sm") + "<span class='dim'>" + (anyManaged ? "None created" : "Service not configured") + "</span></div>"));
      d.managed.forEach((m) => tree.append(el("div", "tn", svg("cube", "sm") + "<span class='ix-mono'>" + esc(m.db_name) + "</span><small>" + esc(m.engine) + "</small>")));
    }
    function drawInfo() {
      info.innerHTML = "";
      if (!schema) { info.append(d.files.length ? el("div", "ix-empty", "Loading…") : na("No database to inspect", d.reason || "Add a SQLite file to the upload to browse it here.", null, "info")); }
      else {
        const tables = schema.tables.filter((t) => t.type === "table"), rows = tables.reduce((s, t) => s + (t.rows || 0), 0);
        info.append(kpis([{ label: "Tables", value: num(tables.length), foot: (schema.tables.length - tables.length) + " views" }, { label: "Rows", value: num(rows), foot: "all tables" }]));
        info.append(kvList([["File", "<span title='" + esc(schema.path) + "'>" + esc(schema.path) + "</span>"], ["Size", bytes(schema.bytes)], ["Page size", num(schema.info.page_size)], ["Pages", num(schema.info.page_count)], ["Free pages", num(schema.info.freelist_count)],
          ["Encoding", esc(schema.info.encoding)], ["Journal", esc(schema.info.journal_mode)], ["User version", num(schema.info.user_version)], ["Indexes", num(tables.reduce((s, t) => s + t.indexes.length, 0))], ["Foreign keys", num(tables.reduce((s, t) => s + t.foreign_keys.length, 0))], ["Triggers", num(schema.triggers.length)]]));
        const h = el("div", "", "<div class='ix-ph'><h3>Table sizes</h3></div>"); const hb = el("div", "ix-pb"); hb.append(hbars(tables.slice().sort((a, b) => (b.rows || 0) - (a.rows || 0)).slice(0, 12).map((t) => ({ label: t.name, value: t.rows || 0 })))); h.append(hb); info.append(h);
      }
      const m = el("div", "", "<div class='ix-ph'><h3>Managed engines</h3></div>");
      m.append(table([{ label: "Engine", html: (r) => esc(r.label) }, { label: "State", html: (r) => r.available ? pill("available", "ok", true) : pill("off", "", true) }], Object.values(d.engines || {})));
      info.append(m);
    }
    function drawResults() {
      results.innerHTML = ""; results.style.cssText = "flex:1;min-height:0;overflow:auto";
      if (rtab === "er") { results.append(schema ? erDiagram(schema.tables) : el("div", "ix-empty", "Open a database to draw its schema.")); return; }
      if (rtab === "ddl") { results.append(schema ? codeView(schema.tables.map((t) => (t.sql || "") + ";").join("\n\n"), "sql", 2000) : el("div", "ix-empty", "Open a database to see its DDL.")); return; }
      if (!lastResult) { results.append(el("div", "ix-empty", d.files.length ? "Run a query to see results. Ctrl+Enter runs the editor." : "No database to query.")); return; }
      if (lastResult.error) { results.append(na("Query failed", lastResult.error, null, "alert")); return; }
      if (rtab === "plan") { results.append(lastResult.plan.length ? table([{ label: "Id", cls: "num", key: "id" }, { label: "Parent", cls: "num", key: "parent" }, { label: "Detail", cls: "mono wrap", key: "detail" }], lastResult.plan) : el("div", "ix-empty", "No plan for this statement.")); return; }
      const cols = lastResult.columns.map((c, i) => ({ label: c, cls: "mono", html: (r) => r[i] == null ? "<span class='dim'>NULL</span>" : typeof r[i] === "number" ? "<span style='color:var(--c3)'>" + esc(r[i]) + "</span>" : esc(String(r[i])) }));
      results.append(cols.length ? table([{ label: "#", cls: "num dim", html: (_, i) => String(i + 1) }].concat(cols), lastResult.rows, { empty: "The query returned no rows." }) : el("div", "ix-empty", "Statement ran; no result set."));
    }
    async function loadSchema() {
      schema = null; drawTree(); drawInfo();
      if (!current || !d.can_query) { if (!d.can_query && current) info.prepend(na("Read access only", "Viewing data needs the developer role on this project.", null, "lock")); return; }
      try { schema = await Api.get("/api/projects/" + p.slug + "/studio/schema?path=" + encodeURIComponent(current)); }
      catch (e) { info.innerHTML = ""; info.append(na("Cannot open the database", e.message, null, "alert")); return; }
      const big = schema.tables.filter((t) => t.type === "table").sort((a, b) => (b.rows || 0) - (a.rows || 0))[0];
      if (big && !lastResult) ed.setValue("SELECT *\nFROM \"" + big.name.replace(/"/g, '""') + "\"\nLIMIT 100;");
      drawTree(); drawInfo(); drawResults();
    }
    async function run() {
      if (!current) return toast("No database selected", "error");
      const sql = ed.value().trim(); if (!sql) return;
      K.spin(runB, "Running…"); status.textContent = "running…";
      try { lastResult = await Api.post("/api/projects/" + p.slug + "/studio/query", { path: current, sql }); if (rtab !== "plan") rtab = "results"; }
      catch (e) { lastResult = { error: e.message }; }
      K.unspin(runB);
      rtabs.querySelectorAll("button").forEach((x, i) => x.classList.toggle("on", ["results", "plan", "er", "ddl"][i] === rtab));
      status.innerHTML = lastResult.error ? "<span style='color:var(--bad)'>error</span>" : "<span>" + num(lastResult.row_count) + " rows" + (lastResult.truncated ? " (limit reached)" : "") + "</span><span>" + ms(lastResult.elapsed_ms) + "</span><span>" + esc(current) + "</span>";
      if (!lastResult.error) { const i = history.indexOf(sql); if (i >= 0) history.splice(i, 1); history.unshift(sql); history.splice(20); try { localStorage.setItem("ix-sql-" + p.slug, JSON.stringify(history)); } catch (e) { /* ignore */ } fillHist(); }
      drawResults();
    }
    drawTree(); drawInfo(); drawResults(); await loadSchema();
    if (current && d.can_query) run();
    // The managed database workflows (create, rotate, usage) stay as they were.
    const mg = await K.databasesCard(p); mg.style.marginTop = "0"; root.append(mg);
  });
  function formatSql(s) { return s.replace(/\s+/g, " ").replace(/\s*(\bselect\b|\bfrom\b|\bwhere\b|\bgroup by\b|\border by\b|\bhaving\b|\blimit\b|\b(?:left |inner |right |cross )?join\b|\bunion\b)\s*/gi, (m) => "\n" + m.trim().toUpperCase() + " ").replace(/\s*\band\b\s*/gi, "\n  AND ").trim(); }

  // ================================================================== PIPELINES
  const PL_CLS = { success: "ok", passed: "ok", ready: "ok", done: "ok", failed: "bad", error: "bad", cancelled: "def", running: "run", building: "run", queued: "wait", pending: "wait", waiting_approval: "wait", skipped: "def" };
  const PL_DOT = { ok: "ok", bad: "bad", run: "info pulse", wait: "warn", def: "" };
  function jobsGraph(jobs, onNode) {
    // jobs: [{ name, stage, needs, status?, duration_ms? }]; stage order = first appearance; needs override the column.
    const stages = []; jobs.forEach((j) => { if (!stages.includes(j.stage)) stages.push(j.stage); });
    const col = {}; const by = Object.fromEntries(jobs.map((j) => [j.name, j]));
    const c = (j, seen = new Set()) => { if (col[j.name] != null) return col[j.name]; if (seen.has(j.name)) return 0; seen.add(j.name);
      const base = stages.indexOf(j.stage); const dep = (j.needs || []).map((n) => by[n]).filter(Boolean).map((x) => c(x, seen) + 1);
      return (col[j.name] = Math.max(base, ...dep, 0)); };
    jobs.forEach((j) => c(j));
    const nodes = jobs.map((j) => { const cls = j.status ? PL_CLS[j.status] || "def" : "def"; return { id: j.name, label: j.name, col: col[j.name], cls, dot: PL_DOT[cls], meta: j.image || j.stage, sub: j.duration_ms != null ? duration(j.duration_ms) : (j.status || "defined").replace("_", " "), job: j }; });
    const edges = [];
    jobs.forEach((j) => { const needs = (j.needs && j.needs.length) ? j.needs : jobs.filter((x) => stages.indexOf(x.stage) === stages.indexOf(j.stage) - 1).map((x) => x.name);
      needs.forEach((n) => edges.push([n, j.name, j.status ? (PL_CLS[j.status] === "run" ? "run" : PL_CLS[by[n] && by[n].status] === "ok" ? "ok" : "") : ""])); });
    const maxCol = Math.max(0, ...Object.values(col));
    const colStage = Array.from({ length: maxCol + 1 }, (_, i) => (jobs.find((j) => col[j.name] === i) || {}).stage || "");
    return dag(nodes, edges, { onNode, stages: colStage });
  }
  function deployGraph(dep, stages) {
    const order = (stages || []).map((s) => s.stage);
    const list = order.length ? stages : [];
    const failed = dep.status === "failed";
    return list.map((s, i) => ({ name: s.stage, stage: "step " + (i + 1), needs: i ? [list[i - 1].stage] : [], status: s.errors && failed && i === list.length - 1 ? "failed" : (dep.status === "building" && i === list.length - 1 ? "running" : failed && i === list.length - 1 ? "failed" : "success"),
      duration_ms: new Date(s.end) - new Date(s.start), image: s.lines + " log lines" }));
  }
  routePage("pipelines", "pipelines", async (p, root) => {
    const [d, rn] = await Promise.all([Api.get("/api/projects/" + p.slug + "/pipelines"), Api.get("/api/projects/" + p.slug + "/runners")]);
    const editable = can(p);
    let config = null;
    if (d.yaml) { try { const v = await Api.post("/api/projects/" + p.slug + "/pipelines/validate", { yaml: d.yaml }); if (v.ok) config = v.config; } catch (e) { /* shown below */ } }
    const last = d.runs[0];
    root.append(head({ icon: "branch", title: "Pipelines", sub: "codeskys.yml" + (config ? " · " + Object.keys(config.jobs).length + " jobs" : ""),
      pills: [pill(d.available ? "Runner online" : "Runner not configured", d.available ? "ok" : "warn", true), last ? pill("Last run #" + last.number + " · " + last.status, PL_CLS[last.status] === "ok" ? "ok" : PL_CLS[last.status] === "bad" ? "bad" : "info", true) : ""],
      tools: [ibtn("Refresh", "refresh", () => K.render()), editable && d.available && d.yaml ? ibtn("Run pipeline", "play", async () => { try { const r = await Api.post("/api/projects/" + p.slug + "/pipelines/runs", {}); K.go("#/projects/" + p.slug + "/pipelines/" + r.run.id); } catch (e) { toast(e.message, "error"); } }, "pri") : null] }));
    const runs = d.runs, fin = runs.filter((r) => ["success", "passed", "failed", "cancelled"].includes(r.status));
    const deps = rn.deployments, depDone = deps.filter((x) => ["ready", "failed", "expired"].includes(x.status));
    root.append(kpis([
      { label: "Pipeline runs", value: num(runs.length), foot: d.available ? "latest 30" : "runner not configured" },
      { label: "Run success", value: fin.length ? pct(fin.filter((r) => PL_CLS[r.status] === "ok").length / fin.length, 0) : "—", foot: fin.length + " finished" },
      { label: "Deploy pipelines", value: num(deps.length), foot: "build → deploy runs", spark: depDone.slice(0, 20).reverse().map((x) => (x.duration_ms || 0) / 1000) },
      { label: "Deploy success", value: depDone.length ? pct(depDone.filter((x) => x.status !== "failed").length / depDone.length, 0) : "—", foot: depDone.length + " finished", tone: depDone.some((x) => x.status === "failed") ? "warn" : "ok" },
      { label: "Median build", value: depDone.length ? duration(median(depDone.map((x) => x.duration_ms || 0))) : "—", foot: "deployments" },
      { label: "Secrets", value: num(d.secrets.length), foot: "pipeline secrets" },
    ]));

    // Definition graph (codeskys.yml) and the executed deployment pipeline (stages from the build log).
    const detail = el("div", "");
    const showJob = (n) => { detail.innerHTML = ""; const j = n.job; detail.append(kvList([["Job", esc(j.name)], ["Stage", esc(j.stage)], ["Needs", esc((j.needs || []).join(", ") || "—")], ["Image", esc(j.image || "—")], ["Status", esc(j.status || "defined")], ["Duration", j.duration_ms != null ? duration(j.duration_ms) : "—"]]));
      if (j.run) detail.append(codeView([].concat(j.run).join("\n"), "yaml", 200)); };
    const defJobs = config ? Object.entries(config.jobs).map(([name, j]) => ({ name, stage: j.stage || "test", needs: j.needs || [], image: j.image, run: j.run, status: null })) : [];
    const defP = panel("Pipeline graph", { meta: config ? "definition · codeskys.yml" : "no valid codeskys.yml", flush: true, body: config ? jobsGraph(defJobs, showJob) : na("No pipeline defined", d.problem || "Write a codeskys.yml below and save it to draw the pipeline.", null, "info") });
    const detP = panel("Job", { flush: true, body: detail }); detail.append(el("div", "ix-empty", "Select a job in the graph."));
    if (config) root.append(grid([9, defP], [3, detP]));

    const latest = deps[0];
    if (latest) {
      const st = rn.stages[String(latest.id)] || [];
      const g = deployGraph(latest, st);
      const logBox = terminal([], { title: "deployment #" + latest.number + " · build log", max: 300, empty: "Loading log…" });
      const exP = panel("Deployment pipeline · #" + latest.number, { meta: latest.status + " · " + (latest.trigger || "") + " · " + timeAgo(latest.created_at), flush: true, actions: [linkBtn("Open deployment", "external", "#/projects/" + p.slug + "/deployments/" + latest.id)],
        body: g.length ? jobsGraph(g, (n) => logBox.update(allLogs.filter((l) => l.stage === n.id))) : na("No stage timing", "This deployment's log has no stage markers.", null, "info") });
      let allLogs = [];
      const tlRows = deps.slice(0, 10).map((x) => { const s = rn.stages[String(x.id)] || []; return { label: "#" + x.number + " " + x.status, right: x.duration_ms ? duration(x.duration_ms) : "", segs: s.length ? s.map((y) => ({ from: y.start, to: y.end, cls: x.status === "failed" ? "bad" : x.status === "building" ? "run" : "ok", title: "#" + x.number + " · " + y.stage })) : (x.started_at ? [{ from: x.started_at, to: x.finished_at, cls: x.status === "failed" ? "bad" : "ok" }] : []) }; }).filter((r) => r.segs.length);
      const tl = panel("Execution timeline", { meta: "stages per deployment, from the build log", flush: true, body: gantt(tlRows) });
      root.append(grid([8, exP], [4, tl]));
      const lp = panel("Job log", { flush: true, body: logBox, actions: [linkBtn("Download", "download", "/api/deployments/" + latest.id + "/logs?download=1")] }); root.append(lp);
      Api.get("/api/deployments/" + latest.id + "/logs").then((r) => { allLogs = r.logs; logBox.update(r.logs); }).catch((e) => logBox.update([{ line: e.message, level: "error" }]));
    }

    // Runs table
    const runsP = panel("Pipeline runs", { meta: runs.length + " runs", flush: true, body: table([{ label: "Run", html: (r) => "<b>#" + r.number + "</b>" }, { label: "Status", html: (r) => pill(r.status, PL_CLS[r.status] === "ok" ? "ok" : PL_CLS[r.status] === "bad" ? "bad" : "info", true) }, { label: "Trigger", key: "trigger" }, { label: "Branch", cls: "mono", key: "branch" }, { label: "Commit", cls: "mono", html: (r) => esc((r.commit_sha || "").slice(0, 7) || "—") }, { label: "Started", cls: "dim", html: (r) => esc(timeAgo(r.created_at)) }],
      runs, { empty: d.available ? "No runs yet." : "Runs appear here once a pipeline runner is configured (PIPELINES_RUNNER_URL).", onRow: (r) => K.go("#/projects/" + p.slug + "/pipelines/" + r.id) }) });
    // Config editor + secrets (the existing workflow)
    const yed = editor(d.yaml || "version: 1\non:\n  push: {branches: [main]}\n  manual: true\njobs:\n  test:\n    stage: test\n    image: " + d.images[0] + "\n    run: [\"npm ci\", \"npm test\"]\n", "yaml", { readOnly: !editable, height: 300 });
    const msg = el("div", "ix-mono"); msg.style.cssText = "font-size:12px;padding:6px 12px;border-top:1px solid var(--line)"; if (d.problem) msg.innerHTML = "<span style='color:var(--bad)'>Saved config has problems: " + esc(d.problem) + "</span>"; else msg.innerHTML = "<span class='dim'>Allowed images: " + d.images.map(esc).join(", ") + "</span>";
    const cfgP = panel("codeskys.yml", { flush: true, body: [yed, msg], actions: editable ? [ibtn("Validate", "check", async () => { const r = await Api.post("/api/projects/" + p.slug + "/pipelines/validate", { yaml: yed.value() }); msg.innerHTML = r.ok ? "<span style='color:var(--live)'>Valid: " + Object.keys(r.config.jobs).length + " jobs.</span>" : "<span style='color:var(--bad)'>" + esc(r.error) + "</span>"; }),
      ibtn("Save", "check", async () => { try { await Api.put("/api/projects/" + p.slug + "/pipelines/config", { yaml: yed.value() }); toast("Pipeline saved"); K.render(); } catch (e) { msg.innerHTML = "<span style='color:var(--bad)'>" + esc(e.message) + "</span>"; } }, "pri")] : [] });
    const secBody = el("div", "");
    secBody.append(table([{ label: "Secret", cls: "mono", key: "k" }, { label: "", html: () => "<span class='dim'>encrypted · masked in logs</span>" }, { label: "", html: (r) => editable ? "<button class='ix-btn' data-k='" + esc(r.k) + "'>Delete</button>" : "" }], d.secrets.map((k) => ({ k })), { empty: "No pipeline secrets." }));
    secBody.querySelectorAll("button[data-k]").forEach((b) => (b.onclick = async () => { await Api.del("/api/projects/" + p.slug + "/pipelines/secrets/" + encodeURIComponent(b.dataset.k)); K.render(); }));
    if (editable) { const f = el("div", ""); f.style.cssText = "display:flex;gap:6px;padding:10px 12px"; const k = el("input", "input mono"); k.placeholder = "NAME"; k.style.cssText = "height:30px;width:170px;flex:none"; const v = el("input", "input"); v.type = "password"; v.placeholder = "value"; v.style.cssText = "height:30px;flex:1";
      f.append(k, v, ibtn("Add", "plus", async () => { try { await Api.put("/api/projects/" + p.slug + "/pipelines/secrets", { key: k.value.trim(), value: v.value }); K.render(); } catch (e) { toast(e.message, "error"); } })); secBody.append(f); }
    const secP = panel("Pipeline secrets", { flush: true, body: secBody });
    const col = el("div", ""); col.style.cssText = "display:flex;flex-direction:column;gap:12px"; col.append(runsP, secP);
    if (!config) cfgP.body.prepend(na("No pipeline defined", d.problem || "Write a codeskys.yml and save it to draw its job graph next to the deployment pipeline.", null, "info"));
    root.append(grid([7, cfgP], [5, col]));
  });
  function median(a) { const s = a.slice().sort((x, y) => x - y); return s.length ? s[Math.floor(s.length / 2)] : 0; }
  K.route("projects/:slug/pipelines/:runId", (a) => K.projectShell(a.slug, "pipelines", async (p, body) => {
    const root = ixRoot(); body.append(root);
    const r = (await Api.get("/api/projects/" + p.slug + "/pipelines/runs/" + a.runId)).run;
    const editable = can(p);
    root.append(head({ icon: "branch", title: "Pipeline #" + r.number, sub: r.trigger + " · " + (r.branch || "") + (r.pr_number ? " · PR #" + r.pr_number : ""), pills: [pill(r.status, PL_CLS[r.status] === "ok" ? "ok" : PL_CLS[r.status] === "bad" ? "bad" : "info", true)],
      tools: [linkBtn("All pipelines", "branch", "#/projects/" + p.slug + "/pipelines"), editable && ["running", "cancelling"].includes(r.status) ? ibtn("Cancel", "x", async () => { await Api.post("/api/projects/" + p.slug + "/pipelines/runs/" + r.id + "/cancel"); K.render(); }) : null,
        editable && ["failed", "cancelled"].includes(r.status) ? ibtn("Re-run failed jobs", "refresh", async () => { await Api.post("/api/projects/" + p.slug + "/pipelines/runs/" + r.id + "/retry"); K.render(); }) : null, ibtn("Refresh", "refresh", () => K.render())] }));
    const logBox = terminal([], { title: "select a job", max: 360 });
    const detail = el("div", "");
    const show = (n) => { const j = n.job; logBox.update((j.log || "").split("\n").map((line) => ({ line }))); detail.innerHTML = "";
      detail.append(kvList([["Job", esc(j.name)], ["Stage", esc(j.stage)], ["Needs", esc((j.needs || []).join(", ") || "—")], ["Environment", esc(j.environment || "—")], ["Status", esc(j.status)], ["Duration", j.duration_ms != null ? duration(j.duration_ms) : "—"]]));
      if (j.status === "waiting_approval" && editable) detail.append(ibtn("Approve" + (j.environment === "production" ? " production deploy" : ""), "check", async () => { try { await Api.post("/api/projects/" + p.slug + "/pipelines/runs/" + r.id + "/jobs/" + j.id + "/approve"); toast("Approved"); K.render(); } catch (e) { toast(e.message, "error"); } }, "pri"));
      if (j.deployment_id) detail.append(linkBtn("Deployment created", "external", "#/projects/" + p.slug + "/deployments/" + j.deployment_id));
      if (j.artifact && editable) { const l = el("a", "ix-btn", svg("download", "sm") + "Artifacts (" + bytes(j.artifact.size) + ")"); l.href = "/api/projects/" + p.slug + "/pipelines/artifacts/" + j.artifact.id; detail.append(l); } };
    root.append(grid([9, panel("Pipeline graph", { flush: true, body: jobsGraph(r.jobs, show) })], [3, panel("Job", { flush: true, body: detail })]));
    detail.append(el("div", "ix-empty", "Select a job in the graph."));
    root.append(panel("Execution timeline", { flush: true, body: gantt(r.jobs.filter((j) => j.started_at).map((j) => ({ label: j.name, right: j.duration_ms != null ? duration(j.duration_ms) : "", segs: [{ from: j.started_at, to: j.finished_at, cls: PL_CLS[j.status] || "" }] }))) }));
    root.append(panel("Job log", { flush: true, body: logBox }));
  }));

  // ================================================================== BUILD RUNNERS
  routePage("agents", "agents", async (p, root) => {
    let hours = 24;
    const d = await Api.get("/api/projects/" + p.slug + "/runners?hours=" + hours);
    const online = d.runners.filter((r) => r.state === "online").length;
    const active = d.deployments.filter((x) => ["queued", "building"].includes(x.status));
    root.append(head({ icon: "terminal", title: "Build runners", sub: "build limits " + d.build_limits.memory + " · " + d.build_limits.cpus + " CPU",
      pills: [pill(online + " of " + d.runners.length + " runners online", online === d.runners.length ? "ok" : "warn", true), pill(active.length ? active.length + " running" : "idle", active.length ? "info" : "", active.length ? "pulse" : true)],
      tools: [ibtn("Refresh", "refresh", () => K.render()), linkBtn("Deployments", "deployments", "#/projects/" + p.slug + "/deployments")] }));
    const done = d.deployments.filter((x) => ["ready", "failed", "expired"].includes(x.status));
    const failed = done.filter((x) => x.status === "failed").length;
    const hostLast = d.host[d.host.length - 1];
    const waits = d.deployments.filter((x) => x.started_at).map((x) => new Date(x.started_at) - new Date(x.created_at)).filter((x) => x >= 0);
    root.append(kpis([
      { label: "Active jobs", value: num(active.length), foot: d.queue.filter((q) => q.state === "pending").length + " pending in queue", tone: active.length ? "" : "" },
      { label: "Jobs run", value: num(d.deployments.length), foot: "last " + d.deployments.length + " deployments", spark: done.slice(0, 30).reverse().map((x) => (x.duration_ms || 0) / 1000) },
      { label: "Failure rate", value: done.length ? pct(failed / done.length, 0) : "—", foot: failed + " failed of " + done.length, tone: failed ? "warn" : "ok" },
      { label: "Median duration", value: done.length ? duration(median(done.map((x) => x.duration_ms || 0))) : "—", foot: "p95 " + (done.length ? duration(pctl(done.map((x) => x.duration_ms || 0), .95)) : "—") },
      { label: "Queue wait", value: waits.length ? duration(median(waits)) : "—", foot: "created → started (median)" },
      { label: "Host CPU", value: hostLast && hostLast.cpu != null ? hostLast.cpu.toFixed(0) + "%" : "—", foot: hostLast ? "sampled " + timeAgo(hostLast.ts) : "no samples", spark: d.host.map((x) => x.cpu || 0), sparkColor: "var(--c3)" },
      { label: "Host memory", value: hostLast && hostLast.mem != null ? hostLast.mem.toFixed(0) + "%" : "—", foot: "of physical memory", spark: d.host.map((x) => x.mem || 0), sparkColor: "var(--c5)" },
    ]));
    const fleet = el("div", "ix-runners");
    d.runners.forEach((r) => {
      const st = r.state === "online" ? ["online", "ok"] : r.state === "external" ? ["external", "info"] : r.state === "offline" ? ["offline", "bad"] : ["not configured", "warn"];
      const c = el("div", "ix-runner", "<header><i class='ix-dot " + st[1] + (r.state === "online" ? " pulse" : "") + "'></i><b>" + esc(r.name) + "</b>" + pill(st[0], st[1]) + "</header><p>" + esc(r.detail) + "</p>");
      const kv = el("div", "kvs"); const add = (a, b) => kv.insertAdjacentHTML("beforeend", "<span>" + esc(a) + "</span><b title='" + esc(b) + "'>" + esc(b) + "</b>");
      add("Role", r.kind);
      if (r.info && r.info.ok) { add("Docker", r.info.version || "—"); add("CPUs", String(r.info.cpus || "—")); add("Memory", num(r.info.memory_mb) + " MB"); add("Containers", String(r.info.containers_running ?? "—")); add("Reserved", num(r.reserved_mb) + " MB"); }
      if (r.info && !r.info.ok && r.info.error) add("Error", [].concat(r.info.error).join(" "));
      if (r.id === "deploy-worker") { add("Last job", r.last_activity ? timeAgo(r.last_activity) : "—"); add("Holding leases", String((r.active || []).length)); }
      c.append(kv); fleet.append(c);
    });
    root.append(panel("Runner fleet", { meta: d.runners.length + " runners", flush: true, body: fleet }));

    const times = d.host.map((x) => x.ts);
    const hs = [{ name: "CPU %", values: d.host.map((x) => x.cpu), color: "var(--c3)", type: "area" }, { name: "Memory %", values: d.host.map((x) => x.mem), color: "var(--c5)", type: "line" }];
    const hostP = panel("Host utilisation", { meta: "kova.sysmetrics samples · " + hours + " h", actions: [legend(hs)], body: tsChart({ times, series: hs, height: 200, fmtY: (v) => Math.round(v) + "%", empty: "No host samples yet: the worker records one every few minutes." }) });
    const qs = [{ name: "Building", values: d.host.map((x) => x.building), color: "var(--c1)", type: "bar" }, { name: "Queue depth", values: d.host.map((x) => x.queue), color: "var(--c2)", type: "line" }];
    const loadP = panel("Concurrency & queue", { meta: "whole server", actions: [legend(qs)], body: tsChart({ times, series: qs, height: 200 }) });
    root.append(grid([7, hostP], [5, loadP]));

    const stRows = d.deployments.slice(0, 12).map((x) => { const s = d.stages[String(x.id)] || []; return { label: "#" + x.number + " · " + x.status, right: x.duration_ms ? duration(x.duration_ms) : x.status === "building" ? "running" : "",
      segs: s.length ? s.map((y) => ({ from: y.start, to: y.end, cls: x.status === "failed" ? "bad" : x.status === "building" ? "run" : "ok", title: "#" + x.number + " · " + y.stage + " · " + y.lines + " lines" })) : (x.started_at ? [{ from: x.started_at, to: x.finished_at, cls: x.status === "failed" ? "bad" : "ok" }] : []) }; }).filter((r) => r.segs.length);
    const tlP = panel("Build execution timeline", { meta: "stage spans from the build logs", flush: true, body: gantt(stRows) });
    const qP = panel("Execution queue", { meta: d.queue.length + " jobs", flush: true, body: table([{ label: "Job", cls: "mono", html: (r) => "#" + r.id }, { label: "Kind", cls: "mono", key: "kind" }, { label: "State", html: (r) => pill(r.state, r.state === "done" ? "ok" : r.state === "failed" ? "bad" : r.state === "running" ? "info" : "warn", true) },
      { label: "Attempts", cls: "num", html: (r) => r.attempts + "/" + r.max_attempts }, { label: "Worker", cls: "mono dim", html: (r) => esc(r.worker || "—") }, { label: "Updated", cls: "dim", html: (r) => esc(timeAgo(r.updated_at)) }], d.queue.slice(0, 40), { max: 330, empty: "No jobs recorded for this project." }) });
    root.append(grid([7, tlP], [5, qP]));

    const logBox = terminal([], { title: "select a job", max: 340, empty: "Select a job to stream its log." });
    let follow = null;
    const showLog = async (x) => {
      logBox.querySelector(".ix-term-bar .ix-mono").textContent = "deployment #" + x.number + " · " + x.status;
      const load = async () => { try { const r = await Api.get("/api/deployments/" + x.id + "/logs"); logBox.update(r.logs); } catch (e) { logBox.update([{ line: e.message, level: "error" }]); } };
      follow = ["queued", "building"].includes(x.status) ? x.id : null; await load();
    };
    const hist = panel("Job history", { meta: d.deployments.length + " runs", flush: true, body: table([{ label: "Run", html: (r) => "<b>#" + r.number + "</b>" }, { label: "Status", html: (r) => K.statusChip(r.status) }, { label: "Target", key: "target" }, { label: "Trigger", key: "trigger" },
      { label: "Engine", cls: "mono dim", key: "provider" }, { label: "Commit", cls: "mono", html: (r) => esc((r.commit_sha || "").slice(0, 7) || "—") }, { label: "Wait", cls: "num", html: (r) => r.started_at ? duration(new Date(r.started_at) - new Date(r.created_at)) : "—" },
      { label: "Duration", cls: "num", html: (r) => r.duration_ms ? duration(r.duration_ms) : "—" }, { label: "Started", cls: "dim", html: (r) => esc(timeAgo(r.created_at)) }], d.deployments, { max: 380, onRow: showLog, empty: "No deployments yet." }) });
    root.append(grid([6, hist], [6, panel("Live build log", { flush: true, body: logBox })]));
    if (d.deployments[0]) showLog(active[0] || d.deployments[0]);
    live(null, 4000, async () => { if (!follow) return; const x = d.deployments.find((y) => y.id === follow); if (x) { try { const r = await Api.get("/api/deployments/" + x.id + "/logs"); logBox.update(r.logs); } catch (e) { /* keep */ } } });
  });
  function pctl(a, q) { const s = a.slice().sort((x, y) => x - y); return s.length ? s[Math.min(s.length - 1, Math.floor(s.length * q))] : 0; }

  // ================================================================== DOMAIN MANAGEMENT
  routePage("domains", "domains", async (p, root) => {
    const [d, mon] = await Promise.all([Api.get("/api/projects/" + p.slug + "/domains"), Api.get("/api/projects/" + p.slug + "/monitoring?range=24h").catch(() => null)]);
    const doms = d.domains, active = doms.filter((x) => x.status === "active"), custom = doms.filter((x) => !x.is_system);
    const primary = doms.find((x) => x.is_primary) || doms[0];
    const certs = Object.fromEntries(((mon && mon.certificates) || []).map((c) => [c.hostname.toLowerCase(), c]));
    root.append(head({ icon: "link", title: "Domain management", sub: primary ? primary.hostname : "",
      pills: [pill(active.length + " active", "ok", true), custom.length - custom.filter((x) => x.status === "active").length ? pill((custom.length - custom.filter((x) => x.status === "active").length) + " pending verification", "warn", true) : ""],
      tools: [ibtn("Refresh", "refresh", () => K.render()), can(p) ? ibtn("Add domain", "plus", () => K.addDomain(p), "pri") : null] }));
    const soon = Object.values(certs).filter((c) => c.expires_at && (new Date(c.expires_at) - Date.now()) < 14 * 86400000).length;
    root.append(kpis([{ label: "Hostnames", value: num(doms.length), foot: custom.length + " custom · " + (doms.length - custom.length) + " platform" },
      { label: "Verified", value: num(active.length), foot: "DNS ownership confirmed", tone: active.length === doms.length ? "ok" : "warn" },
      { label: "Primary", value: primary ? primary.hostname : "—", foot: "canonical address" },
      { label: "TLS certificates", value: num(Object.keys(certs).length), foot: soon ? soon + " expire within 14 days" : "checked daily", tone: soon ? "warn" : "" },
      { label: "Uptime 24 h", value: mon && mon.uptime.percent != null ? mon.uptime.percent.toFixed(2) + "%" : "—", foot: mon && mon.uptime.checks ? mon.uptime.checks + " probes · p50 " + ms(mon.uptime.p50_ms) : "no probes yet" }]));
    const flow = el("div", "ix-flow");
    const prod = p.production;
    flow.innerHTML = "<div class='fn'><b>Visitor</b><small>browser · DNS lookup</small></div><div class='fa'></div>" +
      "<div class='fn'><b>" + esc(primary ? primary.hostname : (p.live_url || "/live/" + p.slug + "/")) + "</b><small>" + (custom.length ? "CNAME → platform host" : "platform subdomain") + "</small></div><div class='fa'></div>" +
      "<div class='fn'><b>Codeskys proxy</b><small>" + (location.protocol === "https:" ? "TLS termination · HTTP→HTTPS" : "HTTP (local server)") + "</small></div><div class='fa'></div>" +
      "<div class='fn " + (prod && prod.status === "ready" ? "" : "off") + "'><b>" + esc(p.name) + "</b><small>" + (prod ? "deployment #" + prod.number + " · " + esc(prod.status) : "not deployed") + "</small></div>";
    root.append(panel("Request routing", { meta: "how a visitor reaches this project", flush: true, body: flow }));
    const detail = el("div", "");
    const showDom = (dom) => {
      detail.innerHTML = "";
      const c = certs[dom.hostname.toLowerCase()];
      detail.append(kvList([["Hostname", esc(dom.hostname)], ["Status", dom.status === "active" ? pill("active", "ok", true) : pill("pending", "warn", true)], ["Primary", dom.is_primary ? "yes" : "no"], ["Type", dom.is_system ? "platform subdomain" : "custom domain"],
        ["Added", esc(dom.created_at ? dateTime(dom.created_at) : "—")], ["Verified", esc(dom.verified_at ? dateTime(dom.verified_at) : "—")], ["HTTPS", dom.https === false ? "off" : "automatic"],
        ["Certificate", c ? (c.expires_at ? "expires " + esc(dateTime(c.expires_at)) : "<span style='color:var(--bad)'>" + esc(c.error || "unknown") + "</span>") : "<span class='dim'>not checked yet</span>"]]));
      if (dom.dns) detail.append(el("div", "", "<div class='ix-ph'><h3>DNS records</h3></div>"), table([{ label: "Type", cls: "mono", key: "type" }, { label: "Name", cls: "mono wrap", key: "name" }, { label: "Value", cls: "mono wrap", key: "value" }], [dom.dns.cname, dom.dns.txt]));
      const act = el("div", ""); act.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;padding:10px 12px";
      if (can(p)) {
        if (dom.status === "active" && !dom.is_primary) act.append(ibtn("Make primary", "check", async () => { await Api.post("/api/projects/" + p.slug + "/domains/" + dom.id + "/primary"); toast("Primary domain updated"); K.render(); }));
        if (!dom.is_system && dom.status !== "active") act.append(ibtn("Verify DNS", "refresh", () => K.verifyDomain(p, dom), "pri"));
        if (!dom.is_system) act.append(ibtn("Remove", "trash", () => K.confirmModal({ title: "Remove " + dom.hostname + "?", confirmLabel: "Remove", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/domains/" + dom.id); toast("Domain removed"); K.render(); } })));
      }
      if (dom.status === "active") { const a = el("a", "ix-btn", svg("external", "sm") + "Open"); a.href = dom.is_system ? (p.live_url || "/sites/" + p.slug + "/") : "https://" + dom.hostname; a.target = "_blank"; a.rel = "noopener"; act.append(a); }
      detail.append(act);
    };
    const tbl = table([{ label: "Hostname", html: (r) => "<span class='ix-mono'>" + esc(r.hostname) + "</span>" + (r.is_primary ? " " + pill("primary", "info") : "") }, { label: "Type", cls: "dim", html: (r) => r.is_system ? "platform" : "custom" },
      { label: "Verification", html: (r) => r.status === "active" ? pill("verified", "ok", true) : pill("pending", "warn", true) }, { label: "TLS", html: (r) => { const c = certs[r.hostname.toLowerCase()]; return r.is_system ? "<span class='dim'>platform</span>" : c && c.expires_at ? esc(Math.round((new Date(c.expires_at) - Date.now()) / 86400000)) + " days left" : c && c.error ? "<span style='color:var(--bad)'>error</span>" : "<span class='dim'>not checked</span>"; } },
      { label: "Added", cls: "dim", html: (r) => esc(r.created_at ? timeAgo(r.created_at) : "—") }], doms, { onRow: showDom, empty: "No domains." });
    root.append(grid([7, panel("Domains", { meta: doms.length + " hostnames", flush: true, body: tbl })], [5, panel("Domain detail", { flush: true, body: detail })]));
    if (doms[0]) showDom(primary || doms[0]);
    else detail.append(kvList([["Address", esc(p.live_url || "/live/" + p.slug + "/")], ["Served by", "Codeskys (path on the platform host)"], ["Custom domains", "none"], ["HTTPS", location.protocol === "https:" ? "automatic" : "off (local server)"]]),
      na("No custom domain yet", "Add a domain you own, then create the CNAME and TXT records shown here and verify.", null, "info"));
    const up = mon && mon.uptime.series.length ? tsChart({ times: mon.uptime.series.map((x) => x.ts), series: [{ name: "Latency", values: mon.uptime.series.map((x) => x.ok ? x.latency_ms : null), color: "var(--c2)", type: "area" }], height: 150, fmtY: (v) => ms(v) }) : el("div", "ix-empty", "No uptime probes in the last 24 hours.");
    root.append(panel("Primary address health", { meta: "uptime probe latency · 24 h", body: up }));
  });

  // ================================================================== IDENTITY & ANALYSIS
  routePage("identity", "identity", async (p, root) => {
    const [m, act, an, sess, mfa] = await Promise.all([Api.get("/api/projects/" + p.slug + "/members"), Api.get("/api/projects/" + p.slug + "/activity"),
      Api.get("/api/analytics?days=30&project=" + encodeURIComponent(p.slug)), Api.get("/api/account/sessions").catch(() => null), Api.get("/api/account/mfa").catch(() => null)]);
    const people = [{ name: m.owner ? m.owner.name : "—", email: m.owner ? m.owner.email : "", role: "owner", added_at: p.created_at }].concat(m.members);
    root.append(head({ icon: "user", title: "Identity & analysis", sub: "access boundary: Codeskys accounts and project roles",
      pills: [pill(people.length + " with access", "info", true), pill("Your role: " + (m.my_role || "owner"), "")],
      tools: [linkBtn("Account security", "lock", "#/settings?s=security"), can(p) && (m.my_role === "owner" || m.my_role === "admin") ? linkBtn("Manage access", "team", "#/projects/" + p.slug + "/settings") : null] }));
    const actions = act.activity; const actors = new Set(actions.map((x) => x.actor));
    root.append(kpis([{ label: "People with access", value: num(people.length), foot: m.member_limit ? "limit " + m.member_limit : "" },
      { label: "Pending invitations", value: num((m.invitations || []).length), foot: "admins only" },
      { label: "Audit events", value: num(actions.length), foot: "latest 100", spark: dailyCounts(actions, 14) },
      { label: "Active actors", value: num(actors.size), foot: "in the audit log" },
      { label: "Deployments 30 d", value: num(an.total), foot: an.ready + " ready · " + an.failed + " failed", spark: an.daily.map((x) => x.ready + x.failed + x.other) },
      { label: "Your sign-in", value: mfa ? (mfa.enabled ? "2-step" : "password") : "—", foot: sess ? sess.sessions.length + " active sessions" : "", tone: mfa && !mfa.enabled ? "warn" : "ok" }]));
    const ROLES = [["View project, deployments, logs", 1, 1, 1, 1], ["Download source, query data", 1, 1, 1, 0], ["Deploy, edit env vars and settings", 1, 1, 1, 0], ["Manage members and domains", 1, 1, 0, 0], ["Delete project, transfer", 1, 0, 0, 0]];
    const matrix = table([{ label: "Permission", key: "0" }].concat(["Owner", "Admin", "Developer", "Viewer"].map((r, i) => ({ label: r, html: (row) => row[i + 1] ? "<span style='color:var(--live)'>" + svg("check", "sm") + "</span>" : "<span class='dim'>—</span>" }))), ROLES);
    const ppl = table([{ label: "Person", html: (r) => "<b>" + esc(r.name || r.email) + "</b><div class='dim' style='font-size:11.5px'>" + esc(r.email) + "</div>" }, { label: "Role", html: (r) => pill(r.role, r.role === "owner" ? "info" : r.role === "viewer" ? "" : "ok") },
      { label: "Added", cls: "dim", html: (r) => esc(r.added_at ? timeAgo(r.added_at) : "—") }, { label: "Last action", cls: "dim", html: (r) => { const a = actions.find((x) => x.actor === r.name); return a ? esc(timeAgo(a.ts)) : "—"; } }], people);
    root.append(grid([6, panel("Access directory", { meta: (m.team ? "team " + m.team.name + " · " : "") + people.length + " identities", flush: true, body: ppl })], [6, panel("Role permissions", { flush: true, body: matrix })]));
    const times = an.daily.map((x) => x.date + "T12:00:00");
    const ds = [{ name: "Ready", values: an.daily.map((x) => x.ready), color: "var(--c1)", type: "bar" }, { name: "Failed", values: an.daily.map((x) => x.failed), color: "var(--c4)", type: "bar" }, { name: "Other", values: an.daily.map((x) => x.other), color: "var(--c6)", type: "bar" }];
    const byAction = {}; actions.forEach((x) => { const k = x.action.split(".")[0]; byAction[k] = (byAction[k] || 0) + 1; });
    root.append(grid([8, panel("Deployment activity · 30 days", { actions: [legend(ds)], body: tsChart({ times, series: ds, stacked: true, height: 190 }) })],
      [4, panel("Audit events by area", { body: donut(Object.entries(byAction).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([k, v], i) => ({ label: k, value: v, color: COLORS[i] })), num(actions.length), "events") })]));
    const trig = panel("Deploy triggers", { body: hbars(an.triggers.map((x) => ({ label: x.name, value: x.count }))) });
    const durs = an.durations.map((x) => x.ms);
    const build = panel("Build duration", { meta: "p50 " + (an.p50_ms ? duration(an.p50_ms) : "—") + " · p95 " + (an.p95_ms ? duration(an.p95_ms) : "—"), body: tsChart({ times: an.durations.map((x) => x.at), series: [{ name: "Duration", values: durs.map((x) => x / 1000), color: "var(--c2)", type: "line", fmt: (v) => v.toFixed(1) + " s" }], height: 150, fmtY: (v) => Math.round(v) + " s", empty: "No finished builds." }) });
    const sessP = panel("Your sessions", { flush: true, body: sess ? table([{ label: "Device", cls: "ell", html: (r) => esc(uaName(r.user_agent)) + (r.current ? " " + pill("this device", "ok") : "") }, { label: "Address", cls: "mono", key: "ip" }, { label: "Last seen", cls: "dim", html: (r) => esc(timeAgo(r.last_seen_at)) }], sess.sessions, { max: 240 }) : na("Sessions unavailable", "Session records are not readable here.", null, "info") });
    root.append(grid([4, trig], [4, build], [4, sessP]));
    const audit = panel("Audit trail", { meta: actions.length + " events", flush: true });
    const q = el("input", "input"); q.type = "search"; q.placeholder = "Filter action, actor, target"; q.style.cssText = "height:28px;width:240px;font-size:12px"; audit.actions.append(q);
    const drawA = () => { const t = q.value.trim().toLowerCase(); audit.body.innerHTML = ""; audit.body.append(table([{ label: "Time", cls: "mono dim", html: (r) => esc(dateTime(r.ts)) }, { label: "Actor", key: "actor" }, { label: "Action", html: (r) => "<span class='ix-code'>" + esc(r.action) + "</span>" }, { label: "Target", cls: "mono ell", key: "target" }, { label: "Detail", cls: "dim ell", key: "detail" }],
      actions.filter((x) => !t || (x.action + " " + x.actor + " " + (x.target || "") + " " + (x.detail || "")).toLowerCase().includes(t)), { max: 380, onRow: (r) => drawer("Audit event #" + r.id, [["Event", kvList([["Time", esc(dateTime(r.ts))], ["Actor", esc(r.actor)], ["Action", esc(r.action)], ["Target", esc(r.target || "—")]])], ["Detail", pre(r.detail || "—")]]) })); };
    q.oninput = drawA; drawA(); root.append(audit);
    root.append(na("End-user authentication", "Sign-in for the visitors of the app you deploy is not provided by Codeskys; this page covers access to the project itself.", null, "info"));
  });
  function dailyCounts(items, days) { const out = Array(days).fill(0); const now = Date.now(); items.forEach((x) => { const i = days - 1 - Math.floor((now - new Date(x.ts)) / 86400000); if (i >= 0 && i < days) out[i]++; }); return out; }
  function uaName(ua) { if (!ua) return "Unknown device"; const b = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : ua.split(" ")[0]; const o = /Windows/.test(ua) ? "Windows" : /Mac OS/.test(ua) ? "macOS" : /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Linux/.test(ua) ? "Linux" : ""; return b + (o ? " · " + o : ""); }

  // ================================================================== FUNCTIONS
  routePage("functions", "functions", async (p, root) => {
    const base = "/api/projects/" + p.slug + "/functions";
    const d = await Api.get(base);
    const fns = d.functions || [];
    root.append(head({ icon: "bolt", title: "Functions", sub: Object.values(d.runtimes || {}).join(" · "),
      pills: [pill(d.available ? "Runner online" : "Runner not configured", d.available ? "ok" : "warn", true), pill(fns.length + " functions", fns.length ? "info" : "")], tools: [ibtn("Refresh", "refresh", () => K.render())] }));
    const s24 = fns.reduce((a, f) => ({ n: a.n + (f.last_24h ? f.last_24h.invocations : 0), f: a.f + (f.last_24h ? f.last_24h.failed : 0) }), { n: 0, f: 0 });
    root.append(kpis([{ label: "Functions", value: num(fns.length), foot: d.limits ? "limit " + d.limits.functions + " per project" : "" },
      { label: "Invocations 24 h", value: num(s24.n), foot: s24.f + " failed", tone: s24.f ? "warn" : "" },
      { label: "Month usage", value: d.used_this_month != null ? num(d.used_this_month) : "—", foot: d.limits ? "of " + num(d.limits.invocations) : "" },
      { label: "HTTP endpoints", value: num(fns.filter((f) => f.http_enabled).length), foot: "public URLs" },
      { label: "Scheduled", value: num(fns.filter((f) => f.schedule).length), foot: "cron triggers" },
      { label: "Dead letters", value: num(fns.reduce((a, f) => a + (f.dead_letters || 0), 0)), foot: "need a replay", tone: fns.some((f) => f.dead_letters) ? "bad" : "" }]));
    if (!d.available) root.append(na("Function runner not configured", d.reason || "No function runner is configured on this server.", "Set <code>FUNCTIONS_RUNNER_URL</code> and <code>FUNCTIONS_RUNNER_TOKEN</code> and run <code>infra/functions</code> on the host to execute functions.", "alert"));
    if (fns.length) {
      let sel = fns[0];
      const list = el("div", "ix-tree");
      const center = el("div", ""), side = el("div", "");
      const draw = async () => {
        list.innerHTML = "<div class='tg'>Functions</div>";
        fns.forEach((f) => { const n = el("div", "tn" + (f === sel ? " on" : ""), svg("bolt", "sm") + "<span class='ix-mono'>" + esc(f.name) + "</span><small>v" + f.version + "</small>"); n.onclick = () => { sel = f; draw(); }; list.append(n); });
        center.innerHTML = ""; side.innerHTML = "";
        let detail = null, inv = null;
        try { [detail, inv] = await Promise.all([Api.get(base + "/" + sel.id), Api.get(base + "/" + sel.id + "/invocations")]); } catch (e) { center.append(na("Cannot load the function", e.message, null, "alert")); return; }
        const lang = /python/.test(sel.runtime) ? "python" : "js";
        center.append(el("div", "ix-ph", "<h3>" + esc(sel.name) + "</h3><span class='ix-meta'>" + esc((d.runtimes || {})[sel.runtime] || sel.runtime) + " · v" + sel.version + " · sha " + esc(((detail.versions || []).find((v) => v.active) || {}).sha256 || "").slice(0, 12) + "</span>"), codeView(detail.code || "", lang, 320));
        const invs = inv.invocations || [];
        const ser = invs.slice().reverse();
        center.append(el("div", "ix-ph", "<h3>Invocations</h3><span class='ix-meta'>" + invs.length + " recent</span>"),
          tsChart({ times: ser.map((x) => x.created_at), series: [{ name: "Duration", values: ser.map((x) => x.duration_ms), color: "var(--c2)", type: "bar", fmt: ms }], height: 130, fmtY: ms, empty: "No invocations yet." }),
          table([{ label: "Run", cls: "mono", html: (r) => "#" + r.id }, { label: "Status", html: (r) => pill(r.status, r.status === "ok" ? "ok" : ["queued", "running", "retrying"].includes(r.status) ? "info" : "bad", true) }, { label: "Trigger", key: "trigger" }, { label: "Duration", cls: "num", html: (r) => ms(r.duration_ms) }, { label: "When", cls: "dim", html: (r) => esc(timeAgo(r.created_at)) }],
            invs.slice(0, 30), { max: 260, empty: "No invocations yet.", onRow: async (r) => { try { const x = (await Api.get(base + "/" + sel.id + "/invocations/" + r.id)).invocation; drawer("Invocation #" + x.id, [["Summary", kvList([["Status", esc(x.status)], ["Duration", ms(x.duration_ms)], ["Attempt", x.attempt + " of " + x.max_attempts], ["Trigger", esc(x.trigger)], ["Version", "v" + esc(x.version)]])], ["Error", pre(x.error || "—")], ["Result", pre(x.result == null ? "—" : JSON.stringify(x.result, null, 2))], ["Logs", pre(x.logs || "(no output)")]]); } catch (e) { toast(e.message, "error"); } } }));
        const trig = [[sel.http_enabled, "HTTP", sel.url ? location.origin + sel.url : ""], [!!sel.schedule, "Schedule", sel.schedule], [sel.events && sel.events.length, "Events", (sel.events || []).join(", ")], [!!sel.webhook_url, "Signed webhook", sel.webhook_url ? location.origin + sel.webhook_url : ""]];
        side.append(el("div", "ix-ph", "<h3>Configuration</h3>"), kvList([["Status", sel.status === "paused" ? pill("paused", "warn", true) : pill("active", "ok", true)], ["Timeout", sel.timeout_s + " s"], ["Memory", sel.memory_mb + " MB"], ["Concurrency", String(sel.concurrency)], ["Retries", String(sel.retries)], ["Secrets", String((detail.secrets || []).length)]]),
          el("div", "ix-ph", "<h3>Triggers</h3>"), checks(trig.map(([on, n, v]) => [on ? "ok" : "na", n, v || "", on ? "on" : "off"])),
          el("div", "ix-ph", "<h3>Versions</h3>"), table([{ label: "Ver", cls: "mono", html: (r) => "v" + r.number }, { label: "Sha", cls: "mono dim", html: (r) => esc(r.sha256.slice(0, 10)) }, { label: "", html: (r) => r.active ? pill("active", "ok") : "" }, { label: "Created", cls: "dim", html: (r) => esc(timeAgo(r.created_at)) }], detail.versions || []));
      };
      const lp = panel("Explorer", { flush: true, body: list }), cp = panel("Function", { flush: true, body: center }), sp = panel("Details", { flush: true, body: side });
      root.append(grid([2, lp], [7, cp], [3, sp]));
      await draw();
    }
    // Plan limits, trigger types and the handler contract (what a function on this server gets).
    const lim = d.limits || {};
    const limP = panel("Runtime limits", { meta: "this project's plan", flush: true, body: kvList([["Functions", num(lim.functions)], ["Timeout", (lim.timeout || "—") + " s"], ["Memory", (lim.memory || "—") + " MB"],
      ["Invocations / month", num(lim.invocations)], ["Used this month", num(d.used_this_month)], ["Network access", "none (isolated)"], ["Runtimes", esc(Object.values(d.runtimes || {}).join(", "))]]) });
    const trgP = panel("Trigger types", { flush: true, body: checks([[d.available ? "ok" : "na", "HTTP", "public URL per function", d.available ? "ready" : "needs runner"], [d.available ? "ok" : "na", "Schedule", "cron, evaluated in UTC", d.available ? "ready" : "needs runner"],
      [d.available ? "ok" : "na", "Project events", (d.events || []).slice(0, 4).join(", ") + ((d.events || []).length > 4 ? " …" : ""), (d.events || []).length + " events"], [d.available ? "ok" : "na", "Signed webhook", "HMAC-SHA256 of the body", d.available ? "ready" : "needs runner"],
      [d.available ? "ok" : "na", "Manual run", "from this page, with a JSON event", d.available ? "ready" : "needs runner"]]) });
    const tplTabs = el("div", "ix-tabs"); const tplBody = el("div", "");
    const TPL = { "python3.12": ["python", "def handler(event, context):\n    # event: the JSON payload; context.env: this function's secrets\n    name = (event or {}).get(\"name\", \"world\")\n    return {\"hello\": name}\n"],
      node20: ["js", "exports.handler = async (event, context) => {\n  // event: the JSON payload; context.env: this function's secrets\n  const name = (event && event.name) || \"world\";\n  return { hello: name };\n};\n"] };
    Object.entries(TPL).forEach(([k, [lang, code]], i) => { const b = el("button", i ? "" : "on", esc((d.runtimes || {})[k] || k)); b.type = "button";
      b.onclick = () => { tplTabs.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); tplBody.innerHTML = ""; tplBody.append(codeView(code, lang, 220)); }; tplTabs.append(b); });
    tplBody.append(codeView(TPL["python3.12"][1], "python", 220));
    root.append(grid([4, limP], [4, trgP], [4, panel("Handler contract", { flush: true, body: [tplTabs, tplBody] })]));
    // Create, run, edit, roll back, secrets and webhooks: the existing management card.
    root.append(await K.functionsCard(p));
  });

  // ================================================================== DATA & STORAGE
  // The overview is drawn here; Files, Datasets, Volumes, Object storage and Databases keep their views (console.js, app.js).
  const ST_TABS = [["", "Overview"], ["files", "Files"], ["datasets", "Datasets"], ["volumes", "Persistent volumes"], ["objects", "Object storage"], ["databases", "Databases"]];
  routePage("storage", "storage", async (p, root, params) => {
    const tab = params.tab || "";
    const [o, f] = await Promise.all([Api.get("/api/projects/" + p.slug + "/storage/overview"), Api.get("/api/projects/" + p.slug + "/storage/files").catch(() => ({ available: false, files: [] }))]);
    const dk = o.disk;
    root.append(head({ icon: "folder", title: "Data & storage", sub: f.deployment ? "deployment #" + f.deployment.number + " · " + (f.root || "project root") : "",
      pills: [pill(o.available ? "Source stored" : "No stored source", o.available ? "ok" : "warn", true), dk ? pill("Disk " + dk.used_pct + "% used", dk.used_pct > 90 ? "bad" : dk.used_pct > 80 ? "warn" : "") : ""],
      tools: [ibtn("Refresh", "refresh", () => K.render())] }));
    const tb = el("div", "ix-tabs");
    ST_TABS.forEach(([k, l]) => { const b = el("button", k === tab ? "on" : "", esc(l)); b.type = "button"; b.onclick = () => K.go("#/projects/" + p.slug + "/storage" + (k ? "?tab=" + k : "")); tb.append(b); });
    root.append(tb);
    root.append(kpis([{ label: "Project storage", value: bytes(o.project.used_bytes), foot: o.project.archives + " snapshots · " + num(o.project.site_files) + " published files", spark: o.history.map((h) => h.cumulative_bytes) },
      { label: "Deployed source", value: num(o.source.files), unit: "files", foot: num(o.source.directories) + " folders · " + bytes(o.source.unpacked_bytes) + " unpacked" },
      { label: "Upload limit", value: o.limits.upload_used_pct == null ? "—" : o.limits.upload_used_pct + "%", foot: "of " + bytes(o.limits.upload_bytes) + " · " + num(o.limits.upload_files) + " files", tone: o.limits.upload_used_pct > 80 ? "warn" : "" },
      { label: "Server disk", value: dk ? dk.used_pct + "%" : "—", foot: dk ? bytes(dk.free_bytes) + " free of " + bytes(dk.total_bytes) : "not readable", tone: dk && dk.used_pct > 90 ? "bad" : dk && dk.used_pct > 80 ? "warn" : "" },
      { label: "Published site", value: bytes(o.project.site_bytes), foot: num(o.project.site_files) + " files served" }]));
    if (tab) { const host = el("div", ""); root.append(host);
      if (tab === "files" || tab === "datasets") return K.storagePages[tab](p, host);
      host.append(await (tab === "volumes" ? K.volumesCard(p) : tab === "objects" ? K.storageCard(p) : K.databasesCard(p))); return; }
    if (!o.available) root.append(na("No stored source", o.reason || "", null, "info"));
    // directory tree | explorer | distribution
    const files = f.files || [];
    const tree = el("div", "ix-tree"); const dirs = new Map();
    files.forEach((x) => { const parts = x.path.split("/"); for (let i = 1; i < parts.length; i++) { const d = parts.slice(0, i).join("/"); const e = dirs.get(d) || { files: 0, bytes: 0 }; e.files++; e.bytes += x.bytes; dirs.set(d, e); } });
    const explorer = f.available ? K.storagePages.explorer(p, f) : na("Nothing to browse", f.reason || o.reason || "", null, "info");
    const node = (label, path, depth, info) => { const n = el("div", "tn", svg("folder", "sm") + "<span class='ix-mono'>" + esc(label) + "</span><small>" + num(info.files) + " · " + bytes(info.bytes) + "</small>"); n.style.paddingLeft = (10 + depth * 14) + "px";
      n.onclick = () => { tree.querySelectorAll(".tn.on").forEach((x) => x.classList.remove("on")); n.classList.add("on"); if (explorer.go) explorer.go(path); }; return n; };
    tree.append(el("div", "tg", "Deployed source"), node(f.root || "/", "", 0, { files: files.length, bytes: files.reduce((a, x) => a + x.bytes, 0) }));
    [...dirs.keys()].sort().slice(0, 300).forEach((d) => tree.append(node(d.split("/").pop() + "/", d, d.split("/").length, dirs.get(d))));
    tree.firstChild.nextSibling.classList.add("on");
    const byKind = {}; files.forEach((x) => { byKind[x.kind] = (byKind[x.kind] || 0) + x.bytes; });
    const kinds = Object.entries(byKind).sort((a, b) => b[1] - a[1]);
    const dist = el("div", ""); dist.append(donut(kinds.slice(0, 6).map(([k, v], i) => ({ label: k, value: v, color: COLORS[i] })), bytes(kinds.reduce((a, x) => a + x[1], 0)), "by file type"));
    dist.querySelectorAll(".ix-dl b").forEach((b, i) => { if (kinds[i]) b.textContent = bytes(kinds[i][1]); });
    const big = files.slice().sort((a, b) => b.bytes - a.bytes).slice(0, 6);
    const distP = panel("Storage distribution", { body: [dist, el("div", "", "<div style='height:12px'></div>"), hbars(big.map((x) => ({ label: x.path, value: x.bytes })), bytes)] });
    const treeP = panel("Directories", { meta: num(dirs.size) + " folders", flush: true, body: tree }); tree.style.maxHeight = "560px";
    const expP = panel("File explorer", { flush: true, body: explorer }); expP.body.style.padding = "10px 12px";
    root.append(grid([3, treeP], [6, expP], [3, distP]));
    const times = o.history.map((h) => h.at || h.created_at).filter(Boolean);
    const growth = times.length === o.history.length && o.history.length ? tsChart({ times, series: [{ name: "Stored", values: o.history.map((h) => h.cumulative_bytes), color: "var(--c2)", type: "area" }], height: 170, fmtY: bytes })
      : hbars(o.history.map((h) => ({ label: "#" + h.deployment, value: h.cumulative_bytes })), bytes);
    const diskP = panel("Server disk", { body: dk ? donut([{ label: "Used", value: dk.total_bytes - dk.free_bytes, color: "var(--c1)" }, { label: "Free", value: dk.free_bytes, color: "var(--surface-3)" }], dk.used_pct + "%", "used") : el("div", "ix-empty", "Disk usage is not readable.") });
    if (dk) diskP.querySelectorAll(".ix-dl b").forEach((b, i) => { b.textContent = bytes(i ? dk.free_bytes : dk.total_bytes - dk.free_bytes); });
    const arts = panel("Stored artifacts", { meta: "source snapshots · newest 5 kept", flush: true, body: table([{ label: "Deployment", html: (r) => "<a class='link' href='#/projects/" + esc(p.slug) + "/deployments/" + r.id + "'>#" + r.deployment + "</a>" }, { label: "Status", html: (r) => K.statusChip(r.status) },
      { label: "Target", key: "target" }, { label: "Stored", cls: "dim", html: (r) => esc(dateTime(r.at)) }, { label: "Size", cls: "num", html: (r) => bytes(r.bytes) }, { label: "SHA-1", cls: "mono dim", html: (r) => esc((r.sha1 || "—").slice(0, 12)) }], o.artifacts, { empty: "No artifacts are stored for this project." }) });
    root.append(grid([5, panel("Storage growth", { meta: "cumulative snapshot size per deployment", body: growth })], [3, diskP], [4, arts]));
  });

  // ================================================================== DEPLOY PREVIEWS
  routePage("previews", "previews", async (p, root) => {
    const d = await Api.get("/api/projects/" + p.slug + "/deployments");
    const all = d.deployments, prev = all.filter((x) => x.target === "preview"), prod = all.find((x) => x.id === d.current_id);
    const live1 = prev.filter((x) => x.status === "ready");
    root.append(head({ icon: "eye", title: "Deploy previews", sub: "isolated builds next to production" + (prod ? " · production #" + prod.number : ""),
      pills: [pill(live1.length + " live previews", live1.length ? "ok" : "", true), pill(prev.length + " total", "")],
      tools: [ibtn("Refresh", "refresh", () => K.render()), can(p) && !(p.access && p.access.blocked) ? ibtn("New preview", "plus", () => K.openDeployModal(p), "pri") : null] }));
    const fin = prev.filter((x) => ["ready", "failed", "expired"].includes(x.status));
    const branches = {}; prev.forEach((x) => { (branches[x.branch] = branches[x.branch] || []).push(x); });
    root.append(kpis([{ label: "Preview builds", value: num(prev.length), foot: Object.keys(branches).length + " branches", spark: dailyCounts(prev.map((x) => ({ ts: x.created_at })), 14) },
      { label: "Live now", value: num(live1.length), foot: "ready preview URLs", tone: live1.length ? "ok" : "" },
      { label: "Success rate", value: fin.length ? pct(fin.filter((x) => x.status !== "failed").length / fin.length, 0) : "—", foot: fin.length + " finished" },
      { label: "Median build", value: fin.length ? duration(median(fin.map((x) => x.duration_ms || 0))) : "—", foot: "previews" },
      { label: "Production", value: prod ? "#" + prod.number : "—", foot: prod ? prod.status + " · " + timeAgo(prod.created_at) : "not deployed" }]));
    const brTable = table([{ label: "Branch", html: (r) => "<span class='ix-mono'>" + svg("branch", "sm") + " " + esc(r.branch) + "</span>" }, { label: "Previews", cls: "num", html: (r) => num(r.list.length) },
      { label: "Latest", html: (r) => K.statusChip(r.list[0].status) }, { label: "Updated", cls: "dim", html: (r) => esc(timeAgo(r.list[0].created_at)) }], Object.entries(branches).map(([branch, list]) => ({ branch, list })), { empty: "No preview branches yet." });
    const cmp = el("div", "");
    const compare = async (x) => {
      cmp.innerHTML = "";
      if (!prod || prod.id === x.id) { cmp.append(el("div", "ix-empty", prod ? "This is the production deployment." : "No production deployment to compare with.")); return; }
      try {
        const c = await Api.get("/api/deployments/" + prod.id + "/compare/" + x.id);
        cmp.append(kvList([["Production", "#" + prod.number + " · " + esc((prod.commit_sha || "").slice(0, 7))], ["Preview", "#" + x.number + " · " + esc((x.commit_sha || "").slice(0, 7))], ["Commit changed", c.commit_changed ? "yes" : "no"],
          ["Env added", esc((c.env_added || []).join(", ") || "—")], ["Env removed", esc((c.env_removed || []).join(", ") || "—")], ["Build time Δ", c.duration_ms_delta == null ? "—" : (c.duration_ms_delta > 0 ? "+" : "−") + duration(Math.abs(c.duration_ms_delta))], ["Config snapshots", c.snapshots_available ? "both recorded" : "not recorded"]]));
        cmp.append(el("div", "ix-ph", "<h3>Configuration changes</h3>"), table([{ label: "Setting", cls: "mono", key: "setting" }, { label: "Production", cls: "mono wrap", html: (r) => esc(r.from == null ? "—" : String(r.from)) }, { label: "Preview", cls: "mono wrap", html: (r) => esc(r.to == null ? "—" : String(r.to)) }], c.settings_changed || [], { max: 240, empty: "No configuration differences." }));
        if (can(p) && x.status === "ready") { const act = el("div", ""); act.style.cssText = "padding:10px 12px";
          act.append(ibtn("Promote to production", "rocket", () => K.confirmModal({ title: "Promote preview #" + x.number + "?", desc: "It becomes the production deployment of " + p.name + ".", confirmLabel: "Promote",
            onConfirm: async () => { await Api.post("/api/deployments/" + x.id + "/promote"); toast("Preview promoted"); K.render(); } }), "pri")); cmp.append(act); }
      } catch (e) { cmp.append(na("Comparison unavailable", e.message, null, "info")); }
    };
    // Previews next to the production builds they branch from, so their timing can be compared.
    const tl = gantt(all.slice(0, 14).filter((x) => x.started_at || x.created_at).map((x) => ({ label: "#" + x.number + (x.target === "preview" ? " preview · " : " prod · ") + x.branch, right: x.duration_ms ? duration(x.duration_ms) : x.status, segs: [{ from: x.started_at || x.created_at, to: x.finished_at, cls: x.status === "failed" ? "bad" : ["queued", "building"].includes(x.status) ? "run" : "ok" }] })));
    const list = table([{ label: "Preview", html: (r) => "<b>#" + r.number + "</b>" }, { label: "Status", html: (r) => K.statusChip(r.status) }, { label: "Branch", cls: "mono", key: "branch" }, { label: "Commit", cls: "mono", html: (r) => esc((r.commit_sha || "").slice(0, 7) || "—") + " <span class='dim'>" + esc((r.commit_message || "").slice(0, 40)) + "</span>" },
      { label: "Build", cls: "num", html: (r) => r.duration_ms ? duration(r.duration_ms) : "—" }, { label: "Expires", cls: "dim", html: (r) => esc(r.expires_at ? (r.status === "expired" ? "expired" : timeAgo(r.expires_at)) : "—") },
      { label: "URL", html: (r) => r.status === "ready" && r.url ? "<a class='ix-btn' target='_blank' rel='noopener' href='" + esc(r.url) + "'>" + svg("external", "sm") + "Open</a>" : "" }], prev, { empty: "No preview deployments. Choose Preview as the target when deploying.", onRow: compare });
    root.append(grid([8, panel("Preview deployments", { meta: prev.length + " builds", flush: true, body: list })], [4, panel("Compare with production", { flush: true, body: cmp })]));
    cmp.append(el("div", "ix-empty", "Select a preview to compare it with production."));
    root.append(grid([5, panel("Branches", { flush: true, body: brTable })], [7, panel("Build timeline", { flush: true, body: tl })]));
  });
})();
