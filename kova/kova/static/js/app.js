/* Codeskys dashboard — single-page app over the Codeskys JSON API. */
(function () {
  "use strict";
  const svg = Icons.svg;
  const $ = (sel, root) => (root || document).querySelector(sel);
  const layer = document.getElementById("layer");

  // ---------------------------------------------------------------- state
  const State = {
    user: null, status: null, notifUnread: 0,
    cache: {},
  };

  // ---------------------------------------------------------------- dom helpers
  function el(tag, cls, html) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html !== undefined) n.innerHTML = html;
    return n;
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

  // ---------------------------------------------------------------- formatting
  function timeAgo(iso) {
    if (!iso) return "—";
    const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
    const s = Math.round((Date.now() - d.getTime()) / 1000);
    if (s < 0) return "just now";
    if (s < 60) return s + "s ago";
    const m = Math.round(s / 60); if (m < 60) return m + "m ago";
    const h = Math.round(m / 60); if (h < 24) return h + "h ago";
    const dd = Math.round(h / 24); if (dd < 7) return dd + "d ago";
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  function dateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
    return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  function duration(ms) {
    if (!ms && ms !== 0) return "—";
    const s = Math.round(ms / 1000);
    if (s < 60) return s + "s";
    return Math.floor(s / 60) + "m " + (s % 60) + "s";
  }
  const STATUS_LABEL = { ready: "Ready", failed: "Failed", building: "Building", queued: "Queued",
    cancelled: "Cancelled", expired: "Expired" };
  function expiryLabel(iso) {
    if (!iso) return null;
    const ms = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z").getTime() - Date.now();
    if (ms <= 0) return "expired";
    const total = Math.max(1, Math.floor(ms / 60000));   // whole minutes left, never "60m"
    const h = Math.floor(total / 60), m = total % 60;
    if (h >= 48) return `expires in ${Math.floor(h / 24)}d ${h % 24}h`;
    return h >= 1 ? `expires in ${h}h ${m}m` : `expires in ${m}m`;
  }
  function simBadge(dep) {
    return dep && dep.is_simulated ? "<span class='badge warn' title='Built by the Codeskys simulator, not a real server'>Simulated</span>" : "";
  }
  // Where visitors reach the project: the live deployment's own URL (https://<slug>.apps.<domain>
  // for apps, /live/<slug>/ for uploaded sites); the built-in site page only without one.
  // Paid hosting (₹510): while it runs, the deployments are not limited to 24 hours.
  function hostingActive(iso) { return !!iso && new Date(iso).getTime() + 24 * 3600000 > Date.now(); }
  function liveUrl(p) { const d = p && p.production; return d && !d.is_simulated && d.url ? d.url : "/sites/" + p.slug + "/"; }
  function liveHost(p) { const u = liveUrl(p); return (/^https?:/.test(u) ? u.replace(/^https?:\/\//, "") : (typeof location !== "undefined" ? location.host : "codeskys.com") + u).replace(/\/$/, ""); }
  function isLifetime(iso) { return !!iso && new Date(iso).getFullYear() >= 2100; }
  // The address a visitor opens for a project (the real link, whichever way it was published).
  function liveHref(p) { return liveUrl(p); }
  function absUrl(u) { return u && u.startsWith("/") ? location.origin + u : u; }
  function openNew(u) { window.open(u, "_blank", "noopener,noreferrer"); }
  function shortDate(iso) { return iso ? dateTime(iso) : "—"; }
  // The one-line plan status shown at the top of a project: how long it stays live, or that the
  // free period has ended.
  function planStrip(p) {
    const a = p.access || {};
    if (a.admin) return el("div", "callout info", svg("shield") + "<div><b>Administrator account.</b> Free-plan limits and expiry do not apply here, so you can test freely.</div>");
    if (a.is_free === false) {
      if (a.lifetime) return el("div", "callout live", svg("check") + "<div><b>Lifetime hosting.</b> Your projects stay live for as long as you keep your account.</div>");
      if (a.expires_at) return el("div", "callout live", svg("check") + "<div><b>Paid hosting.</b> Your projects stay live until " + esc(dateTime(a.expires_at)) + ".</div>");
      return null;
    }
    if (a.blocked) {
      const c = el("div", "callout bad plan-strip");
      c.innerHTML = svg("alert") + "<div><b>Your free 24 hours have ended.</b> This project’s link now shows a 404 page. Upgrade to bring it back online.</div>";
      c.append(K.btn("Upgrade", { cls: "accent sm", icon: "bolt", href: "#/billing" }));
      return c;
    }
    if (a.expires_at) {
      const c = el("div", "callout info plan-strip");
      c.innerHTML = svg("clock") + "<div><b>Free live for 24 hours.</b> Expires <b>" + esc(dateTime(a.expires_at)) + "</b> (" + esc((expiryLabel(a.expires_at) || "").replace("expires ", "")) + "). " +
        "You can update and redeploy as many times as you like before then; the expiry stays the same.</div>";
      c.append(K.btn("Upgrade", { cls: "sm", icon: "bolt", href: "#/billing" }));
      return c;
    }
    return el("div", "callout info", svg("clock") + "<div><b>Free plan.</b> Your project goes live for 24 hours as soon as it is published.</div>");
  }
  function statusChip(s) { return '<span class="status ' + s + '"><i></i>' + (STATUS_LABEL[s] || s) + "</span>"; }
  function fwLogo(fw, cls) {
    const letters = { nextjs: "N", react: "⚛", cra: "⚛", vue: "V", nuxt: "N", svelte: "S", angular: "A", astro: "A",
      gatsby: "G", node: "⬡", flask: "Fl", fastapi: "Fa", streamlit: "St", django: "Dj", docker: "D", static: "{}", auto: "✦",
      spring: "Sp", laravel: "La", php: "P", gradio: "Gr", nestjs: "Ne", dash: "Da", upload: "⇪" };
    return '<span class="fw-logo fw-' + fw + " " + (cls || "") + '">' + (letters[fw] || "{}") + "</span>";
  }
  // Branch field: the repository's branches (default first) and "Other branch…" to type one.
  function branchPicker(branches, current, onCh) {
    const f = el("div", "field"); f.innerHTML = "<label>Branch</label>";
    const s = el("select", "select");
    const other = el("input", "input mono"); other.placeholder = "branch name"; other.style.cssText = "display:none;margin-top:6px";
    f.append(s, other);
    const value = () => (s.value === "__other" ? other.value.trim() : s.value);
    function set(list, def) {
      const names = (list || []).filter(Boolean);
      s.innerHTML = names.map((x) => "<option " + (x === def ? "selected" : "") + ">" + esc(x) + "</option>").join("") +
        (names.length ? "<option value='__other'>Other branch…</option>" : "<option value=''>No branches yet</option>");
      s.disabled = !names.length; other.style.display = "none";
      if (onCh) onCh(value());
    }
    s.onchange = () => { other.style.display = s.value === "__other" ? "" : "none"; if (s.value === "__other") other.focus(); if (onCh) onCh(value()); };
    other.oninput = () => { if (onCh) onCh(value()); };
    set(branches, current);
    return { field: f, set, value };
  }
  function detectionHint(r) {
    return r.detected ? "Detected: " + r.detection : "Automatic: Codeskys reads your code and picks the framework when it builds.";
  }

  // ---------------------------------------------------------------- toast
  const toasts = document.getElementById("toasts");
  function toast(msg, kind) {
    const t = el("div", "toast " + (kind === "error" ? "error" : ""));
    t.innerHTML = svg(kind === "error" ? "alert" : "check", "sm") + "<span>" + esc(msg) + "</span>";
    toasts.append(t);
    setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .2s"; setTimeout(() => t.remove(), 220); }, 3600);
  }

  // ---------------------------------------------------------------- overlays
  function closeLayer() { clear(layer); document.removeEventListener("keydown", onLayerKey); }
  function onLayerKey(e) { if (e.key === "Escape") closeLayer(); }
  function openModal({ title, desc, body, foot, wide }) {
    clear(layer);
    const overlay = el("div", "overlay");
    const modal = el("div", "modal" + (wide ? " wide" : ""));
    const head = el("div", "modal-head", "<h3>" + esc(title) + "</h3>" + (desc ? "<p>" + esc(desc) + "</p>" : ""));
    const mbody = el("div", "modal-body");
    if (typeof body === "string") mbody.innerHTML = body; else if (body) mbody.append(body);
    modal.append(head, mbody);
    if (foot) { const mfoot = el("div", "modal-foot"); mfoot.append(...foot); modal.append(mfoot); }
    overlay.append(modal);
    overlay.addEventListener("mousedown", (e) => { if (e.target === overlay) closeLayer(); });
    layer.append(overlay);
    document.addEventListener("keydown", onLayerKey);
    const first = mbody.querySelector("input,select,textarea,button");
    if (first) setTimeout(() => first.focus(), 40);
    return { modal, body: mbody, close: closeLayer };
  }
  function confirmModal({ title, desc, body, confirmLabel, danger, onConfirm }) {
    const btn = el("button", "btn " + (danger ? "danger" : "accent"), esc(confirmLabel || "Confirm"));
    const cancel = el("button", "btn ghost", "Cancel");
    cancel.onclick = closeLayer;
    btn.onclick = async () => {
      btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Working…';
      // Close only this dialog: onConfirm may have replaced it with one that must stay open (a new secret).
      try { await onConfirm(); if (layer.contains(btn)) closeLayer(); }
      catch (e) { toast(e.message, "error"); btn.disabled = false; btn.textContent = confirmLabel || "Confirm"; }
    };
    openModal({ title, desc, body: body || "", foot: [cancel, btn] });
    return btn;
  }
  function dropdown(anchor, items) {
    clear(layer);
    const overlay = el("div", "overlay");
    overlay.style.background = "transparent"; overlay.style.backdropFilter = "none"; overlay.style.padding = "0";
    const dd = el("div", "dropdown");
    const r = anchor.getBoundingClientRect();
    dd.style.top = r.bottom + 6 + "px";
    dd.style.left = Math.min(r.left, window.innerWidth - 240) + "px";
    items.forEach((it) => {
      if (it.sep) { dd.append(el("div", "sep")); return; }
      if (it.head) { dd.append(el("div", "head", "<b>" + esc(it.head) + "</b><span>" + esc(it.sub || "") + "</span>")); return; }
      const b = el("button", it.danger ? "danger" : "", (it.icon ? svg(it.icon, "sm") : "") + "<span>" + esc(it.label) + "</span>");
      b.onclick = () => { closeLayer(); it.action && it.action(); };
      dd.append(b);
    });
    overlay.append(dd);
    overlay.addEventListener("mousedown", (e) => { if (!dd.contains(e.target)) closeLayer(); });
    layer.append(overlay);
    document.addEventListener("keydown", onLayerKey);
  }

  // ---------------------------------------------------------------- routing
  const routes = [];
  function route(pattern, handler) {
    const keys = [];
    const rx = new RegExp("^" + pattern.replace(/:[^/]+/g, (m) => { keys.push(m.slice(1)); return "([^/]+)"; }) + "$");
    // A page module loaded later (modules.js, console.js) may replace a route registered here.
    const at = routes.findIndex((r) => r.pattern === pattern);
    if (at >= 0) routes[at] = { pattern, rx, keys, handler }; else routes.push({ pattern, rx, keys, handler });
  }
  function parseHash() {
    let h = location.hash.replace(/^#\/?/, "");
    const [path, query] = h.split("?");
    const params = {};
    if (query) query.split("&").forEach((p) => { const [k, v] = p.split("="); params[decodeURIComponent(k)] = decodeURIComponent(v || ""); });
    return { path: path || "", params };
  }
  let currentNav = "overview";
  async function render() {
    const { path, params } = parseHash();
    for (const r of routes) {
      const m = r.rx.exec(path);
      if (m) {
        const args = {};
        r.keys.forEach((k, i) => (args[k] = decodeURIComponent(m[i + 1])));
        closeLayer();
        try { await r.handler(args, params); }
        catch (e) { if (e && e.status !== 401) showError(e); }
        $("#view").focus({ preventScroll: true });
        return;
      }
    }
    location.hash = "#/";
  }
  function go(hash) { location.hash = hash; }
  function showError(e) {
    const empty = el("div", "empty");
    empty.append(el("div", "art", svg("alert")), el("h3", "", "Something went wrong"),
      el("p", "", esc(e.message || "Unexpected error.")), btn("Reload", { onClick: () => location.reload() }));
    setView(view(empty));
  }

  // ---------------------------------------------------------------- layout chrome
  function view(...nodes) { const c = el("div", "content"); c.append(...nodes); return c; }
  function viewWide(...nodes) { const c = el("div", "content wide"); c.append(...nodes); return c; }
  function setView(node) { const v = $("#view"); clear(v); v.append(node); v.scrollTop = 0; }
  function setCrumbs(parts) {
    const c = clear($("#crumbs"));
    parts.forEach((p, i) => {
      if (i) c.append(el("span", "sep", svg("chevron", "sm")));
      if (p.href !== undefined && i < parts.length - 1) {
        const a = el("a", i === 0 ? "hide-sm" : "", esc(p.label)); a.href = p.href; c.append(a);
      } else c.append(el("strong", "", esc(p.label)));
    });
  }
  function pageHead(title, desc, actions) {
    const h = el("div", "page-head");
    const left = el("div");
    left.append(el("h1", "", esc(title)));
    if (desc) left.append(el("p", "", esc(desc)));
    h.append(left);
    if (actions && actions.length) { const a = el("div", "actions"); a.append(...actions); h.append(a); }
    return h;
  }
  function btn(label, { cls, icon, onClick, href } = {}) {
    const b = el(href ? "a" : "button", "btn " + (cls || ""), (icon ? svg(icon, "sm") : "") + (label ? "<span>" + esc(label) + "</span>" : ""));
    // Anything that is not a page inside this dashboard (#/...) opens in a new tab: live sites,
    // domains, repositories and external pages never replace the dashboard.
    if (href) { b.href = href; if (!href.startsWith("#")) { b.target = "_blank"; b.rel = "noopener noreferrer"; } }
    if (onClick) b.onclick = onClick;
    return b;
  }
  function spin(b, label) { b.disabled = true; b.dataset.label = b.innerHTML; b.innerHTML = '<span class="spinner"></span> ' + (label || "Working…"); }
  function unspin(b) { if (b.dataset.label) b.innerHTML = b.dataset.label; b.disabled = false; }

  const NAV = [
    { id: "overview", label: "Overview", href: "#/", icon: "overview" },
    { id: "mission", label: "Mission Control", href: "#/mission", icon: "bolt" },
    { id: "projects", label: "Projects", href: "#/projects", icon: "projects" },
    { id: "license", label: "License", href: "#/license", icon: "key" },
    { id: "deployments", label: "Deployments", href: "#/deployments", icon: "deployments" },
    { id: "analytics", label: "Analytics", href: "#/analytics", icon: "analytics" },
    { id: "activity", label: "Activity", href: "#/activity", icon: "activity" },
    { id: "platform-suite", label: "Platform features", href: "#/platform-suite", icon: "overview" },
  ];
  const NAV_MANAGE = [
    { id: "platform", label: "Platform", href: "#/platform", icon: "shield", admin: true },
    { id: "team", label: "Team", href: "#/team", icon: "team", admin: true },
    { id: "integrations", label: "Integrations", href: "#/integrations", icon: "integrations", admin: true },
    { id: "settings", label: "Settings", href: "#/settings", icon: "settings" },
    { id: "payments", label: "Payments", href: "#/payments", icon: "billing", admin: true },
    { id: "billing", label: "Usage & Billing", href: "#/billing", icon: "billing" },
  ];

  function buildSidebar() {
    const s = clear($("#sidebar"));
    s.append(el("a", "brand", '<span class="brand-mark"><img src="/static/images/codeskys-mark.png" alt="" style="width:100%;height:100%;object-fit:contain"></span><span>Codeskys</span><small>BETA</small>'));
    const wsBtn = el("button", "ws-switch", '<span class="ws-avatar">' + esc((State.user.name[0] || "W")) + '</span><span><b>' +
      esc(State.user.name.split(" ")[0]) + "’s workspace</b><span>" + esc(planName(State.user.plan) + " plan") + "</span></span>" + svg("chevrondown", "sm"));
    wsBtn.onclick = () => go("#/billing");
    $(".brand", s).href = "#/";
    s.append(wsBtn);
    const mk = (items, label) => {
      if (label) s.append(el("div", "nav-label", label));
      const nav = el("nav", "nav");
      items.forEach((it) => {
        if (it.admin && State.user.role !== "admin") return;
        const a = el("a", it.id === currentNav ? "active" : "", svg(it.icon, "sm") + "<span>" + esc(it.label) + "</span>");
        a.href = it.href;
        if (it.id === "deployments" && State.buildingCount) a.append(el("span", "count", String(State.buildingCount)));
        if (it.id === "payments") { a.id = "nav-payments"; if (State.pendingPayments) a.append(el("span", "count hot", String(State.pendingPayments))); }
        nav.append(a);
      });
      s.append(nav);
    };
    mk(NAV);
    mk(NAV_MANAGE, "Manage");
    // "Learning" only for people in a cohort or on an institution's staff (kova.institutions).
    Promise.all([Api.get("/api/my/assignments"), Api.get("/api/institutions")]).then(([m, i]) => {
      if (!m.assignments.length && !i.institutions.length) return;
      const navs = s.querySelectorAll("nav.nav"); const last = navs[navs.length - 1];
      if (!last || $("#nav-learning", s)) return;
      const a = el("a", currentNav === "learning" ? "active" : "", svg("book", "sm") + "<span>Learning</span>"); a.id = "nav-learning"; a.href = "#/learning";
      last.append(a);
    }).catch(() => {});
    // Administrators see how many UPI payments are waiting for approval.
    if (State.user.role === "admin") {
      Api.get("/api/admin/upi?status=submitted").then((r) => {
        State.pendingPayments = (r.counts || {}).submitted || 0;
        const link = $("#nav-payments");
        if (link) { const old = $(".count", link); if (old) old.remove(); if (State.pendingPayments) link.append(el("span", "count hot", String(State.pendingPayments))); }
      }).catch(() => {});
    }
    // The build engine is an operator detail, so only administrators see it.
    if (State.user.role === "admin") {
      const foot = el("div", "side-foot");
      const prov = State.status && State.status.provider === "coolify";
      foot.append(el("div", "provider-pill", svg(prov ? "shield" : "bolt", "sm") +
        "<span>Engine: <b style='color:var(--ink)'>" + engineLabel(prov ? "coolify" : "simulator") + "</b>" + (State.status && State.status.build ? " · build <code>" + esc(State.status.build) + "</code>" : "") + "</span>"));
      s.append(foot);
    }
  }
  function cap(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }
  // Students never see the backend product name; administrators do.
  function engineLabel(provider) {
    if (provider !== "coolify") return cap(provider || "simulator");
    const local = State.status && State.status.engine && State.status.engine.kind === "local-docker";
    return State.user && State.user.role === "admin" ? (local ? "Local Docker" : "Coolify") : "Codeskys";
  }
  // Presets whose "Runtime version" setting is the Node.js version (Python presets read runtime.txt / .python-version).
  const NODE_FRAMEWORKS = new Set(["nextjs", "react", "cra", "vue", "nuxt", "svelte", "angular", "astro", "gatsby", "node", "nestjs"]);
  function frameworkName(fw) { return ({ flask: "Python (Flask)", django: "Python (Django)", fastapi: "Python (FastAPI)", streamlit: "Python (Streamlit)", gradio: "Python (Gradio)", dash: "Python (Plotly Dash)", spring: "Java (Spring Boot)", laravel: "PHP (Laravel)", php: "PHP", docs: "Notebook & docs preview", docker: "Own Dockerfile", compose: "Docker Compose", static: "Static files" })[fw] || cap(fw || "unknown"); }
  function setNav(id) { currentNav = id; buildSidebar(); }

  // ---------------------------------------------------------------- top bar wiring
  function applyTheme(t) {
    document.documentElement.setAttribute("data-theme", t);
    const ic = $("#theme-icon");
    if (ic) ic.outerHTML = svg(t === "dark" ? "moon" : "sun").replace("<svg", '<svg id="theme-icon"');
    try { localStorage.setItem("kova-theme", t); } catch (_) {}
  }
  function initChrome() {
    try { applyTheme(localStorage.getItem("kova-theme") || "dark"); } catch (_) { applyTheme("dark"); }
    $("#theme-toggle").onclick = () => applyTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
    $("#burger").onclick = () => $("#shell").classList.toggle("nav-open");
    $("#view").addEventListener("click", (e) => { if ($("#shell").classList.contains("nav-open") && e.target.closest("a")) $("#shell").classList.remove("nav-open"); });
    document.addEventListener("click", (e) => { const a = e.target.closest("#sidebar a"); if (a) $("#shell").classList.remove("nav-open"); });
    $("#search-trigger").onclick = openPalette;
    $("#notif-btn").onclick = openNotifications;
    $("#avatar-btn").onclick = openAccountMenu;
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
    });
    $("#avatar-btn").textContent = State.user.name[0] || "C";
  }

  function openAccountMenu() {
    dropdown($("#avatar-btn"), [
      { head: State.user.name, sub: State.user.email },
      { label: "Account settings", icon: "user", action: () => go("#/settings?s=account") },
      { label: "AI Assistant", icon: "book", action: () => go("#/assistant") },
      { label: "API tokens", icon: "key", action: () => go("#/settings?s=tokens") },
      { label: document.documentElement.getAttribute("data-theme") === "dark" ? "Light theme" : "Dark theme", icon: "sun",
        action: () => applyTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark") },
      { sep: true },
      { label: "Sign out", icon: "logout", danger: true, action: async () => { await Api.post("/api/auth/logout"); location.assign("/login"); } },
    ]);
  }

  async function refreshNotifBadge() {
    try {
      const n = await Api.get("/api/notifications");
      State.notifUnread = n.unread;
      $("#notif-dot").classList.toggle("hidden", !n.unread);
    } catch (_) {}
  }
  async function openNotifications() {
    let data;
    try { data = await Api.get("/api/notifications"); } catch (e) { return toast(e.message, "error"); }
    const body = el("div");
    if (!data.notifications.length) body.innerHTML = '<div class="empty"><div class="art">' + svg("notifications") + '</div><h3>No notifications</h3><p>Deployment results and account activity will show up here.</p></div>';
    else {
      const ul = el("ul", "feed");
      data.notifications.forEach((n) => {
        const li = el("li", n.is_read ? "" : "unread");
        const kind = n.kind.includes("ready") ? "live" : n.kind.includes("failed") ? "bad" : "accent";
        li.innerHTML = '<span class="ico ' + kind + '">' + svg(kind === "bad" ? "alert" : "rocket", "sm") + '</span>' +
          '<div class="txt"><b>' + esc(n.title) + "</b><div class='muted small'>" + esc(n.body) + "</div></div>" +
          '<span class="when">' + timeAgo(n.created_at) + "</span>";
        if (n.link) { li.style.cursor = "pointer"; li.onclick = () => { closeLayer(); go(n.link.replace(/^#/, "#")); }; }
        ul.append(li);
      });
      body.append(ul);
    }
    const readAll = el("button", "btn ghost sm", "Mark all read");
    readAll.onclick = async () => { await Api.post("/api/notifications/read", {}); refreshNotifBadge(); closeLayer(); };
    openModal({ title: "Notifications", body, foot: [readAll, btn("Close", { cls: "accent", onClick: closeLayer })] });
  }

  // ---------------------------------------------------------------- command palette
  async function openPalette() {
    let projects = [];
    try { projects = (await Api.get("/api/projects")).projects; } catch (_) {}
    clear(layer);
    const overlay = el("div", "overlay");
    const modal = el("div", "modal palette");
    const input = el("input"); input.placeholder = "Search projects or jump to…"; input.autofocus = true;
    const inWrap = el("div", "pal-input", svg("search", "sm")); inWrap.append(input);
    const list = el("div", "pal-list");
    modal.append(inWrap, list);
    overlay.append(modal);
    overlay.addEventListener("mousedown", (e) => { if (e.target === overlay) closeLayer(); });
    layer.append(overlay);
    const commands = [
      { group: "Actions", label: "New project", icon: "plus", go: "#/new" },
      { group: "Go to", label: "Overview", icon: "overview", go: "#/" },
      { group: "Go to", label: "Mission Control", icon: "bolt", go: "#/mission" },
      { group: "Mission Control", label: "Application fleet", icon: "cube", go: "#/mission?tab=fleet" },
      { group: "Mission Control", label: "Deployment queue", icon: "deployments", go: "#/mission?tab=deployments" },
      { group: "Mission Control", label: "Service dependencies", icon: "link", go: "#/mission?tab=dependencies" },
      { group: "Mission Control", label: "Operational events", icon: "activity", go: "#/mission?tab=events" },
      { group: "Go to", label: "Projects", icon: "projects", go: "#/projects" },
      { group: "Go to", label: "Deployments", icon: "deployments", go: "#/deployments" },
      { group: "Go to", label: "Analytics", icon: "analytics", go: "#/analytics" },
      { group: "Go to", label: "Activity", icon: "activity", go: "#/activity" },
      { group: "Go to", label: "Settings", icon: "settings", go: "#/settings" },
    ];
    if (State.user.role === "admin") {
      commands.push({ group: "Go to", label: "Platform", icon: "shield", go: "#/platform" });
      commands.push({ group: "Go to", label: "Team", icon: "team", go: "#/team" });
      commands.push({ group: "Go to", label: "Integrations", icon: "integrations", go: "#/integrations" });
    }
    let active = 0, flat = [];
    function paint() {
      const q = input.value.trim().toLowerCase();
      clear(list); flat = [];
      const projMatches = projects.filter((p) => !q || p.name.toLowerCase().includes(q) || p.slug.includes(q));
      const cmdMatches = commands.filter((c) => !q || c.label.toLowerCase().includes(q));
      if (projMatches.length) {
        list.append(el("div", "pal-group", "Projects"));
        projMatches.slice(0, 6).forEach((p) => addItem({ icon: null, fw: p.framework, label: p.name, hint: p.slug, go: "#/projects/" + p.slug }));
      }
      let lastGroup = "";
      cmdMatches.forEach((c) => {
        if (c.group !== lastGroup) { list.append(el("div", "pal-group", c.group)); lastGroup = c.group; }
        addItem(c);
      });
      highlight();
    }
    function addItem(it) {
      const b = el("button", "pal-item", (it.fw ? fwLogo(it.fw) : svg(it.icon || "chevron", "sm")) + "<span>" + esc(it.label) + "</span>" + (it.hint ? '<span class="hint">' + esc(it.hint) + "</span>" : ""));
      const idx = flat.length;
      b.onmousemove = () => { active = idx; highlight(); };
      b.onclick = () => { closeLayer(); go(it.go); };
      list.append(b); flat.push(b);
    }
    function highlight() { flat.forEach((b, i) => b.classList.toggle("on", i === active)); if (flat[active]) flat[active].scrollIntoView({ block: "nearest" }); }
    input.addEventListener("input", () => { active = 0; paint(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); active = Math.min(active + 1, flat.length - 1); highlight(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); highlight(); }
      else if (e.key === "Enter") { e.preventDefault(); if (flat[active]) flat[active].click(); }
      else if (e.key === "Escape") closeLayer();
    });
    paint(); setTimeout(() => input.focus(), 30);
  }

  // expose shared helpers to the rest of the module (loaded below)
  window.Codeskys = {
    State, el, esc, clear, svg, $, timeAgo, dateTime, duration, statusChip, fwLogo, toast, STATUS_LABEL,
    openModal, confirmModal, dropdown, closeLayer, route, go, render, view, viewWide, setView, setCrumbs,
    pageHead, btn, spin, unspin, setNav, cap, refreshNotifBadge,
  };

  // ================================================================ PAGES
  const K = window.Codeskys;

  function skeletonPage() { setView(view(el("div", "skel h", "&nbsp;"), el("div", "skel box"))); }

  function emptyState(icon, title, desc, action) {
    const e = el("div", "empty", '<div class="art">' + svg(icon) + "</div><h3>" + esc(title) + "</h3><p>" + esc(desc) + "</p>");
    if (action) e.append(action);
    return e;
  }

  function bars(daily) {
    const w = 100, h = 42, max = Math.max(1, ...daily.map((d) => d.ready + d.failed + d.other));
    const bw = w / daily.length;
    let r = '<svg class="chart" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" style="height:120px">';
    daily.forEach((d, i) => {
      const x = i * bw, total = d.ready + d.failed + d.other;
      let y = h;
      [["bar-ok", d.ready], ["bar-other", d.other], ["bar-bad", d.failed]].forEach(([c, v]) => {
        if (!v) return; const bh = (v / max) * (h - 4); y -= bh;
        r += '<rect class="' + c + '" x="' + (x + bw * 0.14) + '" y="' + y + '" width="' + bw * 0.72 + '" height="' + bh + '" rx="0.6"/>';
      });
    });
    return r + "</svg>";
  }

  function lineChart(points, labelFn) {
    const w = 320, h = 120, pad = 6;
    const max = Math.max(1, ...points.map((p) => p.v));
    const step = points.length > 1 ? (w - pad * 2) / (points.length - 1) : 0;
    const xy = points.map((p, i) => [pad + i * step, h - pad - (p.v / max) * (h - pad * 2 - 10)]);
    const line = xy.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    const area = line + " L" + xy[xy.length - 1][0].toFixed(1) + " " + (h - pad) + " L" + xy[0][0].toFixed(1) + " " + (h - pad) + " Z";
    let r = '<svg class="chart" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" style="height:150px">';
    r += '<defs><linearGradient id="kova-area" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--accent)" stop-opacity="0.28"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>';
    r += '<path class="area" d="' + area + '"/><path class="line" d="' + line + '"/>';
    xy.forEach((p) => (r += '<circle class="pt" cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="2.4"/>'));
    return r + "</svg>";
  }

  // ---------------------------------------------------------------- OVERVIEW
  K.route("", async () => {
    K.setNav("overview"); skeletonPage();
    const d = await Api.get("/api/overview");
    if (parseHash().path !== "") return;      // the person moved on while this loaded: do not overwrite that page
    State.buildingCount = d.stats.building; State.status = State.status || {}; State.status.provider = d.provider;
    K.setNav("overview");
    K.setCrumbs([{ label: "Overview" }]);
    const hour = new Date().getHours();
    const greet = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
    const head = K.pageHead(greet + ", " + State.user.name.split(" ")[0], "Here’s what’s happening across your workspace.",
      [K.btn("Browse templates", { cls: "ghost", icon: "book", href: "#/new?tab=templates" }), K.btn("New project", { cls: "accent", icon: "plus", href: "#/new" })]);

    const s = d.stats;
    const stats = el("div", "stats");
    stats.append(
      stat("projects", "Projects", String(s.projects), s.live + " live"),
      stat("deployments", "Deploys · 30d", String(s.deploys_30d), s.building ? s.building + " in progress" : "All settled"),
      stat("analytics", "Success rate", s.success_rate == null ? "—" : s.success_rate + "%", "last 30 days"),
      stat("clock", "Avg build", s.avg_build_ms ? duration(s.avg_build_ms) : "—", s.build_minutes + " build min used"));

    const grid = el("div", "layout-2");
    // left: deploy activity + recent projects
    const left = el("div", "stack");
    const chartCard = el("div", "card");
    chartCard.append(el("div", "card-head", "<div><h3>Deployment activity</h3><p>Last 14 days</p></div>" +
      '<div class="actions"><span class="legend"><span><i class="ok"></i>Ready</span><span><i class="bad"></i>Failed</span><span><i class="other"></i>Other</span></span></div>'));
    const cp = el("div", "card-pad"); cp.innerHTML = bars(d.daily); chartCard.append(cp);
    left.append(chartCard);

    const projCard = el("div", "card");
    projCard.append(el("div", "card-head", "<div><h3>Recent projects</h3></div><div class='actions'></div>"));
    $(".actions", projCard.querySelector(".card-head")).append(K.btn("View all", { cls: "ghost sm", href: "#/projects" }));
    if (!d.projects.length) projCard.append(emptyState("rocket", "No projects yet", "Import a Git repository to create your first deployment.", K.btn("New project", { cls: "accent", icon: "plus", href: "#/new" })));
    else { const ul = el("div", "list"); d.projects.forEach((p) => ul.append(projectRow(p))); projCard.append(ul); }
    left.append(projCard);

    // right: recent deployments + plan
    const right = el("div", "stack");
    const recent = el("div", "card");
    recent.append(el("div", "card-head", "<div><h3>Latest deployments</h3></div>"));
    if (!d.recent.length) recent.append(el("div", "card-pad muted", "No deployments yet."));
    else { const ul = el("ul", "feed"); d.recent.forEach((dep) => ul.append(deployFeedItem(dep))); recent.append(ul); }
    right.append(recent);

    const planCard = el("div", "card card-pad");
    const lim = d.limits;
    planCard.innerHTML = "<div class='row'><h3 style='margin:0'>" + planName(d.plan) + " plan</h3><span class='spacer'></span>" +
      "<a class='link small' href='#/billing'>Manage</a></div>";
    const usg = el("div"); usg.style.marginTop = "14px";
    usg.append(usageRow("Projects", s.projects, lim.projects));
    usg.append(usageRow("Build minutes · 30d", Math.round(s.build_minutes), lim.build_minutes));
    usg.append(usageRow("Concurrent builds", s.building, lim.concurrent));
    planCard.append(usg);
    right.append(planCard);

    if (d.provider !== "coolify" && State.user.role === "admin") {
      const co = el("div", "callout info"); co.innerHTML = svg("info") + "<div>Deployments currently run on the <b>built-in simulator</b>. Connect your Coolify server in <a class='link' href='#/integrations'>Integrations</a> to run real builds.</div>";
      right.append(co);
    }

    grid.append(left, right);
    setView(view(head, stats, grid));
    refreshNotifBadge();
  });

  function stat(icon, label, value, foot) {
    return el("article", "card stat", '<div class="label">' + svg(icon, "sm") + esc(label) + "</div><div class='value'>" + esc(value) + "</div><div class='foot'>" + esc(foot) + "</div>");
  }
  function usageRow(label, used, total) {
    const pct = total ? Math.min(100, Math.round((used / total) * 100)) : 0;
    const r = el("div"); r.style.margin = "10px 0";
    r.innerHTML = "<div class='row small muted' style='justify-content:space-between;margin-bottom:5px'><span>" + esc(label) + "</span><b style='color:var(--ink)'>" + used + " / " + total + "</b></div><div class='meter " + (pct > 85 ? "warn" : "") + "'><div style='width:" + pct + "%'></div></div>";
    return r;
  }
  function projectRow(p) {
    const a = el("a"); a.href = "#/projects/" + p.slug;
    const st = p.production ? p.production.status : p.latest ? p.latest.status : null;
    a.innerHTML = fwLogo(p.framework) + "<div class='txt' style='flex:1;min-width:0'><div class='row'><b class='ellipsis'>" + esc(p.name) + "</b>" +
      (p.is_paused ? "<span class='badge warn'>Paused</span>" : "") + "</div><div class='muted small ellipsis'>" + esc(liveHost(p)) + "</div></div>" +
      "<div class='row' style='gap:14px'>" + (st ? statusChip(st) : "<span class='muted small'>No deploys</span>") + "<span class='muted small' style='width:64px;text-align:right'>" + timeAgo(p.updated_at) + "</span></div>";
    return a;
  }
  function deployFeedItem(dep) {
    const li = el("li"); li.style.cursor = dep.is_latest === false ? "default" : "pointer";
    if (dep.is_latest === false) li.style.opacity = ".75";
    const kind = dep.status === "ready" ? "live" : dep.status === "failed" ? "bad" : "accent";
    li.innerHTML = "<span class='ico " + kind + "'>" + svg(dep.status === "failed" ? "alert" : "rocket", "sm") + "</span>" +
      "<div class='txt'><b>" + esc(dep.project_name) + "</b> <span class='muted small'>#" + dep.number + " · " + (dep.target) + "</span>" +
      "<div class='muted small ellipsis'>" + esc(dep.commit_message || dep.branch) + "</div></div>" +
      "<span class='when'>" + timeAgo(dep.created_at) + "</span>";
    if (dep.is_latest !== false) li.onclick = () => go("#/projects/" + dep.project_slug + "/deployments/" + dep.id);
    return li;
  }

  // ---------------------------------------------------------------- PROJECTS LIST
  K.route("projects", async (_a, params) => {
    K.setNav("projects"); skeletonPage();
    const scope = params.scope === "mine" ? "?scope=mine" : "";
    const d = await Api.get("/api/projects" + scope);
    K.setCrumbs([{ label: "Projects" }]);
    const head = K.pageHead("Projects", d.projects.length + (d.projects.length === 1 ? " project" : " projects") + " in your workspace",
      [K.btn("New project", { cls: "accent", icon: "plus", href: "#/new" })]);

    const toolbar = el("div", "toolbar");
    const search = el("div", "search", svg("search", "sm"));
    const input = el("input", "input"); input.placeholder = "Search projects…"; input.value = params.q || "";
    search.append(input); toolbar.append(search);
    const fwSel = el("select", "select"); fwSel.style.maxWidth = "170px";
    fwSel.innerHTML = "<option value=''>All frameworks</option>" + [...new Set(d.projects.map((p) => p.framework))].map((f) => "<option value='" + f + "'>" + esc(d.projects.find((p) => p.framework === f).framework_name) + "</option>").join("");
    toolbar.append(fwSel);
    if (State.user.role === "admin") {
      const seg = el("div", "seg");
      const all = el("button", scope ? "" : "on", "All"); const mine = el("button", scope ? "on" : "", "Mine");
      all.onclick = () => go("#/projects"); mine.onclick = () => go("#/projects?scope=mine");
      seg.append(all, mine); toolbar.append(seg);
    }

    const grid = el("div", "project-grid");
    const empty = emptyState("rocket", "No projects yet", "Import a Git repository and Codeskys will build and deploy it automatically.", K.btn("Import a repository", { cls: "accent", icon: "git", href: "#/new" }));
    function paint() {
      const q = input.value.trim().toLowerCase(); const fw = fwSel.value;
      clear(grid);
      const items = d.projects.filter((p) => (!q || p.name.toLowerCase().includes(q) || p.slug.includes(q) || (p.repo_full_name || "").toLowerCase().includes(q)) && (!fw || p.framework === fw));
      if (!d.projects.length) { setBody(empty); return; }
      if (!items.length) { setBody(el("div", "card card-pad muted", "No projects match your filters.")); return; }
      items.forEach((p) => grid.append(projectCard(p)));
      setBody(grid);
    }
    let bodyNode;
    function setBody(node) { if (bodyNode) bodyNode.replaceWith(node); bodyNode = node; }
    bodyNode = grid;
    input.oninput = paint; fwSel.onchange = paint;
    setView(view(head, toolbar, grid)); paint();
  });

  function projectCard(p) {
    const card = el("div", "pcard");
    const top = el("div", "top", fwLogo(p.framework, "lg") + "<div style='flex:1;min-width:0'><div class='name ellipsis'>" + esc(p.name) + "</div><div class='url ellipsis'>" + esc(p.repo_full_name || p.repo_url) + "</div></div>");
    const menu = el("button", "icon-btn", svg("dots", "sm")); menu.style.width = "30px"; menu.style.height = "30px";
    menu.onclick = (e) => { e.preventDefault(); e.stopPropagation(); projectMenu(menu, p); };
    top.append(menu);
    card.append(top);
    const st = p.production ? p.production.status : p.latest ? p.latest.status : null;
    const thumb = el("div", "preview-thumb " + (st === "failed" && !p.production ? "failed" : p.production ? "" : "empty"));
    if (p.production) thumb.innerHTML = "<div class='bar'></div><div class='l1'></div><div class='l2'></div><div class='l3'></div>";
    else thumb.textContent = "No production deployment";
    card.append(thumb);
    const body = el("div", "body");
    body.append(el("div", "row", (st ? statusChip(st) : "<span class='muted small'>Not deployed</span>") + "<span class='spacer'></span>" + (p.is_paused ? "<span class='badge warn'>Paused</span>" : "")));
    card.append(body);
    const foot = el("div", "foot", svg("branch", "sm") + "<span>" + esc(p.branch) + "</span><span class='spacer'></span>" + svg("clock", "sm") + "<span>" + timeAgo(p.updated_at) + "</span>");
    card.append(foot);
    card.style.cursor = "pointer";
    card.onclick = () => go("#/projects/" + p.slug);
    return card;
  }
  function projectMenu(anchor, p) {
    K.dropdown(anchor, [
      { label: "Open", icon: "external", action: () => go("#/projects/" + p.slug) },
      { label: "Deploy now", icon: "rocket", action: () => triggerDeploy(p.slug) },
      { label: "Settings", icon: "settings", action: () => go("#/projects/" + p.slug + "/settings") },
      p.is_job ? { label: "View results", icon: "analytics", action: () => go("#/projects/" + p.slug + "/results") } :
      { label: "Visit Live Site", icon: "globe", action: () => (p.production && p.production.status === "ready" ? openNew(liveUrl(p)) : toast("This project is not live yet.", "error")) },
    ]);
  }
  async function triggerDeploy(slug, opts) {
    try { const r = await Api.post("/api/projects/" + slug + "/deploy", opts || {}); toast("Deployment started"); go("#/projects/" + slug + "/deployments/" + r.deployment.id); }
    catch (e) { toast(e.message, "error"); }
  }

  // ---------------------------------------------------------------- NEW PROJECT
  K.route("new", async (_a, params) => {
    K.setNav("projects");
    K.setCrumbs([{ label: "Projects", href: "#/projects" }, { label: "New project" }]);
    const fwRes = await Api.get("/api/frameworks");
    const fw = fwRes.frameworks;
    State.maxUploadMb = fwRes.max_upload_mb || 100;
    const tab = ["templates", "connected", "upload"].includes(params.tab) ? params.tab : "import";
    const head = K.pageHead("Start a new project", "Upload your website files, import a Git repository, or begin from a template.");
    const tabs = el("div", "tabs");
    const tConn = el("a", tab === "connected" ? "on" : "", "My repositories"); tConn.href = "#/new?tab=connected";
    const tImport = el("a", tab === "import" ? "on" : "", "Paste a URL"); tImport.href = "#/new";
    const tTpl = el("a", tab === "templates" ? "on" : "", "Templates"); tTpl.href = "#/new?tab=templates";
    const tUp = el("a", tab === "upload" ? "on" : "", "Upload files"); tUp.href = "#/new?tab=upload";
    tabs.append(tUp, tConn, tImport, tTpl);
    const wrap = el("div");
    setView(view(head, tabs, wrap));
    if (tab === "templates") renderTemplates(wrap, fw);
    else if (tab === "upload") renderUpload(wrap);
    else if (tab === "connected") renderConnected(wrap, fw);
    else renderImport(wrap, fw, params.repo, params.private === "1");
  });

  // ---------------------------------------------------------------- FILE UPLOAD
  function fmtBytes(n) { return n < 1048576 ? Math.max(1, Math.round(n / 1024)) + " KB" : (n / 1048576).toFixed(1) + " MB"; }

  // A drag-and-drop zip chooser shared by "new project" and "upload new version".
  // Accepts a .zip OR a whole project folder (chosen or dragged in). A folder is packed into a
  // zip in the browser (see zipper.js) just before it is sent. `ready()` gives the File to send.
  function zipPicker() {
    const box = el("label", "drop");
    const input = el("input"); input.type = "file"; input.accept = ".zip,application/zip"; input.hidden = true;
    const dirInput = el("input"); dirInput.type = "file"; dirInput.hidden = true; dirInput.multiple = true;
    dirInput.setAttribute("webkitdirectory", ""); dirInput.setAttribute("directory", "");
    const msg = el("div", "drop-msg");
    box.append(input, msg);
    const links = el("div", "drop-links");
    const pickDir = el("button", "link-btn", "choose a folder"); pickDir.type = "button";
    const pickZip = el("button", "link-btn", "choose a .zip"); pickZip.type = "button";
    links.append(document.createTextNode("Or "), pickDir, document.createTextNode(" · "), pickZip);
    links.addEventListener("click", (e) => e.stopPropagation());
    pickDir.onclick = (e) => { e.preventDefault(); e.stopPropagation(); dirInput.click(); };
    pickZip.onclick = (e) => { e.preventDefault(); e.stopPropagation(); input.click(); };
    let file = null, folder = null;   // folder = { entries, rootName }
    let changed = () => {};
    const maxMb = () => State.maxUploadMb || 100;
    function show() {
      if (folder) {
        const bytes = folder.entries.reduce((n, e) => n + e.file.size, 0);
        msg.innerHTML = svg("check") + "<div><b>" + esc(folder.rootName || "Your folder") + "</b><div class='muted small'>" + folder.entries.length + " files · " + fmtBytes(bytes) +
          (folder.skipped ? " · node_modules and hidden system files left out" : "") + " · click to choose again</div></div>";
      } else if (file) {
        msg.innerHTML = svg("check") + "<div><b>" + esc(file.name) + "</b><div class='muted small'>" + fmtBytes(file.size) + " · click to choose a different file</div></div>";
      } else {
        msg.innerHTML = svg("upload") + "<div><b>Drop your project folder or .zip here</b><div class='muted small'>or click to choose a .zip</div></div>";
      }
    }
    function setZip(f) {
      if (f && !f.name.toLowerCase().endsWith(".zip")) { toast("That isn’t a .zip file. Drop a .zip, or drop your whole project folder.", "error"); return; }
      file = f || null; folder = null; show(); changed();
    }
    function setFolder(res, hadSkips) {
      if (!res.entries.length) { toast("That folder has no files to upload.", "error"); return; }
      res.skipped = hadSkips; folder = res; file = null; show(); changed();
    }
    input.onchange = () => setZip(input.files[0]);
    dirInput.onchange = () => { const all = dirInput.files.length; const r = ZipTools.fromInput(dirInput.files); setFolder(r, r.entries.length < all); dirInput.value = ""; };
    ["dragenter", "dragover"].forEach((ev) => box.addEventListener(ev, (e) => { e.preventDefault(); box.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => box.addEventListener(ev, (e) => { e.preventDefault(); box.classList.remove("over"); }));
    box.addEventListener("drop", async (e) => {
      const items = [...(e.dataTransfer.items || [])];
      const hasDir = items.some((i) => i.webkitGetAsEntry && i.webkitGetAsEntry() && i.webkitGetAsEntry().isDirectory);
      if (hasDir) {
        msg.innerHTML = "<span class='spinner'></span><div><b>Reading your folder…</b></div>";
        try { const r = await ZipTools.fromDrop(e.dataTransfer); setFolder(r, true); } catch (err) { toast("Couldn’t read that folder. Try ‘choose a folder’ instead.", "error"); show(); }
      } else setZip(e.dataTransfer.files[0]);
    });
    show();
    const node = el("div"); node.append(box, links, dirInput);
    return {
      node,
      has: () => !!(file || folder),
      onChange(fn) { changed = fn; },
      clear() { file = null; folder = null; input.value = ""; show(); },
      open() { input.click(); },
      // The file to send: the chosen zip, or the folder packed into a zip.
      async ready(onPack) {
        if (file) return file;
        if (!folder) return null;
        const total = folder.entries.reduce((n, e) => n + e.file.size, 0);
        if (total > maxMb() * 1024 * 1024) throw new Error("This folder is " + fmtBytes(total) + ". The limit is " + maxMb() + " MB. Remove large files such as videos or node_modules and try again.");
        const blob = await ZipTools.build(folder.entries, onPack);
        return new File([blob], (folder.rootName || "project") + ".zip", { type: "application/zip" });
      },
    };
  }

  function progressBar() {
    const wrap = el("div", "upload-progress"); wrap.hidden = true;
    const bar = el("div", "bar"); const fill = el("div", "fill"); bar.append(fill);
    const txt = el("div", "muted small"); wrap.append(bar, txt);
    let done = "Upload complete — checking your project…";
    return { node: wrap, hide() { wrap.hidden = true; }, after(t) { done = t; },
             set(f) { wrap.hidden = false; fill.style.width = Math.round(f * 100) + "%"; txt.textContent = f < 1 ? "Uploading… " + Math.round(f * 100) + "%" : done; } };
  }

  function renderUpload(wrap) {
    const card = el("div", "card card-pad");
    card.innerHTML = "<h3 style='margin:0 0 4px'>Upload your project</h3>" +
      "<p class='muted' style='margin:0 0 16px'>Drop your project <b>folder</b> or a <b>.zip</b> — a website (HTML, CSS, JavaScript or a built <b>dist</b> folder) or an application's source code. Up to <b>" + (State.maxUploadMb || 100) + " MB</b>. Codeskys checks what it contains and shows how it will be deployed before anything starts.</p>";
    const nf = el("div", "field"); nf.innerHTML = "<label>Project name</label>";
    const ni = el("input", "input"); ni.placeholder = "My portfolio"; nf.append(ni);
    const lf = el("div", "field"); lf.innerHTML = "<label>Link name <span class='muted small'>(optional)</span></label>";
    const li = el("input", "input mono"); li.placeholder = "rahul-portfolio"; lf.append(li);
    const hint = el("div", "muted small", "Your link will be built from your project name."); lf.append(hint);
    li.oninput = () => { hint.textContent = li.value.trim() ? "Your link: …/" + li.value.trim().toLowerCase() : "Your link will be built from your project name."; };
    const picker = zipPicker(); const prog = progressBar(); const slot = el("div");
    const go1 = el("button", "btn accent", "Check project");
    go1.style.marginTop = "14px";
    const flow = uploadFlow({ picker, prog, slot, button: go1, deploy: async (fields) => {
      if (!ni.value.trim()) throw new Error("Give your project a name.");
      const form = new FormData();
      form.append("name", ni.value.trim()); form.append("slug", li.value.trim());
      Object.entries(fields).forEach(([k, v]) => form.append(k, v));
      const r = await Api.upload("/api/projects/upload", form);
      toast(fields.mode === "docs" ? "Publishing your documentation" : "Deployment started");
      go("#/projects/" + r.project.slug + "/deployments/" + r.deployment_id);
    } });
    go1.onclick = () => {
      if (!ni.value.trim()) return toast("Give your project a name.", "error");
      flow.check();
    };
    const ff = el("div", "field"); ff.innerHTML = "<label>Your files</label>"; ff.append(picker.node);
    card.append(nf, lf, ff, prog.node, go1, slot);
    wrap.append(card);
  }

  // Pre-deployment readiness (kova/readiness.py). The upload is checked first and the report says what
  // Codeskys found: an application, a static website, or (documents, datasets, notebooks...) nothing
  // to run, with what is missing. Deploy sends only the token of the checked upload, not the files again.
  const ORIGIN = { source: "Your files", unsupported: "Not supported", infrastructure: "Codeskys server", configuration: "Settings" };
  function uploadFlow({ picker, prog, slot, button, slug, deploy }) {
    let token = null, rootDir = null;
    const reset = () => { token = null; rootDir = null; clear(slot); prog.hide(); button.style.display = ""; };
    picker.onChange(reset);
    async function check() {
      if (!picker.has() && !token) return toast("Choose your project folder or a .zip first.", "error");
      spin(button, token ? "Checking…" : "Preparing…");
      try {
        const form = new FormData();
        if (token) form.append("check_token", token);
        else { const f = await picker.ready(); button.innerHTML = '<span class="spinner"></span> Uploading…'; form.append("file", f); }
        if (slug) form.append("slug", slug);
        if (rootDir !== null) form.append("root_dir", rootDir);
        prog.after("Upload complete — checking your project…");
        const r = await Api.upload("/api/projects/upload/check", form, token ? null : prog.set);
        token = r.check_token; prog.hide(); show(r.readiness);
      } catch (e) {
        if (e.status === 404 || /expired/.test(e.message)) token = null;
        toast(e.message, "error");
      }
      unspin(button);
    }
    async function send(fields, b) {
      spin(b, "Starting…");
      try { await deploy(Object.assign({ check_token: token, root_dir: rootDir === null ? "" : rootDir }, fields)); }
      catch (e) {
        unspin(b);
        if (e.data && e.data.readiness) { token = e.data.check_token || token; show(e.data.readiness); }
        toast(e.message, "error");
      }
    }
    function show(r) {
      if (rootDir === null && r.deploy_as === "build") rootDir = r.root_dir || "";
      button.style.display = "none";      // the report's own buttons take over
      clear(slot);
      slot.append(readinessView(r, {
        token,
        deploy: (b) => send({}, b),
        docs: (fields, b) => send(Object.assign({ mode: "docs" }, fields), b),
        replace: () => { reset(); picker.clear(); picker.open(); },
        root: (dir) => { rootDir = dir; check(); },
      }));
    }
    return { check };
  }

  function readinessView(r, act) {
    const box = el("div", "card card-pad readiness");
    box.append(el("div", "rd-head", "<span class='badge " + (r.ready ? "live" : "bad") + "'>" + (r.ready ? "Ready to deploy" : "Not deployable") + "</span><b>" + esc(r.label || "Upload checked") + "</b>"));
    box.append(el("p", "rd-summary", esc(r.summary)));
    const s = r.settings || {};
    const kinds = Object.entries(r.counts || {}).map(([k, n]) => n + " " + k + (n === 1 ? "" : "s")).join(", ");
    const facts = [["Upload", r.size + (r.unpacked ? " · " + r.unpacked + " unpacked" : "")], ["Files", (r.file_count || 0) + (kinds ? " (" + kinds + ")" : "")]];
    if (r.framework_name) facts.push(["Framework", r.framework_name]);
    if (s.runtime) facts.push(["Runtime", s.runtime]);
    if (r.deploy_as === "build") facts.push(["Application root", r.root_dir ? r.root_dir + "/" : "top of the upload"]);
    if (r.deploy_as === "static") facts.push(["Published folder", r.root_dir ? r.root_dir + "/" : "top of the upload"]);
    if (s.install) facts.push(["Install command", s.install]);
    if (s.build) facts.push(["Build command", s.build]);
    if (s.start) facts.push(["Start command", s.start]);
    if (s.port) facts.push(["Port", String(s.port)]);
    if ((r.services || []).length) facts.push(["Required services", r.services.join(", ")]);
    const grid = el("div", "rd-facts");
    facts.forEach(([k, v]) => grid.append(el("div", "kv", "<div class='k'>" + esc(k) + "</div><div class='v mono'>" + esc(v) + "</div>")));
    box.append(grid);
    if ((r.checks || []).length) {
      const ul = el("ul", "rd-checks");
      r.checks.forEach((c) => ul.append(el("li", "rd-" + c.status, svg(c.status === "pass" ? "check" : c.status === "fail" ? "x" : "alert") + "<span><b>" + esc(c.name) + "</b> — " + esc(c.detail) + "</span>")));
      box.append(ul);
    }
    (r.problems || []).forEach((p) => box.append(el("div", "callout bad", "<span class='i'>" + svg("alert") + "</span><div><b>" + esc(ORIGIN[p.origin] || "Problem") + ":</b> " + esc(p.message) + "</div>")));
    if (r.missing) box.append(el("div", "callout info", "<span class='i'>" + svg("info") + "</span><div><b>What is missing:</b> " + esc(r.missing) + "</div>"));
    (r.warnings || []).forEach((w) => box.append(el("div", "callout warn", "<span class='i'>" + svg("alert") + "</span><div>" + esc(w) + "</div>")));
    const roots = (r.candidates || []).filter((c) => c.deployable);
    if (roots.length > 1) {
      const f = el("div", "field rd-root"); f.innerHTML = "<label>Application root</label>";
      const sel = el("select", "input");
      roots.forEach((c) => { const o = el("option"); o.value = c.root; o.textContent = (c.root || "(top of the upload)") + " — " + c.label; if (c.root === (r.root_dir || "")) o.selected = true; sel.append(o); });
      const use = K.btn("Use this folder", { cls: "ghost", onClick: () => act.root(sel.value) });
      f.append(sel, use); box.append(f);
    }
    const files = el("details", "rd-files"); if (!r.ready) files.open = true;
    files.append(el("summary", "", "Files detected (" + (r.file_count || 0) + (r.file_count > (r.files || []).length ? ", first " + r.files.length + " shown" : "") + ")"));
    const fl = el("ul");
    (r.files || []).forEach((f) => fl.append(el("li", "", "<span class='mono'>" + esc(f.path) + "</span><span class='muted small'>" + esc(f.size) + " · " + esc(f.kind) + "</span>")));
    files.append(fl); box.append(files);
    const actions = el("div", "rd-actions");
    if (r.ready) { const d = el("button", "btn accent", "Deploy"); d.onclick = () => act.deploy(d); actions.append(d); }
    actions.append(K.btn(r.ready ? "Choose different files" : "Replace source files", { cls: r.ready ? "ghost" : "accent", icon: "upload", onClick: act.replace }));
    let docsPanel = null;
    if ((r.options || []).includes("docs")) {
      actions.append(K.btn("Publish as documentation…", { cls: "ghost", icon: "book", onClick: () => {
        if (docsPanel) { docsPanel.remove(); docsPanel = null; return; }
        docsPanel = docsPublisher(r, act); box.append(docsPanel);
      } }));
    }
    box.append(actions);
    box.querySelectorAll(".callout").forEach((c) => { c.dataset.keep = "1"; });   // real findings, never an upsell
    return box;
  }

  // Documentation hosting is only ever the student's explicit choice, after a preview and a confirmation.
  function docsPublisher(r, act) {
    const wrap = el("div", "rd-docs");
    wrap.append(el("p", "muted small", "Preview of the documentation site. Markdown, text and notebooks become web pages (no scripts; notebooks are not executed); PDFs and images are linked. Nothing is published until you confirm."));
    const frame = el("iframe", "rd-preview"); frame.setAttribute("sandbox", ""); frame.title = "Documentation preview";
    frame.src = "/api/projects/upload/check/" + encodeURIComponent(act.token) + "/docs/";
    wrap.append(frame);
    if ((r.confidential || []).length) wrap.append(el("div", "callout warn", "<span class='i'>" + svg("lock") + "</span><div><b>Marked confidential or owner-only:</b> " + r.confidential.map(esc).join(", ") + ". Publish only if you are allowed to make it public.</div>"));
    const tick = (label) => { const l = el("label", "rd-tick"); const c = el("input"); c.type = "checkbox"; l.append(c, document.createTextNode(" " + label)); wrap.append(l); return c; };
    const pub = tick("These documents may be public on the internet.");
    const conf = (r.confidential || []).length ? tick("I am allowed to publish the documents marked confidential.") : null;
    const go1 = el("button", "btn accent", "Publish documentation");
    go1.onclick = () => {
      if (!pub.checked || (conf && !conf.checked)) return toast("Confirm that the documents may be public first.", "error");
      act.docs({ confirm_public: "1", confirm_confidential: conf ? "1" : "" }, go1);
    };
    wrap.append(go1);
    wrap.querySelectorAll(".callout").forEach((c) => { c.dataset.keep = "1"; });
    return wrap;
  }

  // Upload a new version of an uploaded project (free projects keep their original 24 hours).
  function openUploadModal(p) {
    const b = el("div");
    b.append(el("p", "muted", "Upload a new folder or .zip to replace your live site. The link stays the same, and the new version appears as soon as it is ready."));
    const picker = zipPicker(); const prog = progressBar(); const slot = el("div");
    const go1 = el("button", "btn accent", "Check project");
    b.append(picker.node, prog.node, slot);
    const flow = uploadFlow({ picker, prog, slot, button: go1, slug: p.slug, deploy: async (fields) => {
      const form = new FormData();
      Object.entries(fields).forEach(([k, v]) => form.append(k, v));
      const r = await Api.upload("/api/projects/" + p.slug + "/upload", form);
      K.closeLayer(); toast(fields.mode === "docs" ? "Publishing your documentation" : "Deployment started");
      go("#/projects/" + p.slug + "/deployments/" + r.deployment.id);
    } });
    go1.onclick = () => flow.check();
    openModal({ title: "Upload new files", desc: p.name, body: b, wide: true, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
  }

  const TEMPLATES = [
    { name: "Next.js Starter", fw: "nextjs", desc: "Full-stack React framework with server rendering and file-based routing.", repo: "https://github.com/vercel/next-learn-starter", tags: ["React", "SSR"] },
    { name: "Vite + React", fw: "react", desc: "Lightning-fast React single-page app bundled with Vite.", repo: "https://github.com/vitejs/vite-plugin-react", tags: ["React", "SPA"] },
    { name: "Vue 3 SPA", fw: "vue", desc: "Modern Vue 3 single-page application with the composition API.", repo: "https://github.com/coollabsio/coolify-examples", tags: ["Vue"] },
    { name: "SvelteKit", fw: "svelte", desc: "The fastest way to build Svelte apps with routing and SSR.", repo: "https://github.com/sveltejs/template", tags: ["Svelte"] },
    { name: "Nuxt", fw: "nuxt", desc: "Intuitive Vue framework for server-rendered applications.", repo: "https://github.com/nuxt/starter", tags: ["Vue", "SSR"] },
    { name: "Astro Blog", fw: "astro", desc: "Content-focused static site with islands architecture.", repo: "https://github.com/coollabsio/coolify-examples", tags: ["Static"] },
    { name: "Gatsby", fw: "gatsby", desc: "React-based static site generator with a rich plugin ecosystem.", repo: "https://github.com/gatsbyjs/gatsby-starter-default", tags: ["React", "Static"] },
    { name: "Node.js API", fw: "node", desc: "Express-style Node.js server ready to deploy as a web service.", repo: "https://github.com/heroku/node-js-getting-started", tags: ["Node", "API"] },
    { name: "Python Flask", fw: "flask", desc: "Minimal Python web app served with Gunicorn.", repo: "https://github.com/heroku/python-getting-started", tags: ["Python"] },
    { name: "Static HTML", fw: "static", desc: "A plain HTML/CSS/JS site served straight from your repo.", repo: "https://github.com/cloudacademy/static-website-example", tags: ["Static"] },
  ];

  function renderTemplates(wrap, fw) {
    const grid = el("div", "tpl-grid");
    TEMPLATES.forEach((t) => {
      const c = el("div", "card tpl");
      c.append(el("div", "row", fwLogo(t.fw, "lg") + "<div><h4>" + esc(t.name) + "</h4></div>"));
      c.append(el("p", "", esc(t.desc)));
      c.append(el("div", "tags", t.tags.map((x) => "<span class='badge'>" + esc(x) + "</span>").join("")));
      const use = K.btn("Use template", { cls: "accent block", icon: "rocket", onClick: () => go("#/new?repo=" + encodeURIComponent(t.repo)) });
      c.append(use);
      grid.append(c);
    });
    wrap.append(grid);
  }

  async function renderConnected(wrap, fw) {
    const card = el("div", "card");
    card.append(el("div", "card-head", "<div><h3>Your repositories</h3><p>Pick a repository from a connected account — private ones included.</p></div>"));
    const body = el("div", "card-pad");
    card.append(body);
    wrap.append(card);
    let provs = [];
    try { provs = (await Api.get("/api/git/providers")).providers; }
    catch (e) { body.append(el("p", "muted", "Could not load providers.")); return; }
    const connected = provs.filter((p) => p.connected);
    if (!connected.length) {
      clear(body);
      const box = emptyState("git", "No Git account connected",
        "Connect GitHub or GitLab to browse your repositories and deploy private ones.");
      const btns = el("div", "np-connect");
      provs.forEach((pr) => btns.append(K.btn("Connect your " + pr.label + " account", { cls: pr.provider === "github" ? "accent" : "", icon: "git", onClick: () => connectGit(pr) })));
      box.append(btns);
      body.append(box);
      return;
    }
    const bar = el("div", "toolbar");
    const seg = el("div", "seg");
    let active = connected[0].provider;
    connected.forEach((p) => {
      const b = el("button", p.provider === active ? "on" : "", esc(p.label) + " · " + esc(p.username));
      b.onclick = () => { active = p.provider; seg.querySelectorAll("button").forEach((x) => x.classList.remove("on")); b.classList.add("on"); load(); };
      seg.append(b);
    });
    const search = el("div", "search", svg("search", "sm"));
    const input = el("input", "input"); input.placeholder = "Filter repositories…";
    search.append(input);
    bar.append(seg, search);
    const list = el("div");
    clear(body); body.append(bar, list);
    let repos = [];
    function paint() {
      const q = input.value.trim().toLowerCase();
      clear(list);
      const items = repos.filter((r) => !q || r.full_name.toLowerCase().includes(q));
      if (!items.length) {
        const address = /^https?:|\.[a-z]{2,}(\/|$)/i.test(q);      // an address typed into the search box belongs to the other tab
        list.append(el("p", "muted", address ? "This box searches your repositories. To enter an address, use <a class='link' href='#/new?tab=import&repo=" + encodeURIComponent(input.value.trim()).replace(/'/g, "%27") + "'>Paste a URL</a>." : "No repositories match."));
        return;
      }
      items.slice(0, 60).forEach((r) => {
        const row = el("div", "row");
        row.style.cssText = "padding:12px 0;border-top:1px solid var(--line);gap:12px";
        row.innerHTML = svg("git", "sm") + "<div style='flex:1;min-width:0'><div class='row'><b class='ellipsis'>" +
          esc(r.full_name) + "</b>" + (r.private ? "<span class='badge'>Private</span>" : "") +
          (r.language ? "<span class='badge'>" + esc(r.language) + "</span>" : "") +
          "</div><div class='muted small ellipsis'>" + esc(r.description || "No description") + "</div></div>" +
          "<span class='muted small'>" + timeAgo(r.updated_at) + "</span>";
        row.append(K.btn("Import", { cls: "accent sm", icon: "rocket", onClick: () => importRepo(r, active, fw) }));
        list.append(row);
      });
    }
    input.oninput = paint;
    async function load() {
      clear(list); list.append(el("div", "skel h"), el("div", "skel h"));
      try { repos = (await Api.get("/api/git/" + active + "/repos")).repos; paint(); }
      catch (e) { clear(list); list.append(el("div", "callout bad", svg("alert") + "<div>" + esc(e.message) + "</div>")); }
    }
    load();
  }

  async function importRepo(repo, provider, fw) {
    const b = el("div");
    b.innerHTML = "<div class='repo-preview'>" + svg("git", "lg") + "<div style='flex:1;min-width:0'><b>" +
      esc(repo.full_name) + "</b>" + (repo.private ? " <span class='badge'>Private</span>" : "") +
      "<div class='muted small ellipsis'>" + esc(repo.description || "No description") + "</div></div></div>";
    const nf = el("div", "field"); nf.innerHTML = "<label>Project name</label>";
    const ni = el("input", "input"); ni.value = repo.name; nf.append(ni);
    const branch = branchPicker([repo.default_branch], repo.default_branch);
    const ff = el("div", "field"); ff.innerHTML = "<label>Framework preset</label>";
    const fs = el("select", "select");
    // "Automatic" until the code is read: a preset is never picked just because it is first in the list.
    fs.innerHTML = "<option value='auto'>Automatic (recommended)</option>" +
      fw.map((f) => "<option value='" + f.id + "'>" + esc(f.name) + "</option>").join("");
    const fh = el("div", "hint", "Checking the repository…");
    ff.append(fs, fh);
    const note = el("div");
    const g = el("div", "grid-2"); g.append(nf, branch.field);
    b.append(g, ff, note);
    const go1 = el("button", "btn accent", "Create & Deploy");
    openModal({ title: "Import " + repo.name, body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
    let rootDir = "";
    async function check() {
      clear(note); go1.disabled = false;
      try {
        const { repo: seen } = await Api.get("/api/git/inspect?url=" + encodeURIComponent(repo.url) + "&provider=" + provider);
        if (seen.empty) {
          go1.disabled = true; branch.set([], null); fh.textContent = "";
          const c = el("div", "callout warn", svg("info") + "<div>" + esc(seen.detection) + "</div>");
          c.append(K.btn("Refresh", { cls: "ghost sm", onClick: check }));
          note.append(c);
          return;
        }
        branch.set(seen.branches, seen.default_branch);
        fs.value = seen.framework; rootDir = seen.root_dir || "";
        fh.textContent = detectionHint(seen);
        if (seen.category === "unsafe" || (!seen.detected && seen.detection)) {
          note.append(el("div", "callout " + (seen.category === "unsafe" ? "bad" : "warn"), svg("info") + "<div>" + esc(seen.detection) + "</div>"));
          if (seen.category === "unsafe") go1.disabled = true;
        }
      } catch (e) { fh.textContent = e.message + " Codeskys will detect the framework when it builds."; }
    }
    check();
    go1.onclick = async () => {
      spin(go1, "Creating…");
      try {
        const r = await Api.post("/api/projects", {
          name: ni.value.trim(), repo_url: repo.url, branch: branch.value(), framework: fs.value,
          root_dir: fs.value === "auto" ? "" : rootDir,
          git_provider: provider, repo_external_id: repo.external_id, is_private: repo.private, deploy: true,
        });
        K.closeLayer(); toast("Project created");
        if (r.deployment_id) go("#/projects/" + r.project.slug + "/deployments/" + r.deployment_id);
        else go("#/projects/" + r.project.slug);
      } catch (e) { toast(e.message, "error"); unspin(go1); }
    };
  }

  function renderImport(wrap, fw, prefillRepo) {
    const hero = el("div", "import-hero");
    const form = el("div", "card card-pad");
    const side = el("div", "card card-pad");
    hero.append(form, side);
    wrap.append(hero);

    const model = { repo: null, framework: "static", name: "", slug: "", branch: "main", env: [],
      install_command: "", build_command: "", output_dir: "", start_command: "", root_dir: "", port: "", deploy: true };

    form.innerHTML = "<h3 style='margin:0 0 4px'>Import Git repository</h3><p class='muted' style='margin:0 0 16px'>Paste the GitHub address or the live address of your project.</p>";
    const repoField = el("div", "field");
    repoField.innerHTML = "<label>Project address</label>";
    const repoGroup = el("div", "input-group right");
    const repoInput = el("input", "input mono"); repoInput.placeholder = "https://github.com/owner/repo"; repoInput.value = prefillRepo || "";
    const repoBtn = el("button", "btn accent", "Fetch");
    repoGroup.append(repoInput, repoBtn); repoField.append(repoGroup);
    const repoHint = el("div", "hint", "Codeskys reads public repository metadata to detect the framework."); repoField.append(repoHint);
    form.append(repoField);

    const detail = el("div"); form.append(detail);

    async function fetchRepo() {
      const url = repoInput.value.trim();
      if (!url) return;
      spin(repoBtn, "Fetching…");
      try {
        const seen = await Api.post("/api/project-reader/inspect", { url });
        if (seen.known) { paintProgram(seen); return; }
        if (!seen.repository) { toast("Codeskys publishes from a GitHub address or your files. Paste the GitHub address of this project.", "error"); return; }
        const { repo } = await Api.get("/api/git/inspect?url=" + encodeURIComponent(url));
        model.repo = repo; model.framework = repo.framework || "auto";
        model.name = repo.repo; model.branch = repo.default_branch || ""; if (repo.root_dir) model.root_dir = repo.root_dir;
        applyFrameworkDefaults();
        paintDetail(repo);
        offerAnalysis(url);
      } catch (e) { toast(e.message, "error"); }
      finally { unspin(repoBtn); }
    }
    // A program project: both links, read once and published with its own work and results (kova/reader.py).
    function paintProgram(seen) {
      clear(detail);
      const box = el("div", "stack"); box.style.cssText = "display:grid;gap:14px;margin-top:16px"; detail.append(box);
      side.innerHTML = "<h3 style='margin:0 0 14px'>How it works</h3><ol style='margin:0;padding-left:20px;line-height:1.9'><li>Codeskys confirms that the project is yours.</li><li>It reads your live project and your GitHub repository.</li><li>It publishes your application and your completed work.</li><li>You get one link to share.</li></ol>";
      box.append(el("div", "callout live", svg("check") + "<div><b>" + esc(seen.project.name) + "</b> " + esc(seen.project.title) + "</div>"));
      const field = (label, value, hint) => {
        const f = el("div", "field"), id = "pr-" + label.split(" ")[0].toLowerCase();
        f.innerHTML = "<label for='" + id + "'>" + esc(label) + "</label>";
        const input = el("input", "input mono"); input.id = id; input.value = value || ""; input.placeholder = hint;
        f.append(input); box.append(f); return input;
      };
      const live = field("Live project", seen.live_url, "https://my-project.example.com");
      const github = field("GitHub repository", seen.github_url, "https://github.com/your-name/your-project");
      if (!seen.github_connected) box.append(el("div", "callout info", svg("info") + "<div>Connect GitHub once, so Codeskys can confirm that the repository is yours. <a class='link' href='#/new?tab=connected'>Connect GitHub</a> · <a class='link' href='/help/github' target='_blank' rel='noopener'>Guide</a></div>"));
      const out = el("div"); out.setAttribute("aria-live", "polite");
      const toLicense = () => { sessionStorage.setItem("codeskys-license", JSON.stringify([live.value.trim(), github.value.trim()])); go("#/license"); };
      if (seen.licensed === false) {
        box.append(el("div", "callout info", svg("key") + "<div><b>This project needs its license first.</b> Get the license, then come back here and create the project.</div>"));
        const get = K.btn("Get license", { cls: "accent", icon: "key", onClick: toLicense }); get.style.justifySelf = "start"; box.append(get);
        if (State.user.role !== "admin") return;
      }
      const run = K.btn("Create project", { cls: seen.licensed === false ? "" : "accent", icon: "rocket", onClick: async () => {
        clear(out);
        if (!live.value.trim() || !github.value.trim()) { out.append(el("div", "callout bad", svg("alert") + "<div>Enter both links.</div>")); return; }
        spin(run, "Reading your project…");
        try {
          const r = await Api.post("/api/project-reader/create", { live_url: live.value.trim(), github_url: github.value.trim() });
          go("#/projects/" + r.project.slug);
        } catch (e) {
          const link = e.message.includes("read-only access") && seen.github_access_url ? " <a class='link' target='_blank' rel='noopener' href='" + esc(seen.github_access_url) + "'>Give access on GitHub</a> · <a class='link' target='_blank' rel='noopener' href='/help/github#guide-access'>Guide</a>" : "";
          out.append(el("div", "callout bad", svg("alert") + "<div>" + esc(e.message) + link + "</div>"));
        }
        finally { unspin(run); }
      } });
      run.style.justifySelf = "start"; box.append(run, out);
    }
    repoBtn.onclick = fetchRepo;
    repoInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); fetchRepo(); } });

    // Whole-repository analysis: every app found, with commands, port, runtime, env and notes.
    // Opt-in and read-only: the live engine ("Automatic" + auto settings) still decides the commands.
    const analysisBox = el("div");
    function offerAnalysis(url) {
      clear(analysisBox);
      analysisBox.append(K.btn("Analyse the whole repository", { cls: "sm ghost", icon: "search", onClick: () => analyse(url, model.branch) }));
      detail.prepend(analysisBox);
    }
    async function analyse(url, branch) {
      clear(analysisBox);
      analysisBox.append(el("div", "muted small", "<span class='spinner'></span> Analysing the repository…"));
      try {
        const a = (await Api.get("/api/git/analyze?url=" + encodeURIComponent(url) + "&branch=" + encodeURIComponent(branch || ""))).analysis;
        paintAnalysis(a);
      } catch (e) { clear(analysisBox); analysisBox.append(el("div", "muted small", "Analysis unavailable: " + esc(e.message))); }
    }
    function useApp(app) {
      model.root_dir = app.root || "";
      paintDetail(model.repo); detail.prepend(analysisBox);
    }
    function paintAnalysis(a) {
      clear(analysisBox);
      const box = el("div", "card card-pad analysis"); box.style.margin = "12px 0";
      box.append(el("div", "row", svg("search", "sm") + "<b>Detected in this repository</b>" + (a.monorepo ? "<span class='badge'>Monorepo</span>" : "") +
        (a.needs_confirmation ? "<span class='badge warn'>Please confirm</span>" : "")));
      (a.warnings || []).forEach((w) => box.append(el("div", "callout warn", svg("info") + "<div>" + esc(w) + "</div>")));
      (a.apps || []).forEach((app) => {
        const row = el("div", "analysis-app");
        const where = app.root ? "/" + app.root : "repository root";
        let html = "<div style='flex:1;min-width:0'><b>" + esc(app.label) + "</b> <span class='muted small'>in " + esc(where) + "</span>";
        if (app.deploy_path) {
          html += "<div class='muted small mono'>" + esc([app.install, app.build, app.start].filter(Boolean).join("  →  ") || "no commands needed") +
            (app.port ? " · port " + app.port : "") + (app.runtime ? " · " + esc(app.runtime.name + " " + app.runtime.version) : "") + "</div>";
        } else html += "<div class='muted small'>" + esc(app.reason) + "</div>";
        if (app.databases && app.databases.length) html += "<div class='muted small'>Uses: " + esc(app.databases.join(", ")) + "</div>";
        if (app.env_required && app.env_required.length) html += "<div class='muted small'>Needs env: <code>" + esc(app.env_required.join(", ")) + "</code></div>";
        (app.notes || []).concat(app.workers || []).forEach((n) => { html += "<div class='muted small'>• " + esc(n) + "</div>"; });
        html += "</div>";
        row.innerHTML = html;
        if (app.deploy_path && app.root) row.append(K.btn(model.root_dir === app.root ? "Selected" : "Use this folder", { cls: "sm", onClick: () => useApp(app) }));
        box.append(row);
      });
      analysisBox.append(box);
      if (!analysisBox.isConnected) detail.prepend(analysisBox);
    }

    function applyFrameworkDefaults() {
      const f = fw.find((x) => x.id === model.framework) || {};
      model.install_command = f.install || ""; model.build_command = f.build || "";
      model.output_dir = f.output || ""; model.start_command = f.start || ""; model.port = f.port || "";
    }

    function paintDetail(repo) {
      clear(detail);
      if (repo.reachable === false) {
        const c = el("div", "callout warn"); c.dataset.keep = "1"; c.innerHTML = svg("info") + "<div>Couldn’t read this repository from GitHub right now. You can still deploy it — pick the framework and build settings below.</div>";
        detail.append(c);
      } else {
        const prev = el("div", "repo-preview");
        prev.innerHTML = svg("git", "lg") + "<div style='flex:1;min-width:0'><div class='row'><b>" + esc(repo.full_name) + "</b>" + (repo.language ? "<span class='badge'>" + esc(repo.language) + "</span>" : "") + "</div>" +
          "<div class='muted small ellipsis'>" + esc(repo.description || "No description") + "</div>" +
          (repo.latest_commit ? "<div class='muted small' style='margin-top:4px'>" + svg("history", "sm") + " " + esc(repo.latest_commit.message) + "</div>" : "") + "</div>";
        detail.append(prev);
      }
      if (repo.empty) {
        const c = el("div", "callout warn", svg("info") + "<div>" + esc(repo.detection) + "</div>");
        c.append(K.btn("Refresh", { cls: "ghost sm", onClick: fetchRepo }));
        detail.append(c);
        return;
      }
      // name + branch
      const g = el("div", "grid-2");
      g.append(field("Project name", (i) => { i.value = model.name; i.oninput = () => (model.name = i.value); }),
        branchPicker(repo.branches || [model.branch], model.branch, (v) => (model.branch = v)).field);
      detail.append(g);

      detail.append(el("label", "field", "<label>Framework preset</label>"));
      const pick = el("div", "fw-pick");
      [{ id: "auto", name: "Automatic" }, ...fw].forEach((f) => {
        const o = el("button", "fw-opt" + (f.id === model.framework ? " on" : ""), fwLogo(f.id) + "<span>" + esc(f.name) + "</span>");
        o.onclick = () => { model.framework = f.id; applyFrameworkDefaults(); pick.querySelectorAll(".fw-opt").forEach((x) => x.classList.remove("on")); o.classList.add("on"); refreshAdv(); };
        pick.append(o);
      });
      detail.append(pick, el("div", "hint", esc(detectionHint(repo))));
      const unsafe = repo.category === "unsafe";
      if (unsafe || (!repo.detected && repo.detection)) {
        detail.append(el("div", "callout " + (unsafe ? "bad" : "warn"), svg("info") + "<div>" + esc(repo.detection) + "</div>"));
      }

      const adv = el("details", "adv");
      adv.innerHTML = "<summary>" + svg("chevron", "sm") + "Build & output settings</summary>";
      const inner = el("div", "inner"); adv.append(inner);
      function refreshAdv() {
        clear(inner);
        inner.append(
          field("Root directory", (i) => { i.placeholder = "./"; i.value = model.root_dir; i.oninput = () => (model.root_dir = i.value); }, model.root_dir, true),
          field("Install command", (i) => { i.value = model.install_command; i.oninput = () => (model.install_command = i.value); }, "", true),
          field("Build command", (i) => { i.value = model.build_command; i.oninput = () => (model.build_command = i.value); }, "", true));
        const g2 = el("div", "grid-2");
        g2.append(field("Output directory", (i) => { i.value = model.output_dir; i.oninput = () => (model.output_dir = i.value); }, "", true),
          field("Port", (i) => { i.type = "number"; i.value = model.port; i.oninput = () => (model.port = i.value); }));
        inner.append(g2);
        inner.append(field("Start command", (i) => { i.value = model.start_command; i.placeholder = "(static sites need none)"; i.oninput = () => (model.start_command = i.value); }, "", true));
      }
      refreshAdv(); detail.append(adv);

      // env vars
      const envWrap = el("div", "field");
      envWrap.innerHTML = "<label>Environment variables</label><div class='hint'>Available to your build and runtime. Add secrets like API keys here.</div>";
      const envList = el("div"); envWrap.append(envList);
      function addEnvRow(k, v) {
        const row = el("div", "env-row");
        const ik = el("input", "input mono"); ik.placeholder = "KEY"; ik.value = k || "";
        const iv = el("input", "input mono"); iv.placeholder = "value"; iv.value = v || "";
        const del = el("button", "icon-btn", svg("x", "sm")); del.style.width = "34px"; del.style.height = "36px";
        del.onclick = () => row.remove();
        row.append(ik, iv, del); envList.append(row);
        return { ik, iv };
      }
      const addBtn = K.btn("Add variable", { cls: "ghost sm", icon: "plus", onClick: () => addEnvRow() });
      envWrap.append(addBtn);
      detail.append(envWrap);
      model._collectEnv = () => Array.from(envList.querySelectorAll(".env-row")).map((r) => {
        const [k, v] = r.querySelectorAll("input"); return { key: k.value.trim(), value: v.value };
      }).filter((e) => e.key);

      const deployCheck = el("label", "check");
      deployCheck.innerHTML = "<input type='checkbox' checked><div><b>Deploy immediately</b><span>Build and publish as soon as the project is created.</span></div>";
      deployCheck.querySelector("input").onchange = (e) => (model.deploy = e.target.checked);
      detail.append(deployCheck);

      const create = K.btn("Create & Deploy", { cls: "accent lg", icon: "rocket" });
      create.disabled = unsafe;
      create.onclick = async () => {
        if (!model.name.trim()) return toast("Give your project a name.", "error");
        spin(create, "Creating…");
        try {
          const payload = { name: model.name, repo_url: model.repo.url, framework: model.framework, branch: model.branch,
            install_command: model.install_command, build_command: model.build_command, output_dir: model.output_dir,
            start_command: model.start_command, root_dir: model.root_dir, port: model.port || undefined,
            node_version: model.node_version || undefined, env: model._collectEnv(), deploy: model.deploy };
          const r = await Api.post("/api/projects", payload);
          if (r.deploy_error) toast("Project created, but it could not be deployed: " + r.deploy_error, "error");
          else toast("Project created");
          if (r.deployment_id) go("#/projects/" + r.project.slug + "/deployments/" + r.deployment_id);
          else go("#/projects/" + r.project.slug);
        } catch (e) { toast(e.message, "error"); unspin(create); }
      };
      const foot = el("div", "row"); foot.style.marginTop = "18px"; foot.append(create, K.btn("Cancel", { cls: "ghost", href: "#/projects" }));
      detail.append(foot);
    }

    // side panel
    side.innerHTML = "<h3 style='margin:0 0 14px'>How it works</h3>";
    const steps = el("ol", "steps-v");
    [["Connect", "Paste a public Git repository URL."], ["Configure", "Codeskys detects your framework and fills in build commands."],
     ["Deploy", "We clone, build and publish — with live logs you can watch."], ["Share", "Get a live URL instantly, then add your own domain."]].forEach(([t, d], i) => {
      const li = el("li", i === 0 ? "on" : ""); li.innerHTML = "<span class='num'>" + (i + 1) + "</span><div><b>" + t + "</b>" + esc(d) + "</div>"; steps.append(li);
    });
    side.append(steps);
    const co = el("div", "callout info"); co.style.marginTop = "16px";
    co.innerHTML = svg("info") + "<div>Only <b>public</b> repositories are supported in this version. Private repo support arrives with Git provider sign-in.</div>";
    side.append(co);

    if (prefillRepo) fetchRepo();

    function field(label, setup, _v, mono) {
      const f = el("div", "field"); f.innerHTML = "<label>" + esc(label) + "</label>";
      const i = el("input", "input" + (mono ? " mono" : "")); setup(i); f.append(i); return f;
    }
  }

  // ---------------------------------------------------------------- PROJECT DETAIL (tabs)
  const PROJECT_TABS = [["", "Overview"], ["deployments", "Deployments"], ["domains", "Domains"], ["env", "Environment"], ["activity", "Activity"], ["settings", "Settings"]];
  const PROJECT_NAV = [
    { group: "Workspace", items: [["", "Project overview"], ["reviews", "Reviews"], ["results", "Results"], ["license", "License"], ["settings", "Project configuration"]] },
    { group: "Build & delivery", items: [["deployments", "Deployments"], ["pipelines", "Pipelines"], ["previews", "Deploy previews"], ["agents", "Build runners"], ["devops", "DevOps"]] },
    { group: "Infrastructure", items: [["compute", "Cloud compute"], ["database", "Database"], ["storage", "Data & storage"], ["functions", "Functions"]] },
    { group: "Security & network", items: [["identity", "Identity & analytics"], ["security", "Web security"], ["env", "Environment variables"], ["domains", "Domain management"], ["edge", "Edge network"]] },
    { group: "Operations", items: [["forms", "Forms"], ["observability", "Observability"], ["activity", "Activity logs"]] },
  ];
  K.projectShell = (...a) => projectShell(...a);       // for page modules (results.js, console.js)
  Object.assign(K, { storageCard: (p) => storageCard(p), volumesCard: (p) => volumesCard(p), databasesCard: (p) => databasesCard(p),
    functionsCard: (p) => functionsCard(p), addDomain: (p) => addDomain(p), verifyDomain: (p, d) => verifyDomain(p, d), openDeployModal: (p) => openDeployModal(p) });
  async function projectShell(slug, activeTab, builder) {
    // A project's Deployments tab belongs under "Deployments" in the left menu.
    K.setNav(activeTab === "deployments" ? "deployments" : "projects");
    let p;
    try { p = (await Api.get("/api/projects/" + slug)).project; }
    catch (e) { if (e.status === 404) return setView(view(emptyState("alert", "Project not found", "This project may have been deleted.", K.btn("Back to projects", { cls: "accent", href: "#/projects" })))); throw e; }
    // Viewers of a shared project do not get the deploy hook URLs (kova.teams).
    if (!p.hooks) { const hidden = "Hidden: you have view access"; p.hooks = { github: hidden, gitlab: hidden, generic: hidden, secret_set: false }; }
    K.setCrumbs([{ label: "Projects", href: "#/projects" }, { label: p.name }]);
    const head = el("div", "proj-head");
    head.append(el("span", "", fwLogo(p.framework, "lg")).firstChild);
    const t = el("div", "", "<h1>" + esc(p.name) + "</h1><div class='muted small'>" + svg("git", "sm") + " " + esc(p.repo_full_name || p.repo_url) + "</div>");
    t.style.minWidth = "0"; head.append(t);
    const actions = el("div", "actions");
    const liveNow = !!p.production && p.production.status === "ready";
    const visit = p.is_job ? K.btn("View results", { cls: "ghost", icon: "analytics", href: "#/projects/" + p.slug + "/results" })
      : K.btn("Visit Live Site", { cls: "ghost", icon: "external", href: liveNow ? liveHref(p) : undefined });
    if (!liveNow && !p.is_job) { visit.disabled = true; visit.title = "Not live yet"; }
    actions.append(visit);
    if (p.shared) actions.append(el("span", "badge", "Shared · " + esc(p.my_role)));
    if (p.my_role === "viewer") { /* read-only access: no deploy button */ }
    else if (p.access && p.access.blocked) actions.append(K.btn("Upgrade to continue", { cls: "accent", icon: "bolt", href: "#/billing" }));
    else actions.append(K.btn(p.program ? "Read project again" : p.source_type === "upload" ? "Upload new files" : "Deploy", { cls: "accent", icon: p.source_type === "upload" ? "upload" : "rocket", onClick: () => openDeployModal(p) }));
    const more = el("button", "icon-btn", svg("dots", "sm")); more.onclick = () => projectDetailMenu(more, p); actions.append(more); head.append(actions);

    const layout = el("div", "layout-side project-workspace");
    const nav = el("nav", "subnav project-subnav"); nav.setAttribute("aria-label", "Project navigation");
    PROJECT_NAV.forEach((group) => {
      nav.append(el("div", "project-subnav-label", group.group));
      group.items.forEach(([key, label]) => {
        const href = "#/projects/" + slug + (key ? "/" + key : "");
        const a = el("a", key === activeTab ? "on" : "", esc(label)); a.href = href;
        if (key === activeTab) a.setAttribute("aria-current", "page");
        nav.append(a);
      });
    });
    const body = el("div", "stack project-workspace-body");
    layout.append(nav, body);
    const strip = planStrip(p);
    if (strip) strip.style.marginBottom = "16px";
    setView(view(...[head, strip, layout].filter(Boolean)));
    await builder(p, body);
  }

  function projectDetailMenu(anchor, p) {
    K.dropdown(anchor, [
      { label: p.access && p.access.blocked ? "Upgrade to continue" : p.program ? "Read project again" : p.source_type === "upload" ? "Upload new files" : "Deploy now", icon: p.access && p.access.blocked ? "bolt" : p.source_type === "upload" ? "upload" : "rocket", action: () => openDeployModal(p) },
      ...(p.source_type === "upload" ? [] : [{ label: "Open repository", icon: "git", action: () => openNew(p.repo_url) }]),
      { label: p.is_paused ? "Resume project" : "Pause project", icon: p.is_paused ? "play" : "pause", action: () => togglePause(p) },
      { sep: true },
      { label: "Project settings", icon: "settings", action: () => go("#/projects/" + p.slug + "/settings") },
      { label: "Delete project", icon: "trash", danger: true, action: () => deleteProject(p) },
    ]);
  }
  async function togglePause(p) {
    try { await Api.patch("/api/projects/" + p.slug, { is_paused: !p.is_paused }); toast(p.is_paused ? "Project resumed" : "Project paused"); K.render(); }
    catch (e) { toast(e.message, "error"); }
  }
  function deleteProject(p) {
    const b = el("div");
    const a = p.access || {};
    // The free plan includes ONE project for life. Deleting it does not give a second one, so
    // say so clearly before the person confirms.
    if (a.is_free && !a.admin && (a.expires_at || a.blocked)) {
      const w = el("div", "callout bad delete-warning");
      w.innerHTML = svg("alert") + "<div><b>This is your only free project.</b> The Hobby plan includes one project. If you delete it, you will not be able to upload a new project on the Hobby plan. You will need to upgrade to publish another one.</div>";
      b.append(w);
    }
    b.append(el("p", "muted", "This permanently removes the project, its deployments and domains. This cannot be undone."));
    const f = el("div", "field"); f.innerHTML = "<label>Type <b>" + esc(p.slug) + "</b> to confirm</label>";
    const i = el("input", "input mono"); i.placeholder = p.slug; f.append(i); b.append(f);
    confirmModal({ title: a.is_free && !a.admin && (a.expires_at || a.blocked) ? "Delete your only free project?" : "Delete " + p.name, body: b, confirmLabel: "Delete project", danger: true,
      onConfirm: async () => { await Api.del("/api/projects/" + p.slug, { confirm: i.value.trim() }); toast("Project deleted"); go("#/projects"); } });
  }
  // A program project (kova/reader.py): its links are read again and a new version is published.
  async function readAgain(p) {
    toast("Reading your project. This can take a minute.");
    try { await Api.post("/api/project-reader/" + encodeURIComponent(p.slug) + "/refresh", {}); toast("Your project was read again and is being published.", "success"); K.render(); }
    catch (e) { toast(e.message, "error"); }
  }

  function openDeployModal(p) {
    if (p.access && p.access.blocked) { toast(p.access.reason || "Your free 24 hours have ended. Upgrade to continue.", "error"); return go("#/billing"); }
    if (p.program) return readAgain(p);
    if (p.source_type === "upload") return openUploadModal(p);
    const b = el("div");
    const g = el("div", "field"); g.innerHTML = "<label>Branch</label>";
    const branch = el("input", "input mono"); branch.value = p.branch; g.append(branch);
    const target = el("div", "field"); target.innerHTML = "<label>Target</label>";
    const sel = el("select", "select"); sel.innerHTML = "<option value='production'>Production</option><option value='preview'>Preview</option>"; target.append(sel);
    const cc = el("label", "check"); cc.innerHTML = "<input type='checkbox'><div><b>Clear build cache</b><span>Force a clean rebuild from scratch.</span></div>";
    b.append(g, target, cc);
    const go1 = el("button", "btn accent", "Deploy");
    go1.onclick = async () => {
      spin(go1, "Starting…");
      try { const r = await Api.post("/api/projects/" + p.slug + "/deploy", { branch: branch.value.trim(), target: sel.value, clear_cache: cc.querySelector("input").checked });
        K.closeLayer(); toast("Deployment started"); go("#/projects/" + p.slug + "/deployments/" + r.deployment.id); }
      catch (e) { toast(e.message, "error"); unspin(go1); }
    };
    openModal({ title: "Deploy " + p.name, desc: "Trigger a new build and deployment.", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
  }

  // project overview tab
  K.route("projects/:slug", (a) => projectShell(a.slug, "", async (p, body) => {
    const dd = await Api.get("/api/projects/" + p.slug + "/deployments");
    const prod = p.production;
    const acc = p.access || {};
    // Operational summary: every value below comes from the project, its deployments, its latest review and
    // its stored data (kova.projectdata). Nothing is drawn when there is no data.
    const [reviews, storage] = await Promise.all([
      Api.get("/api/projects/" + p.slug + "/reviews").catch(() => null),
      Api.get("/api/projects/" + p.slug + "/storage/overview").catch(() => null)]);
    const done = dd.deployments.filter((d) => ["ready", "failed", "cancelled", "expired"].includes(d.status)).slice(0, 20);
    const ok = done.filter((d) => d.status === "ready" || d.status === "expired").length;
    const lastRev = reviews && reviews.reviews[0];
    const open = lastRev ? (lastRev.counts.critical || 0) + (lastRev.counts.high || 0) : null;
    const k = el("div", "mc-kpis ov-kpis");
    const kpi = (label, value, foot, tone, href) => { const c = el(href ? "a" : "div", "mc-kpi " + (tone || ""), "<span>" + esc(label) + "</span><b>" + esc(value) + "</b><small>" + esc(foot) + "</small>"); if (href) c.href = href; k.append(c); };
    kpi("Application", prod ? (STATUS_LABEL[prod.status] || prod.status) : acc.blocked ? "Expired" : "Not deployed", prod ? "deployment #" + prod.number + " · " + timeAgo(prod.finished_at || prod.created_at) : "no production deployment",
        prod && prod.status === "ready" ? "live" : prod && prod.status === "failed" ? "bad" : "", prod ? "#/projects/" + p.slug + "/deployments/" + prod.id : "");
    kpi("Deployment success", done.length ? Math.round(ok * 100 / done.length) + "%" : "—", done.length ? ok + " of the last " + done.length + " succeeded" : "none finished yet", done.length && ok < done.length ? "warn" : "", "#/projects/" + p.slug + "/deployments");
    kpi("Review findings", lastRev ? String(open) + " critical/high" : "Not reviewed", lastRev ? "review #" + lastRev.id + " · " + timeAgo(lastRev.created_at) : "no review run yet", open ? "bad" : "", "#/projects/" + p.slug + "/reviews");
    kpi("Stored data", storage ? (storage.project.used_bytes >= 1048576 ? (storage.project.used_bytes / 1048576).toFixed(1) + " MB" : Math.round(storage.project.used_bytes / 1024) + " KB") : "—",
        storage && storage.source.files ? storage.source.files.toLocaleString() + " files in the deployed source" : storage ? "no stored source" : "not readable", "", "#/projects/" + p.slug + "/storage");
    body.append(k);

    const card = el("div", "card");
    const head = el("div", "card-head", "<div><h3>Application</h3><p>" + esc(p.framework_name) + " · " + esc(p.source_type === "upload" ? p.program ? "live project and GitHub repository" : "uploaded files" : (p.repo_full_name || p.repo_url) + " @ " + p.branch) + "</p></div><div class='actions'></div>");
    if (prod && prod.status === "ready") $(".actions", head).append(p.is_job ? K.btn("View results", { cls: "ghost sm", icon: "analytics", href: "#/projects/" + p.slug + "/results" }) : K.btn("Visit Live Site", { cls: "ghost sm", icon: "external", href: liveUrl(p) }));
    if (p.my_role !== "viewer") $(".actions", head).append(K.btn("Configuration", { cls: "ghost sm", icon: "settings", href: "#/projects/" + p.slug + "/settings" }));
    card.append(head);
    if (prod && prod.status === "ready" && !prod.is_simulated && !hostingActive(p.hosting_until) && !(p.access && p.access.admin)) {
      // Only when Paid Hosting can really be bought (payments configured and checkout open).
      Api.get("/api/billing").then((bill) => {
        const offer = bill && bill.enabled && bill.checkout_open && (bill.catalog || []).find((c) => c.grants_plan === "hosting");
        if (!offer) return;
        const price = "₹" + (offer.amount / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 });
        const ub = K.btn("Upgrade to Paid Hosting " + price, { cls: "accent sm", icon: "rocket", href: "#/billing" });
        ub.title = "Keep this deployment live for " + (offer.period_days >= 3650 ? "life" : offer.period_days + " days") + " instead of 24 hours"; $(".actions", head).prepend(ub);
      }).catch(() => {});
    }
    const info = el("div", "info ov-info");
    const planBadge = acc.admin ? "<span class='badge'>Admin</span>" : acc.lifetime ? "<span class='badge live'>Lifetime</span>" : acc.is_free ? "<span class='badge accent'>Free · 24 hours</span>" : "<span class='badge live'>Paid hosting</span>";
    info.append(kv("Status", (prod ? statusChip(prod.status) : (acc.blocked ? "<span class='status expired'><i></i>Expired</span>" : "<span class='muted'>Not deployed</span>")) + " " + simBadge(prod) + " " + planBadge, true));
    const liveAddr = absUrl(liveUrl(p));
    info.append(kv("Live URL", prod && prod.status === "ready"
      ? "<a class='link' href='" + esc(liveAddr) + "' target='_blank' rel='noopener noreferrer'>" + esc(liveHost(p)) + "</a>"
      : "<span class='muted'>" + esc(liveHost(p)) + "</span>"));
    info.append(kv("Framework", esc(p.framework_name)));
    info.append(kv("Application root", p.root_dir ? "<code>" + esc(p.root_dir) + "/</code>" : "<span class='muted'>top of the source</span>"));
    info.append(kv("Start command", p.start_command ? "<code>" + esc(p.start_command) + "</code>" : "<span class='muted'>" + (p.framework === "docker" ? "from the Dockerfile (CMD / ENTRYPOINT)" : p.framework === "compose" ? "per service, from the compose file" : "the framework preset, detected at build time") + "</span>"));
    info.append(kv("Port", p.port ? String(p.port) : "—"));
    info.append(kv("Resources", esc((p.limits_memory || "—") + " memory · " + (p.limits_cpus || "—") + " CPU")));
    info.append(kv("Branch", "<span class='branch'>" + svg("branch", "sm") + esc(p.branch) + "</span>"));
    if (prod) { info.append(kv("Last deploy", dateTime(prod.finished_at || prod.created_at))); info.append(kv("Build time", duration(prod.duration_ms)));
      info.append(kv("Expires", acc.admin || acc.lifetime ? "Never" : prod.expires_at ? (esc(expiryLabel(prod.expires_at)) + " <span class='muted small'>(" + dateTime(prod.expires_at) + ")</span>") : "—"));
      if (hostingActive(p.hosting_until) && !isLifetime(p.hosting_until)) info.append(kv("Paid hosting", "until " + esc(dateTime(p.hosting_until)) + " <span class='muted small'>(+24 h grace)</span>", true));
      info.append(kv("Commit", "<span class='sha'>" + esc((prod.commit_sha || "").slice(0, 7)) + "</span> " + esc(prod.commit_message || ""), true)); }
    card.append(info);
    body.append(card);

    const recent = el("div", "card"); recent.style.marginTop = "16px";
    const ch = el("div", "card-head", "<div><h3>History</h3><p>Only your latest deployment can be opened and redeployed. Older ones are kept as a record.</p></div><div class='actions'></div>");
    $(".actions", ch).append(K.btn("View all", { cls: "ghost sm", href: "#/projects/" + p.slug + "/deployments" }));
    recent.append(ch);
    if (!dd.deployments.length) recent.append(el("div", "card-pad muted", "No deployments yet."));
    else dd.deployments.slice(0, 5).forEach((d) => recent.append(depRow(p, d, dd.current_id, dd.latest_id)));
    body.append(recent);
  }));
  function kv(k, v, full) { return el("div", "kv" + (full ? " full" : ""), "<div class='k'>" + esc(k) + "</div><div class='v'>" + v + "</div>"); }
  // One line of the deployment history. Only the project's LATEST deployment is clickable;
  // older ones are shown as a plain record (they cannot be opened or redeployed).
  function depRow(p, d, currentId, latestId) {
    const latest = latestId === undefined || d.id === latestId;
    const row = el("div", "dep-row" + (latest ? "" : " history"));
    if (!latest) row.title = "Older deployments are kept as history. Open the latest deployment to make changes.";
    const exp = d.expires_at ? " · " + (d.status === "expired" ? "expired " : "expires ") + shortDate(d.expires_at) : "";
    row.innerHTML = "<div><div class='row'><span class='id'>#" + d.number + "</span>" + (latest ? "<span class='badge accent'>Latest</span>" : "") + (d.id === currentId ? "<span class='badge live'>Production</span>" : d.target === "preview" ? "<span class='badge'>Preview</span>" : "") + "</div><div class='meta'>" + esc(d.trigger) + esc(exp) + "</div></div>" +
      "<div>" + statusChip(d.status) + "</div>" +
      "<div class='commit'><span class='sha'>" + esc((d.commit_sha || "").slice(0, 7)) + "</span><span class='msg'>" + esc(d.commit_message || d.branch) + "</span></div>" +
      "<div class='meta'><div class='branch'>" + svg("branch", "sm") + esc(d.branch) + "</div><div>" + timeAgo(d.created_at) + "</div></div>" +
      "<div>" + (latest ? svg("chevron", "sm") : "") + "</div>";
    if (latest) row.onclick = () => go("#/projects/" + p.slug + "/deployments/" + d.id);
    return row;
  }

  // deployments tab
  K.route("projects/:slug/deployments", (a) => projectShell(a.slug, "deployments", async (p, body) => {
    const dd = await Api.get("/api/projects/" + p.slug + "/deployments");
    const card = el("div", "card");
    card.append(el("div", "card-head", "<div><h3>Deployment history</h3><p>" + dd.deployments.length + " total · only the latest deployment can be opened or redeployed</p></div>"));
    if (!dd.deployments.length) card.append(emptyState("deployments", "No deployments", "Deploy this project to see its build history here.", K.btn("Deploy now", { cls: "accent", icon: "rocket", onClick: () => openDeployModal(p) })));
    else dd.deployments.forEach((d) => card.append(depRow(p, d, dd.current_id, dd.latest_id)));
    body.append(card);
  }));

  // activity tab
  K.route("projects/:slug/activity", (a) => projectShell(a.slug, "activity", async (p, body) => {
    const d = await Api.get("/api/projects/" + p.slug + "/activity");
    const card = el("div", "card");
    card.append(el("div", "card-head", "<div><h3>Activity</h3></div>"));
    if (!d.activity.length) card.append(el("div", "card-pad muted", "No activity recorded yet."));
    else { const ul = el("ul", "feed"); d.activity.forEach((x) => ul.append(activityItem(x))); card.append(ul); }
    body.append(card);
  }));
  function activityItem(x) {
    const li = el("li");
    li.innerHTML = "<span class='ico'>" + svg(actIcon(x.action), "sm") + "</span><div class='txt'><div><b>" + esc(x.actor) + "</b> <span class='muted'>" + esc(actLabel(x.action)) + "</span> " + (x.target ? "<span class='sha'>" + esc(x.target) + "</span>" : "") + "</div>" + (x.detail ? "<div class='muted small'>" + esc(x.detail) + "</div>" : "") + "</div><span class='when'>" + timeAgo(x.ts) + "</span>";
    return li;
  }
  function actIcon(a) { if (a.startsWith("deploy")) return "rocket"; if (a.startsWith("domain")) return "globe"; if (a.startsWith("env")) return "key"; if (a.startsWith("project")) return "projects"; if (a.startsWith("login") || a.startsWith("logout")) return "user"; if (a.startsWith("user")) return "team"; return "activity"; }
  function actLabel(a) { return ({ "project.created": "created the project", "project.updated": "updated settings", "project.deleted": "deleted a project", "deploy.triggered": "started deployment", "deploy.hook": "triggered via hook", "deploy.promoted": "promoted deployment", "deploy.cancelled": "cancelled deployment", "env.saved": "saved environment variables", "env.deleted": "removed a variable", "env.revealed": "revealed a secret", "domain.added": "added a domain", "domain.verified": "verified a domain", "domain.removed": "removed a domain", "login.ok": "signed in", "logout": "signed out", "user.created": "added a member", "user.updated": "updated a member" }[a] || a.replace(/[._]/g, " ")); }

  // ---------------------------------------------------------------- DEPLOYMENT DETAIL + LIVE LOGS
  const STAGES = ["queued", "initializing", "cloning", "installing", "building", "deploying", "ready"];
  let logPoll = null;
  let buildTimer = null;
  function stopPoll() { if (logPoll) { clearTimeout(logPoll); logPoll = null; } if (buildTimer) { clearInterval(buildTimer); buildTimer = null; } }
  // For regular people, every "not available yet" warning is shown as an upgrade message instead.
  // Administrators keep the original warnings so that each one can be found and fixed later.
  function softenWarnings(root) {
    if (!State.user || State.user.role === "admin") return;
    root.querySelectorAll(".callout.warn:not([data-keep])").forEach((c) => {
      c.className = "callout info upgrade-note";
      c.innerHTML = svg("bolt") + "<div><b>Included in paid plans.</b> Upgrade your plan to unlock this feature.</div>";
      c.append(K.btn("View plans", { cls: "sm accent", href: "#/billing" }));
    });
  }

  K.route("projects/:slug/deployments/:id", async (a) => {
    stopPoll();
    K.setNav("deployments");   // a deployment page is part of "Deployments" in the left menu
    let d, logs, access = {}, diagnosis;
    try { const r = await Api.get("/api/deployments/" + a.id); d = r.deployment; logs = r.logs; access = r.access || {}; diagnosis = r.diagnosis; }
    catch (e) { if (e.status === 404) return setView(view(emptyState("alert", "Deployment not found", "", K.btn("Back", { cls: "accent", href: "#/projects/" + a.slug + "/deployments" })))); throw e; }
    K.setCrumbs([{ label: "Deployments", href: "#/deployments" }, { label: d.project_name, href: "#/projects/" + a.slug }, { label: "Deploy #" + d.number }]);

    const head = el("div", "proj-head");
    head.append(el("div", "", "<h1>Deployment #" + d.number + "</h1><div class='muted small'>" + esc(d.project_name) + " · " + esc(d.trigger) + "</div>"));
    const actions = el("div", "actions");
    head.append(actions);
    const bodyWrap = el("div");
    setView(viewWide(head, bodyWrap));

    function paintActions() {
      clear(actions);
      if (d.status === "building" || d.status === "queued") actions.append(K.btn("Cancel", { cls: "danger-ghost", icon: "x", onClick: cancelDep }));
      if (d.url && d.status === "ready" && (d.is_latest || d.is_current)) actions.append(K.btn("Visit", { cls: "ghost", icon: "external", href: d.url }));
      if (!d.is_latest) return;   // older deployments are view-only history: no actions
      if (access.blocked && ["ready", "failed", "cancelled", "expired"].includes(d.status)) {
        actions.append(K.btn("Upgrade to continue", { cls: "accent", icon: "bolt", href: "#/billing" }));
        return;
      }
      if (d.is_upload && ["ready", "failed", "cancelled"].includes(d.status)) actions.append(K.btn("Upload new files", { cls: "accent", icon: "upload", onClick: () => openUploadModal({ slug: a.slug, name: d.project_name }) }));
      if (d.status === "ready" && !d.is_current && !d.is_upload) actions.append(K.btn("Promote to production", { cls: "accent", icon: "rocket", onClick: promote }));
      if (!d.is_upload && ["ready", "failed", "cancelled"].includes(d.status)) actions.append(K.btn("Redeploy", { cls: d.status === "ready" && d.is_current ? "accent" : "", icon: "refresh", onClick: redeploy }));
    }
    async function cancelDep() { try { await Api.post("/api/deployments/" + d.id + "/cancel"); toast("Cancelling…"); } catch (e) { toast(e.message, "error"); } }
    async function promote() { try { const r = await Api.post("/api/deployments/" + d.id + "/promote"); toast(r.mode === "instant" ? "Promoted to production" : "Rebuilding for production"); if (r.mode === "rebuild") go("#/projects/" + a.slug + "/deployments/" + r.deployment_id); else K.render(); } catch (e) { toast(e.message, "error"); } }
    async function redeploy() { try { const r = await Api.post("/api/deployments/" + d.id + "/redeploy"); toast("Redeploying"); go("#/projects/" + a.slug + "/deployments/" + r.deployment.id); } catch (e) { toast(e.message, "error"); } }

    // summary header
    const summary = el("div", "card"); const dh = el("div", "deploy-head");
    function paintSummary() {
      clear(dh);
      dh.append(cell("Status", statusChip(d.status) + (d.is_current ? " <span class='badge live'>Production</span>" : "") + " " + simBadge(d)));
      dh.append(cell("Target", d.target === "preview" ? "Preview" : "Production"));
      dh.append(cell("Commit", "<span class='sha'>" + esc((d.commit_sha || "").slice(0, 7)) + "</span>"));
      dh.append(cell("Duration", d.duration_ms ? duration(d.duration_ms) : (d.status === "building" ? "running…" : "—")));
      dh.append(cell("Created", timeAgo(d.created_at)));
      if (d.status === "expired") dh.append(cell("Expired", timeAgo(d.expired_at) + (d.teardown_note ? "<div class='muted small'>" + esc(d.teardown_note) + "</div>" : "")));
      else if (d.expires_at) dh.append(cell("Lifetime", esc(expiryLabel(d.expires_at) || "—")));
    }
    function cell(k, v) { return el("div", "", "<div class='k muted small' style='margin-bottom:4px'>" + esc(k) + "</div><div>" + v + "</div>"); }
    summary.append(dh);

    // commit line
    const commitLine = el("div", "card card-pad"); commitLine.style.margin = "16px 0";
    commitLine.innerHTML = "<div class='row'>" + svg("git") + "<div style='flex:1;min-width:0'><b>" + esc(d.commit_message || "Deploy " + d.branch) + "</b><div class='muted small'><span class='branch'>" + svg("branch", "sm") + esc(d.branch) + "</span>" + (d.triggered_by ? " · by " + esc(d.triggered_by) : "") + "</div></div>" + (d.is_upload ? "" : "<a class='link small' href='" + esc(d.repo_url) + "' target='_blank'>View source </a>") + "</div>";

    // steps
    const stepsWrap = el("div", "steps");
    function paintSteps() {
      clear(stepsWrap);
      const curIdx = STAGES.indexOf(d.stage === "unpacking" ? "building" : d.stage);
      STAGES.filter((s) => s !== "queued").forEach((s) => {
        const idx = STAGES.indexOf(s);
        let cls = "step";
        if (d.status === "failed" && idx === curIdx) cls += " fail";
        else if (d.status === "ready" || idx < curIdx) cls += " done";
        else if (idx === curIdx && (d.status === "building")) cls += " active";
        const st = el("div", cls, "<div class='bar'></div><div class='lbl'>" + cap(s) + "</div>");
        stepsWrap.append(st);
      });
    }

    // log console
    const logCard = el("div", "log");
    const bar = el("div", "log-bar");
    const filter = el("input", "input"); filter.placeholder = "Filter logs…";
    const liveBadge = el("span", "badge"); 
    const barLeft = el("span", "row", svg("terminal", "sm") + "<span>Build logs</span>");
    const barGap = el("span"); barGap.style.flex = "1";
    bar.append(barLeft, liveBadge, barGap, filter);
    const copyBtn = el("button", "btn sm", svg("copy", "sm")); copyBtn.title = "Copy log"; bar.append(copyBtn);
    const dl = el("a", "btn sm", svg("download", "sm")); dl.title = "Download log (secrets redacted)";
    dl.href = "/api/deployments/" + d.id + "/logs?download=1"; bar.append(dl);
    const logBody = el("div", "log-body");
    logCard.append(bar, logBody);
    let allLogs = [], lastId = 0;
    function appendLogs(entries) {
      entries.forEach((l) => {
        allLogs.push(l); lastId = l.id;
        const line = el("div", "log-line " + (l.level || ""));
        line.dataset.text = l.line.toLowerCase(); line.dataset.id = l.id;
        line.innerHTML = "<span class='n'>" + allLogs.length + "</span><span class='t'>" + (l.ts ? l.ts.slice(11, 19) : "") + "</span><span class='m'>" + esc(l.line) + "</span>";
        logBody.append(line);
      });
      applyFilter();
      logBody.scrollTop = logBody.scrollHeight;
    }
    function applyFilter() {
      const q = filter.value.trim().toLowerCase();
      logBody.querySelectorAll(".log-line").forEach((l) => l.classList.toggle("hidden", q && !l.dataset.text.includes(q)));
    }
    filter.oninput = applyFilter;
    copyBtn.onclick = () => { navigator.clipboard.writeText(allLogs.map((l) => l.line).join("\n")).then(() => toast("Logs copied")); };

    // The "building" screen. People never see queue jargon: while a project waits or builds they see
    // a calm progress page. The percentage is REAL (it follows the build stage), and after a while a
    // clear note explains that larger projects take longer and asks them to keep the page open.
    const hall = el("div", "build-card"); hall.hidden = true;
    const PCT = { queued: 6, initializing: 14, cloning: 30, installing: 48, building: 70, deploying: 90 };
    const COPY = {
      queued: ["Preparing your build", "Your project is next in line and will start in a moment."],
      initializing: ["Setting things up", "Preparing a clean, secure build environment for your project."],
      cloning: ["Fetching your code", "Bringing your project files onto the build server."],
      installing: ["Installing dependencies", "Downloading the packages your project needs. Projects with many dependencies take longer here."],
      building: ["Building your project", "Compiling and packaging your application."],
      deploying: ["Going live", "Starting your app and creating your live link."],
    };
    const TIPS = ["Your live link will appear on this page the moment it is ready.", "Every build runs in its own isolated environment.", "You can follow every step in the build log below.", "Nothing is lost if your connection drops; the build keeps running."];
    const LONG_AFTER_MIN = 12;
    let hallTick = 0, hallReady = false;
    const H = {};
    function mountHall() {
      hall.innerHTML = "<div class='bc-head'><span class='bc-ico'></span><div class='bc-title'><b></b><span></span></div><div class='bc-pct'></div></div>" +
        "<div class='bc-bar'><i></i></div>" +
        "<div class='bc-meta'><span class='bc-stage'></span><span class='bc-time'></span></div>" +
        "<div class='bc-tip'></div>" +
        "<div class='bc-long' hidden></div>";
      H.ico = $(".bc-ico", hall); H.title = $(".bc-title b", hall); H.sub = $(".bc-title span", hall); H.pct = $(".bc-pct", hall);
      H.fill = $(".bc-bar i", hall); H.stage = $(".bc-stage", hall); H.time = $(".bc-time", hall); H.tip = $(".bc-tip", hall); H.long = $(".bc-long", hall);
      H.ico.innerHTML = svg("rocket");
      hallReady = true;
    }
    function hallMinutes() { const t = Date.parse(d.started_at || d.created_at); return isNaN(t) ? 0 : Math.max(0, (Date.now() - t) / 60000); }
    function paintHall() {
      const waiting = d.status === "queued" || d.status === "building";
      hall.hidden = !waiting;
      if (!waiting) { clearInterval(buildTimer); buildTimer = null; return; }
      if (!hallReady) mountHall();
      const stage = COPY[d.stage] ? d.stage : (d.status === "queued" ? "queued" : "building");
      const pct = PCT[stage] || 6;
      const ahead = d.builds_ahead || 0;
      H.title.textContent = COPY[stage][0];
      H.sub.textContent = stage === "queued" && ahead > 0 ? (ahead === 1 ? "One project is being built just before yours." : ahead + " projects are being built just before yours.") : COPY[stage][1];
      H.pct.textContent = pct + "%";
      H.fill.style.width = pct + "%";
      H.stage.textContent = "Step " + Math.max(1, Math.min(6, STAGES.indexOf(stage) + (stage === "queued" ? 1 : 0))) + " of 6";
      tickHall();
      if (!buildTimer) buildTimer = setInterval(tickHall, 1000);
    }
    function tickHall() {
      if (!hallReady) return;
      const mins = hallMinutes(), s = Math.floor(mins * 60);
      H.time.textContent = "Elapsed " + String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
      if (s % 6 === 0) H.tip.textContent = TIPS[hallTick++ % TIPS.length];
      if (!H.tip.textContent) H.tip.textContent = TIPS[0];
      if (mins >= LONG_AFTER_MIN) {
        H.long.hidden = false;
        if (!H.long.dataset.shown) {
          H.long.dataset.shown = "1";
          H.long.innerHTML = svg("info") + "<div><b>This build is taking longer than usual.</b> Your project is large or has many dependencies, so it needs more time to build and deploy. This is normal for complex projects and can take 20–30 minutes. <b>Please keep this page open</b>; your live link appears here automatically as soon as it is ready.</div>";
        }
      } else H.long.hidden = true;
    }
    if (d.is_latest === false) {
      const old = el("div", "callout info"); old.style.marginBottom = "16px";
      old.innerHTML = svg("info") + "<div><b>This is an older deployment, kept as history.</b> It can’t be redeployed. Open the project’s latest deployment to make changes.</div>";
      old.append(K.btn("Go to deployments", { cls: "sm", href: "#/projects/" + a.slug + "/deployments" }));
      bodyWrap.append(old);
    }
    // Rule-based diagnosis of a failed deployment (no AI provider involved).
    const diagBox = el("div");
    function paintDiagnosis(items) {
      clear(diagBox);
      if (!items || !items.length) return;
      const c = el("div", "card card-pad diagnosis"); c.style.margin = "0 0 16px";
      c.append(el("div", "row", svg("alert") + "<b>Why this deployment failed</b><span class='muted small'>— matched against known build and runtime errors</span>"));
      items.forEach((f) => {
        const it = el("div", "diag-item");
        it.innerHTML = "<b>" + esc(f.title) + "</b><div>" + esc(f.suggestion) + "</div>" + (f.evidence ? "<div class='muted small mono ellipsis'>" + esc(f.evidence) + "</div>" : "");
        if (f.line_id) { it.style.cursor = "pointer"; it.onclick = () => { const n = logBody.querySelector("[data-id='" + f.line_id + "']"); if (n) { n.scrollIntoView({ block: "center" }); n.classList.add("hl"); } }; }
        c.append(it);
      });
      diagBox.append(c);
    }
    paintDiagnosis(diagnosis);
    bodyWrap.append(hall, summary, commitLine, stepsWrap, diagBox, logCard);
    paintActions(); paintSummary(); paintSteps(); paintHall();
    liveBadge.textContent = d.status === "building" || d.status === "queued" ? "● Live" : cap(d.status);
    liveBadge.className = "badge " + (d.status === "ready" ? "live" : d.status === "failed" ? "bad" : d.status === "building" ? "warn" : "");
    appendLogs(logs);

    async function poll() {
      try {
        const r = await Api.get("/api/deployments/" + d.id + "?after=" + lastId);
        d = r.deployment; access = r.access || access;
        if (r.logs.length) appendLogs(r.logs);
        paintActions(); paintSummary(); paintSteps(); paintHall();
        liveBadge.textContent = d.status === "building" || d.status === "queued" ? "● Live" : cap(d.status);
        liveBadge.className = "badge " + (d.status === "ready" ? "live" : d.status === "failed" ? "bad" : d.status === "building" ? "warn" : "");
        if (d.status === "building" || d.status === "queued") logPoll = setTimeout(poll, 1000);
        else {
          stopPoll(); refreshNotifBadge();
          if (d.status === "failed") Api.get("/api/deployments/" + d.id + "/diagnosis").then((x) => paintDiagnosis(x.diagnosis)).catch(() => {});
        }
      } catch (e) { stopPoll(); }
    }
    if (d.status === "building" || d.status === "queued") logPoll = setTimeout(poll, 1000);
  });

  // ---------------------------------------------------------------- ENV TAB
  K.route("projects/:slug/env", (a) => projectShell(a.slug, "env", async (p, body) => {
    const d = await Api.get("/api/projects/" + p.slug + "/env");
    const card = el("div", "card");
    const ch = el("div", "card-head", "<div><h3>Environment variables</h3><p>Injected into builds and runtime for the selected targets.</p></div><div class='actions'></div>");
    $(".actions", ch).append(K.btn("Bulk edit", { cls: "ghost", icon: "terminal", onClick: () => bulkEnv(p) }), K.btn("Add variable", { cls: "accent", icon: "plus", onClick: () => editEnv(p) }));
    card.append(ch);
    if (!d.env.length) card.append(emptyState("key", "No variables yet", "Add API keys, database URLs and other configuration your app needs.", K.btn("Add variable", { cls: "accent", icon: "plus", onClick: () => editEnv(p) })));
    else {
      const table = el("table", "table");
      table.innerHTML = "<thead><tr><th>Key</th><th>Value</th><th>Targets</th><th></th></tr></thead>";
      const tb = el("tbody");
      d.env.forEach((e) => {
        const tr = el("tr");
        const valCell = el("td");
        if (e.is_secret) {
          valCell.innerHTML = "<span class='muted mono'>" + "•".repeat(Math.min(14, e.length || 8)) + "</span>";
          const rb = el("button", "btn sm ghost", "Reveal"); rb.style.marginLeft = "8px"; rb.title = "Show this secret (recorded in the activity log)";
          rb.onclick = async () => { try { const r = await Api.get("/api/projects/" + p.slug + "/env/" + e.id + "/reveal"); valCell.innerHTML = "<span class='secret-reveal'>" + esc(r.env.value) + "</span>"; } catch (err) { toast(err.message, "error"); } };
          valCell.append(rb);
        } else valCell.innerHTML = "<span class='mono'>" + esc(e.value) + "</span>";
        tr.innerHTML = "<td><b class='mono'>" + esc(e.key) + "</b></td>";
        tr.append(valCell);
        const tg = el("td", "", e.targets.map((t) => "<span class='badge'>" + esc(t) + "</span>").join(" "));
        tr.append(tg);
        const act = el("td"); act.style.textAlign = "right";
        const edit = el("button", "btn sm ghost", svg("settings", "sm")); edit.onclick = () => editEnv(p, e);
        const del = el("button", "btn sm danger-ghost", svg("trash", "sm")); del.onclick = () => confirmModal({ title: "Delete " + e.key + "?", desc: "Remove this variable from the project.", confirmLabel: "Delete", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/env/" + e.id); toast("Variable deleted"); K.render(); } });
        act.append(edit, del); tr.append(act);
        tb.append(tr);
      });
      table.append(tb); const tw = el("div", "table-wrap"); tw.append(table); card.append(tw);
    }
    body.append(card);
  }));
  function editEnv(p, e) {
    const b = el("div");
    const kf = el("div", "field"); kf.innerHTML = "<label>Key</label>"; const ki = el("input", "input mono"); ki.placeholder = "DATABASE_URL"; ki.value = e ? e.key : ""; if (e) ki.disabled = true; kf.append(ki);
    const vf = el("div", "field"); vf.innerHTML = "<label>Value</label>"; const vi = el("textarea", "textarea"); vi.style.minHeight = "80px"; vi.value = e ? (e.value || "") : ""; if (e && e.is_secret && e.value == null) vi.placeholder = "Leave blank to keep the current secret"; vf.append(vi);
    const sf = el("div", "field"); sf.innerHTML = "<label>Targets</label>";
    const tgs = el("div", "row");
    const prod = mkCheck("Production", !e || e.targets.includes("production"));
    const prev = mkCheck("Preview", !e || e.targets.includes("preview"));
    tgs.append(prod.wrap, prev.wrap); sf.append(tgs);
    const secret = el("label", "check"); secret.innerHTML = "<input type='checkbox' " + (!e || e.is_secret ? "checked" : "") + "><div><b>Encrypt as secret</b><span>Hide the value in the dashboard after saving.</span></div>";
    b.append(kf, vf, sf, secret);
    const save = el("button", "btn accent", "Save variable");
    save.onclick = async () => {
      const targets = []; if (prod.input.checked) targets.push("production"); if (prev.input.checked) targets.push("preview");
      const item = { key: ki.value.trim(), value: vi.value, is_secret: secret.querySelector("input").checked, targets };
      if (e && e.is_secret && vi.value === "") { toast("Enter a value or delete the variable.", "error"); return; }
      spin(save, "Saving…");
      try { await Api.post("/api/projects/" + p.slug + "/env", item); K.closeLayer(); toast("Variable saved"); K.render(); }
      catch (err) { toast(err.message, "error"); unspin(save); }
    };
    openModal({ title: e ? "Edit " + e.key : "Add environment variable", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }
  function mkCheck(label, on) { const wrap = el("label", "check"); const input = el("input"); input.type = "checkbox"; input.checked = on; wrap.append(input, el("div", "", "<b>" + esc(label) + "</b>")); return { wrap, input }; }
  function bulkEnv(p) {
    const b = el("div");
    b.innerHTML = "<p class='muted small'>Paste variables in <b>.env</b> format — one KEY=value per line.</p>";
    const ta = el("textarea", "textarea"); ta.placeholder = "API_URL=https://api.example.com\nSECRET_KEY=..."; ta.style.minHeight = "200px"; b.append(ta);
    const save = el("button", "btn accent", "Import variables");
    save.onclick = async () => {
      const items = ta.value.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#") && l.includes("=")).map((l) => { const i = l.indexOf("="); return { key: l.slice(0, i).trim(), value: l.slice(i + 1).trim().replace(/^["']|["']$/g, "") }; });
      if (!items.length) return toast("No variables found.", "error");
      spin(save, "Importing…");
      try { await Api.post("/api/projects/" + p.slug + "/env", { items }); K.closeLayer(); toast(items.length + " variables imported"); K.render(); }
      catch (e) { toast(e.message, "error"); unspin(save); }
    };
    openModal({ title: "Bulk import variables", body: b, wide: true, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }

  // ---------------------------------------------------------------- DOMAINS TAB
  function showDns(dom) {
    if (!dom.dns) return;
    const b = el("div");
    b.innerHTML = "<p class='muted small'>Add these records at your DNS provider, then verify. Changes can take a few minutes to propagate.</p>";
    const t = el("table", "dns");
    t.innerHTML = "<thead><tr><th>Type</th><th>Name</th><th>Value</th></tr></thead><tbody>" +
      "<tr><td>" + dom.dns.cname.type + "</td><td>" + esc(dom.dns.cname.name) + "</td><td>" + esc(dom.dns.cname.value) + "</td></tr>" +
      "<tr><td>" + dom.dns.txt.type + "</td><td>" + esc(dom.dns.txt.name) + "</td><td>" + esc(dom.dns.txt.value) + "</td></tr></tbody>";
    b.append(t);
    openModal({ title: "DNS records for " + dom.hostname, body: b, wide: true, foot: [K.btn("Done", { cls: "accent", onClick: K.closeLayer })] });
  }
  function addDomain(p) {
    const b = el("div");
    const f = el("div", "field"); f.innerHTML = "<label>Domain</label><div class='hint'>Enter a domain or subdomain you own, like www.example.com.</div>";
    const i = el("input", "input mono"); i.placeholder = "www.example.com"; f.append(i); b.append(f);
    const save = el("button", "btn accent", "Add domain");
    save.onclick = async () => { spin(save, "Adding…"); try { await Api.post("/api/projects/" + p.slug + "/domains", { hostname: i.value.trim() }); K.closeLayer(); toast("Domain added — add the DNS records to verify"); K.render(); } catch (e) { toast(e.message, "error"); unspin(save); } };
    openModal({ title: "Add a domain", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }
  async function verifyDomain(p, dom) {
    toast("Checking DNS…");
    try { const r = await Api.post("/api/projects/" + p.slug + "/domains/" + dom.id + "/verify"); if (r.verified) { toast("Domain verified"); } else { toast("DNS records not found yet — check and try again", "error"); showDns(dom); } K.render(); }
    catch (e) { toast(e.message, "error"); }
  }

  // ---------------------------------------------------------------- PROJECT WORKSPACE MODULES
  function moduleHeader(title, description, state, setupText) {
    const wrap = el("div", "card");
    const head = el("div", "card-head");
    head.innerHTML = "<div><h3>" + esc(title) + "</h3><p>" + esc(description) + "</p></div>";
    const badge = el("span", "badge " + (state === "Available" ? "live" : "warn"), state);
    head.append(badge); wrap.append(head);
    if (setupText) wrap.append(el("div", "card-pad muted", setupText));
    return wrap;
  }

  K.route("projects/:slug/devops", (a) => projectShell(a.slug, "devops", async (p, body) => {
    const provs = await Api.get("/api/git/providers");
    const acc = provs.providers.find((x) => x.provider === (p.git_provider || "github"));
    const git = moduleHeader("Source control", "Repository connection and branch automation for this project.", p.git_account ? "Available" : "Needs connection", "");
    const pad = el("div", "card-pad stack");
    pad.append(kv("Provider", cap(p.git_provider || "github")), kv("Repository", esc(p.repo_full_name || p.repo_url)),
      kv("Branch", esc(p.branch)), kv("Account", p.git_account ? esc(p.git_account.username) : "Public repository URL / account not linked"),
      kv("Automatic redeploy", p.auto_deploy ? "Enabled" : "Disabled"));
    if (!p.git_account && acc && acc.configured) pad.append(K.btn("Connect " + acc.label, { cls: "accent", icon: "link", onClick: () => connectGit(acc) }));
    git.append(pad); body.append(git);
    const hooks = moduleHeader("Deployment webhooks", "Verified Git push hooks and CI triggers for this project.", "Available", "");
    const hb = el("div", "card-pad stack");
    hb.append(el("p", "muted small", "Add the matching endpoint in your repository's webhook settings. The project signing secret is never displayed by this page."));
    hb.append(el("div", "field", "<label>GitHub webhook URL</label>").appendChild(copyBox(p.hooks.github)).parentNode);
    hb.append(el("div", "field", "<label>GitLab webhook URL</label>").appendChild(copyBox(p.hooks.gitlab)).parentNode);
    hb.append(el("div", "field", "<label>Generic deploy hook</label>").appendChild(copyBox(p.hooks.generic)).parentNode);
    hb.append(K.btn("Rotate hook URLs", { cls: "danger-ghost", icon: "refresh", onClick: () => confirmModal({ title: "Rotate project hooks?", desc: "Old URLs stop working immediately. Update your repository settings after rotation.", confirmLabel: "Rotate hooks", danger: true, onConfirm: async () => { await Api.post("/api/projects/" + p.slug + "/hook/rotate"); toast("Hook URLs rotated"); K.render(); } }) }));
    hooks.append(hb); body.append(hooks);
    const api = el("div", "callout info"); api.innerHTML = svg("terminal") + "<div>Personal API tokens are available under <a class='link' href='#/settings?s=tokens'>Account settings → API tokens</a>. Use scoped, revocable tokens in CI. Never commit tokens into a repository.</div>"; body.append(api);
  }));

  K.route("projects/:slug/compute", (a) => projectShell(a.slug, "compute", async (p, body) => {
    const status = await Api.get("/api/platform/status");
    const card = moduleHeader("Cloud compute", "Runtime configuration and resource ceilings applied to this project's application.", status.provider === "coolify" ? "Available" : "Needs provider", "");
    const pad = el("div", "card-pad stack");
    pad.append(kv("Deployment engine", engineLabel(status.provider)), kv("Provider status", status.engine && status.engine.configured ? status.engine.state : "Not configured"),
      kv("Memory limit", esc(p.limits_memory || "512M")), kv("CPU limit", esc(p.limits_cpus || "0.5")), kv("Application port", String(p.port || 3000)),
      kv("Runtime", NODE_FRAMEWORKS.has(p.framework) ? "Node.js " + esc(p.node_version || "20.x") : esc(frameworkName(p.framework))));
    if (State.user.role === "admin") {
      const mem = inputField("Memory limit", p.limits_memory || "512M", "512M");
      const cpu = inputField("CPU limit", p.limits_cpus || "0.5", "0.5");
      const save = K.btn("Save resource limits", { cls: "accent", onClick: async () => { try { await Api.patch("/api/projects/" + p.slug, { limits_memory: mem.input.value.trim(), limits_cpus: cpu.input.value.trim() }); toast("Resource limits saved"); K.render(); } catch (e) { toast(e.message, "error"); } } });
      pad.append(mem.field, cpu.field, save);
    } else pad.append(el("p", "muted small", "Build resource ceilings are managed by the Codeskys administrator."));
    card.append(pad); body.append(card);
    body.append(await computeUsageCard(p));
  }));

  // Live resource usage of the project's containers (kova.monitor.compute_report): measured by the host
  // collector from Docker, refreshed every 15 s while the page is open. Never shows a value it did not measure.
  async function computeUsageCard(p) {
    const card = el("div", "card");
    const head = el("div", "card-head", "<div><h3>Resource usage</h3><p>Measured from the running containers by Codeskys.</p></div><div class='actions'></div>");
    const badge = el("span", "badge"); const sel = el("select", "input"); sel.style.maxWidth = "120px";
    [["1h", "1 hour"], ["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"]].forEach(([v, t]) => { const o = el("option"); o.value = v; o.textContent = t; sel.append(o); });
    sel.value = "1h";
    $(".actions", head).append(badge, sel); card.append(head);
    const pad = el("div", "card-pad stack"); card.append(pad);
    const route = location.hash;
    const bytes = (n) => n == null ? "—" : n >= 1073741824 ? (n / 1073741824).toFixed(2) + " GB" : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round(n / 1024) + " KB";
    const rate = (n) => n == null ? "—" : n >= 1048576 ? (n / 1048576).toFixed(2) + " MB/s" : n >= 1024 ? (n / 1024).toFixed(1) + " KB/s" : Math.round(n) + " B/s";
    const pct = (n) => n == null ? "—" : n + " %";
    const uptime = (s) => s == null ? "—" : s >= 86400 ? Math.floor(s / 86400) + " d " + Math.floor(s % 86400 / 3600) + " h" : s >= 3600 ? Math.floor(s / 3600) + " h " + Math.floor(s % 3600 / 60) + " min" : Math.floor(s / 60) + " min";
    const chart = (title, pts, fmt) => {
      const vals = pts.filter((x) => x.v != null);
      const box = el("div", "card card-pad"); box.style.minWidth = "0";
      box.innerHTML = "<div class='row small' style='justify-content:space-between'><b>" + esc(title) + "</b><span class='muted'>" +
        (vals.length ? "peak " + esc(fmt(Math.max(...vals.map((x) => x.v)))) : "") + "</span></div>" +
        (vals.length > 1 ? lineChart(vals) : "<div class='muted small' style='padding:24px 0'>Not enough samples yet for a graph.</div>");
      return box;
    };
    const STATES = { live: ["live", "Live"], collecting: ["warn", "Collecting data"], collector_offline: ["bad", "Metrics collector offline"], not_deployed: ["", "Not deployed"] };
    async function load(first) {
      if (!location.hash.startsWith(route.split("?")[0])) return false;
      let d;
      try { d = await Api.get("/api/projects/" + p.slug + "/compute?range=" + sel.value); }
      catch (e) { if (first) pad.innerHTML = "<div class='muted'>" + esc(e.message) + "</div>"; return true; }
      const [cls, label] = STATES[d.state] || ["", d.state];
      badge.className = "badge " + cls; badge.textContent = label + (d.state === "live" && d.latest ? " · " + d.latest.age_s + " s ago" : "");
      pad.innerHTML = "";
      if (d.state === "not_deployed") { pad.append(emptyState("deployments", "No running app yet", "Deploy this project to see its live CPU, memory, disk and network use.", K.btn("Deploy", { cls: "accent", icon: "rocket", onClick: () => openDeployModal(p) }))); return true; }
      if (!d.latest) {
        pad.append(el("p", "muted", d.state === "collector_offline" ? "The metrics collector on the server is not sending measurements, so no usage can be shown. Configured limits are listed above." :
          "Collecting data: the first measurement arrives within a minute of the app running. This page refreshes on its own."));
        return true;
      }
      const l = d.latest, pk = d.peaks || {};
      if (d.state === "collector_offline") pad.append(el("div", "callout warn", svg("alert") + "<div>No new measurements for " + uptime(l.age_s) + ". The values below are the last ones received.</div>"));
      const stats = el("div", "stats");
      stats.append(
        stat("bolt", "CPU", pct(l.cpu_of_limit_pct ?? l.cpu_pct), l.cpu_limit ? "of " + l.cpu_limit + " CPU allocated · peak " + pct(pk.cpu_of_limit_pct) : "of one CPU · peak " + pct(pk.cpu_pct)),
        stat("cube", "Memory", bytes(l.mem_bytes), (l.mem_limit ? l.mem_pct + " % of " + bytes(l.mem_limit) : "no limit") + " · peak " + bytes(pk.mem_bytes)),
        stat("download", "Network in", rate(l.net_rx_rate), bytes(l.net_rx) + " since start"),
        stat("upload", "Network out", rate(l.net_tx_rate), bytes(l.net_tx) + " since start"));
      const stats2 = el("div", "stats");
      stats2.append(
        stat("clock", "Uptime", uptime(l.uptime_s), l.containers + (l.containers === 1 ? " container" : " containers")),
        stat("history", "Restarts", l.restarts == null ? "—" : String(l.restarts), "since the container was created"),
        stat("check", "Health", l.health ? l.health[0].toUpperCase() + l.health.slice(1) : "—", "reported by Docker"),
        stat("folder", "Disk written", bytes(l.disk_bytes), (l.pids == null ? "" : l.pids + (l.pids === 1 ? " process" : " processes"))));
      pad.append(stats, stats2);
      const enforced = d.enforced || {};
      pad.append(el("div", "muted small", "Limits enforced by Docker on the container: " + (enforced.cpus ? enforced.cpus + " CPU" : "no CPU limit") + ", " +
        (enforced.memory_bytes ? bytes(enforced.memory_bytes) + " memory" : "no memory limit") + ". " + d.samples + " samples in this period, kept for " + d.keep_days + " days."));
      const grid = el("div", "layout-2"); grid.style.gap = "12px";
      grid.append(chart("CPU (% of allocation)", d.series.map((x) => ({ v: x.cpu_of_limit_pct ?? x.cpu_pct })), (v) => v + " %"),
        chart("Memory", d.series.map((x) => ({ v: x.mem_bytes })), bytes));
      const grid2 = el("div", "layout-2"); grid2.style.gap = "12px";
      grid2.append(chart("Network in", d.series.map((x) => ({ v: x.net_rx_rate })), rate), chart("Network out", d.series.map((x) => ({ v: x.net_tx_rate })), rate));
      pad.append(grid, grid2);
      return true;
    }
    sel.onchange = () => load(true);
    await load(true);
    const timer = setInterval(async () => { if (!(await load(false))) clearInterval(timer); }, 15000);
    return card;
  }

  K.route("projects/:slug/observability", (a) => projectShell(a.slug, "observability", async (p, body) => {
    const d = await Api.get("/api/analytics?days=30&project=" + encodeURIComponent(p.slug));
    const stats = el("div", "stats");
    stats.append(stat("deployments", "Deployments", String(d.total), "Last 30 days"), stat("check", "Successful", String(d.ready), "Builds marked ready"),
      stat("alert", "Failed", String(d.failed), "Builds marked failed"), stat("timer", "Build minutes", String(d.build_minutes), "Recorded build time"));
    body.append(stats);
    const card = el("div", "card"); card.append(el("div", "card-head", "<div><h3>Deployment observability</h3><p>Build outcomes and performance recorded by Codeskys.</p></div><span class='badge live'>Available</span>"));
    const pad = el("div", "card-pad stack");
    if (d.durations.length) d.durations.slice().reverse().forEach((x) => pad.append(el("div", "row", "<span class='muted small'>" + esc(dateTime(x.at)) + "</span><b>" + esc(duration(x.ms)) + "</b><span class='muted small'>#" + x.id + "</span>")));
    else pad.append(el("p", "muted", "No completed deployment timing data yet."));
    card.append(pad); body.append(card);
    body.append(await monitoringCard(p));
    body.append(K.btn("Open live CPU, memory and network use", { cls: "ghost", icon: "bolt", href: "#/projects/" + p.slug + "/compute" }));
  }));

  // projects/:slug/{edge,security,identity,database,functions,previews,agents,domains,pipelines}: modules.js.
  // projects/:slug/storage: console.js (overview, files, datasets, volumes, object storage, databases).
  // ---------------------------------------------------------------- PROJECT FORMS
  K.route("projects/:slug/forms", (a) => projectShell(a.slug, "forms", async (p, body) => {
    const d = await Api.get("/api/projects/" + p.slug + "/forms");
    const card = el("div", "card");
    const head = el("div", "card-head", "<div><h3>Forms</h3><p>Collect submissions from your deployed site through a Codeskys-hosted endpoint.</p></div><div class='actions'></div>");
    $(".actions", head).append(K.btn("Create form", { cls: "accent", icon: "plus", onClick: () => openFormEditor(p) })); card.append(head);
    if (!d.forms.length) card.append(emptyState("forms", "No forms yet", "Create a form endpoint, then POST JSON from your website to its public URL.", K.btn("Create your first form", { cls: "accent", icon: "plus", onClick: () => openFormEditor(p) })));
    else d.forms.forEach((f) => {
      const row = el("div", "form-module-row");
      const info = el("div", "form-module-info", "<b>" + esc(f.name) + "</b><div class='muted small'>" + f.fields.length + " field(s) · " + f.submissions + " submission(s) · " + (f.is_active ? "Active" : "Paused") + "</div><code>" + esc(location.origin + f.endpoint) + "</code>");
      const actions = el("div", "actions");
      actions.append(K.btn("Copy endpoint", { cls: "ghost sm", icon: "copy", onClick: () => navigator.clipboard.writeText(location.origin + f.endpoint).then(() => toast("Form endpoint copied")) }));
      actions.append(K.btn("Submissions", { cls: "accent sm", icon: "inbox", href: "#/projects/" + p.slug + "/forms/" + f.id }));
      actions.append(K.btn(f.is_active ? "Pause" : "Activate", { cls: "ghost sm", onClick: async () => { await Api.patch("/api/projects/" + p.slug + "/forms/" + f.id, { is_active: !f.is_active }); toast("Form updated"); K.render(); } }));
      actions.append(K.btn("Delete", { cls: "danger-ghost sm", icon: "trash", onClick: () => confirmModal({ title: "Delete form?", desc: "All stored submissions for this form will also be deleted.", confirmLabel: "Delete form", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/forms/" + f.id); toast("Form deleted"); K.render(); } }) }));
      row.append(info, actions); card.append(row);
    });
    body.append(card);
    const docs = el("div", "callout info"); docs.innerHTML = svg("code") + "<div>Submission endpoint: <code>POST /api/public/forms/&lt;form-key&gt;</code>. Send JSON fields matching the form definition. The form endpoint is rate-limited; submissions are visible only to this project's owner and administrators.</div>"; body.append(docs);
  }));

  K.route("projects/:slug/forms/:formId", async (a) => projectShell(a.slug, "forms", async (p, body) => {
    const d = await Api.get("/api/projects/" + p.slug + "/forms/" + a.formId + "/submissions");
    const card = el("div", "card");
    const head = el("div", "card-head", "<div><h3>Form submissions</h3><p>" + d.total + " total · latest 500 shown</p></div><div class='actions'></div>");
    $(".actions", head).append(K.btn("Back to forms", { cls: "ghost", href: "#/projects/" + p.slug + "/forms" }));
    $(".actions", head).append(K.btn("Export CSV", { cls: "accent", icon: "download", onClick: () => exportSubmissionsCsv(d.submissions) })); card.append(head);
    if (!d.submissions.length) card.append(el("div", "card-pad muted", "No submissions have been received yet."));
    else d.submissions.forEach((s) => {
      const row = el("div", "form-submission");
      row.innerHTML = "<b>#" + s.id + "</b><span class='muted small'>" + esc(dateTime(s.created_at)) + "</span>";
      const data = el("div", "form-submission-data");
      Object.entries(s.data).forEach(([k, v]) => data.append(el("div", "form-submission-field", "<span>" + esc(k) + "</span><b>" + esc(typeof v === "boolean" ? (v ? "Yes" : "No") : v == null ? "—" : v) + "</b>")));
      (s.files || []).forEach((f) => { const fl = el("div", "form-submission-field", "<span>" + esc(f.field) + "</span>"); const dl = el("a", "link", esc(f.filename) + " (" + fmtBytes(f.size) + ")"); dl.href = f.url; dl.setAttribute("download", ""); fl.append(dl); data.append(fl); });
      row.append(data);
      if (p.my_role !== "viewer") row.append(K.btn("Delete", { cls: "sm danger-ghost", onClick: () => confirmModal({ title: "Delete submission #" + s.id + "?", desc: "Its data and files are removed for good.", confirmLabel: "Delete", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/forms/" + a.formId + "/submissions/" + s.id); toast("Deleted"); K.render(); } }) }));
      card.append(row);
    });
    body.append(card);
  }));

  function openFormEditor(p) {
    const wrap = el("div", "stack");
    const nf = el("div", "field"); nf.innerHTML = "<label>Form name</label>"; const name = el("input", "input"); name.placeholder = "Contact form"; name.value = "Contact form"; nf.append(name); wrap.append(nf);
    const fieldsWrap = el("div", "stack");
    const fields = [
      { name: "name", label: "Name", type: "text", required: true, max_length: 120 },
      { name: "email", label: "Email", type: "email", required: true, max_length: 254 },
      { name: "message", label: "Message", type: "textarea", required: true, max_length: 4000 },
    ];
    function paintFields() {
      clear(fieldsWrap);
      fields.forEach((f, i) => {
        const c = el("div", "form-builder-field");
        const g = el("div", "grid-2");
        const kn = inputField("Field key", f.name, "field_name"); kn.input.oninput = () => f.name = kn.input.value;
        const lb = inputField("Label", f.label, "Field label"); lb.input.oninput = () => f.label = lb.input.value;
        g.append(kn.field, lb.field);
        const g2 = el("div", "grid-2");
        const ty = el("div", "field"); ty.innerHTML = "<label>Type</label>"; const sel = el("select", "select"); sel.innerHTML = ["text", "email", "textarea", "number", "url", "checkbox", "file"].map((x) => "<option value='" + x + "' " + (f.type === x ? "selected" : "") + ">" + x + "</option>").join(""); sel.onchange = () => f.type = sel.value; ty.append(sel);
        const req = mkCheck("Required", f.required); req.input.onchange = () => f.required = req.input.checked;
        g2.append(ty, req.wrap);
        const rm = K.btn("Remove field", { cls: "danger-ghost sm", icon: "trash", onClick: () => { fields.splice(i, 1); paintFields(); } });
        c.append(g, g2, rm); fieldsWrap.append(c);
      });
    }
    paintFields();
    const add = K.btn("Add field", { cls: "ghost", icon: "plus", onClick: () => { fields.push({ name: "field_" + (fields.length + 1), label: "New field", type: "text", required: false, max_length: 1000 }); paintFields(); } });
    wrap.append(el("div", "field", "<label>Fields</label>"), fieldsWrap, add);
    const sf = inputField("Success message", "Thanks — your response has been received.", "Thank you"); wrap.append(sf.field);
    const nt = inputField("Email new responses to (optional)", "", State.user.email); wrap.append(nt.field);
    nt.field.append(el("div", "hint", "Up to 5 people who have access to this project, separated by commas. File fields accept PDF, images, Office documents, text and ZIP files up to 5 MB."));
    const save = K.btn("Create form", { cls: "accent", icon: "check", onClick: async () => {
      try {
        const r = await Api.post("/api/projects/" + p.slug + "/forms", { name: name.value, fields, success_message: sf.input.value, notify_emails: nt.input.value });
        K.closeLayer(); toast("Form created"); K.render();
      } catch (e) { toast(e.message, "error"); }
    } });
    openModal({ title: "Create project form", desc: "Create a public endpoint and manage incoming submissions in Codeskys.", body: wrap, wide: true, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }
  function exportSubmissionsCsv(submissions) {
    if (!submissions.length) return toast("There are no submissions to export.", "error");
    const headers = [...new Set(submissions.flatMap((x) => Object.keys(x.data)))];
    const quoteCsv = (v) => {
      let value = String(v == null ? "" : v);
      // Prevent spreadsheet formula execution when a submission is opened in Excel/Sheets.
      if (/^[\s\u0000-\u001f]*[=+\-@]/.test(value)) value = "'" + value;
      return '"' + value.replace(/"/g, '""') + '"';
    };
    const csv = [ ["id", "created_at", ...headers], ...submissions.map((x) => [x.id, x.created_at, ...headers.map((h) => x.data[h] == null ? "" : x.data[h])]) ].map((row) => row.map(quoteCsv).join(",")).join("\r\n");
    const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob); const a = document.createElement("a"); a.href = url; a.download = "codeskys-form-submissions.csv"; a.click(); URL.revokeObjectURL(url);
  }

  // ---------------------------------------------------------------- PROJECT SETTINGS TAB
  K.route("projects/:slug/settings", (a) => projectShell(a.slug, "settings", async (p, body) => {
    const stack = el("div", "stack");
    // ---- Project name: the name AND the live link (checked for availability as you type)
    const nameCard = el("div", "card setting"); nameCard.id = "name";
    nameCard.append(el("div", "card-head", "<div><h3>Project name</h3><p>Your project name is also part of its live link. Change the name and the link changes with it.</p></div>"));
    const nb = el("div", "card-pad"); nameCard.append(nb);
    const nameField = el("div", "field"); nameField.innerHTML = "<label for='pname'>Project name</label>";
    const nameWrap = el("div", "name-input");
    const ni = el("input", "input"); ni.id = "pname"; ni.value = p.name; ni.maxLength = 64; ni.autocomplete = "off"; ni.spellcheck = false;
    const mark = el("span", "name-mark"); mark.setAttribute("aria-live", "polite");
    nameWrap.append(ni, mark); nameField.append(nameWrap);
    const linkLine = el("div", "link-preview"); nameField.append(linkLine);
    const nameMsg = el("div", "name-msg"); nameField.append(nameMsg);
    nb.append(nameField);
    const nfoot = el("div", "card-foot"); const nact = el("div", "actions");
    const saveName = el("button", "btn accent", "Save changes"); saveName.disabled = true;
    nfoot.append(el("span", "muted small", p.link_editable ? "" : "This app’s link can’t be renamed yet; only its display name changes."), nact); nact.append(saveName); nameCard.append(nfoot);
    const linkFor = (slug) => absUrl(liveHref(p)).replace("/live/" + p.slug + "/", "/live/" + slug + "/").replace("/sites/" + p.slug + "/", "/sites/" + slug + "/").replace("//" + p.slug + ".", "//" + slug + ".");
    const showLink = (slug) => { linkLine.innerHTML = svg("link", "sm") + "<span>Your link: <b>" + esc(linkFor(slug).replace(/^https?:\/\//, "")) + "</b></span>"; };
    showLink(p.slug);
    let verdict = { ok: false, slug: p.slug, same: true };
    let checkTimer = null, checkSeq = 0;
    function paintVerdict(state, msg) {
      mark.className = "name-mark " + state;
      mark.innerHTML = state === "ok" ? svg("check", "sm") : state === "bad" ? svg("x", "sm") : state === "busy" ? "<span class='spinner'></span>" : "";
      mark.title = state === "ok" ? "Available" : state === "bad" ? "Not available" : "";
      nameMsg.className = "name-msg " + state; nameMsg.textContent = msg || "";
    }
    function refreshSave() {
      const changed = ni.value.trim() !== p.name || (verdict.slug !== p.slug && p.link_editable);
      saveName.disabled = !(verdict.ok && changed);
    }
    async function runCheck() {
      const v = ni.value.trim(); const seq = ++checkSeq;
      if (!v) { verdict = { ok: false, slug: p.slug, same: true }; paintVerdict("bad", "Type a project name."); refreshSave(); return; }
      if (!p.link_editable) { verdict = { ok: true, slug: p.slug, same: true }; paintVerdict("", ""); refreshSave(); return; }
      paintVerdict("busy", "Checking…"); saveName.disabled = true;
      try {
        const r = await Api.get("/api/projects/" + p.slug + "/link-check?name=" + encodeURIComponent(v));
        if (seq !== checkSeq) return;           // a newer keystroke is already being checked
        verdict = { ok: r.available, slug: r.slug || p.slug, same: r.same };
        showLink(r.slug || p.slug);
        if (r.same) paintVerdict("", "This is your current link.");
        else if (r.available) paintVerdict("ok", "Available. Your link will be " + (r.slug || ""));
        else paintVerdict("bad", r.reason || "That name is not available.");
      } catch (e) { if (seq === checkSeq) { verdict = { ok: false, slug: p.slug, same: true }; paintVerdict("bad", e.message); } }
      refreshSave();
    }
    ni.addEventListener("input", () => { clearTimeout(checkTimer); verdict = { ok: false, slug: p.slug, same: true }; saveName.disabled = true; checkTimer = setTimeout(runCheck, 350); });
    saveName.onclick = async () => {
      const newName = ni.value.trim();
      const linkChanges = p.link_editable && verdict.slug !== p.slug;
      const doSave = async () => {
        const body = { name: newName }; if (linkChanges) body.slug = verdict.slug;
        const r = await Api.patch("/api/projects/" + p.slug, body);
        toast(linkChanges ? "Project name and link updated" : "Project name updated");
        if (linkChanges) go("#/projects/" + r.project.slug + "/settings"); else K.render();
      };
      if (!linkChanges) { spin(saveName, "Saving…"); try { await doSave(); } catch (e) { toast(e.message, "error"); unspin(saveName); refreshSave(); } return; }
      const b = el("div"); b.innerHTML = "<p class='muted'>Your live link is changing:</p><div class='link-change'><div><span class='muted small'>Old link</span><code>" + esc(linkFor(p.slug).replace(/^https?:\/\//, "")) + "</code></div><div><span class='muted small'>New link</span><code>" + esc(linkFor(verdict.slug).replace(/^https?:\/\//, "")) + "</code></div></div><p class='muted small' style='margin-top:12px'>The old link stops working straight away, so update anywhere you have shared it.</p>";
      confirmModal({ title: "Change your live link?", body: b, confirmLabel: "Change name and link", onConfirm: doSave });
    };
    refreshSave();

    // ---- Description: its own card, separate from the name
    const descCard = settingCard("Description", "A short note about what this project is. It does not affect your link.");
    const df = el("div", "field"); df.innerHTML = "<label for='pdesc'>Description</label>";
    const di = el("textarea", "textarea"); di.id = "pdesc"; di.rows = 3; di.maxLength = 300; di.value = p.description || ""; di.style.height = "auto"; di.style.padding = "9px 11px";
    df.append(di); descCard.body.append(df);
    descCard.save(async () => { await Api.patch("/api/projects/" + p.slug, { description: di.value }); });

    // build settings
    const build = settingCard("Build & development", "How Codeskys builds and runs your project.");
    const bf = el("div", "field"); bf.innerHTML = "<label>Framework</label>"; const bs = el("select", "select");
    const fws = (await Api.get("/api/frameworks")).frameworks;
    bs.innerHTML = fws.map((f) => "<option value='" + f.id + "' " + (f.id === p.framework ? "selected" : "") + ">" + esc(f.name) + "</option>").join(""); bf.append(bs);
    const brf = el("div", "field"); brf.innerHTML = "<label>Production branch</label>"; const bri = el("input", "input mono"); bri.value = p.branch; brf.append(bri);
    const g2 = el("div", "grid-2"); g2.append(bf, brf);
    const inst = inputField("Install command", p.install_command, p.defaults.install_command);
    const bld = inputField("Build command", p.build_command, p.defaults.build_command);
    const outp = inputField("Output directory", p.output_dir, p.defaults.output_dir);
    const start = inputField("Start command", p.start_command, p.defaults.start_command);
    const g3 = el("div", "grid-2"); const rootF = inputField("Root directory", p.root_dir, "./"); const portF = inputField("Port", String(p.port), "");
    g3.append(rootF.field, portF.field);
    build.body.append(g2, inst.field, bld.field, outp.field, start.field, g3);
    build.save(async () => { await Api.patch("/api/projects/" + p.slug, { framework: bs.value, branch: bri.value.trim(), install_command: inst.input.value, build_command: bld.input.value, output_dir: outp.input.value, start_command: start.input.value, root_dir: rootF.input.value, port: portF.input.value || p.port }); });

    // git / auto deploy
    const git = settingCard("Git & auto-deploy", "Control how new commits are deployed.");
    const auto = toggleRow("Automatic deployments", "Deploy automatically when the deploy hook is called.", p.auto_deploy);
    const prev = toggleRow("Preview deployments", "Create preview deployments for non-production branches.", p.preview_deploys);
    git.body.append(auto.row, prev.row);
    // The free 24 hours are a plan rule, so only an administrator can change a project's lifetime.
    const ttlF = el("div", "field");
    ttlF.innerHTML = "<label>Deployment lifetime (hours) <span class='badge'>Admin</span></label><div class='hint'>Free projects are torn down automatically once they reach this age.</div>";
    const ttlI = el("input", "input"); ttlI.type = "number"; ttlI.min = "1"; ttlI.value = p.ttl_hours; ttlF.append(ttlI);
    if (State.user.role === "admin") git.body.append(ttlF);
    const hook = el("div", "field"); hook.style.marginTop = "6px";
    hook.innerHTML = "<label>Webhook URLs</label><div class='hint'>Add the matching URL in your repository settings so every push redeploys. GitHub signs with the secret; GitLab sends it as a token.</div>";
    hook.append(el("div", "muted small", "GitHub — Settings → Webhooks (content type: application/json)"));
    hook.append(copyBox(p.hooks.github));
    hook.append(el("div", "muted small", "GitLab — Settings → Webhooks (Secret token)"));
    hook.append(copyBox(p.hooks.gitlab));
    hook.append(el("div", "muted small", "Plain CI hook (POST, no signature)"));
    hook.append(copyBox(p.hooks.generic));
    const secretNote = el("div", "callout info");
    secretNote.innerHTML = svg("lock") + "<div>The signing secret is stored on the server and never shown here. Use <b>Rotate</b> to issue a new one, then update it in your repository.</div>";
    hook.append(secretNote);
    const rotate = K.btn("Rotate hook URL", { cls: "ghost sm", icon: "refresh", onClick: () => confirmModal({ title: "Rotate deploy hook?", desc: "The current URL will stop working immediately.", confirmLabel: "Rotate", onConfirm: async () => { await Api.post("/api/projects/" + p.slug + "/hook/rotate"); toast("Hook rotated"); K.render(); } }) });
    hook.append(rotate);
    git.body.append(hook);
    git.save(async () => { await Api.patch("/api/projects/" + p.slug, { auto_deploy: auto.input.checked, preview_deploys: prev.input.checked, ...(State.user.role === "admin" ? { ttl_hours: ttlI.value } : {}) }); });

    // danger
    const danger = el("div", "card setting"); danger.style.borderColor = "var(--bad)";
    danger.append(el("div", "card-head", "<div><h3 style='color:var(--bad)'>Danger zone</h3></div>"));
    const dbody = el("div", "card-pad stack");
    const pauseRow = el("div", "row"); pauseRow.innerHTML = "<div><b>" + (p.is_paused ? "Resume project" : "Pause project") + "</b><div class='muted small'>" + (p.is_paused ? "Allow deployments again." : "Block all new deployments for this project.") + "</div></div><span class='spacer'></span>";
    pauseRow.append(K.btn(p.is_paused ? "Resume" : "Pause", { onClick: () => togglePause(p) }));
    const delRow = el("div", "row"); delRow.innerHTML = "<div><b>Delete this project</b><div class='muted small'>Permanently remove the project and all its data.</div></div><span class='spacer'></span>";
    delRow.append(K.btn("Delete project", { cls: "danger", icon: "trash", onClick: () => deleteProject(p) }));
    dbody.append(pauseRow, el("div", "divider"), delRow); danger.append(dbody);

    const cards = [nameCard, descCard.card, build.card, git.card];
    cards.push(await outgoingHooksCard(p));
    cards.push(await databasesCard(p));
    cards.push(await storageCard(p));
    cards.push(await volumesCard(p));
    cards.push(await functionsCard(p));
    cards.push(await monitoringCard(p));
    cards.push(await peopleCard(p));
    cards.push(await aiCard(p));
    cards.push(authorizationCard(p), liveAppCard(p), danger);
    stack.append(...cards);
    body.append(stack);
  }));

  // Codeskys authorization: links this project to the student's existing
  // authorization. The credential is sent once to the server, verified by the
  // authorization service, and never stored or shown again.
  function authorizationCard(p) {
    const a = p.authorization || {};
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>Codeskys authorization</h3><p>Lets this project's real deployments use protected Codeskys services.</p></div>"));
    const bd = el("div", "card-pad stack"); card.append(bd);
    if (a.linked) {
      bd.append(el("div", "callout info", svg("lock") + "<div><b>Linked.</b> Repository verified with GitHub" +
        (a.github_repo_id ? " (repository id <code>" + esc(String(a.github_repo_id)) + "</code>)" : " on the next deployment") +
        ". Each real deployment gets its own short-lived credential, which is revoked when the deployment expires, fails or is deleted.</div>"));
      return card;
    }
    bd.append(el("div", "muted small", "Not linked. Your app can still be deployed, but protected Codeskys services will refuse it. " +
      "If you already have a Codeskys deployment credential (it starts with <code>dpl_live_</code>), link it here. " +
      "It is checked once and never stored."));
    const cf = el("div", "field"); cf.innerHTML = "<label>Deployment credential</label>";
    const ci = el("input", "input mono"); ci.type = "password"; ci.autocomplete = "off"; ci.spellcheck = false; ci.placeholder = "dpl_live_…"; cf.append(ci);
    const inf = el("div", "field"); inf.innerHTML = "<label>GitHub App installation id <span class='muted small'>(private repositories only)</span></label>";
    const ii = el("input", "input mono"); ii.inputMode = "numeric"; ii.placeholder = "e.g. 179150342"; inf.append(ii);
    const b = el("button", "btn accent", "Link authorization");
    b.onclick = async () => {
      const credential = ci.value.trim();
      if (!credential) { toast("Enter your deployment credential.", "error"); return; }
      spin(b, "Verifying…");
      try {
        const body = { credential };
        if (ii.value.trim()) body.github_installation_id = ii.value.trim();
        await Api.post("/api/projects/" + p.slug + "/authorization/link", body);
        ci.value = "";
        toast("Authorization linked");
        K.render();
      } catch (e) { ci.value = ""; toast(e.message, "error"); unspin(b); }
    };
    bd.append(cf, inf, b);
    return card;
  }

  // Live application controls, for real (Coolify) deployments only.
  function liveAppCard(p) {
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>Live application</h3><p>Start, stop or restart the running app without rebuilding it.</p></div>"));
    const bd = el("div", "card-pad stack"); card.append(bd);
    if (p.provider !== "coolify" || !p.provider_ref) {
      bd.append(el("div", "muted small", "Available after this project's first real deployment. Simulated deployments do not run an app."));
      return card;
    }
    const state = el("div", "row", "<span class='muted small'>Status: <b>" + esc(p.app_state || "unknown") + "</b></span><span class='spacer'></span>");
    const refresh = K.btn("Refresh", { cls: "ghost sm", icon: "refresh", onClick: async () => {
      try { const s = await Api.get("/api/projects/" + p.slug + "/app"); toast("Status: " + s.status); K.render(); }
      catch (e) { toast(e.message, "error"); } } });
    state.append(refresh);
    const actions = el("div", "row");
    const act = (label, action, cls) => K.btn(label, { cls: cls || "ghost", onClick: async () => {
      try { await Api.post("/api/projects/" + p.slug + "/app/" + action); toast(label + " requested"); K.render(); }
      catch (e) { toast(e.message, "error"); } } });
    actions.append(act("Start", "start"), act("Restart", "restart"),
      K.btn("Stop", { cls: "danger", onClick: () => confirmModal({ title: "Stop the live app?", desc: "Visitors will get an error until you start it again.", confirmLabel: "Stop", onConfirm: async () => { await Api.post("/api/projects/" + p.slug + "/app/stop"); toast("Stopped"); K.render(); } }) }));
    bd.append(state, actions);
    return card;
  }
  // Managed S3-compatible object storage (kova.objectstore): a private bucket with its own key.
  async function storageCard(p) {
    const card = el("div", "card setting");
    const head = el("div", "card-head", "<div><h3>Storage</h3><p>A private S3-compatible bucket for this project’s files. Its endpoint and keys are added to your environment variables (S3_*).</p></div><div class='actions'></div>");
    card.append(head);
    const list = el("div");
    card.append(list);
    let data;
    try { data = await Api.get("/api/projects/" + p.slug + "/storage"); } catch (e) { list.append(el("div", "card-pad muted", esc(e.message))); return card; }
    if (!data.available) { list.append(el("div", "card-pad muted small", esc(data.reason))); return card; }
    $(".actions", head).append(K.btn("Add bucket", { cls: "sm", icon: "plus", onClick: async () => {
      try {
        const r = await Api.post("/api/projects/" + p.slug + "/storage");
        showSecret("Bucket created", "Bucket " + esc(r.bucket.bucket) + ", key " + esc(r.bucket.access_key_id) + ". Copy the secret key now — Codeskys won’t show it again. Redeploy so your app gets the S3_* variables.", r.secret_access_key);
        K.render();
      } catch (e) { toast(e.message, "error"); }
    } }));
    if (!data.buckets.length) list.append(el("div", "card-pad muted small", "No buckets yet."));
    data.buckets.forEach((b) => {
      const row = el("div", "row"); row.style.cssText = "padding:12px 20px;border-top:1px solid var(--line);gap:10px";
      const used = b.size_bytes == null ? "usage not measured yet" : fmtBytes(b.size_bytes) + " of " + b.quota_mb + " MB · " + b.objects + " file(s)";
      row.innerHTML = "<div style='flex:1;min-width:0'><b class='mono ellipsis'>" + esc(b.bucket) + "</b><div class='muted small'>" + esc(used) + " · key <code>" + esc(b.access_key_id) + "</code></div></div>";
      row.append(K.btn("Files", { cls: "sm ghost", onClick: () => files(b) }));
      row.append(K.btn("Usage", { cls: "sm ghost", onClick: async () => { try { await Api.post("/api/projects/" + p.slug + "/storage/" + b.id + "/usage"); K.render(); } catch (e) { toast(e.message, "error"); } } }));
      row.append(K.btn("Lifecycle", { cls: "sm ghost", onClick: async () => {
        const cur = (await Api.get("/api/projects/" + p.slug + "/storage/" + b.id + "/lifecycle")).rules || {};
        const bd = el("div"); const ex = inputField("Delete files after (days)", cur.expire_days || ""); const ab = inputField("Abort unfinished multipart uploads after (days)", cur.abort_multipart_days || ""); const px = inputField("Only files starting with (optional prefix)", cur.prefix || "", "tmp/");
        bd.append(ex.field, ab.field, px.field);
        confirmModal({ title: "Lifecycle rule for " + b.bucket, body: bd, confirmLabel: "Save rule", onConfirm: async () => { await Api.put("/api/projects/" + p.slug + "/storage/" + b.id + "/lifecycle", { expire_days: ex.input.value || null, abort_multipart_days: ab.input.value || null, prefix: px.input.value.trim() }); toast("Lifecycle rule saved"); } });
      } }));
      row.append(K.btn("New key", { cls: "sm ghost", onClick: () => confirmModal({ title: "Create a new key?", desc: "The old key stops working at once. The S3_* variables are updated; redeploy so the app uses them.", confirmLabel: "Create new key", onConfirm: async () => {
        const r = await Api.post("/api/projects/" + p.slug + "/storage/" + b.id + "/rotate");
        showSecret("New secret key", "Key " + esc(r.access_key_id) + ". Copy the secret now — Codeskys won’t show it again.", r.secret_access_key);
      } }) }));
      const del = el("button", "btn sm danger-ghost", svg("trash", "sm")); del.title = "Delete bucket";
      del.onclick = () => {
        const bd = el("div");
        bd.append(el("p", "muted", "The bucket <b>" + esc(b.bucket) + "</b> and every file in it are deleted and cannot be recovered. Type its name to confirm."));
        const inp = el("input", "input mono"); inp.placeholder = b.bucket; bd.append(inp);
        const go1 = el("button", "btn danger", "Delete bucket");
        go1.onclick = async () => {
          spin(go1, "Deleting…");
          try { await Api.del("/api/projects/" + p.slug + "/storage/" + b.id, { confirm: inp.value.trim() }); K.closeLayer(); toast("Bucket deleted"); K.render(); }
          catch (e) { toast(e.message, "error"); unspin(go1); }
        };
        openModal({ title: "Delete this bucket?", body: bd, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
      };
      row.append(del); list.append(row);
    });
    async function files(b) {
      const bd = el("div");
      try {
        const r = await Api.get("/api/projects/" + p.slug + "/storage/" + b.id + "/objects");
        if (!r.objects.length) bd.append(el("div", "muted", "This bucket is empty."));
        r.objects.forEach((o) => {
          const line = el("div", "row small"); line.style.gap = "10px";
          line.innerHTML = "<span class='mono ellipsis' style='flex:1;min-width:0'>" + esc(o.key) + "</span><span class='muted'>" + fmtBytes(o.size) + "</span>";
          line.append(K.btn("Link", { cls: "sm ghost", onClick: async () => {
            try { const s = await Api.post("/api/projects/" + p.slug + "/storage/" + b.id + "/sign", { key: o.key, expires: 900 });
              showSecret("Download link (15 minutes)", "Anyone with this link can download the file until it expires.", s.url); } catch (e) { toast(e.message, "error"); }
          } }));
          bd.append(line);
        });
      } catch (e) { bd.append(el("div", "muted", esc(e.message))); }
      openModal({ title: "Files in " + b.bucket, body: bd, foot: [K.btn("Close", { cls: "ghost", onClick: K.closeLayer })] });
    }
    return card;
  }

  // Serverless functions (kova.functions): small handlers run on demand in isolated containers.
  async function functionsCard(p) {
    const card = el("div", "card setting");
    const head = el("div", "card-head", "<div><h3>Functions</h3><p>Small Python or Node.js handlers that run on demand in an isolated container — over HTTP, on a schedule, on project events or from a signed webhook.</p></div><div class='actions'></div>");
    card.append(head);
    const list = el("div");
    card.append(list);
    const base = "/api/projects/" + p.slug + "/functions";
    let data;
    try { data = await Api.get(base); } catch (e) { list.append(el("div", "card-pad muted", esc(e.message))); return card; }
    if (!data.available) { list.append(el("div", "card-pad muted small", esc(data.reason))); return card; }
    list.append(el("div", "card-pad muted small", esc(data.used_this_month.toLocaleString()) + " of " + esc(data.limits.invocations.toLocaleString()) +
      " invocations used this month · up to " + data.limits.functions + " function(s) per project, " + data.limits.timeout + " s, " + data.limits.memory + " MB"));
    $(".actions", head).append(K.btn("Add function", { cls: "sm", icon: "plus", onClick: () => editor(null) }));
    if (!data.functions.length) list.append(el("div", "card-pad muted small", "No functions yet."));
    data.functions.forEach((f) => {
      const row = el("div", "row"); row.style.cssText = "padding:12px 20px;border-top:1px solid var(--line);gap:10px";
      const triggers = [f.http_enabled ? "HTTP" : "", f.schedule ? "schedule <code>" + esc(f.schedule) + "</code>" : "", f.events.length ? "events" : "", f.webhook_url ? "webhook" : ""].filter(Boolean).join(" · ") || "manual only";
      const s = f.last_24h;
      row.innerHTML = "<div style='flex:1;min-width:0'><b class='mono ellipsis'>" + esc(f.name) + "</b>" + (f.status === "paused" ? " <span class='muted small'>(paused)</span>" : "") +
        "<div class='muted small'>" + esc(data.runtimes[f.runtime] || f.runtime) + " · v" + esc(String(f.version)) + " · " + triggers +
        " · 24 h: " + s.invocations + " run(s), " + s.failed + " failed" + (s.avg_ms != null ? ", avg " + s.avg_ms + " ms" : "") +
        (f.dead_letters ? " · <b>" + f.dead_letters + " dead letter(s)</b>" : "") + (f.queued ? " · " + f.queued + " queued" : "") + "</div>" +
        (f.url ? "<div class='small'><a class='mono' target='_blank' rel='noopener' href='" + esc(f.url) + "'>" + esc(location.origin + f.url) + "</a></div>" : "") + "</div>";
      row.append(K.btn("Run", { cls: "sm ghost", onClick: () => runIt(f) }));
      row.append(K.btn("Runs", { cls: "sm ghost", onClick: () => runs(f) }));
      row.append(K.btn("Edit", { cls: "sm ghost", onClick: () => editor(f) }));
      const del = el("button", "btn sm danger-ghost", svg("trash", "sm")); del.title = "Delete function";
      del.onclick = () => {
        const b = el("div");
        b.append(el("p", "muted", "The function <b>" + esc(f.name) + "</b>, its versions, secrets and run history are deleted. Type its name to confirm."));
        const inp = el("input", "input mono"); inp.placeholder = f.name; b.append(inp);
        const go1 = el("button", "btn danger", "Delete function");
        go1.onclick = async () => {
          spin(go1, "Deleting…");
          try { await Api.del(base + "/" + f.id, { confirm: inp.value.trim() }); K.closeLayer(); toast("Function deleted"); K.render(); }
          catch (e) { toast(e.message, "error"); unspin(go1); }
        };
        openModal({ title: "Delete this function?", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
      };
      row.append(del); list.append(row);
    });

    function field(label, input, hint) {
      const f = el("div", "field"); f.innerHTML = "<label>" + label + "</label>"; f.append(input);
      if (hint) f.append(el("div", "muted small", esc(hint)));
      return f;
    }
    function check(label, on) {
      const c = el("input"); c.type = "checkbox"; c.checked = !!on;
      const l = el("label", "row small"); l.style.gap = "8px"; l.append(c, document.createTextNode(label));
      return [c, l];
    }
    function showRun(inv) {
      const b = el("div");
      b.append(el("p", "muted small", "Status <b>" + esc(inv.status) + "</b>" + (inv.duration_ms != null ? " · " + inv.duration_ms + " ms" : "") + " · attempt " + inv.attempt + " of " + inv.max_attempts + " · " + esc(inv.trigger) + (inv.version ? " · v" + inv.version : "")));
      if (inv.error) { const pre = el("pre", "mono small"); pre.textContent = inv.error; b.append(pre); }
      if (inv.result != null) { b.append(el("div", "small", "<b>Result</b>")); const pre = el("pre", "mono small"); pre.textContent = JSON.stringify(inv.result, null, 2); b.append(pre); }
      b.append(el("div", "small", "<b>Logs</b>")); const lg = el("pre", "mono small"); lg.textContent = inv.logs || "(no output)"; b.append(lg);
      openModal({ title: "Run #" + inv.id, body: b, wide: true, foot: [K.btn("Close", { cls: "ghost", onClick: K.closeLayer })] });
    }
    function runIt(f) {
      const b = el("div");
      const ev = el("textarea", "input mono"); ev.rows = 6; ev.value = "{}";
      const [bg, bgl] = check("Run in the background (retried on failure)", false);
      b.append(field("Event (JSON)", ev), bgl);
      const go1 = el("button", "btn accent", "Run");
      go1.onclick = async () => {
        let event; try { event = JSON.parse(ev.value || "null"); } catch (e) { toast("The event is not valid JSON.", "error"); return; }
        spin(go1, "Running…");
        try {
          const r = await Api.post(base + "/" + f.id + "/invoke", { event, background: bg.checked });
          K.closeLayer();
          if (r.invocation) showRun(r.invocation); else toast("Queued as run #" + r.invocation_id);
        } catch (e) { toast(e.message, "error"); unspin(go1); }
      };
      openModal({ title: "Run " + f.name, body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
    }
    async function runs(f) {
      const b = el("div");
      try {
        const r = await Api.get(base + "/" + f.id + "/invocations");
        if (!r.invocations.length) b.append(el("div", "muted", "No runs yet."));
        r.invocations.forEach((i) => {
          const line = el("div", "row small"); line.style.cssText = "gap:10px;padding:4px 0";
          line.innerHTML = "<span class='mono'>#" + i.id + "</span><span style='flex:1;min-width:0' class='ellipsis'><b>" + esc(i.status) + "</b> · " + esc(i.trigger) +
            (i.duration_ms != null ? " · " + i.duration_ms + " ms" : "") + " · " + esc(timeAgo(i.created_at)) + (i.error ? " · <span class='muted'>" + esc(i.error) + "</span>" : "") + "</span>";
          line.append(K.btn("Details", { cls: "sm ghost", onClick: async () => { try { showRun((await Api.get(base + "/" + f.id + "/invocations/" + i.id)).invocation); } catch (e) { toast(e.message, "error"); } } }));
          if (["dead", "error", "timeout", "oom", "cancelled"].includes(i.status)) line.append(K.btn("Replay", { cls: "sm ghost", onClick: async () => {
            try { const q = await Api.post(base + "/" + f.id + "/invocations/" + i.id + "/replay"); toast("Queued as run #" + q.invocation_id); } catch (e) { toast(e.message, "error"); }
          } }));
          b.append(line);
        });
      } catch (e) { b.append(el("div", "muted", esc(e.message))); }
      openModal({ title: "Runs of " + f.name, body: b, wide: true, foot: [K.btn("Close", { cls: "ghost", onClick: K.closeLayer })] });
    }
    const STARTER = { "python3.12": "def handler(event, context):\n    return {\"hello\": \"world\"}\n",
                      node20: "exports.handler = async (event, context) => ({ hello: \"world\" });\n" };
    async function editor(f) {
      let detail = null;
      if (f) { try { detail = await Api.get(base + "/" + f.id); } catch (e) { toast(e.message, "error"); return; } }
      const b = el("div");
      const name = el("input", "input mono"); name.placeholder = "send-email"; if (f) { name.value = f.name; name.disabled = true; }
      const rt = el("select", "input"); Object.entries(data.runtimes).forEach(([id, label]) => { const o = el("option"); o.value = id; o.textContent = label; rt.append(o); });
      if (f) { rt.value = f.runtime; rt.disabled = true; }
      const code = el("textarea", "input mono"); code.rows = 12; code.spellcheck = false;
      code.value = detail ? detail.code : STARTER[rt.value];
      rt.onchange = () => { if (!f) code.value = STARTER[rt.value]; };
      const [http, httpl] = check("Public HTTP URL", f && f.http_enabled);
      const sched = el("input", "input mono"); sched.placeholder = "*/15 * * * *  (empty = no schedule)"; sched.value = f ? f.schedule : "";
      const evs = el("div", "row small"); evs.style.cssText = "gap:12px;flex-wrap:wrap";
      const evBoxes = data.events.map((e) => { const [c, l] = check(e, f && f.events.includes(e)); c.value = e; evs.append(l); return c; });
      const num = (v) => { const i = el("input", "input"); i.type = "number"; i.value = v; i.style.maxWidth = "110px"; return i; };
      const timeout = num(f ? f.timeout_s : Math.min(10, data.limits.timeout)), memory = num(f ? f.memory_mb : 128), conc = num(f ? f.concurrency : 1), retries = num(f ? f.retries : 2);
      const limits = el("div", "row"); limits.style.cssText = "gap:12px;flex-wrap:wrap";
      limits.append(field("Timeout (s)", timeout), field("Memory (MB)", memory), field("Concurrency", conc), field("Retries", retries));
      b.append(field("Name", name), field("Runtime", rt), field("Code", code, f ? "Saving changed code creates version " + ((f.version || 0) + 1) + "." : "Define handler(event, context) (Python) or exports.handler (Node.js). Functions have no network access."),
        httpl, field("Schedule (cron, UTC)", sched), field("Run on project events", evs), limits);
      if (detail) {
        const vs = el("div", "small");
        detail.versions.forEach((v) => {
          const line = el("div", "row"); line.style.gap = "8px";
          line.innerHTML = "<span class='mono'>v" + v.number + "</span><span class='muted'>" + esc(timeAgo(v.created_at)) + " · " + esc(v.sha256.slice(0, 12)) + "</span>" + (v.active ? " <b>active</b>" : "");
          if (!v.active) line.append(K.btn("Roll back", { cls: "sm ghost", onClick: async () => { try { await Api.post(base + "/" + f.id + "/rollback", { version: v.number }); K.closeLayer(); toast("Now running v" + v.number); K.render(); } catch (e) { toast(e.message, "error"); } } }));
          vs.append(line);
        });
        b.append(field("Versions", vs));
        const sec = el("div", "small");
        detail.secrets.forEach((k) => {
          const line = el("div", "row"); line.style.gap = "8px"; line.innerHTML = "<code>" + esc(k) + "</code>";
          line.append(K.btn("Remove", { cls: "sm ghost", onClick: async () => { try { await Api.del(base + "/" + f.id + "/secrets/" + encodeURIComponent(k)); line.remove(); } catch (e) { toast(e.message, "error"); } } }));
          sec.append(line);
        });
        const sk = el("input", "input mono"); sk.placeholder = "API_KEY"; const sv = el("input", "input mono"); sv.placeholder = "value"; sv.type = "password";
        const addRow = el("div", "row"); addRow.style.gap = "8px"; addRow.append(sk, sv, K.btn("Add", { cls: "sm ghost", onClick: async () => {
          try { await Api.put(base + "/" + f.id + "/secrets", { key: sk.value.trim(), value: sv.value }); toast("Secret saved"); K.closeLayer(); editor(f); } catch (e) { toast(e.message, "error"); }
        } }));
        sec.append(addRow);
        b.append(field("Secrets (context.env in the handler)", sec));
        b.append(field("Signed webhook", K.btn(f.webhook_url ? "Replace webhook secret" : "Turn on webhook", { cls: "sm ghost", onClick: async () => {
          try { const r = await Api.post(base + "/" + f.id + "/webhook");
            showSecret("Webhook", "POST to " + esc(location.origin + r.webhook_url) + " with the header X-Codeskys-Signature: sha256=(HMAC-SHA256 of the body). Copy the secret now — Codeskys won’t show it again.", r.secret); } catch (e) { toast(e.message, "error"); }
        } }), f.webhook_url ? "Active at " + location.origin + f.webhook_url : ""));
      }
      const save = el("button", "btn accent", f ? "Save" : "Create function");
      save.onclick = async () => {
        const settings = { http_enabled: http.checked, schedule: sched.value.trim(), events: evBoxes.filter((c) => c.checked).map((c) => c.value),
          timeout_s: +timeout.value, memory_mb: +memory.value, concurrency: +conc.value, retries: +retries.value };
        spin(save, "Saving…");
        try {
          if (!f) await Api.post(base, Object.assign({ name: name.value.trim(), runtime: rt.value, code: code.value }, settings));
          else {
            await Api.patch(base + "/" + f.id, settings);
            if (code.value !== detail.code) await Api.post(base + "/" + f.id + "/versions", { code: code.value });
          }
          K.closeLayer(); toast(f ? "Function saved" : "Function created"); K.render();
        } catch (e) { toast(e.message, "error"); unspin(save); }
      };
      const foot = [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer })];
      if (f) foot.push(K.btn(f.status === "paused" ? "Resume" : "Pause", { cls: "ghost", onClick: async () => {
        try { await Api.patch(base + "/" + f.id, { status: f.status === "paused" ? "active" : "paused" }); K.closeLayer(); K.render(); } catch (e) { toast(e.message, "error"); }
      } }));
      foot.push(save);
      openModal({ title: f ? "Function " + f.name : "New function", body: b, wide: true, foot });
    }
    return card;
  }

  // AI (kova.aigateway): assistance and project API keys. Off unless the server has a provider.
  async function aiCard(p) {
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>AI assistance & API</h3><p>Optional. Uses only the AI providers this Codeskys server configured; deployment logs are redacted, and code is sent only when you paste it below.</p></div>"));
    const body = el("div", "card-pad stack"); card.append(body);
    let d;
    try { d = await Api.get("/api/projects/" + p.slug + "/ai"); } catch (e) { body.append(el("div", "muted", esc(e.message))); return card; }
    if (!d.enabled || !d.providers) body.append(el("div", "muted small", "AI is not set up on this server. The assistant below still shows the rule-based diagnosis."));
    else body.append(el("div", "muted small", "Models: " + d.models.map(esc).join(", ") + " · your tokens this month: " + d.my_tokens.used.toLocaleString() + " of " + d.my_tokens.limit.toLocaleString()));
    if (p.my_role !== "viewer") {
      const row = el("div", "row"); const task = el("select", "select");
      task.innerHTML = d.tasks.map((t) => "<option value='" + t + "'>" + t.replace(/_/g, " ") + "</option>").join("");
      const text = el("textarea", "input mono"); text.rows = 4; text.placeholder = "Optional: paste code or an error message to include (sent to the AI provider)";
      const out = el("div", "small");
      row.append(task, K.btn("Ask", { cls: "accent sm", onClick: async () => {
        out.textContent = "Thinking…";
        try {
          const r = await Api.post("/api/projects/" + p.slug + "/ai/assist", { task: task.value, text: text.value });
          out.innerHTML = (r.ai ? "<b>" + esc(r.ai.provider) + "</b><pre class='mono small' style='white-space:pre-wrap'>" + esc(r.ai.answer) + "</pre>" : "<div class='muted'>" + esc(r.note || "") + "</div>") +
            (r.rule_based && r.rule_based.length ? "<div><b>Rule-based findings</b><ul>" + r.rule_based.map((f) => "<li>" + esc(f.title) + " — " + esc(f.suggestion || "") + "</li>").join("") + "</ul></div>" : "");
        } catch (e) { out.textContent = e.message; }
      } }));
      body.append(row, text, out);
      if (d.enabled) {
        body.append(el("h4", "", "Project API keys"), el("div", "muted small", "OpenAI-compatible endpoint: <code>" + esc(d.endpoint) + "</code> (chat/completions, models)."));
        d.keys.forEach((k) => { const r = el("div", "row small", "<code style='flex:1'>" + esc(k.prefix) + "…</code><span class='muted'>" + esc(k.name) + (k.revoked_at ? " · revoked" : "") + "</span>");
          if (!k.revoked_at) r.append(K.btn("Revoke", { cls: "sm danger-ghost", onClick: async () => { await Api.del("/api/projects/" + p.slug + "/ai/keys/" + k.id); K.render(); } })); body.append(r); });
        body.append(K.btn("New API key", { cls: "sm", icon: "plus", onClick: async () => { const r = await Api.post("/api/projects/" + p.slug + "/ai/keys", { name: "key" }); showSecret("AI API key", "Use it as a Bearer token. Codeskys won’t show it again.", r.key); } }));
      }
    }
    return card;
  }
  async function platformAI(body) {
    const d = await Api.get("/api/admin/ai");
    body.append(el("div", "callout " + (d.enabled ? "info" : "warn"), "<div>" + (d.enabled ? "The AI gateway is on (KOVA_AI_GATEWAY=1)." : "The AI gateway is off. Set KOVA_AI_GATEWAY=1 to use it; nothing is sent to any provider while it is off.") +
      " Spent this month: $" + d.spent_usd.toFixed(4) + (d.monthly_budget_usd ? " of $" + d.monthly_budget_usd : " (no platform budget set)") + ".</div>"));
    const list = el("div", "card card-pad stack");
    list.append(el("h3", "", "Providers"));
    if (!d.providers.length) list.append(el("div", "muted small", "No providers. A local OpenAI-compatible server (for example Ollama at http://host:11434/v1) costs nothing."));
    d.providers.forEach((pr) => {
      const u = d.usage.find((x) => x.provider_id === pr.id) || {};
      const r = el("div", "row small", "<div style='flex:1'><b>" + esc(pr.name) + "</b> <code>" + esc(pr.base_url) + "</code><div class='muted'>models " + esc(pr.models) + " · priority " + pr.priority + (pr.has_key ? " · key stored" : "") + " · " + (u.n || 0) + " calls, " + (u.tokens || 0) + " tokens, " + (u.errors || 0) + " errors this month</div></div>");
      r.append(K.btn("Check", { cls: "sm ghost", onClick: async () => { const c = await Api.post("/api/admin/ai/providers/" + pr.id + "/check"); toast(c.ok ? "Available: " + c.available.join(", ") + (c.missing.length ? " · missing " + c.missing.join(", ") : "") : "Not reachable", c.ok ? undefined : "error"); } }),
        K.btn(pr.enabled ? "Disable" : "Enable", { cls: "sm ghost", onClick: async () => { await Api.patch("/api/admin/ai/providers/" + pr.id, { enabled: !pr.enabled }); K.render(); } }),
        K.btn("Delete", { cls: "sm danger-ghost", onClick: async () => { await Api.del("/api/admin/ai/providers/" + pr.id); K.render(); } }));
      list.append(r);
    });
    const f = el("div", "grid-2"); const fields = {};
    [["name", "Name"], ["base_url", "Base URL (…/v1)"], ["models", "Models (comma-separated)"], ["api_key", "API key (optional)"], ["priority", "Priority (lower first)"], ["price_in_per_1k", "USD per 1K input tokens"], ["price_out_per_1k", "USD per 1K output tokens"], ["monthly_budget_usd", "Monthly budget USD (0 = none)"]].forEach(([k, l]) => { const x = inputField(l, ""); if (k === "api_key") x.input.type = "password"; fields[k] = x.input; f.append(x.field); });
    list.append(f, K.btn("Add provider", { cls: "accent sm", icon: "plus", onClick: async () => { const b = {}; Object.entries(fields).forEach(([k, i]) => { if (i.value) b[k] = i.value; }); try { await Api.post("/api/admin/ai/providers", b); K.render(); } catch (e) { toast(e.message, "error"); } } }));
    body.append(list);
  }
  // Persistent volumes (kova.volumes): kept across deployments; attach/detach applies from the next deployment.
  async function volumesCard(p) {
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>Persistent volumes</h3><p>Folders whose files survive redeploys and restarts (uploads, SQLite files, caches). Container apps only.</p></div>"));
    const body = el("div", "card-pad stack"); card.append(body);
    let d;
    try { d = await Api.get("/api/projects/" + p.slug + "/volumes"); } catch (e) { body.append(el("div", "muted", esc(e.message))); return card; }
    if (!d.enabled && !d.volumes.length) { body.append(el("div", "muted small", "Persistent volumes are not available on this Codeskys server yet.")); return card; }
    const canEdit = p.my_role !== "viewer" && d.enabled, admin = p.my_role === "owner" || p.my_role === "admin";
    if (!d.volumes.length) body.append(el("div", "muted small", "No volumes. Your plan allows " + d.limit.volumes + " volume(s), " + d.limit.total_mb + " MB per project."));
    d.volumes.forEach((v) => {
      const row = el("div", "row small", "<div style='flex:1'><b>" + esc(v.name) + "</b> at <code>" + esc(v.mount_path) + "</code><div class='muted'>" + v.size_mb + " MB · " + esc(v.status) +
        (v.used_bytes != null ? " · " + fmtBytes(v.used_bytes) + " used (measured " + esc(timeAgo(v.measured_at)) + ")" : " · not measured yet") + (v.protected ? " · protected" : "") + "</div></div>");
      const base = "/api/projects/" + p.slug + "/volumes/" + v.id;
      if (canEdit && v.status !== "deleting") row.append(K.btn(v.status === "active" ? "Detach" : "Attach", { cls: "sm ghost", onClick: async () => { const r = await Api.patch(base, { status: v.status === "active" ? "detached" : "active" }); toast(r.note); K.render(); } }));
      if (admin && v.status !== "deleting") {
        row.append(K.btn(v.protected ? "Unprotect" : "Protect", { cls: "sm ghost", onClick: async () => { await Api.patch(base, { protected: !v.protected }); K.render(); } }));
        if (!v.protected) row.append(K.btn("Delete", { cls: "sm danger-ghost", onClick: () => { const b = el("div"); const f = inputField("Type " + v.name + " to delete its data", ""); b.append(f.field);
          confirmModal({ title: "Delete volume " + v.name + "?", body: b, danger: true, confirmLabel: "Delete data", onConfirm: async () => { await Api.del(base, { confirm: f.input.value.trim() }); K.render(); } }); } }));
      }
      body.append(row);
    });
    if (canEdit) {
      const f = el("div", "row"); const n = el("input", "input mono"); n.placeholder = "data"; const m = el("input", "input mono"); m.placeholder = "/data"; const s = el("input", "input"); s.type = "number"; s.value = "256"; s.style.maxWidth = "100px";
      f.append(n, m, s, K.btn("Add volume", { cls: "sm", icon: "plus", onClick: async () => { try { const r = await Api.post("/api/projects/" + p.slug + "/volumes", { name: n.value.trim(), mount_path: m.value.trim(), size_mb: Number(s.value) }); toast(r.note); K.render(); } catch (e) { toast(e.message, "error"); } } }));
      body.append(f, el("div", "muted small", "Mount paths under /data, /srv, /var/lib, /app, /home, /uploads or /storage. Size is a measured quota; you are alerted above it."));
    }
    return card;
  }
  // People & access (kova.teams): direct project members, invitations and the project's team.
  async function peopleCard(p) {
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>People & access</h3><p>Share this project. Viewers read; developers deploy and change settings; admins also share and delete. Billing and limits stay with the owner.</p></div>"));
    const body = el("div", "card-pad stack"); card.append(body);
    let m;
    try { m = await Api.get("/api/projects/" + p.slug + "/members"); } catch (e) { body.append(el("div", "muted", esc(e.message))); return card; }
    const canManage = m.my_role === "owner" || m.my_role === "admin";
    const roleSel = (cur) => { const s = el("select", "select"); ["viewer", "developer"].concat(m.my_role === "owner" ? ["admin"] : []).forEach((r) => { const o = el("option"); o.value = r; o.textContent = cap(r); o.selected = r === cur; s.append(o); }); return s; };
    if (m.owner) body.append(el("div", "row", "<div style='flex:1'><b>" + esc(m.owner.name) + "</b> <span class='muted small'>" + esc(m.owner.email) + "</span></div><span class='badge accent'>Owner</span>"));
    m.members.forEach((u) => {
      const row = el("div", "row"); const who = el("div", "", "<b>" + esc(u.name) + "</b> <span class='muted small'>" + esc(u.email) + "</span>"); who.style.flex = "1"; row.append(who);
      if (canManage && u.id !== State.user.id && (u.role !== "admin" || m.my_role === "owner")) {
        const s = roleSel(u.role); s.onchange = async () => { try { await Api.patch("/api/projects/" + p.slug + "/members/" + u.id, { role: s.value }); toast("Role changed"); } catch (e) { toast(e.message, "error"); } };
        row.append(s);
        row.append(K.btn("Remove", { cls: "sm danger-ghost", onClick: () => confirmModal({ title: "Remove " + u.name + "?", desc: "Their access ends immediately.", confirmLabel: "Remove", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/members/" + u.id); toast("Removed"); K.render(); } }) }));
      } else {
        row.append(el("span", "badge", esc(cap(u.role))));
        if (u.id === State.user.id) row.append(K.btn("Leave", { cls: "sm danger-ghost", onClick: () => confirmModal({ title: "Leave this project?", desc: "You lose access immediately.", confirmLabel: "Leave", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/members/" + u.id); go("#/projects"); } }) }));
      }
      body.append(row);
    });
    if (m.team) body.append(el("div", "muted small", "Also shared with everyone in the team <b>" + esc(m.team.name) + "</b> (by their team role)."));
    m.invitations.forEach((i) => {
      const row = el("div", "row", "<div style='flex:1'>" + esc(i.email) + " <span class='muted small'>invited as " + esc(i.role) + " · expires " + esc(i.expires_at.slice(0, 10)) + "</span></div>");
      row.append(K.btn("Revoke", { cls: "sm ghost", onClick: async () => { await Api.del("/api/projects/" + p.slug + "/invites/" + i.id); K.render(); } }));
      body.append(row);
    });
    if (canManage) {
      const f = el("div", "row"); const email = el("input", "input"); email.type = "email"; email.placeholder = "name@example.com"; email.style.flex = "1";
      const r = roleSel("developer");
      f.append(email, r, K.btn("Invite", { cls: "accent sm", icon: "plus", onClick: async () => {
        try { const res = await Api.post("/api/projects/" + p.slug + "/members", { email: email.value.trim(), role: r.value });
          showSecret("Invitation created", "Send this link if the email does not arrive. Only " + res.invitation.email + " can accept it, within " + res.invitation.expires_in_days + " days.", res.invitation.link); }
        catch (e) { toast(e.message, "error"); } } }));
      body.append(f, el("div", "muted small", "Your plan allows " + m.member_limit + " people besides the owner."));
    }
    if (m.my_role === "owner") {
      let teams = [];
      try { teams = (await Api.get("/api/teams")).teams.filter((t) => t.my_role === "owner" || t.my_role === "admin"); } catch (_e) { /* none */ }
      const tf = el("div", "row"); tf.append(el("span", "", "Team"));
      const ts = el("select", "select"); ts.innerHTML = "<option value=''>No team</option>" + teams.map((t) => "<option value='" + t.id + "'" + (m.team && m.team.id === t.id ? " selected" : "") + ">" + esc(t.name) + "</option>").join("");
      ts.onchange = async () => { try { await Api.post("/api/projects/" + p.slug + "/team", { team_id: ts.value ? Number(ts.value) : null }); toast("Saved"); K.render(); } catch (e) { toast(e.message, "error"); } };
      const link = el("a", "link small", "Manage teams"); link.href = "#/settings?s=teams";
      tf.append(ts, link);
      body.append(tf);
    }
    return card;
  }

  // Monitoring (kova.monitor): measured uptime, latency, traffic, container metrics and alerts. No estimates.
  async function monitoringCard(p) {
    const card = el("div", "card setting");
    const head = el("div", "card-head", "<div><h3>Monitoring</h3><p>Uptime checks, response times, traffic and resource use of the live deployment, as measured by Codeskys. <a href='/status' target='_blank' rel='noopener'>Platform status</a></p></div><div class='actions'></div>");
    card.append(head);
    const body = el("div", "card-pad");
    card.append(body);
    const sel = el("select", "input"); sel.style.maxWidth = "120px";
    [["1h", "1 hour"], ["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"], ["90d", "90 days"]].forEach(([v, t]) => { const o = el("option"); o.value = v; o.textContent = t; sel.append(o); });
    sel.value = "24h";
    $(".actions", head).append(sel);
    const spark = (vals, color) => {
      if (vals.length < 2) return "";
      const max = Math.max(...vals, 1), w = 240, h = 36;
      const pts = vals.map((v, i) => (i * w / (vals.length - 1)).toFixed(1) + "," + (h - (v / max) * h).toFixed(1)).join(" ");
      return "<svg viewBox='0 0 " + w + " " + h + "' width='" + w + "' height='" + h + "' aria-hidden='true'><polyline fill='none' stroke='" + color + "' stroke-width='1.5' points='" + pts + "'/></svg>";
    };
    async function load() {
      body.innerHTML = "<div class='muted small'>Loading…</div>";
      let m;
      try { m = await Api.get("/api/projects/" + p.slug + "/monitoring?range=" + sel.value); } catch (e) { body.innerHTML = "<div class='muted'>" + esc(e.message) + "</div>"; return; }
      const u = m.uptime, t = m.traffic, ms = m.metrics.series, last = ms[ms.length - 1];
      const rows = [];
      rows.push("<div><b>Uptime</b> " + (u.percent == null ? "<span class='muted'>no checks yet (every " + Math.round(m.interval_s / 60) + " min)</span>" :
        u.percent + " % of " + u.checks + " checks" + (u.p50_ms != null ? " · median " + u.p50_ms + " ms, p95 " + u.p95_ms + " ms" : "")) + "</div>" +
        spark(u.series.filter((c) => c.latency_ms != null).map((c) => c.latency_ms), "var(--accent, #4b7bec)"));
      rows.push("<div><b>Traffic</b> " + (t.requests ? t.requests.toLocaleString() + " requests · " + fmtBytes(t.bytes_out) + " sent · " + t.errors_4xx + " 4xx · " + t.errors_5xx + " 5xx" :
        "<span class='muted'>counted for uploaded sites and HTTP functions served by Codeskys</span>") + "</div>" + spark(t.series.map((x) => x.requests), "#2fa36b"));
      rows.push("<div><b>Resources</b> " + (last ? last.cpu_pct + " % CPU · " + fmtBytes(last.mem_bytes) + (last.mem_limit ? " of " + fmtBytes(last.mem_limit) : "") + " memory · network " + fmtBytes(last.net_rx) + " in / " + fmtBytes(last.net_tx) + " out" :
        "<span class='muted'>no container metrics — the host metrics collector is not running for this server</span>") + "</div>" + (ms.length ? spark(ms.map((x) => x.cpu_pct), "#e0a100") : ""));
      rows.push("<div><b>Builds</b> " + m.builds.count + " in this period" + (m.builds.count ? " · " + m.builds.failed + " failed" + (m.builds.avg_ms != null ? " · average " + Math.round(m.builds.avg_ms / 1000) + " s" : "") : "") + "</div>");
      m.certificates.forEach((c) => rows.push("<div><b>Certificate</b> <code>" + esc(c.hostname) + "</code> " + (c.expires_at ? "expires " + esc(c.expires_at.slice(0, 10)) : "<span class='muted'>" + esc(c.error || "not checked") + "</span>") + "</div>"));
      const open = m.alerts.filter((a) => a.state === "open");
      rows.push("<div><b>Alerts</b> " + (open.length ? open.map((a) => esc(a.kind) + " (" + esc(a.detail) + ", since " + esc(timeAgo(a.opened_at)) + ")").join(" · ") : "<span class='muted'>none open</span>") + "</div>");
      body.innerHTML = rows.map((r) => "<div style='margin-bottom:10px'>" + r + "</div>").join("");
    }
    sel.onchange = load;
    await load();
    return card;
  }

  // Managed databases (kova.dbservice): real databases on the platform's shared servers.
  async function databasesCard(p) {
    const card = el("div", "card setting");
    const head = el("div", "card-head", "<div><h3>Databases</h3><p>A managed PostgreSQL, PostgreSQL + pgvector, MySQL, MariaDB, Redis or MongoDB database for this project. Its connection URL is added to your environment variables.</p></div><div class='actions'></div>");
    card.append(head);
    const list = el("div");
    card.append(list);
    let data;
    try { data = await Api.get("/api/projects/" + p.slug + "/databases"); } catch (e) { list.append(el("div", "card-pad muted", esc(e.message))); return card; }
    const engines = data.engines || {};
    const anyAvailable = Object.values(engines).some((e) => e.available);
    if (anyAvailable) $(".actions", head).append(K.btn("Add database", { cls: "sm", icon: "plus", onClick: add }));
    else list.append(el("div", "card-pad muted small", "Managed databases are not available on this server yet."));
    if (anyAvailable && !data.databases.length) list.append(el("div", "card-pad muted small", "No databases yet."));
    const STATUS = { active: "", read_only: " · <b>read-only (over storage quota)</b>", suspended: " · <b>suspended (far over storage quota)</b>" };
    data.databases.forEach((d) => {
      const row = el("div", "row"); row.style.cssText = "padding:12px 20px;border-top:1px solid var(--line);gap:10px";
      const used = d.size_bytes == null ? "size not measured yet" : fmtBytes(d.size_bytes) + " of " + d.quota_mb + " MB";
      row.innerHTML = "<div style='flex:1;min-width:0'><b class='mono ellipsis'>" + esc(d.database) + "</b><div class='muted small'>" + esc(d.label) +
        " · " + esc(used) + " · <code>" + esc(d.env_key) + "</code>" + (d.key_prefix ? " · key prefix <code>" + esc(d.key_prefix) + "</code>" : "") + (STATUS[d.status] || "") + "</div></div>";
      row.append(K.btn("Usage", { cls: "sm ghost", onClick: async () => { try { await Api.post("/api/projects/" + p.slug + "/databases/" + d.id + "/usage"); K.render(); } catch (e) { toast(e.message, "error"); } } }));
      row.append(K.btn("New password", { cls: "sm ghost", onClick: () => confirmModal({ title: "Create a new password?", desc: "The old password stops working at once. " + d.env_key + " is updated; redeploy so the app uses it.", confirmLabel: "Create new password", onConfirm: async () => {
        const r = await Api.post("/api/projects/" + p.slug + "/databases/" + d.id + "/rotate");
        showSecret("New connection URL", "Copy it now — Codeskys won’t show it again.", r.connection_url);
      } }) }));
      const del = el("button", "btn sm danger-ghost", svg("trash", "sm")); del.title = "Delete database";
      del.onclick = () => {
        const b = el("div");
        b.append(el("p", "muted", "All data in <b>" + esc(d.database) + "</b> is deleted and cannot be recovered. Type its name to confirm."));
        const inp = el("input", "input mono"); inp.placeholder = d.database; b.append(inp);
        const go1 = el("button", "btn danger", "Delete database");
        go1.onclick = async () => {
          spin(go1, "Deleting…");
          try { await Api.del("/api/projects/" + p.slug + "/databases/" + d.id, { confirm: inp.value.trim() }); K.closeLayer(); toast("Database deleted"); K.render(); }
          catch (e) { toast(e.message, "error"); unspin(go1); }
        };
        openModal({ title: "Delete this database?", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), go1] });
      };
      row.append(del); list.append(row);
    });
    function add() {
      const b = el("div");
      const ef = el("div", "field"); ef.innerHTML = "<label>Database</label>";
      const sel = el("select", "input");
      Object.entries(engines).forEach(([id, e]) => { const o = el("option"); o.value = id; o.textContent = e.label + (e.available ? "" : " — " + e.reason); o.disabled = !e.available; sel.append(o); });
      const first = Object.entries(engines).find(([, e]) => e.available); if (first) sel.value = first[0];
      ef.append(sel);
      const kf = el("div", "field"); kf.innerHTML = "<label>Environment variable</label>";
      const ki = el("input", "input mono"); kf.append(ki);
      const DEFAULT_ENV = { redis: "REDIS_URL", mongodb: "MONGODB_URI" };
      const suggest = () => { const k = DEFAULT_ENV[sel.value] || "DATABASE_URL"; ki.placeholder = k; ki.value = data.databases.some((d) => d.env_key === k) ? "" : k; };
      sel.onchange = suggest; suggest();
      b.append(ef, kf);
      const save = el("button", "btn accent", "Create database");
      save.onclick = async () => {
        spin(save, "Creating…");
        try {
          const r = await Api.post("/api/projects/" + p.slug + "/databases", { engine: sel.value, env_key: ki.value.trim() || "DATABASE_URL" });
          K.closeLayer(); showSecret("Database created", "Copy the connection URL now — Codeskys won’t show it again. It is saved in " + esc(r.database.env_key) + "; redeploy so your app uses it.", r.connection_url); K.render();
        } catch (e) { toast(e.message, "error"); unspin(save); }
      };
      openModal({ title: "Add a managed database", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
    }
    return card;
  }

  // Signed outgoing webhooks: deployment events POSTed to the student's own HTTPS endpoint.
  async function outgoingHooksCard(p) {
    const card = el("div", "card setting");
    const head = el("div", "card-head", "<div><h3>Outgoing webhooks</h3><p>Codeskys POSTs a signed JSON event to your URL when a deployment starts, succeeds, fails or expires.</p></div><div class='actions'></div>");
    card.append(head);
    const list = el("div");
    card.append(list);
    let data;
    try { data = await Api.get("/api/projects/" + p.slug + "/webhooks"); } catch (e) { list.append(el("div", "card-pad muted", esc(e.message))); return card; }
    $(".actions", head).append(K.btn("Add webhook", { cls: "sm", icon: "plus", onClick: add }));
    if (!data.webhooks.length) list.append(el("div", "card-pad muted small", "No webhooks yet."));
    data.webhooks.forEach((h) => {
      const row = el("div", "row"); row.style.cssText = "padding:12px 20px;border-top:1px solid var(--line);gap:10px";
      row.innerHTML = "<div style='flex:1;min-width:0'><b class='mono ellipsis'>" + esc(h.url) + "</b><div class='muted small'>" + esc(h.events.join(", ")) +
        " · " + (h.last_status ? "last delivery: " + esc(h.last_status) + " " + timeAgo(h.last_delivery_at) : "never delivered") + (h.is_active ? "" : " · <b>paused</b>") + "</div></div>";
      row.append(K.btn("Test", { cls: "sm ghost", onClick: async () => { try { await Api.post("/api/projects/" + p.slug + "/webhooks/" + h.id + "/test"); toast("Test event queued"); } catch (e) { toast(e.message, "error"); } } }));
      row.append(K.btn("History", { cls: "sm ghost", onClick: () => history(h) }));
      row.append(K.btn(h.is_active ? "Pause" : "Resume", { cls: "sm ghost", onClick: async () => { await Api.patch("/api/projects/" + p.slug + "/webhooks/" + h.id, { is_active: !h.is_active }); K.render(); } }));
      const del = el("button", "btn sm danger-ghost", svg("trash", "sm"));
      del.onclick = () => confirmModal({ title: "Delete this webhook?", confirmLabel: "Delete", danger: true, onConfirm: async () => { await Api.del("/api/projects/" + p.slug + "/webhooks/" + h.id); toast("Webhook deleted"); K.render(); } });
      row.append(del); list.append(row);
    });
    card.append(el("div", "card-foot", "<span class='muted small'>Verify <code>X-Codeskys-Signature</code> = <code>sha256=HMAC(secret, timestamp + \".\" + body)</code> using <code>X-Codeskys-Timestamp</code>.</span>"));
    async function history(h) {
      const r = await Api.get("/api/projects/" + p.slug + "/webhooks/" + h.id + "/deliveries");
      const b = el("div");
      if (!r.deliveries.length) b.append(el("div", "muted", "No deliveries yet."));
      r.deliveries.forEach((x) => b.append(el("div", "row small", "<span class='badge " + (x.status === "delivered" ? "live" : x.status === "failed" ? "bad" : "warn") + "'>" + esc(x.status) +
        "</span><b>" + esc(x.event) + "</b><span class='muted'>" + timeAgo(x.created_at) + " · " + x.attempts + " attempt(s)" + (x.response_code ? " · HTTP " + x.response_code : "") + (x.error ? " · " + esc(x.error) : "") + "</span>")));
      openModal({ title: "Recent deliveries", body: b, foot: [K.btn("Close", { cls: "ghost", onClick: K.closeLayer })] });
    }
    function add() {
      const b = el("div");
      const uf = el("div", "field"); uf.innerHTML = "<label>Endpoint URL</label>"; const ui = el("input", "input mono"); ui.placeholder = "https://example.com/codeskys-hook"; uf.append(ui);
      const ef = el("div", "field"); ef.innerHTML = "<label>Events</label>";
      const boxes = data.events.map((ev) => { const l = el("label", "check"); l.innerHTML = "<input type='checkbox' checked value='" + esc(ev) + "'><div><b>" + esc(ev) + "</b></div>"; ef.append(l); return l.querySelector("input"); });
      b.append(uf, ef);
      const save = el("button", "btn accent", "Add webhook");
      save.onclick = async () => {
        spin(save, "Saving…");
        try {
          const r = await Api.post("/api/projects/" + p.slug + "/webhooks", { url: ui.value.trim(), events: boxes.filter((x) => x.checked).map((x) => x.value) });
          K.closeLayer(); showSecret("Webhook added", "Copy the signing secret now — Codeskys won’t show it again.", r.secret); K.render();
        } catch (e) { toast(e.message, "error"); unspin(save); }
      };
      openModal({ title: "Add outgoing webhook", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
    }
    return card;
  }

  function settingCard(title, desc) {
    const card = el("div", "card setting");
    card.append(el("div", "card-head", "<div><h3>" + esc(title) + "</h3>" + (desc ? "<p>" + esc(desc) + "</p>" : "") + "</div>"));
    const bd = el("div", "card-pad"); card.append(bd);
    const foot = el("div", "card-foot"); const actions = el("div", "actions"); foot.append(el("span", "muted small", ""), actions); 
    function save(fn) { const b = el("button", "btn accent", "Save changes"); b.onclick = async () => { spin(b, "Saving…"); try { await fn(); toast("Saved"); unspin(b); } catch (e) { toast(e.message, "error"); unspin(b); } }; actions.append(b); card.append(foot); }
    return { card, body: bd, save };
  }
  function inputField(label, val, placeholder) { const field = el("div", "field"); field.innerHTML = "<label>" + esc(label) + "</label>"; const input = el("input", "input mono"); input.value = val || ""; if (placeholder) input.placeholder = placeholder; field.append(input); return { field, input }; }
  function toggleRow(title, desc, on) { const row = el("div", "row"); row.style.padding = "8px 0"; row.innerHTML = "<div style='flex:1'><b>" + esc(title) + "</b><div class='muted small'>" + esc(desc) + "</div></div>"; const lab = el("label", "switch"); const input = el("input"); input.type = "checkbox"; input.checked = !!on; lab.append(input, el("span")); row.append(lab); return { row, input }; }
  function copyBox(text) { const box = el("div", "copy"); box.append(el("span", "", esc(text))); const b = el("button", "", svg("copy", "sm")); b.onclick = () => navigator.clipboard.writeText(text).then(() => toast("Copied")); box.append(b); return box; }

  // ---------------------------------------------------------------- LEARNING (kova.institutions)
  // Students: assignments of their cohorts and verified submissions. Staff: cohorts, CSV onboarding,
  // assignments, submissions, reviews and reports. Shown only to people who are in a cohort or on staff.
  K.route("learning", async (_a, params) => {
    K.setNav("learning"); skeletonPage();
    const [mine, inst] = await Promise.all([Api.get("/api/my/assignments"), Api.get("/api/institutions")]);
    K.setNav("learning");
    K.setCrumbs([{ label: "Learning" }]);
    const head = K.pageHead("Learning", "Assignments, submissions and cohorts.");
    const body = el("div", "stack");
    setView(view(head, body));
    if (mine.assignments.length) {
      const projects = (await Api.get("/api/projects")).projects.filter((x) => !x.shared);
      const card = el("div", "card");
      card.append(el("div", "card-head", "<div><h3>My assignments</h3><p>Submit one of your live projects. Codeskys checks it automatically and your reviewers see it read-only.</p></div>"));
      mine.assignments.forEach((a) => {
        const row = el("div", "card-pad"); row.style.borderTop = "1px solid var(--line)";
        const s = a.submission;
        row.innerHTML = "<b>" + esc(a.title) + "</b> <span class='muted small'>" + esc(a.institution) + " · " + esc(a.cohort) + (a.due_at ? " · due " + esc(dateTime(a.due_at)) : "") + "</span>" +
          (a.description ? "<p class='small'>" + esc(a.description) + "</p>" : "") +
          (a.starter_repo_url ? "<div class='small'>Starter: <a class='link' href='#/new?repo=" + encodeURIComponent(a.starter_repo_url) + "'>" + esc(a.starter_repo_url) + "</a></div>" : "") +
          (s ? "<div class='small' style='margin-top:6px'>Submitted <b>" + esc(s.project_slug) + "</b> · <span class='badge " + (s.status === "verified" ? "ok" : "bad") + "'>" + esc(s.status) + "</span>" + (s.late ? " <span class='badge warn'>late</span>" : "") +
            (s.review ? " · review: <b>" + esc(s.review.state.replace("_", " ")) + "</b>" + (s.review.grade ? " (" + esc(s.review.grade) + ")" : "") + (s.review.note ? " — " + esc(s.review.note) : "") : "") + "</div>" +
            "<ul class='small muted'>" + Object.entries(s.verification.checks).map(([k, c]) => "<li>" + (c.ok ? "✓" : "✗") + " " + esc(k.replace("_", " ")) + (c.required ? "" : " (info)") + ": " + esc(c.detail || "") + "</li>").join("") + "</ul>" : "");
        if (!s || !s.review || s.review.state !== "approved") {
          const f = el("div", "row"); const sel = el("select", "select");
          sel.innerHTML = projects.map((x) => "<option value='" + esc(x.slug) + "'>" + esc(x.name) + "</option>").join("") || "<option value=''>No projects yet</option>";
          f.append(sel, K.btn(s ? "Submit again" : "Submit", { cls: "accent sm", onClick: async () => {
            try { const r = await Api.post("/api/assignments/" + a.id + "/submit", { project: sel.value }); toast(r.submission.status === "verified" ? "Submitted and verified" : "Submitted — some checks failed", r.submission.status === "verified" ? undefined : "error"); K.render(); }
            catch (e) { toast(e.message, "error"); } } }));
          row.append(f);
        }
        card.append(row);
      });
      body.append(card);
    }
    for (const i of inst.institutions) {
      const d = await Api.get("/api/institutions/" + i.id);
      const card = el("div", "card");
      const h = el("div", "card-head", "<div><h3>" + esc(i.name) + "</h3><p>You are " + esc(i.my_role) + " · " + d.staff.length + " staff · " + d.cohorts.length + " cohorts</p></div><div class='actions'></div>");
      card.append(h);
      if (i.my_role === "admin") $(".actions", h).append(K.btn("New cohort", { cls: "sm accent", icon: "plus", onClick: () => {
        const b = el("div"); const n = inputField("Name", "", "Batch 2026"); const st = inputField("Starts (YYYY-MM-DD)", ""); const en = inputField("Ends (YYYY-MM-DD)", "");
        b.append(n.field, st.field, en.field);
        confirmModal({ title: "New cohort", body: b, confirmLabel: "Create", onConfirm: async () => { await Api.post("/api/institutions/" + i.id + "/cohorts", { name: n.input.value, starts_at: st.input.value, ends_at: en.input.value }); K.render(); } });
      } }), K.btn("Add staff", { cls: "sm ghost", icon: "plus", onClick: () => {
        const b = el("div"); const em = inputField("Email of an existing account", ""); const r = el("select", "select"); r.innerHTML = "<option>reviewer</option><option>mentor</option><option>admin</option>"; b.append(em.field, r);
        confirmModal({ title: "Add staff", body: b, confirmLabel: "Add", onConfirm: async () => { await Api.post("/api/institutions/" + i.id + "/staff", { email: em.input.value.trim(), role: r.value }); K.render(); } });
      } }));
      const pad = el("div", "card-pad stack"); card.append(pad);
      pad.append(el("div", "muted small", "Staff: " + d.staff.map((s) => esc(s.name) + " (" + esc(s.role) + ")").join(", ")));
      for (const c of d.cohorts) {
        const box = el("div", "card card-pad");
        box.append(el("div", "row", "<div style='flex:1'><b>" + esc(c.name) + "</b> <span class='muted small'>" + c.students + " students · " + c.assignments + " assignments" + (c.plan ? " · plan " + esc(c.plan) + " until " + esc((c.ends_at || "").slice(0, 10)) : "") + "</span></div>"));
        const acts = el("div", "row");
        const rep = el("a", "btn sm ghost", "Report (CSV)"); rep.href = "/api/cohorts/" + c.id + "/report.csv"; acts.append(rep);
        if (i.my_role === "admin") acts.append(K.btn("Import students (CSV)", { cls: "sm ghost", icon: "upload", onClick: () => {
          const b = el("div"); b.append(el("p", "muted small", "A header row with an <code>email</code> column and optionally <code>name</code>. New accounts get a temporary password, shown once. Up to 1,000 rows per file."));
          const ta = el("textarea", "input mono"); ta.rows = 8; ta.placeholder = "name,email\nAsha Rao,asha@example.edu"; b.append(ta);
          const file = el("input"); file.type = "file"; file.accept = ".csv,text/csv"; file.onchange = async () => { ta.value = await file.files[0].text(); }; b.append(file);
          confirmModal({ title: "Import students into " + c.name, body: b, confirmLabel: "Import", onConfirm: async () => {
            const r = await Api.post("/api/cohorts/" + c.id + "/students/import", { csv: ta.value });
            toast(r.added + " added, " + r.created.length + " new accounts, " + r.skipped.length + " skipped");
            // confirmModal closes the top layer after this resolves: open the passwords once it has.
            const creds = r.created.map((x) => x.email + "," + x.temporary_password).join("\n");
            if (r.created.length) setTimeout(() => showSecret("New accounts", "Share each temporary password with its student. They are not shown again.", creds), 0);
            else K.render();
          } });
        } }));
        if (i.my_role === "admin" || i.my_role === "mentor") acts.append(K.btn("New assignment", { cls: "sm ghost", icon: "plus", onClick: () => {
          const b = el("div"); const t = inputField("Title", ""); const ds = inputField("Description", ""); const sr = inputField("Starter repository (https://…)", ""); const du = inputField("Due (YYYY-MM-DD or with time)", "");
          const g = mkCheck("Require a Git repository and commit", false);
          b.append(t.field, ds.field, sr.field, du.field, g.wrap);
          confirmModal({ title: "New assignment", body: b, confirmLabel: "Create", onConfirm: async () => { await Api.post("/api/cohorts/" + c.id + "/assignments", { title: t.input.value, description: ds.input.value, starter_repo_url: sr.input.value.trim(), due_at: du.input.value, require_git: g.input.checked }); K.render(); } });
        } }));
        box.append(acts);
        const cd = await Api.get("/api/cohorts/" + c.id);
        cd.assignments.forEach((a) => {
          const r = el("div", "row small", "<div style='flex:1'>" + esc(a.title) + " <span class='muted'>" + a.submitted + " submitted" + (a.due_at ? " · due " + esc(a.due_at.slice(0, 10)) : "") + "</span></div>");
          r.append(K.btn("Submissions", { cls: "sm ghost", onClick: () => go("#/learning/assignments/" + a.id) }));
          box.append(r);
        });
        pad.append(box);
      }
      body.append(card);
    }
    if (!mine.assignments.length && !inst.institutions.length) body.append(emptyState("info", "Nothing here yet", "When your institution adds you to a cohort, its assignments appear here."));
  });
  K.route("learning/assignments/:id", async (a) => {
    K.setNav("learning"); skeletonPage();
    const d = await Api.get("/api/assignments/" + a.id + "/submissions");
    K.setNav("learning");
    K.setCrumbs([{ label: "Learning", href: "#/learning" }, { label: d.assignment.title }]);
    const actions = d.my_role === "reviewer" ? [] : [K.btn("Re-check all", { cls: "ghost", icon: "refresh", onClick: async () => { const r = await Api.post("/api/assignments/" + a.id + "/reverify"); toast(r.rechecked + " re-checked"); K.render(); } })];
    const head = K.pageHead(d.assignment.title, d.submissions.length + " submissions", actions);
    const card = el("div", "card");
    if (!d.submissions.length) card.append(el("div", "card-pad muted", "No submissions yet."));
    d.submissions.forEach((s) => {
      const row = el("div", "card-pad"); row.style.borderTop = "1px solid var(--line)";
      row.innerHTML = "<b>" + esc(s.student.name) + "</b> <span class='muted small'>" + esc(s.student.email) + " · " + esc(dateTime(s.submitted_at)) + "</span> <span class='badge " + (s.status === "verified" ? "ok" : "bad") + "'>" + esc(s.status) + "</span>" + (s.late ? " <span class='badge warn'>late</span>" : "") +
        "<div class='small'>Project <a class='link' href='#/projects/" + esc(s.project.slug) + "'>" + esc(s.project.name) + "</a>" + (s.live_url ? " · <a class='link' target='_blank' rel='noopener' href='" + esc(s.live_url) + "'>live</a>" : "") + (s.commit_sha ? " · commit <code>" + esc(s.commit_sha.slice(0, 7)) + "</code>" : "") + "</div>" +
        "<ul class='small muted'>" + Object.entries(s.verification.checks).map(([k, c]) => "<li>" + (c.ok ? "✓" : "✗") + " " + esc(k.replace("_", " ")) + ": " + esc(c.detail || "") + "</li>").join("") + "</ul>" +
        (s.review ? "<div class='small'>Review: <b>" + esc(s.review.state.replace("_", " ")) + "</b>" + (s.review.grade ? " · " + esc(s.review.grade) : "") + (s.review.note ? " — " + esc(s.review.note) : "") + "</div>" : "");
      const f = el("div", "row"); const st = el("select", "select"); st.innerHTML = "<option value='approved'>Approve</option><option value='changes_requested'>Request changes</option>";
      const gr = el("input", "input"); gr.placeholder = "Grade"; gr.style.maxWidth = "90px"; const nt = el("input", "input"); nt.placeholder = "Note to the student"; nt.style.flex = "1";
      f.append(st, gr, nt, K.btn("Save review", { cls: "sm accent", onClick: async () => { try { await Api.post("/api/submissions/" + s.id + "/review", { state: st.value, grade: gr.value, note: nt.value }); toast("Saved"); K.render(); } catch (e) { toast(e.message, "error"); } } }));
      row.append(f); card.append(row);
    });
    setView(view(head, card));
  });

  // ---------------------------------------------------------------- PIPELINES (kova.pipelines)
  // ---------------------------------------------------------------- GLOBAL DEPLOYMENTS
  K.route("deployments", async (_a, params) => {
    K.setNav("deployments"); skeletonPage();
    const status = params.status || "";
    const d = await Api.get("/api/deployments" + (status ? "?status=" + status : ""));
    State.buildingCount = d.deployments.filter((x) => x.status === "building" || x.status === "queued").length;
    K.setNav("deployments");
    K.setCrumbs([{ label: "Deployments" }]);
    const head = K.pageHead("Deployments", "Every build across your workspace.");
    const seg = el("div", "seg");
    [["", "All"], ["building", "Building"], ["ready", "Ready"], ["failed", "Failed"]].forEach(([k, l]) => { const b = el("button", k === status ? "on" : "", l); b.onclick = () => go("#/deployments" + (k ? "?status=" + k : "")); seg.append(b); });
    const toolbar = el("div", "toolbar"); toolbar.append(seg);
    const card = el("div", "card");
    if (!d.deployments.length) card.append(emptyState("deployments", "No deployments", status ? "No deployments with this status." : "Deploy a project to see builds here.", K.btn("New project", { cls: "accent", icon: "plus", href: "#/new" })));
    else d.deployments.forEach((dep) => {
      const row = el("div", "dep-row" + (dep.is_latest ? "" : " history"));
      if (!dep.is_latest) row.title = "Older deployments are kept as history. Open the project's latest deployment to make changes.";
      row.innerHTML = "<div><div class='row'><b class='ellipsis'>" + esc(dep.project_name) + "</b>" + (dep.is_latest ? "<span class='badge accent'>Latest</span>" : "") + "</div><div class='meta'>#" + dep.number + " · " + esc(dep.trigger) + (dep.is_current ? " · <span style='color:var(--live)'>production</span>" : "") + (dep.expires_at ? " · " + (dep.status === "expired" ? "expired " : "expires ") + shortDate(dep.expires_at) : "") + "</div></div>" +
        "<div>" + statusChip(dep.status) + "</div>" +
        "<div class='commit'><span class='sha'>" + esc((dep.commit_sha || "").slice(0, 7)) + "</span><span class='msg'>" + esc(dep.commit_message || dep.branch) + "</span></div>" +
        "<div class='meta'><div class='branch'>" + svg("branch", "sm") + esc(dep.branch) + "</div><div>" + timeAgo(dep.created_at) + "</div></div><div>" + (dep.is_latest ? svg("chevron", "sm") : "") + "</div>";
      if (dep.is_latest) row.onclick = () => go("#/projects/" + dep.project_slug + "/deployments/" + dep.id);
      card.append(row);
    });
    setView(view(head, toolbar, card));
  });

  // ---------------------------------------------------------------- ANALYTICS
  K.route("analytics", async (_a, params) => {
    K.setNav("analytics"); skeletonPage();
    const days = params.days || "30";
    const d = await Api.get("/api/analytics?days=" + days);
    K.setNav("analytics");
    K.setCrumbs([{ label: "Analytics" }]);
    const seg = el("div", "seg");
    [["7", "7d"], ["30", "30d"], ["90", "90d"]].forEach(([k, l]) => { const b = el("button", k === days ? "on" : "", l); b.onclick = () => go("#/analytics?days=" + k); seg.append(b); });
    const head = K.pageHead("Analytics", "Deployment volume, success rate and build performance.", [seg]);

    const stats = el("div", "stats");
    stats.append(stat("deployments", "Deployments", String(d.total), "in " + d.days + " days"),
      stat("analytics", "Success rate", d.total ? Math.round((d.ready / d.total) * 100) + "%" : "—", d.ready + " succeeded"),
      stat("clock", "Median build", d.p50_ms ? duration(d.p50_ms) : "—", d.p95_ms ? "p95 " + duration(d.p95_ms) : ""),
      stat("bolt", "Build minutes", String(d.build_minutes), "compute used"));

    const grid = el("div", "layout-2");
    const left = el("div", "stack");
    const volCard = el("div", "card");
    volCard.append(el("div", "card-head", "<div><h3>Deployments over time</h3></div><div class='actions'><span class='legend'><span><i class='ok'></i>Ready</span><span><i class='bad'></i>Failed</span></span></div>"));
    const vp = el("div", "card-pad"); vp.innerHTML = bars(d.daily); volCard.append(vp); left.append(volCard);

    const projCard = el("div", "card");
    projCard.append(el("div", "card-head", "<div><h3>By project</h3></div>"));
    const pbody = el("div", "card-pad");
    if (!d.projects.length) pbody.innerHTML = "<p class='muted'>No data yet.</p>";
    else { const max = Math.max(...d.projects.map((p) => p.total)); d.projects.slice(0, 8).forEach((p) => { const h = el("div", "hbar"); h.innerHTML = "<span class='ellipsis'>" + esc(p.name) + "</span><div class='track'><div class='fill' style='width:" + Math.round((p.total / max) * 100) + "%'></div></div><span class='num'>" + p.total + "</span>"; pbody.append(h); }); }
    projCard.append(pbody); left.append(projCard);

    const right = el("div", "stack");
    const perfCard = el("div", "card");
    perfCard.append(el("div", "card-head", "<div><h3>Build duration</h3><p>Last " + d.durations.length + " successful builds</p></div>"));
    const perfBody = el("div", "card-pad");
    if (d.durations.length > 1) perfBody.innerHTML = lineChart(d.durations.map((x) => ({ v: x.ms })));
    else perfBody.innerHTML = "<p class='muted'>Not enough builds yet.</p>";
    perfCard.append(perfBody); right.append(perfCard);

    const fwCard = el("div", "card");
    fwCard.append(el("div", "card-head", "<div><h3>Frameworks</h3></div>"));
    const fwBody = el("div", "card-pad");
    if (d.frameworks.length) { const max = Math.max(...d.frameworks.map((f) => f.count)); d.frameworks.forEach((f) => { const h = el("div", "hbar"); h.innerHTML = "<span class='ellipsis'>" + esc(f.name) + "</span><div class='track'><div class='fill' style='width:" + Math.round((f.count / max) * 100) + "%'></div></div><span class='num'>" + f.count + "</span>"; fwBody.append(h); }); } else fwBody.innerHTML = "<p class='muted'>No data yet.</p>";
    fwCard.append(fwBody); right.append(fwCard);

    grid.append(left, right);
    setView(view(head, stats, grid));
  });

  // ---------------------------------------------------------------- ACTIVITY
  K.route("activity", async () => {
    K.setNav("activity"); skeletonPage();
    const d = await Api.get("/api/activity");
    K.setNav("activity");
    K.setCrumbs([{ label: "Activity" }]);
    const head = K.pageHead("Activity", "A log of everything happening across your workspace.");
    const card = el("div", "card");
    if (!d.activity.length) card.append(el("div", "card-pad muted", "No activity yet."));
    else { const ul = el("ul", "feed"); d.activity.forEach((x) => { const li = activityItem(x); if (x.project) { const b = li.querySelector(".txt"); b.append(el("div", "muted small", "in " + x.project)); } ul.append(li); }); card.append(ul); }
    setView(view(head, card));
  });

  // ---------------------------------------------------------------- TEAM (admin)
  K.route("team", async () => {
    K.setNav("team"); skeletonPage();
    const d = await Api.get("/api/admin/users");
    K.setNav("team");
    K.setCrumbs([{ label: "Team" }]);
    const head = K.pageHead("Team", d.users.length + " members in this workspace", [K.btn("Invite member", { cls: "accent", icon: "plus", onClick: () => addMember() })]);
    const card = el("div", "card");
    const table = el("table", "table");
    table.innerHTML = "<thead><tr><th>Member</th><th>Role</th><th>Plan</th><th>Projects</th><th>Last active</th><th></th></tr></thead>";
    const tb = el("tbody");
    d.users.forEach((u) => {
      const tr = el("tr");
      tr.innerHTML = "<td><div class='row'><span class='avatar sm'>" + esc(u.name[0] || "?") + "</span><div style='min-width:0'><b class='ellipsis'>" + esc(u.name) + "</b><div class='muted small ellipsis'>" + esc(u.email) + "</div></div></div></td>" +
        "<td><span class='badge " + (u.role === "admin" ? "accent" : "") + "'>" + cap(u.role) + "</span></td>" +
        "<td>" + planName(u.plan) + "</td><td>" + u.projects + "</td>" +
        "<td class='muted small'>" + (u.last_login_at ? timeAgo(u.last_login_at) : "never") + "</td>";
      const act = el("td"); act.style.textAlign = "right";
      if (!u.is_active) act.append(el("span", "badge bad", "Deactivated"));
      if (u.locked) act.append(el("span", "badge warn", "Locked"));
      const m = el("button", "btn sm ghost", svg("dots", "sm")); m.onclick = () => memberMenu(m, u); act.append(m);
      tr.append(act); tb.append(tr);
    });
    table.append(tb);
    const tw = el("div", "table-wrap"); tw.append(table); card.append(tw);
    setView(view(head, card));
  });
  function memberMenu(anchor, u) {
    const items = [{ head: u.name, sub: u.email }];
    items.push({ label: u.role === "admin" ? "Make member" : "Make admin", icon: "shield", action: () => patchUser(u.id, { role: u.role === "admin" ? "student" : "admin" }) });
    items.push({ label: "Change plan", icon: "billing", action: () => changePlan(u) });
    items.push({ label: "Plan limits & usage", icon: "bolt", action: () => editLimits(u) });
    items.push({ label: "Reset password", icon: "key", action: () => patchUser(u.id, { reset_password: true }, true) });
    if (u.locked) items.push({ label: "Unlock account", icon: "lock", action: () => patchUser(u.id, { unlock: true }) });
    items.push({ sep: true });
    items.push({ label: u.is_active ? "Deactivate" : "Reactivate", icon: u.is_active ? "pause" : "play", danger: u.is_active, action: () => patchUser(u.id, { is_active: !u.is_active }) });
    K.dropdown(anchor, items);
  }
  async function patchUser(id, payload, showTemp) {
    try { const r = await Api.patch("/api/admin/users/" + id, payload);
      if (showTemp && r.temporary_password) showSecret("Temporary password", "Share this with the member. It won’t be shown again.", r.temporary_password);
      else toast("Member updated");
      K.render(); }
    catch (e) { toast(e.message, "error"); }
  }
  // kova.entitlements: measured usage and per-person overrides (empty field = plan default).
  async function editLimits(u) {
    let d;
    try { d = await Api.get("/api/admin/users/" + u.id + "/limits"); } catch (e) { toast(e.message, "error"); return; }
    const b = el("div");
    b.append(el("p", "muted small", "Last " + d.window_days + " days: " + d.build_minutes + " build minutes · " + fmtBytes(d.bandwidth_bytes || 0) + " served · " + d.concurrent_builds + " building now."));
    const inputs = {};
    [["build_minutes", "Build minutes per 30 days"], ["concurrent", "Concurrent builds"], ["bandwidth_gb", "Bandwidth (GB) per 30 days"], ["team_members", "People per team / shared project"]].forEach(([k, label]) => {
      const f = inputField(label + " (plan: " + (d.limits[k] != null && d.overrides[k] == null ? d.limits[k] : "default") + ")", d.overrides[k] != null ? String(d.overrides[k]) : "");
      f.input.type = "number"; f.input.min = "0"; inputs[k] = f.input; b.append(f.field);
    });
    const note = inputField("Note (why)", ""); b.append(note.field);
    confirmModal({ title: "Plan limits for " + u.name, body: b, confirmLabel: "Save", onConfirm: async () => {
      const limits = {}; Object.entries(inputs).forEach(([k, i]) => { if (i.value !== "") limits[k] = Number(i.value); });
      await Api.put("/api/admin/users/" + u.id + "/limits", { limits, note: note.input.value }); toast("Limits saved");
    } });
  }
  function changePlan(u) {
    const b = el("div"); const f = el("div", "field"); f.innerHTML = "<label>Plan</label>";
    const s = el("select", "select"); s.innerHTML = [{id:"hobby",label:"Free"},{id:"pro",label:"Pro"},{id:"team",label:"Premium"}].map((p) => "<option value='" + p.id + "' " + (p.id === u.plan ? "selected" : "") + ">" + p.label + "</option>").join(""); f.append(s); b.append(f);
    confirmModal({ title: "Change plan for " + u.name, body: b, confirmLabel: "Update plan", onConfirm: async () => { await Api.patch("/api/admin/users/" + u.id, { plan: s.value }); toast("Plan updated"); K.render(); } });
  }
  function addMember() {
    const b = el("div");
    const nf = el("div", "field"); nf.innerHTML = "<label>Full name</label>"; const ni = el("input", "input"); nf.append(ni);
    const ef = el("div", "field"); ef.innerHTML = "<label>Email address</label>"; const ei = el("input", "input"); ei.type = "email"; ef.append(ei);
    const g = el("div", "grid-2");
    const rf = el("div", "field"); rf.innerHTML = "<label>Role</label>"; const rs = el("select", "select"); rs.innerHTML = "<option value='student'>Member</option><option value='admin'>Admin</option>"; rf.append(rs);
    const pf = el("div", "field"); pf.innerHTML = "<label>Plan</label>"; const ps = el("select", "select"); ps.innerHTML = "<option value='hobby'>Free</option><option value='pro'>Student (6 months)</option><option value='lifetime'>Lifetime</option><option value='team'>Premium</option>"; pf.append(ps);
    g.append(rf, pf);
    b.append(nf, ef, g);
    const co = el("div", "callout info"); co.innerHTML = svg("info") + "<div>Codeskys generates a temporary password you can share. The member can change it after signing in.</div>";
    b.append(co);
    const save = el("button", "btn accent", "Create member");
    save.onclick = async () => {
      spin(save, "Creating…");
      try { const r = await Api.post("/api/admin/users", { name: ni.value.trim(), email: ei.value.trim(), role: rs.value, plan: ps.value });
        K.closeLayer(); showSecret("Member created", "Share this temporary password with " + r.user.name + ".", r.temporary_password); K.render(); }
      catch (e) { toast(e.message, "error"); unspin(save); }
    };
    openModal({ title: "Invite a member", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }
  function showSecret(title, desc, secret) {
    const b = el("div");
    const box = el("div", "token-new"); box.append(el("div", "secret-reveal", esc(secret)));
    const cp = K.btn("Copy", { cls: "sm", icon: "copy", onClick: () => navigator.clipboard.writeText(secret).then(() => toast("Copied")) });
    cp.style.marginTop = "10px"; box.append(cp);
    b.append(box);
    openModal({ title, desc, body: b, foot: [K.btn("Done", { cls: "accent", onClick: K.closeLayer })] });
  }

  // ---------------------------------------------------------------- INTEGRATIONS (admin)
  K.route("integrations", async () => {
    K.setNav("integrations"); skeletonPage();
    const d = await Api.get("/api/admin/integrations");
    K.setNav("integrations");
    K.setCrumbs([{ label: "Integrations" }]);
    const head = K.pageHead("Integrations", "Connect the infrastructure that builds and hosts your projects.");

    // engine selector
    const engine = el("div", "card");
    engine.append(el("div", "card-head", "<div><h3>Deployment engine</h3><p>Where builds actually run.</p></div>"));
    const ebody = el("div", "card-pad");
    const activeCoolify = d.active_provider === "coolify";
    const banner = el("div", "callout " + (activeCoolify ? "live" : "info"));
    banner.innerHTML = svg(activeCoolify ? "check" : "info") + "<div>" + (activeCoolify
      ? "Builds are running on <b>your Coolify server</b>." 
      : "Builds are running on the <b>built-in simulator</b> — full pipeline, logs and URLs, without real containers. Connect Coolify below to build for real.") + "</div>";
    ebody.append(banner);
    const seg = el("div", "seg"); seg.style.marginTop = "14px";
    const simB = el("button", d.provider === "simulator" ? "on" : "", svg("bolt", "sm") + " Simulator");
    const cooB = el("button", d.provider === "coolify" ? "on" : "", svg("shield", "sm") + " Coolify");
    simB.onclick = () => setProvider("simulator"); cooB.onclick = () => setProvider("coolify");
    seg.append(simB, cooB); ebody.append(seg);
    engine.append(ebody);

    // coolify config
    const cool = el("div", "card");
    const ch = el("div", "card-head", "<div><h3>" + svg("cube", "sm") + " Coolify</h3><p>Self-hosted PaaS that runs your builds and containers.</p></div><div class='actions'></div>");
    if (d.coolify.last_version) $(".actions", ch).append(el("span", "badge live", "v" + d.coolify.last_version));
    cool.append(ch);
    const cbody = el("div", "card-pad");
    const urlF = inputField("Coolify instance URL", d.coolify.url, "https://coolify.yourdomain.com");
    const tokF = inputField("API token", "", d.coolify.token_set ? "Saved (" + (d.coolify.token_hint || "····") + ") — enter a new token to replace" : "Bearer token from Coolify → Keys & Tokens");
    tokF.input.type = "password";
    const g = el("div", "grid-2");
    const projF = inputField("Project UUID", d.coolify.project_uuid, "from Coolify project URL");
    const servF = inputField("Server UUID", d.coolify.server_uuid, "from Coolify server settings");
    g.append(projF.field, servF.field);
    const g2 = el("div", "grid-2");
    const envF = inputField("Environment name", d.coolify.environment_name, "production");
    const domF = inputField("Wildcard base domain", d.coolify.base_domain, "apps.yourdomain.com");
    g2.append(envF.field, domF.field);
    cbody.append(urlF.field, tokF.field, g, g2);
    const hint = el("div", "callout info");
    hint.innerHTML = svg("info") + "<div>In Coolify, create an API token with <b>deploy</b>, <b>read</b> and <b>write</b> permissions. The base domain should point a wildcard DNS record (<code>*.apps.yourdomain.com</code>) at your Coolify server so each project gets its own URL.</div>";
    cbody.append(hint);
    cool.append(cbody);
    const cfoot = el("div", "card-foot");
    const statusTxt = el("span", "muted small", d.coolify.last_check ? "Last check: " + esc(d.coolify.last_check) : "Not tested yet");
    const cact = el("div", "actions");
    const testBtn = K.btn("Test connection", { icon: "refresh" });
    const saveBtn = K.btn("Save", { cls: "accent" });
    cact.append(testBtn, saveBtn); cfoot.append(statusTxt, cact); cool.append(cfoot);

    async function saveCoolify() {
      const payload = { url: urlF.input.value.trim(), project_uuid: projF.input.value.trim(), server_uuid: servF.input.value.trim(), environment_name: envF.input.value.trim() || "production", base_domain: domF.input.value.trim() };
      if (tokF.input.value.trim()) payload.token = tokF.input.value.trim();
      await Api.post("/api/admin/integrations/coolify", payload);
    }
    saveBtn.onclick = async () => { spin(saveBtn, "Saving…"); try { await saveCoolify(); toast("Coolify settings saved"); K.render(); } catch (e) { toast(e.message, "error"); unspin(saveBtn); } };
    testBtn.onclick = async () => {
      spin(testBtn, "Testing…");
      try { await saveCoolify(); const r = await Api.post("/api/admin/integrations/coolify/test");
        unspin(testBtn); showCoolifyTest(r, projF, servF); }
      catch (e) { unspin(testBtn); toast(e.message, "error"); }
    };
    async function setProvider(p) {
      try { const r = await Api.post("/api/admin/integrations/provider", { provider: p }); if (r.warning) toast(r.warning, "error"); else toast("Engine set to " + cap(p)); K.render(); }
      catch (e) { toast(e.message, "error"); }
    }

    // other integrations (roadmap, honest about status)
    const others = el("div", "card");
    others.append(el("div", "card-head", "<div><h3>More integrations</h3><p>Planned for upcoming phases.</p></div>"));
    const ol = el("div", "list");
    [["git", "GitHub App", "Private repositories, PR previews and commit status checks", "Phase 2"],
     ["billing", "Payments", "Plan upgrades, invoices and metered build minutes", "Phase 4"],
     ["key", "Private credentials", "Per-project credential issuing and revocation", "Phase 4"],
     ["notifications", "Slack & email alerts", "Deployment notifications to your team channels", "Phase 3"]].forEach(([ic, name, desc, phase]) => {
      const li = el("div"); li.style.cssText = "display:flex;gap:14px;align-items:center;padding:14px 20px;border-top:1px solid var(--line)";
      li.innerHTML = "<span class='feed'><span class='ico'>" + svg(ic, "sm") + "</span></span><div style='flex:1'><b>" + esc(name) + "</b><div class='muted small'>" + esc(desc) + "</div></div><span class='badge'>" + esc(phase) + "</span>";
      ol.append(li);
    });
    others.append(ol);
    const stack = el("div", "stack");
    stack.append(engine, cool, others);
    setView(view(head, stack));
  });
  function showCoolifyTest(r, projF, servF) {
    const b = el("div");
    b.innerHTML = "<div class='callout live'>" + svg("check") + "<div>Connected to Coolify <b>" + esc(String(r.version)) + "</b></div></div>";
    function pick(title, rows, field) {
      const c = el("div"); c.style.marginTop = "14px";
      c.append(el("div", "nav-label", title));
      if (!rows.length) { c.append(el("p", "muted small", "None found.")); return c; }
      rows.forEach((x) => {
        const row = el("button", "pal-item", svg("cube", "sm") + "<span>" + esc(x.name || x.uuid) + "</span><span class='hint'>" + esc(x.uuid || "") + "</span>");
        row.onclick = () => { field.input.value = x.uuid; toast("Selected " + (x.name || x.uuid)); };
        c.append(row);
      });
      return c;
    }
    b.append(pick("Servers — click to use", r.servers || [], servF));
    b.append(pick("Projects — click to use", r.projects || [], projF));
    const note = el("p", "muted small", "After selecting, press Save to store the UUIDs.");
    b.append(note);
    openModal({ title: "Coolify connection", body: b, wide: true, foot: [K.btn("Done", { cls: "accent", onClick: K.closeLayer })] });
  }

  // ---------------------------------------------------------------- ACCOUNT SETTINGS
  K.route("settings", async (_a, params) => {
    K.setNav("settings"); skeletonPage();
    const tokens = (await Api.get("/api/tokens")).tokens;
    K.setNav("settings");
    K.setCrumbs([{ label: "Settings" }]);
    const head = K.pageHead("Settings", "Your account, security and developer access.");
    const layout = el("div", "layout-side");
    const nav = el("div", "subnav");
    [["account", "Account"], ["git", "Git accounts"], ["security", "Security"], ["tokens", "API tokens"],
     ["teams", "Teams"], ["appearance", "Appearance"]].forEach(([id, label]) => {
      const a = el("a", (params.s || "account") === id ? "on" : "", label); a.href = "#/settings?s=" + id; nav.append(a);
    });
    const main = el("div", "stack");

    // account
    const acc = settingCard("Profile", "How you appear across Codeskys.");
    const nf = el("div", "field"); nf.innerHTML = "<label>Full name</label>"; const ni = el("input", "input"); ni.value = State.user.name; nf.append(ni);
    const ef = el("div", "field"); ef.innerHTML = "<label>Email address</label>"; const ei = el("input", "input"); ei.value = State.user.email; ei.disabled = true; ef.append(ei);
    ef.append(el("div", "hint", "Contact an administrator to change your email address."));
    acc.body.append(nf, ef);
    acc.save(async () => { const r = await Api.patch("/api/account", { name: ni.value.trim() }); State.user = r.user; buildSidebar(); $("#avatar-btn").textContent = r.user.name[0]; });
    acc.card.id = "account";

    // git accounts
    const git = el("div", "card setting"); git.id = "git";
    git.append(el("div", "card-head", "<div><h3>Connected Git accounts</h3><p>Connect an account to deploy private repositories and pick from a list instead of pasting URLs.</p></div>"));
    const gbody = el("div", "card-pad stack");
    try {
      const provs = (await Api.get("/api/git/providers")).providers;
      provs.forEach((pr) => {
        const row = el("div", "row");
        row.style.cssText = "padding:10px 0;gap:12px";
        row.innerHTML = svg("git", "lg") + "<div style='flex:1;min-width:0'><b>" + esc(pr.label) + "</b>" +
          "<div class='muted small'>" + (pr.connected ? "Connected as " + esc(pr.username) : "Not connected") + "</div></div>";
        if (pr.connected) {
          row.append(K.btn("Disconnect", { cls: "danger-ghost sm", icon: "x", onClick: () => disconnectGit(pr) }));
        } else {
          row.append(K.btn("Connect", { cls: "accent sm", icon: "link", onClick: () => connectGit(pr) }));
        }
        gbody.append(row);
      });
      if (!provs.some((x) => x.configured) && State.user.role === "admin") {
        const co = el("div", "callout info");
        co.innerHTML = svg("info") + "<div>No Git provider is configured yet. An administrator sets <b>GITHUB_CLIENT_ID</b> / <b>GITHUB_CLIENT_SECRET</b> (and the GitLab pair) in the environment, using the callback URL shown in the setup guide.</div>";
        gbody.append(co);
      }
    } catch (e) { gbody.append(el("p", "muted", "Could not load Git providers.")); }
    git.append(gbody);

    // security
    const sec = settingCard("Password", "Use at least 12 characters, with upper and lower case letters, a number and a symbol.");
    const cf = el("div", "field"); cf.innerHTML = "<label>Current password</label>"; const ci = el("input", "input"); ci.type = "password"; cf.append(ci);
    const g = el("div", "grid-2");
    const n1 = el("div", "field"); n1.innerHTML = "<label>New password</label>"; const ni1 = el("input", "input"); ni1.type = "password"; n1.append(ni1);
    const n2 = el("div", "field"); n2.innerHTML = "<label>Confirm new password</label>"; const ni2 = el("input", "input"); ni2.type = "password"; n2.append(ni2);
    g.append(n1, n2);
    sec.body.append(cf, g);
    ci.autocomplete = "current-password"; ni1.autocomplete = "new-password"; ni2.autocomplete = "new-password";
    PwTools.eye(ci);
    const w1 = PwTools.eye(ni1), w2 = PwTools.eye(ni2);
    const pm = PwTools.meter(ni1); n1.append(pm.node);
    sec.body.append(PwTools.suggest([ni1, ni2], [w1, w2]));
    sec.save(async () => {
      if (!ci.value) throw new Error("Enter your current password.");
      if (PwTools.score(ni1.value).met < PwTools.RULES.length) throw new Error("Choose a stronger password. Follow the checklist under the new password.");
      if (ni1.value !== ni2.value) throw new Error("The new passwords don’t match.");
      await Api.post("/api/account/password", { current: ci.value, new: ni1.value });
      ci.value = ni1.value = ni2.value = "";
      ni1.dispatchEvent(new Event("input"));
      [w1, w2].forEach((w) => w._reveal && w._reveal(false));
    });
    sec.card.id = "security";
    const mfaCard = await securityExtrasCard();

    // tokens
    const tk = el("div", "card setting"); tk.id = "tokens";
    const tkh = el("div", "card-head", "<div><h3>API tokens</h3><p>Use tokens to drive Codeskys from scripts and CI.</p></div><div class='actions'></div>");
    $(".actions", tkh).append(K.btn("Create token", { cls: "accent", icon: "plus", onClick: () => createToken() }));
    tk.append(tkh);
    if (!tokens.length) tk.append(el("div", "card-pad muted", "No tokens yet. Create one to use the Codeskys API."));
    else {
      const list = el("div", "list");
      tokens.forEach((t) => {
        const li = el("div"); li.style.cssText = "display:flex;gap:14px;align-items:center;padding:14px 20px;border-top:1px solid var(--line)";
        li.innerHTML = svg("key", "sm") + "<div style='flex:1;min-width:0'><b>" + esc(t.name) + "</b> <span class='badge'>" + esc({ full: "Full access", deploy: "Read + deploy", read: "Read only" }[t.scope] || t.scope || "Full access") + "</span><div class='muted small mono'>" + esc(t.prefix) + "••••••••</div></div>" +
          "<div class='muted small' style='text-align:right'>Created " + timeAgo(t.created_at) + "<br>" + (t.last_used_at ? "Used " + timeAgo(t.last_used_at) : "Never used") + "</div>";
        const del = el("button", "btn sm danger-ghost", svg("trash", "sm"));
        del.onclick = () => confirmModal({ title: "Revoke " + t.name + "?", desc: "Any script using this token will stop working immediately.", confirmLabel: "Revoke", danger: true, onConfirm: async () => { await Api.del("/api/tokens/" + t.id); toast("Token revoked"); K.render(); } });
        li.append(del); list.append(li);
      });
      tk.append(list);
    }
    const apiHelp = el("div", "card-foot");
    apiHelp.innerHTML = "<span class='muted small mono'>curl -H \"Authorization: Bearer kova_…\" " + esc(location.origin) + "/api/v1/projects</span>" +
      "<span class='muted small'> · <a class='link' href='/api/openapi.json' target='_blank'>OpenAPI reference</a> · CLI: <code>python codeskys.py login --url " + esc(location.origin) + "</code></span>";
    tk.append(apiHelp);

    // appearance
    const ap = el("div", "card setting"); ap.id = "appearance";
    ap.append(el("div", "card-head", "<div><h3>Appearance</h3><p>Choose how Codeskys looks on this device.</p></div>"));
    const apb = el("div", "card-pad");
    const themeSeg = el("div", "seg");
    const cur = document.documentElement.getAttribute("data-theme");
    const dk = el("button", cur === "dark" ? "on" : "", svg("moon", "sm") + " Dark");
    const lt = el("button", cur === "light" ? "on" : "", svg("sun", "sm") + " Light");
    dk.onclick = () => { applyTheme("dark"); dk.classList.add("on"); lt.classList.remove("on"); };
    lt.onclick = () => { applyTheme("light"); lt.classList.add("on"); dk.classList.remove("on"); };
    themeSeg.append(dk, lt); apb.append(themeSeg); ap.append(apb);

    main.append(acc.card, git, sec.card, mfaCard, tk, await teamsCard(), ap);
    layout.append(nav, main);
    setView(view(head, layout));
    const target = params.s && document.getElementById(params.s);
    if (target) target.scrollIntoView({ block: "start", behavior: "smooth" });
  });
  // Two-step sign-in and signed-in browsers (kova.mfa).
  async function securityExtrasCard() {
    const card = el("div", "card setting"); card.id = "two-step";
    card.append(el("div", "card-head", "<div><h3>Two-step sign-in & devices</h3><p>Ask for a code from an authenticator app after your password, and see where you are signed in.</p></div>"));
    const body = el("div", "card-pad stack"); card.append(body);
    let st, ss;
    try { [st, ss] = await Promise.all([Api.get("/api/account/mfa"), Api.get("/api/account/sessions")]); }
    catch (e) { body.append(el("div", "muted", esc(e.message))); return card; }
    const codesModal = (codes) => showSecret("Recovery codes", "Each code works once if you lose your phone. Store them somewhere safe — Codeskys won’t show them again.", codes.join("  "));
    if (st.enabled) {
      body.append(el("div", "row", "<div style='flex:1'><b>Two-step sign-in is on</b> <span class='muted small'>since " + esc(st.enabled_at.slice(0, 10)) + " · " + st.recovery_codes_left + " recovery codes left</span></div>"));
      const row = el("div", "row");
      row.append(K.btn("New recovery codes", { cls: "sm ghost", onClick: () => {
        const b = el("div"); const f = inputField("Current code", "", "123456"); b.append(f.field);
        confirmModal({ title: "New recovery codes", desc: "The old codes stop working.", body: b, confirmLabel: "Create", onConfirm: async () => { const codes = (await Api.post("/api/account/mfa/recovery-codes", { code: f.input.value.trim() })).recovery_codes; setTimeout(() => codesModal(codes), 0); } });
      } }), K.btn("Turn off", { cls: "sm danger-ghost", onClick: () => {
        const b = el("div"); const pw = inputField("Password", ""); pw.input.type = "password"; const f = inputField("Code or recovery code", ""); b.append(pw.field, f.field);
        confirmModal({ title: "Turn off two-step sign-in?", body: b, confirmLabel: "Turn off", danger: true, onConfirm: async () => { await Api.post("/api/account/mfa/disable", { password: pw.input.value, code: f.input.value.trim() }); toast("Two-step sign-in is off"); K.render(); } });
      } }));
      body.append(row);
    } else {
      body.append(K.btn("Set up two-step sign-in", { cls: "accent sm", icon: "lock", onClick: async () => {
        let r;
        try { r = await Api.post("/api/account/mfa/setup"); } catch (e) { toast(e.message, "error"); return; }
        const b = el("div");
        b.append(el("p", "", "Add this account in an authenticator app (for example Aegis, 2FAS, Google Authenticator or 1Password) by opening the link on your phone or typing the key."));
        b.append(copyBox(r.secret));
        const link = el("a", "link small", "Open in authenticator app"); link.href = r.otpauth_uri; b.append(link);
        const f = inputField("Code from the app", "", "123456"); b.append(f.field);
        confirmModal({ title: "Set up two-step sign-in", body: b, confirmLabel: "Turn on", onConfirm: async () => {
          const out = await Api.post("/api/account/mfa/enable", { code: f.input.value.trim() });
          // confirmModal closes the top layer after this resolves: show the codes once it has.
          K.render(); setTimeout(() => codesModal(out.recovery_codes), 0);
        } });
      } }));
    }
    body.append(el("h4", "", "Signed-in browsers"));
    ss.sessions.forEach((x) => {
      const row = el("div", "row small", "<div style='flex:1;min-width:0'><div class='ellipsis'>" + esc(x.user_agent || "Unknown browser") + "</div><span class='muted'>" + esc(x.ip) + " · last active " + esc(timeAgo(x.last_seen_at)) + "</span></div>");
      if (x.current) row.append(el("span", "badge accent", "This browser"));
      else row.append(K.btn("Sign out", { cls: "sm ghost", onClick: async () => { await Api.del("/api/account/sessions/" + x.id); toast("Signed out"); K.render(); } }));
      body.append(row);
    });
    if (ss.sessions.length > 1) body.append(K.btn("Sign out all other browsers", { cls: "sm danger-ghost", onClick: async () => { const r = await Api.post("/api/account/sessions/revoke-others"); toast(r.revoked + " signed out"); K.render(); } }));
    return card;
  }
  // Teams (kova.teams): invitations waiting for this account, teams, members and invitations.
  async function teamsCard() {
    const card = el("div", "card setting"); card.id = "teams";
    const head = el("div", "card-head", "<div><h3>Teams</h3><p>Group people and share projects with them. A project joins a team from its settings.</p></div><div class='actions'></div>");
    card.append(head);
    const body = el("div", "card-pad stack"); card.append(body);
    $(".actions", head).append(K.btn("New team", { cls: "accent", icon: "plus", onClick: () => {
      const b = el("div"); const f = inputField("Team name", "", "Capstone group A"); b.append(f.field);
      confirmModal({ title: "New team", body: b, confirmLabel: "Create", onConfirm: async () => { await Api.post("/api/teams", { name: f.input.value.trim() }); toast("Team created"); K.render(); } });
    } }));
    let inv, tl;
    try { [inv, tl] = await Promise.all([Api.get("/api/invites"), Api.get("/api/teams")]); }
    catch (e) { body.append(el("div", "muted", esc(e.message))); return card; }
    inv.invitations.forEach((i) => {
      const row = el("div", "callout info", "<div style='flex:1'><b>" + esc(i.invited_by || "Someone") + "</b> invited you to " + (i.team ? "the team <b>" + esc(i.team) + "</b>" : "the project <b>" + esc(i.project) + "</b>") + " as " + esc(i.role) + ".</div>");
      row.append(K.btn("Accept", { cls: "accent sm", onClick: async () => { await Api.post("/api/invites/" + i.id + "/accept"); toast("Joined"); K.render(); } }),
        K.btn("Decline", { cls: "ghost sm", onClick: async () => { await Api.post("/api/invites/" + i.id + "/decline"); K.render(); } }));
      body.append(row);
    });
    if (!tl.teams.length) body.append(el("div", "muted", "You are not in any team yet."));
    for (const t of tl.teams) {
      const d = await Api.get("/api/teams/" + t.id);
      const box = el("div", "card card-pad");
      const manage = t.my_role === "owner" || t.my_role === "admin";
      box.append(el("div", "row", "<div style='flex:1'><b>" + esc(t.name) + "</b> <span class='muted small'>" + t.members + " members · " + t.projects + " projects · you are " + esc(t.my_role) + "</span></div>"));
      d.members.forEach((u) => {
        const row = el("div", "row small", "<div style='flex:1'>" + esc(u.name) + " <span class='muted'>" + esc(u.email) + "</span></div><span class='badge'>" + esc(cap(u.role)) + "</span>");
        if (u.role !== "owner" && (u.id === State.user.id || (manage && (u.role !== "admin" || t.my_role === "owner")))) {
          row.append(K.btn(u.id === State.user.id ? "Leave" : "Remove", { cls: "sm danger-ghost", onClick: async () => { try { await Api.del("/api/teams/" + t.id + "/members/" + u.id); K.render(); } catch (e) { toast(e.message, "error"); } } }));
        }
        box.append(row);
      });
      d.invitations.forEach((i) => {
        const row = el("div", "row small", "<div style='flex:1'>" + esc(i.email) + " <span class='muted'>invited as " + esc(i.role) + "</span></div>");
        row.append(K.btn("Revoke", { cls: "sm ghost", onClick: async () => { await Api.del("/api/teams/" + t.id + "/invites/" + i.id); K.render(); } }));
        box.append(row);
      });
      if (d.projects.length) box.append(el("div", "muted small", "Projects: " + d.projects.map((x) => "<a class='link' href='#/projects/" + esc(x.slug) + "'>" + esc(x.name) + "</a>").join(", ")));
      if (manage) {
        const f = el("div", "row"); const email = el("input", "input"); email.type = "email"; email.placeholder = "name@example.com"; email.style.flex = "1";
        const r = el("select", "select"); ["viewer", "developer"].concat(t.my_role === "owner" ? ["admin"] : []).forEach((x) => { const o = el("option"); o.value = x; o.textContent = cap(x); o.selected = x === "developer"; r.append(o); });
        f.append(email, r, K.btn("Invite", { cls: "sm", icon: "plus", onClick: async () => {
          try { const res = await Api.post("/api/teams/" + t.id + "/invites", { email: email.value.trim(), role: r.value });
            showSecret("Invitation created", "Only " + res.invitation.email + " can accept this link, within " + res.invitation.expires_in_days + " days.", res.invitation.link); }
          catch (e) { toast(e.message, "error"); } } }));
        box.append(f, el("div", "muted small", "Plan allows " + d.team.member_limit + " members besides the owner."));
      }
      if (t.my_role === "owner") box.append(K.btn("Delete team", { cls: "sm danger-ghost", onClick: () => confirmModal({ title: "Delete " + t.name + "?", desc: "Members lose access to the team's projects. The projects stay with their owners.", confirmLabel: "Delete", danger: true, onConfirm: async () => { await Api.del("/api/teams/" + t.id); K.render(); } }) }));
      body.append(box);
    }
    return card;
  }
  // An invitation link from an email: accept it with the signed-in account.
  K.route("invite/:token", async (a) => {
    K.setNav("settings");
    try { await Api.post("/api/invites/accept", { token: a.token }); toast("Invitation accepted"); go("#/projects"); }
    catch (e) { setView(view(emptyState("alert", "Invitation not accepted", e.message, K.btn("Back to projects", { cls: "accent", href: "#/projects" })))); }
  });
  async function connectGit(pr) {
    if (!pr.configured) {
      // Nothing is broken on the person's side: the platform just has not been given this
      // provider's keys yet. Say so plainly and offer the ways that already work.
      const b = el("div");
      const admin = State.user.role === "admin";
      b.innerHTML = "<p class='muted' style='margin-top:0'>Signing in with " + esc(pr.label) + " isn’t switched on for this workspace yet.</p>" +
        (admin ? "<p>To switch it on, add <b>" + esc(pr.provider.toUpperCase()) + "_CLIENT_ID</b> and <b>" + esc(pr.provider.toUpperCase()) + "_CLIENT_SECRET</b> to the server settings, then restart. The setup guide has the exact steps.</p>"
                 : "<p>The Codeskys team needs to finish this setup first. Until then you can <b>upload your files</b> or <b>paste a public GitHub URL</b> to deploy.</p>");
      openModal({ title: "Connect " + pr.label, body: b, foot: [K.btn("Upload files", { cls: "ghost", href: "#/new?tab=upload", onClick: closeLayer }), K.btn("Got it", { cls: "accent", onClick: closeLayer })] });
      return;
    }
    try {
      const { url } = await Api.get("/api/git/" + pr.provider + "/authorize");
      window.location.assign(url);
    } catch (e) { toast(e.message, "error"); }
  }
  function disconnectGit(pr) {
    confirmModal({
      title: "Disconnect " + pr.label + "?",
      desc: "Projects already created keep working, but private repositories will stop deploying until you reconnect.",
      confirmLabel: "Disconnect", danger: true,
      onConfirm: async () => { await Api.del("/api/git/" + pr.provider); toast(pr.label + " disconnected"); K.render(); },
    });
  }

  function createToken() {
    const b = el("div");
    const nf = el("div", "field"); nf.innerHTML = "<label>Token name</label>"; const ni = el("input", "input"); ni.placeholder = "GitHub Actions"; nf.append(ni);
    const ef = el("div", "field"); ef.innerHTML = "<label>Expires</label>"; const es = el("select", "select");
    es.innerHTML = "<option value=''>Never</option><option value='30'>30 days</option><option value='90'>90 days</option><option value='365'>1 year</option>"; ef.append(es);
    const sf = el("div", "field"); sf.innerHTML = "<label>Access</label><div class='hint'>Give CI only what it needs: a <b>Read + deploy</b> token cannot change settings, variables or delete projects.</div>";
    const ss = el("select", "select"); ss.innerHTML = "<option value='full'>Full access</option><option value='deploy'>Read + deploy</option><option value='read'>Read only</option>"; sf.append(ss);
    b.append(nf, ef, sf);
    const save = el("button", "btn accent", "Create token");
    save.onclick = async () => {
      spin(save, "Creating…");
      try { const r = await Api.post("/api/tokens", { name: ni.value.trim(), expires_days: es.value || null, scope: ss.value });
        K.closeLayer(); showSecret("Token created", "Copy it now — Codeskys won’t show it again.", r.token); K.render(); }
      catch (e) { toast(e.message, "error"); unspin(save); }
    };
    openModal({ title: "Create API token", body: b, foot: [K.btn("Cancel", { cls: "ghost", onClick: K.closeLayer }), save] });
  }

  // ---------------------------------------------------------------- BILLING
  const PLANS = [
    { id: "hobby", name: "Free", price: "₹0", per: "", feats: ["1 project, live for 24 hours", "Update and redeploy as often as you like inside the 24 hours", "Same expiry for every update", "100 MB per upload", "Free Codeskys link", "Community support"] },
    { id: "pro", name: "Student · 6 months", price: "₹510", per: " / 6 months", feats: ["Your projects stay live for 6 months", "Up to 100 projects", "3,000 build minutes / month", "Custom domains + SSL", "Email support"] },
    { id: "lifetime", name: "Lifetime", price: "₹1,599", per: " · pay once", best: true, feats: ["Your projects stay live for life", "Up to 100 projects", "3,000 build minutes / month", "Custom domains + SSL", "No renewals, ever"] }
  ];
  const planName = (id) => ({ hobby: "Free", pro: "Student", lifetime: "Lifetime", team: "Premium" }[id] || cap(id));
  const periodLabel = (days) => days >= 3650 ? " · pay once" : days === 180 ? " / 6 months" : " / " + days + " days";
  K.route("billing", async () => {
    K.setNav("billing"); skeletonPage();
    const d = await Api.get("/api/overview");
    K.setNav("billing");
    K.setCrumbs([{ label: "Usage & Billing" }]);
    const head = K.pageHead("Usage & billing", "Your plan, current usage and available upgrades.");
    const lim = d.limits;
    const usage = el("div", "card");
    usage.append(el("div", "card-head", "<div><h3>Current usage</h3><p>Billing period: last 30 days</p></div><div class='actions'><span class='badge accent'>" + planName(d.plan) + " plan</span></div>"));
    const ub = el("div", "card-pad");
    ub.append(usageRow("Projects", d.stats.projects, lim.projects));
    ub.append(usageRow("Build minutes", Math.round(d.stats.build_minutes), lim.build_minutes));
    ub.append(usageRow("Concurrent builds", d.stats.building, lim.concurrent));
    ub.append(usageRow("Deployments", d.stats.deploys_30d, lim.build_minutes));
    // kova.entitlements: whether the build-minute allowance blocks deployments (report-only by default).
    try {
      const u = await Api.get("/api/account/usage");
      if (u.explanation) ub.append(el("div", "muted small", esc(u.explanation) + " Measured over a rolling " + u.window_days + "-day window."));
    } catch (_e) { /* usage details are optional on this page */ }
    usage.append(ub);

    let b = { enabled: false, catalog: [], payments: [], account: { plan: d.plan } };
    try { b = await Api.get("/api/billing"); } catch (_) {}
    let U = { enabled: false, offers: [], payments: [] };
    try { U = await Api.get("/api/upi"); } catch (_) {}
    K.setNav("billing");
    const acct = b.account || { plan: d.plan };
    const status = el("div", "callout info");
    const paidNow = hostingActive(acct.hosting_until);
    status.innerHTML = svg("info") + "<div><b>" + esc(cap(acct.plan)) + " plan</b>" +
      (acct.plan_expires_at ? " · active until " + esc(new Date(acct.plan_expires_at).toLocaleDateString()) :
        acct.managed_by_admin ? " · managed by an administrator" :
        paidNow ? "" : " · your project is live for 24 hours; upgrade to keep it online") +
      (paidNow ? (isLifetime(acct.hosting_until) ? " · <b>Lifetime hosting</b>, nothing more to pay" : " · <b>Paid hosting</b> until " + esc(new Date(acct.hosting_until).toLocaleString())) : "") + "</div>";

    const plans = el("div", "plans");
    let note;
    if (b.enabled && b.checkout_open) {
      b.catalog.forEach((c) => {
        const card = el("div", "card plan");
        const price = "₹" + (c.amount / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 });
        const forever = c.period_days >= 3650;
        card.innerHTML = "<h3>" + esc(c.name) + (forever ? " <span class='badge live'>Best value</span>" : "") + (b.mode === "test" ? " <span class='badge warn'>Test mode</span>" : "") +
          "</h3><div class='price'>" + price + "<small>" + esc(periodLabel(c.period_days)) + "</small></div>";
        const ul = el("ul");
        const hosting = c.grants_plan === "hosting";
        const lim = (PLANS.find((x) => x.id === c.grants_plan) || {}).feats;
        (hosting ? [c.description, forever ? "Pay once. No renewals, ever." : "Renewing adds " + Math.round(c.period_days / 30) + " months to your end date",
                    "No 24-hour limit while it is paid: same live URL, no rebuild", forever ? "Up to 100 projects" : "Up to 100 projects, 24-hour grace after it ends"]
          : [c.description, cap(c.grants_plan) + " plan limits for " + c.period_days + " days", "Renewing extends your current end date"].concat(lim || []))
          .filter(Boolean).forEach((f) => ul.append(el("li", "", svg("check", "sm") + "<span>" + esc(f) + "</span>")));
        card.append(ul);
        const haveLifetime = hosting && isLifetime(acct.hosting_until);
        const label = hosting ? (haveLifetime ? "You have lifetime hosting" : forever ? "Get Lifetime " + price : hostingActive(acct.hosting_until) ? "Renew " + price : "Upgrade to Paid Hosting " + price)
          : acct.plan === c.grants_plan ? "Renew" : "Pay " + price;
        const btn = K.btn(label, { cls: "accent", onClick: () => startCheckout(c, btn) });
        if ((acct.managed_by_admin && !hosting) || haveLifetime) btn.disabled = true;
        card.append(btn);
        plans.append(card);
      });
      note = el("div", "callout info");
      note.innerHTML = svg("info") + "<div>" + (b.mode === "test"
        ? "<b>Test mode.</b> Payments go through the Razorpay sandbox. No real money is charged."
        : "Payments are processed by Razorpay. Your access updates as soon as the payment is confirmed.") + "</div>";
    } else if (U.enabled && U.offers.length) {
      note = upiPlanCards(plans, U, acct);
    } else {
      PLANS.forEach((p) => {
        const c = el("div", "card plan" + (p.id === d.plan ? " current" : ""));
        c.innerHTML = "<h3>" + p.name + (p.id === d.plan ? " <span class='badge accent'>Current</span>" : p.best ? " <span class='badge live'>Best value</span>" : "") + "</h3><div class='price'>" + p.price + "<small>" + p.per + "</small></div>";
        const ul = el("ul"); p.feats.forEach((f) => ul.append(el("li", "", svg("check", "sm") + "<span>" + esc(f) + "</span>")));
        c.append(ul);
        const bt = K.btn(p.id === d.plan ? "Current plan" : p.unavailable ? "Not available yet" : "Upgrade to " + p.name, { cls: p.id === d.plan || p.unavailable ? "" : "accent", onClick: () => toast("Payments are not open yet. Plans are set by an administrator for now.") });
        if (p.id === d.plan || p.unavailable) bt.disabled = true;
        c.append(bt);
        plans.append(c);
      });
      note = el("div", "callout info");
      note.innerHTML = svg("info") + "<div><b>Billing is not connected yet.</b> These are the configured plan prices; no payment is collected from this screen. Plan changes are currently administrator-managed, and plan limits are enforced by the API.</div>";
    }

    const hist = el("div", "card");
    hist.append(el("div", "card-head", "<div><h3>Billing history</h3><p>Payments and receipts</p></div>"));
    if (!b.payments.length) hist.append(el("div", "card-pad muted", "No payments yet."));
    else {
      const table = el("table", "table");
      table.innerHTML = "<thead><tr><th>Date</th><th>Plan</th><th>Amount</th><th>Status</th><th></th></tr></thead>";
      const tb = el("tbody");
      const tone = { paid: "live", pending: "warn", created: "", failed: "bad", refunded: "", partially_refunded: "warn" };
      const label = { created: "Not completed", partially_refunded: "Partly refunded" };
      b.payments.forEach((p) => {
        const tr = el("tr");
        tr.innerHTML = "<td>" + esc(new Date(p.created_at).toLocaleString()) + "</td><td>" + esc(p.plan) + "</td><td>" +
          esc(p.currency) + " " + (p.amount / 100).toFixed(2) + (p.mode === "test" ? " <span class='badge warn'>test</span>" : "") +
          "</td><td><span class='badge " + (tone[p.status] || "") + "'>" + esc(label[p.status] || cap(p.status)) + "</span>" +
          (p.failure_reason ? " <span class='muted small'>" + esc(p.failure_reason) + "</span>" : "") + "</td><td style='text-align:right'>" +
          (p.receipt_available ? "<a class='link small' target='_blank' rel='noopener' href='/billing/receipts/" + encodeURIComponent(p.ref) + "'>Receipt</a>" : "") + "</td>";
        tb.append(tr);
      });
      table.append(tb);
      hist.append(table);
    }
    const waiting = (U.payments || []).find((x) => x.status === "submitted");
    let verifying = null;
    if (waiting) {
      verifying = el("div", "callout warn"); verifying.style.marginBottom = "16px";
      verifying.dataset.keep = "1";
      verifying.innerHTML = svg("clock") + "<div><b>Payment verification in progress.</b> " + esc(money(waiting.amount)) + " for " + esc(waiting.plan_name) + " (" + esc(waiting.ref) + "). Verification takes up to 8 hours; your plan activates automatically once it is approved.</div>";
      verifying.append(K.btn("View status", { cls: "sm", href: "#/pay/" + waiting.ref }));
    }
    const upiHist = upiHistoryCard(U);
    setView(view(...[head, verifying, status, usage, el("div", "divider"), plans, note, upiHist, el("div", "divider"), hist].filter(Boolean)));
  });

  // ---------------------------------------------------------------- UPI PAYMENTS
  // Pay with any UPI app -> type the transaction ID -> an administrator approves it.
  const money = (paise) => "₹" + (paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const durationLabel = (p) => (p.forever || p.period_days >= 3650) ? "Lifetime" : Math.round(p.period_days / 30) + " months";
  const upiTone = { awaiting_payment: "", submitted: "warn", approved: "live", rejected: "bad", cancelled: "" };
  const upiLabel = { awaiting_payment: "Awaiting payment", submitted: "Verifying", approved: "Approved", rejected: "Not verified", cancelled: "Cancelled" };
  function copyButton(text, label) {
    const b = el("button", "copy-btn", svg("copy", "sm")); b.type = "button"; b.title = "Copy " + (label || "");
    b.onclick = () => navigator.clipboard.writeText(text).then(() => toast("Copied")).catch(() => toast("Couldn’t copy. Select the text instead.", "error"));
    return b;
  }
  async function startUpiOrder(code, btn) {
    spin(btn, "Preparing…");
    try { const r = await Api.post("/api/upi/orders", { plan: code }); go("#/pay/" + r.payment.ref); }
    catch (e) { toast(e.message, "error"); unspin(btn); }
  }
  // The three plan cards on Usage & Billing when payments go through UPI.
  function upiPlanCards(plans, U, acct) {
    const paid = hostingActive(acct.hosting_until);
    const free = el("div", "card plan" + (paid ? "" : " current"));
    free.innerHTML = "<h3>" + PLANS[0].name + (paid ? "" : " <span class='badge accent'>Current</span>") + "</h3><div class='price'>₹0</div>";
    const fu = el("ul"); PLANS[0].feats.forEach((f) => fu.append(el("li", "", svg("check", "sm") + "<span>" + esc(f) + "</span>")));
    free.append(fu);
    const fb = K.btn(paid ? "Included" : "Current plan", {}); fb.disabled = true; free.append(fb);
    plans.append(free);
    U.offers.forEach((o) => {
      const forever = o.period_days >= 3650, haveLifetime = isLifetime(acct.hosting_until);
      const card = el("div", "card plan");
      card.innerHTML = "<h3>" + esc(o.name) + (forever ? " <span class='badge live'>Best value</span>" : "") + "</h3><div class='price'>" + esc(money(o.amount).replace(/\.00$/, "")) + "<small>" + esc(forever ? " · pay once" : " / " + durationLabel(o)) + "</small></div>";
      const ul = el("ul");
      [o.description, forever ? "Pay once. No renewals, ever." : "Renewing adds " + durationLabel(o) + " to your end date",
       "No 24-hour limit while it is paid: same live URL, no rebuild", "Up to 100 projects"].forEach((f) => ul.append(el("li", "", svg("check", "sm") + "<span>" + esc(f) + "</span>")));
      card.append(ul);
      const label = haveLifetime ? "You have lifetime hosting" : forever ? "Get Lifetime · " + money(o.amount).replace(/\.00$/, "") : paid ? "Renew · " + money(o.amount).replace(/\.00$/, "") : "Upgrade · " + money(o.amount).replace(/\.00$/, "");
      const btn = K.btn(label, { cls: "accent", onClick: () => startUpiOrder(o.code, btn) });
      if (haveLifetime) btn.disabled = true;
      card.append(btn);
      plans.append(card);
    });
    const note = el("div", "callout info");
    note.innerHTML = svg("info") + "<div><b>Pay with any UPI app</b> (Google Pay, PhonePe, Paytm, BHIM and more). After you pay, enter the transaction ID. Verification takes up to 8 hours, and your plan switches on automatically once it is approved.</div>";
    return note;
  }
  function upiHistoryCard(U) {
    if (!U.payments || !U.payments.length) return null;
    const card = el("div", "card"); card.style.marginTop = "16px";
    card.append(el("div", "card-head", "<div><h3>UPI payments</h3><p>Your payment requests and receipts</p></div>"));
    const table = el("table", "table");
    table.innerHTML = "<thead><tr><th>Date</th><th>Plan</th><th>Amount</th><th>Status</th><th></th></tr></thead>";
    const tb = el("tbody");
    U.payments.filter((p) => p.status !== "cancelled").forEach((p) => {
      const tr = el("tr");
      tr.innerHTML = "<td>" + esc(new Date(p.created_at).toLocaleString()) + "</td><td>" + esc(p.plan_name) + "</td><td>" + esc(money(p.amount)) + "</td><td><span class='badge " + (upiTone[p.status] || "") + "'>" + esc(p.status_label) + "</span></td><td style='text-align:right'></td>";
      const last = tr.lastChild;
      if (p.status === "approved") last.append(Object.assign(el("a", "link small", "Receipt"), { href: "/upi/receipts/" + encodeURIComponent(p.ref), target: "_blank", rel: "noopener" }));
      else last.append(Object.assign(el("a", "link small", p.status === "submitted" ? "View status" : "Continue"), { href: "#/pay/" + p.ref }));
      tb.append(tr);
    });
    table.append(tb); card.append(table);
    return card;
  }

  // The payment page: receipt + "Pay" + "Enter transaction ID" + "Verifying".
  let payTimer = null;
  K.route("pay/:ref", async (a) => {
    clearInterval(payTimer);
    K.setNav("billing"); skeletonPage();
    let pay;
    try { pay = (await Api.get("/api/upi/payments/" + encodeURIComponent(a.ref))).payment; } catch (e) { return showError(e); }
    K.setNav("billing");
    K.setCrumbs([{ label: "Usage & Billing", href: "#/billing" }, { label: "Payment " + pay.ref }]);
    const root = el("div");
    setView(view(K.pageHead("Complete your payment", "Pay with UPI and enter your transaction ID. Your plan switches on automatically once the payment is verified (up to 8 hours)."), root));

    function steps() {
      const now = pay.status === "approved" ? 3 : pay.status === "submitted" ? 2 : pay.status === "cancelled" ? -1 : pay.status === "rejected" ? 1 : 0;
      const ol = el("ol", "pay-steps");
      ["Pay with UPI", "Transaction ID", "Verification", "Plan active"].forEach((t, i) => {
        ol.append(el("li", i < now ? "done" : i === now ? "now" : "", "<span class='n'>" + (i < now ? svg("check", "sm") : (i + 1)) + "</span><span class='t'>" + esc(t) + "</span>"));
      });
      return ol;
    }
    function row(label, value, copyText) {
      const r = el("div", "rc-row"); r.append(el("span", "k", esc(label)));
      const v = el("span", "v", value); if (copyText) v.append(copyButton(copyText, label)); r.append(v); return r;
    }
    function receiptCard() {
      const c = el("div", "card receipt");
      c.append(el("div", "card-head", "<div><h3>Order summary</h3><p>Receipt " + esc(pay.ref) + "</p></div><div class='actions'><span class='badge " + (upiTone[pay.status] || "") + "'>" + esc(pay.status_label) + "</span></div>"));
      const b = el("div", "card-pad rc");
      b.append(row("Order reference", "<b class='mono'>" + esc(pay.ref) + "</b>", pay.ref));
      b.append(row("Billed to", esc(pay.user_name)));
      b.append(row("Plan", esc(pay.plan_name)));
      b.append(row("Hosting period", esc(durationLabel(pay))));
      b.append(row("Pay to", "Codeskys <span class='muted'>· " + esc(pay.upi_id || State.upiId || "UPI") + "</span>"));
      if (pay.utr) b.append(row("Transaction ID", "<b class='mono'>" + esc(pay.utr) + "</b>"));
      if (pay.status === "approved") b.append(row("Hosting active until", pay.period_days >= 3650 ? "Lifetime" : esc(dateTime(pay.entitlement_until))));
      const total = el("div", "rc-total"); total.innerHTML = "<span>Total to pay</span><b>" + esc(money(pay.amount)) + "</b>"; b.append(total);
      b.append(el("p", "muted small", "This is a payment receipt, not a GST tax invoice."));
      c.append(b);
      return c;
    }
    function actionCard() {
      const c = el("div", "card pay-action"); const b = el("div", "card-pad"); c.append(b);
      if (pay.status === "approved") {
        b.append(el("div", "pay-big ok", svg("check")));
        b.append(el("h2", "", "Your plan has been successfully upgraded"));
        b.append(el("p", "muted", pay.period_days >= 3650
          ? "Thank you. Lifetime hosting is now active on your account. Your projects stay live for life, with no renewals."
          : "Thank you. Paid hosting is now active until <b>" + esc(dateTime(pay.entitlement_until)) + "</b>. Your live projects have been extended automatically, with the same links and no rebuild."));
        const act = el("div", "pay-actions");
        act.append(K.btn("Go to dashboard", { cls: "accent", icon: "overview", href: "#/" }),
                   K.btn("View deployments", { icon: "deployments", href: "#/deployments" }),
                   K.btn("Download receipt", { cls: "ghost", icon: "book", href: "/upi/receipts/" + encodeURIComponent(pay.ref) }));
        b.append(act); return c;
      }
      if (pay.status === "submitted") {
        b.append(el("div", "pay-big wait", svg("clock")));
        b.append(el("h2", "", "Payment verification in progress"));
        b.append(el("p", "muted", "Thank you. We have received your transaction ID <b class='mono'>••••••••" + esc((pay.utr || "").slice(-4)) + "</b>. Verification takes <b>up to 8 hours</b>. Your plan activates automatically as soon as it is approved, and you can safely close this page."));
        const tl = el("ul", "pay-timeline");
        tl.innerHTML = "<li class='done'>" + svg("check", "sm") + "<span>Transaction ID received <small>" + esc(timeAgo(pay.submitted_at)) + "</small></span></li><li class='now'><i></i><span>Verification in progress <small>up to 8 hours</small></span></li><li><i></i><span>Plan activated</span></li>";
        b.append(tl);
        const act = el("div", "pay-actions");
        const chk = K.btn("Check status", { cls: "ghost", icon: "refresh", onClick: async () => { spin(chk, "Checking…"); await poll(true); unspin(chk); } });
        act.append(chk, K.btn("Back to billing", { href: "#/billing" })); b.append(act); return c;
      }
      if (pay.status === "cancelled") {
        b.append(el("h2", "", "This payment request was replaced"));
        b.append(el("p", "muted", "You started a newer payment request. Open it from the Billing page."));
        b.append(K.btn("Back to billing", { cls: "accent", href: "#/billing" })); return c;
      }
      if (pay.status === "rejected") {
        const w = el("div", "callout bad"); w.style.marginBottom = "16px";
        w.innerHTML = svg("alert") + "<div><b>We couldn’t verify this payment.</b> " + esc(pay.note || "") + " Check the transaction ID and enter it again. You have " + pay.attempts_left + " " + (pay.attempts_left === 1 ? "try" : "tries") + " left.</div>";
        b.append(w);
      }
      // Step 1: pay (the QR code sits at the top right, so a computer user can scan it with their phone)
      const s1 = el("div", "pay-step"); s1.innerHTML = "<span class='n'>1</span><div><h3>Pay " + esc(money(pay.amount)) + " with your UPI app</h3><p class='muted'>On a phone this opens your UPI app with the amount already filled in.</p></div>";
      const s1head = el("div", "pay-s1head"); s1head.append(s1);
      const qrFile = { 51000: "upi-qr-510.png", 159900: "upi-qr-1599.png" }[pay.amount];
      if (qrFile) {
        const qr = el("button", "pay-qr", "<img src='/static/images/" + qrFile + "' alt='UPI QR code for " + esc(money(pay.amount)) + "' width='128' height='128'><span>" + svg("scan", "sm") + " Scan to pay</span>");
        qr.type = "button"; qr.title = "Click to enlarge";
        qr.onclick = () => {
          const m = el("div", "qr-modal");
          m.innerHTML = "<img src='/static/images/" + qrFile + "' alt='UPI QR code' width='300' height='300'><p><b>" + esc(money(pay.amount)) + "</b> to Codeskys</p><p class='muted small'>Open Google Pay, PhonePe, Paytm or any UPI app on your phone, tap <b>Scan</b>, and pay. Then enter your transaction ID on this page.</p>";
          openModal({ title: "Scan to pay with any UPI app", body: m, foot: [K.btn("Close", { cls: "ghost", onClick: closeLayer })] });
        };
        s1head.append(qr);
      }
      b.append(s1head);
      const methods = el("div", "pay-methods");
      const pl = document.createElement("a"); pl.className = "btn accent lg block"; pl.href = pay.pay_link;
      pl.innerHTML = svg("bolt", "sm") + "<span>Pay " + esc(money(pay.amount)) + " with UPI</span>";
      const nb = el("button", "btn lg block", svg("billing", "sm") + "<span>Pay with Net Banking</span>"); nb.type = "button";
      nb.onclick = () => {
        const m = el("div"); m.innerHTML = "<div class='callout bad'>" + svg("alert") + "<div><b>Net Banking is not available for your account.</b> This payment option is available only for international customers. Customers in India can pay instantly and securely with UPI.</div></div>";
        openModal({ title: "Net Banking unavailable", body: m, foot: [K.btn("Pay with UPI instead", { cls: "accent", href: pay.pay_link, onClick: closeLayer }), K.btn("Close", { cls: "ghost", onClick: closeLayer })] });
      };
      methods.append(pl, nb); b.append(methods);
      b.append(el("p", "muted small pay-mobile", svg("info", "sm") + "<span>UPI payment links work on mobile phones with a UPI app installed (Google Pay, PhonePe, Paytm, BHIM). On a computer, scan the QR code with your phone, or use the UPI ID below.</span>"));
      const alt = el("div", "pay-alt");
      alt.append(row("UPI ID", "<b class='mono'>" + esc(pay.upi_id) + "</b>", pay.upi_id));
      alt.append(row("Amount", "<b>" + esc(money(pay.amount)) + "</b>"));
      alt.append(row("Note / remark", "<b class='mono'>" + esc(pay.ref) + "</b>"));
      b.append(alt);
      // Share or copy the payment link (to pay from another phone).
      const shareText = "Pay " + money(pay.amount) + " to Codeskys via UPI. UPI ID: " + pay.upi_id + " · Reference: " + pay.ref + " · Payment link (open on a phone): " + pay.pay_link;
      const share = el("div", "pay-share");
      share.append(el("span", "muted small", "Pay from another phone:"));
      const sb = el("div", "pay-share-btns");
      const mkS = (label, icon, fn) => { const x = el("button", "btn sm ghost", svg(icon, "sm") + "<span>" + esc(label) + "</span>"); x.type = "button"; x.onclick = fn; return x; };
      sb.append(
        mkS("Copy link", "copy", () => navigator.clipboard.writeText(pay.pay_link).then(() => toast("Payment link copied")).catch(() => toast("Couldn’t copy the link.", "error"))),
        mkS("WhatsApp", "link", () => window.open("https://wa.me/?text=" + encodeURIComponent(shareText), "_blank", "noopener,noreferrer")),
        mkS("Email", "link", () => { location.href = "mailto:?subject=" + encodeURIComponent("Codeskys payment " + pay.ref) + "&body=" + encodeURIComponent(shareText); }));
      if (navigator.share) sb.append(mkS("More…", "link", () => navigator.share({ title: "Codeskys payment", text: shareText }).catch(() => {})));
      share.append(sb); b.append(share);
      // Step 2: transaction ID
      const s2 = el("div", "pay-step"); s2.style.marginTop = "22px";
      s2.innerHTML = "<span class='n'>2</span><div><h3>Enter your transaction ID</h3><p class='muted'>After paying, open the payment in your UPI app and copy the 12-digit <b>UPI Ref No.</b> (also shown as <b>UTR</b> or <b>Transaction ID</b>). Verification takes up to 8 hours.</p></div>";
      b.append(s2);
      const f = el("div", "field"); f.style.marginTop = "10px";
      const ti = el("input", "input mono otp-like"); ti.placeholder = "12-digit transaction ID"; ti.inputMode = "numeric"; ti.maxLength = 14; ti.autocomplete = "off";
      ti.addEventListener("input", () => { ti.value = ti.value.replace(/\D/g, "").slice(0, 12); err.textContent = ""; });
      const err = el("div", "name-msg bad");
      f.append(ti, err); b.append(f);
      const sub = el("button", "btn accent lg block", "Submit");
      sub.onclick = async () => {
        if (ti.value.length !== 12) { err.textContent = "Enter the 12-digit transaction ID from your UPI app."; ti.focus(); return; }
        spin(sub, "Submitting…");
        try {
          const r = await Api.post("/api/upi/payments/" + encodeURIComponent(pay.ref) + "/submit", { utr: ti.value });
          pay = r.payment; toast("Submitted. We’ll verify it shortly."); paint(); startPolling();
        } catch (e) { err.textContent = e.message; unspin(sub); }
      };
      ti.addEventListener("keydown", (e) => { if (e.key === "Enter") sub.click(); });
      b.append(sub);
      b.append(el("p", "muted small", "Entered it wrongly? You can submit it again. Never share your UPI PIN with anyone; Codeskys will never ask for it."));
      return c;
    }
    function paint() {
      clear(root);
      const grid = el("div", "pay-grid"); grid.append(receiptCard(), actionCard());
      root.append(steps(), grid);
    }
    async function poll(manual) {
      try {
        const r = await Api.get("/api/upi/payments/" + encodeURIComponent(pay.ref));
        if (r.payment.status !== pay.status) {
          pay = r.payment; clearInterval(payTimer); paint();
          if (pay.status === "approved") { toast("Payment approved. Your plan is active."); K.refreshNotifBadge && K.refreshNotifBadge(); }
          else if (pay.status === "rejected") toast("We couldn’t verify that payment.", "error");
        } else if (manual) toast("Still verifying. We’ll update this page as soon as it’s approved.");
      } catch (_) { /* keep the last state */ }
    }
    function startPolling() {
      clearInterval(payTimer);
      if (pay.status !== "submitted") return;
      payTimer = setInterval(() => { if (!location.hash.startsWith("#/pay/")) { clearInterval(payTimer); return; } poll(false); }, 8000);
    }
    paint(); startPolling();
  });

  // The short administrator page: payments waiting for approval, the sheet, nothing else.
  K.route("payments", async () => {
    K.setNav("payments"); skeletonPage();
    K.setCrumbs([{ label: "Payments" }]);
    let filter = "submitted", data;
    const body = el("div");
    const dl = K.btn("Download Excel sheet", { cls: "ghost", icon: "billing", href: "/api/admin/upi/export.csv" });
    setView(view(K.pageHead("Payments", "Check each payment in your bank app, then approve it. Every payment is also saved to the Excel sheet.", [dl]), body));
    K.setNav("payments");
    async function load() {
      try { data = await Api.get("/api/admin/upi?status=" + filter); } catch (e) { return showError(e); }
      paint();
    }
    function approve(p) {
      const b = el("div");
      b.innerHTML = "<p class='muted'>Open your bank or UPI app and confirm that this payment really arrived:</p><div class='link-change'><div><span class='muted small'>Amount</span><code>" + esc(money(p.amount)) + "</code></div><div><span class='muted small'>UPI transaction ID</span><code>" + esc(p.utr) + "</code></div><div><span class='muted small'>Paid by</span><code>" + esc(p.user_name) + " · " + esc(p.user_email) + "</code></div></div><p class='muted small' style='margin-top:12px'>Approving switches on " + esc(p.plan_name) + " for this person straight away.</p>";
      confirmModal({ title: "Approve this payment?", body: b, confirmLabel: "Yes, I received it. Approve", onConfirm: async () => { await Api.post("/api/admin/upi/" + encodeURIComponent(p.ref) + "/approve"); toast("Approved. " + p.user_name + " now has paid hosting."); await load(); } });
    }
    function reject(p) {
      const b = el("div"); b.innerHTML = "<p class='muted'>Tell " + esc(p.user_name) + " what to fix. They can enter the transaction ID again.</p>";
      const f = el("div", "field"); f.innerHTML = "<label>Reason</label>"; const i = el("input", "input"); i.placeholder = "e.g. Amount not received. Check the transaction ID"; i.maxLength = 200; f.append(i); b.append(f);
      confirmModal({ title: "Reject this payment?", body: b, confirmLabel: "Reject", danger: true, onConfirm: async () => { await Api.post("/api/admin/upi/" + encodeURIComponent(p.ref) + "/reject", { note: i.value }); toast("Rejected. The person has been told."); await load(); } });
    }
    function paint() {
      clear(body);
      const c = data.counts || {};
      const tabs = el("div", "tabs");
      [["submitted", "To verify", c.submitted || 0], ["approved", "Approved", c.approved || 0], ["rejected", "Rejected", c.rejected || 0], ["all", "All", null]].forEach(([id, label, n]) => {
        const t = el("a", filter === id ? "on" : "", esc(label) + (n === null ? "" : " <span class='count" + (id === "submitted" && n ? " hot" : "") + "'>" + n + "</span>"));
        t.href = "#/payments"; t.onclick = (e) => { e.preventDefault(); filter = id; load(); };
        tabs.append(t);
      });
      body.append(tabs);
      const card = el("div", "card");
      if (!data.payments.length) { card.append(emptyState("check", filter === "submitted" ? "Nothing to verify" : "No payments here", filter === "submitted" ? "New payments appear here as soon as someone submits a transaction ID." : "Payments will be listed here.")); body.append(card); return; }
      const table = el("table", "table");
      table.innerHTML = "<thead><tr><th>Submitted</th><th>Person</th><th>Plan</th><th>Amount</th><th>Transaction ID</th><th>Status</th><th></th></tr></thead>";
      const tb = el("tbody");
      data.payments.forEach((p) => {
        const tr = el("tr");
        tr.innerHTML = "<td>" + esc(dateTime(p.submitted_at || p.created_at)) + "</td><td><b>" + esc(p.user_name) + "</b><div class='muted small'>" + esc(p.user_email) + "</div></td><td>" + esc(p.plan_name) + "</td><td>" + esc(money(p.amount)) + "</td><td class='mono'>" + esc(p.utr || "—") + "</td><td><span class='badge " + (upiTone[p.status] || "") + "'>" + esc(p.status_label) + "</span>" + (p.note ? "<div class='muted small'>" + esc(p.note) + "</div>" : "") + "</td><td style='text-align:right;white-space:nowrap'></td>";
        const last = tr.lastChild;
        if (p.status === "submitted") { last.append(K.btn("Approve", { cls: "accent sm", icon: "check", onClick: () => approve(p) }), document.createTextNode(" "), K.btn("Reject", { cls: "sm", onClick: () => reject(p) })); }
        tb.append(tr);
      });
      table.append(tb); card.append(table); body.append(card);
    }
    await load();
  });


  function loadCheckoutJs() {
    if (window.Razorpay) return Promise.resolve();
    return new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = "https://checkout.razorpay.com/v1/checkout.js";
      s.onload = ok; s.onerror = () => fail(new Error("Could not load the payment window. Check your connection."));
      document.head.append(s);
    });
  }
  async function startCheckout(plan, btn) {
    btn.disabled = true;
    try {
      await loadCheckoutJs();
      const o = await Api.post("/api/billing/orders", { plan: plan.code });
      const rzp = new window.Razorpay({
        key: o.key_id, order_id: o.order_id, amount: o.amount, currency: o.currency,
        name: o.name, description: o.description, prefill: o.prefill,
        handler: async (resp) => {
          try {
            const r = await Api.post("/api/billing/verify", resp);
            if (r.outcome === "paid") toast("Payment confirmed. Your plan is active.");
            else if (r.outcome === "pending") toast("Payment received. Confirmation is pending; this page will update shortly.");
            else toast("The payment could not be confirmed.", "error");
          } catch (err) { toast(err.message, "error"); }
          K.render();
        },
        modal: { ondismiss: () => { btn.disabled = false; } },
      });
      rzp.on("payment.failed", (r) => toast((r && r.error && r.error.description) || "Payment failed.", "error"));
      rzp.open();
    } catch (err) { toast(err.message, "error"); btn.disabled = false; }
  }

  // ---------------------------------------------------------------- PLATFORM (admin)
  K.route("platform", async (_a, params) => {
    K.setNav("platform"); skeletonPage();
    const d = await Api.get("/api/admin/overview");
    K.setNav("platform");
    K.setCrumbs([{ label: "Platform" }]);
    const tab = ["deployments", "queue", "settings", "projects", "system", "status", "ai"].includes(params.t) ? params.t : "overview";
    const head = K.pageHead("Platform", "Everything running on this Codeskys instance.");
    const tabs = el("div", "tabs");
    [["overview", "Overview"], ["deployments", "Deployments"], ["projects", "Projects"],
     ["queue", "Queue"], ["system", "Server & capacity"], ["status", "Status & incidents"], ["ai", "AI gateway"], ["settings", "Settings"]].forEach(([k, label]) => {
      const a = el("a", k === tab ? "on" : "", label);
      a.href = "#/platform" + (k === "overview" ? "" : "?t=" + k);
      tabs.append(a);
    });
    const body = el("div");
    setView(viewWide(head, tabs, body));
    if (tab === "overview") platformOverview(body, d);
    else if (tab === "deployments") await platformDeployments(body);
    else if (tab === "projects") await platformProjects(body);
    else if (tab === "queue") await platformQueue(body);
    else if (tab === "system") await platformSystem(body);
    else if (tab === "status") await platformStatus(body);
    else if (tab === "ai") await platformAI(body);
    else platformSettings(body, d);
  });

  // Component checks, open alerts and incidents (kova.monitor). The public page is /status.
  async function platformStatus(body) {
    const r = await Api.get("/api/admin/monitoring");
    const comps = el("div", "card card-pad");
    comps.innerHTML = "<h3 style='margin:0 0 10px'>Components <a class='small' href='/status' target='_blank' rel='noopener'>public page</a></h3>" +
      (r.components.length ? r.components.map((c) => "<div>" + esc(c.name) + ": <b>" + (c.state === "operational" ? "operational" : "outage") + "</b> · " +
        (c.uptime_percent == null ? "—" : c.uptime_percent + " %") + " over 30 days · checked " + esc(timeAgo(c.checked_at)) + "</div>").join("")
        : "<div class='muted small'>No component checks yet; the worker runs them every few minutes.</div>");
    body.append(comps);
    const al = el("div", "card card-pad"); al.style.marginTop = "16px";
    al.innerHTML = "<h3 style='margin:0 0 10px'>Open alerts</h3>" + (r.open_alerts.length ? r.open_alerts.map((a) =>
      "<div>" + esc(a.kind) + " · " + esc(a.slug || a.subject) + " · " + esc(a.detail) + " · since " + esc(timeAgo(a.opened_at)) + "</div>").join("")
      : "<div class='muted small'>None.</div>");
    body.append(al);
    const form = el("form", "card card-pad"); form.style.marginTop = "16px";
    form.innerHTML = "<h3 style='margin:0 0 10px'>New incident or maintenance</h3>" +
      "<div class='grid-2'><select class='input' name='kind'><option value='incident'>Incident</option><option value='maintenance'>Maintenance</option></select>" +
      "<select class='input' name='impact'><option>none</option><option selected>minor</option><option>major</option><option>critical</option></select></div>" +
      "<input class='input' name='title' maxlength='200' placeholder='Title' required style='margin-top:8px'>" +
      "<textarea class='input' name='body' rows='3' maxlength='4000' placeholder='First update (shown publicly)' required style='margin-top:8px'></textarea>" +
      "<label class='small'><input type='checkbox' name='notify'> Notify every project owner (major/critical incidents and maintenance only)</label>" +
      "<div style='margin-top:8px'><button class='btn primary'>Publish</button></div>";
    form.onsubmit = async (e) => {
      e.preventDefault();
      const f = new FormData(form);
      try {
        await Api.post("/api/admin/incidents", { kind: f.get("kind"), impact: f.get("impact"), title: f.get("title"), body: f.get("body"), notify: !!f.get("notify") });
        toast("Published"); K.render();
      } catch (err) { toast(err.message, "error"); }
    };
    body.append(form);
    r.incidents.forEach((i) => {
      const states = i.kind === "maintenance" ? ["scheduled", "in_progress", "completed"] : ["investigating", "identified", "monitoring", "resolved"];
      const c = el("form", "card card-pad"); c.style.marginTop = "16px";
      c.innerHTML = "<h3 style='margin:0 0 6px'>" + esc(i.title) + "</h3><div class='muted small'>" + esc(i.kind) + " · " + esc(i.status.replace("_", " ")) + " · " + esc(i.impact) + " impact</div>" +
        i.updates.map((u) => "<p class='small'><span class='muted'>" + esc(u.ts) + " · " + esc(u.status.replace("_", " ")) + "</span><br>" + esc(u.body) + "</p>").join("") +
        (i.resolved_at ? "" : "<div class='grid-2'><select class='input' name='status'>" + states.map((s) => "<option" + (s === i.status ? " selected" : "") + ">" + s + "</option>").join("") + "</select>" +
          "<input class='input' name='body' maxlength='4000' placeholder='Update text' required></div><div style='margin-top:8px'><button class='btn'>Post update</button></div>");
      c.onsubmit = async (e) => {
        e.preventDefault();
        const f = new FormData(c);
        try { await Api.post("/api/admin/incidents/" + i.id + "/updates", { status: f.get("status"), body: f.get("body") }); toast("Updated"); K.render(); }
        catch (err) { toast(err.message, "error"); }
      };
      body.append(c);
    });
  }

  // Real host numbers from /proc and statvfs, plus capacity estimates with their assumptions.
  async function platformSystem(body) {
    const r = await Api.get("/api/admin/system");
    const h = r.host, m = h.memory || {}, dk = h.disk || {}, c = r.capacity, pl = r.platform;
    const gb = (b) => b == null ? "—" : (b / 1073741824).toFixed(1) + " GB";
    const mb = (b) => b == null ? "—" : (b / 1048576).toFixed(1) + " MB";
    r.alerts.forEach((a) => body.append(el("div", "callout " + (a.level === "error" ? "warn" : "info"), svg("alert") + "<div>" + esc(a.text) + "</div>")));
    const stats = el("div", "stats");
    stats.append(stat("bolt", "CPU", h.cpu_percent == null ? "—" : h.cpu_percent + "%", h.cpu_cores + " cores · load " + (h.load[0] == null ? "—" : h.load[0].toFixed(2))),
      stat("compute", "Memory", gb(m.used_bytes) + " / " + gb(m.total_bytes), gb(m.available_bytes) + " available"),
      stat("storage", "Disk", gb(dk.used_bytes) + " / " + gb(dk.total_bytes), gb(dk.free_bytes) + " free"),
      stat("deployments", "Live sites", String(Object.values(pl.live_by_engine).reduce((x, y) => x + y, 0)), pl.building + " building · queue " + pl.queue_depth));
    body.append(stats);
    const cap = el("div", "card card-pad"); cap.style.marginTop = "16px";
    cap.innerHTML = "<h3 style='margin:0 0 10px'>Capacity estimate for this server</h3>" +
      "<div class='grid-2'>" +
      kv("Concurrent builds", String(c.concurrent_builds)).outerHTML +
      kv("Container apps (at full limit)", String(c.active_apps_guaranteed)).outerHTML +
      kv("Container apps (typical use)", String(c.active_apps_typical)).outerHTML +
      kv("Static sites (by free disk)", String(c.static_sites_by_disk)).outerHTML + "</div>" +
      "<ul class='muted small'>" + c.assumptions.map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>" +
      "<div class='muted small'>Storage: database " + mb(pl.storage.database_bytes) + " · static sites " + mb(pl.storage.static_artifacts_bytes) + " · uploads " + mb(pl.storage.uploads_bytes) + " · measured " + timeAgo(r.measured_at) + "</div>";
    body.append(cap);
    const hist = await Api.get("/api/admin/system/history?hours=24");
    const hc = el("div", "card card-pad"); hc.style.marginTop = "16px";
    hc.append(el("h3", "", "Last 24 hours"));
    const samples = hist.samples.filter((x) => x.mem_total_bytes);
    if (samples.length < 2) hc.append(el("div", "muted small", "History appears once the worker has recorded a few samples (one per minute)."));
    else {
      const W = 640, H = 120, n = samples.length;
      const pts = (f) => samples.map((x, i) => (i * W / (n - 1)).toFixed(1) + "," + (H - Math.max(0, Math.min(1, f(x))) * H).toFixed(1)).join(" ");
      hc.append(el("div", "", "<svg viewBox='0 0 " + W + " " + H + "' preserveAspectRatio='none' style='width:100%;height:140px' role='img' aria-label='Memory and CPU over 24 hours'>" +
        "<polyline fill='none' stroke='var(--accent)' stroke-width='2' points='" + pts((x) => x.mem_used_bytes / x.mem_total_bytes) + "'/>" +
        "<polyline fill='none' stroke='var(--warn)' stroke-width='2' points='" + pts((x) => (x.cpu_percent || 0) / 100) + "'/></svg>" +
        "<div class='muted small'><span style='color:var(--accent)'>■</span> memory used · <span style='color:var(--warn)'>■</span> CPU % · " + n + " samples</div>"));
    }
    body.append(hc);
  }

  function platformOverview(body, d) {
    const s = d.stats;
    const stats = el("div", "stats");
    stats.append(stat("team", "Students", String(s.students), s.admins + " admin(s)"),
      stat("projects", "Projects", String(s.projects), s.live + " live"),
      stat("deployments", "Deploys · 30d", String(s.deploys_30d), s.in_flight + " in flight"),
      stat("alert", "Failed · 30d", String(s.failed_30d), s.expired_30d + " expired"));
    body.append(stats);

    const engineCard = el("div", "card card-pad");
    const real = d.provider === "coolify";
    engineCard.innerHTML = "<div class='row'>" + svg(real ? "shield" : "bolt") +
      "<div style='flex:1'><b>Deployment engine: " + (real ? "Coolify" : "Simulator") + "</b>" +
      "<div class='muted small'>" + (real ? "Builds run on your Coolify server." :
        "Builds are simulated — nothing is actually built or hosted. Connect Coolify in Integrations for real deployments.") +
      "</div></div><a class='link' href='#/integrations'>Configure</a></div>";
    const queueRow = el("div", "row"); queueRow.style.marginTop = "14px"; queueRow.style.gap = "8px";
    ["pending", "running", "done", "failed"].forEach((k) => {
      const n = d.queue[k] || 0;
      queueRow.append(el("span", "badge " + (k === "failed" && n ? "bad" : k === "running" && n ? "warn" : ""),
        cap(k) + ": " + n));
    });
    engineCard.append(queueRow);
    body.append(engineCard);

    const grid = el("div", "layout-2"); grid.style.marginTop = "16px";
    const left = el("div", "stack");
    const fails = el("div", "card");
    fails.append(el("div", "card-head", "<div><h3>Recent failures</h3></div><div class='actions'></div>"));
    $(".actions", fails.querySelector(".card-head")).append(K.btn("View all", { cls: "ghost sm", href: "#/platform?t=deployments" }));
    if (!d.failures.length) fails.append(el("div", "card-pad muted", "No failed deployments. "));
    else {
      const ul = el("ul", "feed");
      d.failures.forEach((f) => {
        const li = el("li");
        li.innerHTML = "<span class='ico bad'>" + svg("alert", "sm") + "</span><div class='txt'><b>" +
          esc(f.project) + "</b> <span class='muted small'>#" + f.number + " · " + esc(f.owner || "") +
          "</span><div class='muted small ellipsis'>" + esc(f.error || "") + "</div></div><span class='when'>" +
          timeAgo(f.created_at) + "</span>";
        li.style.cursor = "pointer";
        li.onclick = () => go("#/projects/" + f.slug + "/deployments/" + f.id);
        ul.append(li);
      });
      fails.append(ul);
    }
    left.append(fails);

    const usage = el("div", "card");
    usage.append(el("div", "card-head", "<div><h3>Usage by student</h3></div>"));
    const ub = el("div", "card-pad");
    if (!d.usage.length) ub.innerHTML = "<p class='muted'>No activity yet.</p>";
    else {
      const max = Math.max(1, ...d.usage.map((u) => u.deploys));
      d.usage.forEach((u) => {
        const h = el("div", "hbar");
        h.innerHTML = "<span class='ellipsis' title='" + esc(u.email) + "'>" + esc(u.name) + "</span>" +
          "<div class='track'><div class='fill' style='width:" + Math.round((u.deploys / max) * 100) + "%'></div></div>" +
          "<span class='num'>" + u.deploys + "</span>";
        ub.append(h);
      });
    }
    usage.append(ub); left.append(usage);

    const right = el("div", "stack");
    const exp = el("div", "card");
    exp.append(el("div", "card-head", "<div><h3>Expiring soonest</h3><p>Automatic teardown</p></div>"));
    if (!d.expiring.length) exp.append(el("div", "card-pad muted", "Nothing live right now."));
    else {
      const ul = el("ul", "feed");
      d.expiring.forEach((x) => {
        const li = el("li");
        li.innerHTML = "<span class='ico accent'>" + svg("clock", "sm") + "</span><div class='txt'><b>" +
          esc(x.project) + "</b> <span class='muted small'>#" + x.number + "</span><div class='muted small'>" +
          esc(expiryLabel(x.expires_at) || "—") + "</div></div>";
        li.style.cursor = "pointer";
        li.onclick = () => go("#/projects/" + x.slug + "/deployments/" + x.id);
        ul.append(li);
      });
      exp.append(ul);
    }
    right.append(exp);
    const bm = el("div", "card card-pad");
    bm.innerHTML = "<h3 style='margin:0 0 10px'>Build minutes · 30d</h3><div class='stat'><div class='value'>" +
      s.build_minutes_30d + "</div><div class='foot'>across all students</div></div>";
    right.append(bm);
    grid.append(left, right);
    body.append(grid);
  }

  async function platformDeployments(body, status) {
    const seg = el("div", "seg");
    const current = status || "";
    [["", "All"], ["building", "Building"], ["ready", "Live"], ["failed", "Failed"], ["expired", "Expired"]]
      .forEach(([k, label]) => {
        const b = el("button", k === current ? "on" : "", label);
        b.onclick = async () => { clear(body); await platformDeployments(body, k); };
        seg.append(b);
      });
    const bar = el("div", "toolbar"); bar.append(seg);
    const card = el("div", "card");
    body.append(bar, card);
    const d = await Api.get("/api/admin/deployments" + (current ? "?status=" + current : ""));
    if (!d.deployments.length) { card.append(el("div", "card-pad muted", "No deployments.")); return; }
    const table = el("table", "table");
    table.innerHTML = "<thead><tr><th>Project</th><th>Owner</th><th>Status</th><th>Engine</th><th>Lifetime</th><th></th></tr></thead>";
    const tb = el("tbody");
    d.deployments.forEach((x) => {
      const tr = el("tr");
      tr.innerHTML = "<td><b>" + esc(x.project) + "</b> <span class='muted small'>#" + x.number + "</span>" +
        "<div class='muted small'>" + esc(x.branch) + " · " + timeAgo(x.created_at) + "</div></td>" +
        "<td class='muted small'>" + esc(x.owner || "—") + "</td>" +
        "<td>" + statusChip(x.status) + "</td>" +
        "<td>" + (x.is_simulated ? "<span class='badge warn'>Simulated</span>" : "<span class='badge live'>Coolify</span>") + "</td>" +
        "<td class='muted small'>" + esc(x.status === "expired" ? "expired " + timeAgo(x.expired_at) :
          (x.expires_at ? expiryLabel(x.expires_at) : "—")) + "</td>";
      const act = el("td"); act.style.textAlign = "right";
      act.append(K.btn("Open", { cls: "ghost sm", onClick: () => go("#/projects/" + x.slug + "/deployments/" + x.id) }));
      if (x.status === "ready" || x.status === "building" || x.status === "queued") {
        act.append(K.btn(x.status === "ready" ? "Expire" : "Stop", {
          cls: "danger-ghost sm", onClick: () => expireDeployment(x) }));
      }
      tr.append(act); tb.append(tr);
    });
    table.append(tb);
    const tw = el("div", "table-wrap"); tw.append(table); card.append(tw);
  }

  function expireDeployment(x) {
    confirmModal({
      title: (x.status === "ready" ? "Expire " : "Stop ") + x.project + " #" + x.number + "?",
      desc: x.status === "ready"
        ? "The deployment is torn down now and its Coolify application is stopped and deleted. Codeskys only removes applications it created itself."
        : "The running build is cancelled.",
      confirmLabel: x.status === "ready" ? "Expire now" : "Stop build", danger: true,
      onConfirm: async () => {
        const r = await Api.post("/api/admin/deployments/" + x.id + "/expire");
        toast(r.action === "expired" ? (r.note || "Deployment expired") : "Build cancelled");
        K.render();
      },
    });
  }

  async function platformProjects(body) {
    const card = el("div", "card");
    body.append(card);
    const d = await Api.get("/api/admin/projects");
    const selected = new Set();
    const toolbar = el("div", "card-pad row"); toolbar.style.flexWrap = "wrap";
    const results = el("div", "card-pad");
    const count = el("span", "muted", "0 selected");
    const buttons = [];
    let busy = false;
    const update = () => { count.textContent = selected.size + " selected"; buttons.forEach(b => b.disabled = busy || !selected.size); };
    const run = async (action) => {
      if (busy || !selected.size || !window.confirm(action + " selected projects?")) return;
      busy = true; update(); results.replaceChildren();
      try {
        for (const p of d.projects.filter(p => selected.has(p.slug))) {
          const line = el("div", "small"); results.append(line);
          try {
            if (action === "deploy" && p.source_type === "upload") throw new Error("Use Upload new files for this project.");
            const path = "/api/projects/" + encodeURIComponent(p.slug) + (action === "deploy" ? "/deploy" : "/app/" + action);
            await Api.post(path, {});
            line.textContent = p.name + ": " + (action === "deploy" ? "Deployment queued" : "Request accepted");
          } catch (e) { line.textContent = p.name + ": " + e.message; }
        }
      } finally { busy = false; update(); }
    };
    toolbar.append(K.btn("Upload project", {cls:"accent", href:"#/new?tab=upload"}), K.btn("New project", {href:"#/new"}), count);
    for (const action of ["deploy", "start", "stop", "restart"]) {
      const button = K.btn(action[0].toUpperCase()+action.slice(1)+" selected", {cls:"sm", onClick:()=>run(action)});
      buttons.push(button); toolbar.append(button);
    }
    toolbar.append(K.btn("Refresh", {onClick:()=>K.render()}));
    card.append(toolbar, results); update();
    if (!d.projects.length) { card.append(el("div", "card-pad muted", "No projects yet.")); return; }
    const table = el("table", "table");
    table.innerHTML = "<thead><tr><th>Select</th><th>Project</th><th>Owner</th><th>Repository</th><th>Limits</th><th>TTL</th><th>Deploys</th><th>Actions</th></tr></thead>";
    const tb = el("tbody");
    d.projects.forEach((p) => {
      const tr = el("tr", "click");
      tr.innerHTML = "<td><div class='row'>" + fwLogo(p.framework) + "<div><b>" + esc(p.name) + "</b>" +
        (p.live ? " <span class='badge live'>Live</span>" : "") + (p.is_paused ? " <span class='badge warn'>Paused</span>" : "") +
        "</div></div></td><td class='muted small'>" + esc(p.owner || "—") + "</td>" +
        "<td class='muted small'>" + esc(p.repo_full_name) + (p.is_private ? " <span class='badge'>Private</span>" : "") + "</td>" +
        "<td class='muted small mono'>" + esc(p.limits_memory) + " / " + esc(p.limits_cpus) + " CPU</td>" +
        "<td class='muted small'>" + p.ttl_hours + "h</td><td>" + p.deploys + "</td>";
      const cell = el("td"); const check = el("input"); check.type = "checkbox";
      check.setAttribute("aria-label", "Select " + p.name);
      check.onchange = () => { if (check.checked) selected.add(p.slug); else selected.delete(p.slug); update(); };
      cell.append(check); tr.prepend(cell);
      const actions = el("td");
      actions.append(K.btn("Open", {cls:"sm", href:"#/projects/"+p.slug}));
      if (p.source_type === "upload") actions.append(K.btn("Upload new files", {cls:"sm", onClick:()=>openUploadModal(p)}));
      tr.append(actions);
      tb.append(tr);
    });
    table.append(tb);
    const tw = el("div", "table-wrap"); tw.append(table); card.append(tw);
  }

  async function platformQueue(body) {
    const card = el("div", "card");
    card.append(el("div", "card-head", "<div><h3>Job queue</h3><p>Deployments and scheduled teardowns are durable jobs — they survive a restart.</p></div>"));
    body.append(card);
    const d = await Api.get("/api/admin/queue");
    if (!d.jobs.length) { card.append(el("div", "card-pad muted", "The queue is empty.")); return; }
    const table = el("table", "table");
    table.innerHTML = "<thead><tr><th>#</th><th>Kind</th><th>State</th><th>Attempts</th><th>Worker</th><th>Error</th><th></th></tr></thead>";
    const tb = el("tbody");
    d.jobs.forEach((j) => {
      const tr = el("tr");
      const cls = j.state === "failed" ? "bad" : j.state === "running" ? "warn" : j.state === "done" ? "live" : "";
      tr.innerHTML = "<td class='mono'>" + j.id + "</td><td>" + esc(j.kind) + "</td>" +
        "<td><span class='badge " + cls + "'>" + esc(j.state) + "</span></td>" +
        "<td>" + j.attempts + " / " + j.max_attempts + "</td>" +
        "<td class='muted small ellipsis' style='max-width:160px'>" + esc(j.locked_by || "—") + "</td>" +
        "<td class='muted small ellipsis' style='max-width:260px'>" + esc(j.last_error || "") + "</td>";
      const act = el("td"); act.style.textAlign = "right";
      if (j.state === "failed") act.append(K.btn("Retry", { cls: "sm", icon: "refresh", onClick: async () => {
        try { await Api.post("/api/admin/queue/" + j.id + "/retry"); toast("Job queued again"); K.render(); }
        catch (e) { toast(e.message, "error"); } } }));
      tr.append(act); tb.append(tr);
    });
    table.append(tb);
    const tw = el("div", "table-wrap"); tw.append(table); card.append(tw);
  }

  function platformSettings(body, d) {
    const card = settingCard("Deployment defaults", "Applied to newly created projects.");
    const ttl = el("div", "field");
    ttl.innerHTML = "<label>Deployment lifetime (hours)</label><div class='hint'>Every deployment is automatically stopped and deleted once it reaches this age.</div>";
    const ttlI = el("input", "input"); ttlI.type = "number"; ttlI.min = "1"; ttlI.max = "720";
    ttlI.value = d.settings.default_ttl_hours; ttl.append(ttlI);
    card.body.append(ttl);
    card.save(async () => { await Api.post("/api/admin/settings", { default_ttl_hours: ttlI.value }); });

    const limits = el("div", "card setting");
    limits.append(el("div", "card-head", "<div><h3>Build isolation</h3><p>Applied to every Coolify application Codeskys creates.</p></div>"));
    const lb = el("div", "card-pad");
    lb.innerHTML = "<div class='grid-2'>" +
      "<div class='field'><label>Memory limit</label><input class='input mono' value='" + esc(d.settings.build_memory) + "' disabled></div>" +
      "<div class='field'><label>CPU limit</label><input class='input mono' value='" + esc(d.settings.build_cpus) + "' disabled></div></div>";
    const co = el("div", "callout info");
    co.innerHTML = svg("shield") + "<div>Set with <b>KOVA_BUILD_MEMORY</b> and <b>KOVA_BUILD_CPUS</b> in the environment. Student code is never executed by the Codeskys process — it only ever runs inside Coolify's containers on your server.</div>";
    lb.append(co);
    const worker = el("div", "callout " + (d.settings.inline_worker ? "warn" : "live"));
    worker.innerHTML = svg("info") + "<div>" + (d.settings.inline_worker
      ? "The queue worker runs <b>inside the web process</b>. Fine for one machine; for production set <b>KOVA_INLINE_WORKER=0</b> and run <b>python manage.py worker</b> separately."
      : "The queue worker runs as a <b>separate process</b>.") + "</div>";
    lb.append(worker);
    limits.append(lb);
    const stack = el("div", "stack");
    stack.append(card.card, limits);
    body.append(stack);
  }

  // ---------------------------------------------------------------- PLATFORM FEATURE CENTRE
  K.route("platform-suite", async () => {
    K.setNav("platform-suite");
    K.setCrumbs([{ label: "Platform" }, { label: "Features" }]);
    const head = K.pageHead("The Codeskys platform", "One workspace for deploying, managing and understanding your applications.", [
      K.btn("New project", { cls: "accent", icon: "plus", href: "#/new" })
    ]);
    const intro = el("div", "callout info");
    intro.innerHTML = svg("info") + "<div><b>Feature availability is shown honestly.</b> Deployment, previews, analytics and security controls use Codeskys's existing backend. Features that need extra infrastructure are marked as requiring setup; they are not simulated as working services.</div>";
    const items = [
      { id:"agents", icon:"⚙", title:"Agent runners", desc:"Queue, execute and recover deployment build jobs with worker leases, retries and build logs.", state:"Available", cls:"ready", action:"#/deployments", label:"View build activity", detail:"Codeskys's durable job worker runs deployment jobs and retries recoverable failures. It is not a general-purpose AI agent runner." },
      { id:"previews", icon:"◫", title:"Deploy previews", desc:"Create preview deployments alongside production and inspect their build status and logs.", state:"Available", cls:"ready", action:"#/projects", label:"Open projects", detail:"Preview deployments are supported by the existing project deployment workflow. Each preview is a separate deployment target." },
      { id:"ai", icon:"✧", title:"AI gateway", desc:"A central gateway for routing and observing AI model requests from your applications.", state:"Provider required", cls:"setup", action:"", label:"View requirements", detail:"The gateway (routing, token budgets, usage records) is built but off on this server: an administrator has to add an AI provider in Platform → AI gateway. No AI requests are routed until then." },
      { id:"functions", icon:"λ", title:"Functions", desc:"Run backend application code as managed functions with logs and deployment lifecycle.", state:"Runtime required", cls:"setup", action:"", label:"View requirements", detail:"Functions (HTTP, scheduled, background) are built but need the isolated function runner, which is not running on this server yet." },
      { id:"database", icon:"▤", title:"Database", desc:"Connect application databases and manage credentials without exposing secrets.", state:"Database provider required", cls:"setup", action:"#/integrations", label:"Open integrations", detail:"Managed PostgreSQL, pgvector, MySQL, MariaDB, Redis and MongoDB are built but need the shared database servers, which are not running on this server yet." },
      { id:"observability", icon:"⌁", title:"Observability", desc:"Track deployment volume, success rate, build performance, activity and logs.", state:"Available", cls:"ready", action:"#/analytics", label:"Open analytics", detail:"Codeskys provides deployment analytics, build duration metrics, activity history and per-deployment build logs. Application-level traces and live infrastructure metrics are not yet included." },
      { id:"security", icon:"◇", title:"Security", desc:"Account protection, access control, encrypted provider tokens, CSRF and rate limits.", state:"Available", cls:"ready", action:"#/settings?tab=security", label:"Open security settings", detail:"Codeskys includes password hashing, session protection, CSRF checks, role-based authorization, rate limiting and encrypted Git provider tokens. Environment-variable encryption and independent security review remain outstanding." },
      { id:"edge", icon:"◎", title:"Edge network", desc:"Serve applications through a distributed CDN with edge caching and routing.", state:"CDN required", cls:"setup", action:"#/integrations", label:"View integrations", detail:"Codeskys currently deploys through its configured deployment server. It does not operate a global edge network. A CDN or edge provider and DNS configuration are required." }
    ];
    // Real state from the server (kova.status.capabilities), not fixed labels.
    const caps = (await Api.get("/api/platform/status")).capabilities || {};
    const live = (id, on, action, label, detail) => { const it = items.find((x) => x.id === id); if (on) Object.assign(it, { state: "Available", cls: "ready", action, label, detail }); };
    live("ai", caps.ai, "#/projects", "Open a project", "AI requests go through the Codeskys gateway with per-plan token budgets and usage records.");
    live("functions", caps.functions, "#/projects", "Open a project", "HTTP, scheduled and background functions run in an isolated runner with logs and versions.");
    live("database", (caps.databases || []).length, "#/projects", "Open a project", "Managed " + (caps.databases || []).join(", ") + " with generated credentials, backups and private networking.");
    const edge = items.find((x) => x.id === "edge");
    Object.assign(edge, { title: "Proxy, HTTPS and caching", desc: "Routing, automatic HTTPS, compression, image resizing and cache purge on the Codeskys server.",
      state: "Available · single server", cls: "ready", action: "#/projects", label: "Open a project",
      detail: "Runs on one server. It is not a multi-region CDN." });
    const grid = el("div", "kova-feature-grid");
    items.forEach((it) => {
      const card = el("article", "card kova-feature-card");
      card.innerHTML = "<div class='kova-feature-top'><span class='kova-feature-icon'>" + it.icon + "</span><span class='kova-feature-state " + it.cls + "'>" + esc(it.state) + "</span></div><h3>" + esc(it.title) + "</h3><p>" + esc(it.desc) + "</p>";
      const foot = el("div", "kova-feature-foot");
      const action = el("button", "btn " + (it.cls === "ready" ? "accent" : "ghost"), it.label + " ↗");
      action.onclick = () => {
        if (it.action) { go(it.action); return; }
        const body = el("div", "card-pad");
        body.append(el("p", "", esc(it.detail)));
        body.append(el("div", "callout warn", svg("info") + "<div>This feature is not live yet. Codeskys will not display demo data or claim it is operational.</div>"));
        openModal({ title: it.title, desc: "Current implementation status", body, foot: [K.btn("Close", { cls:"ghost", onClick: closeLayer })] });
      };
      foot.append(action); card.append(foot); grid.append(card);
    });
    const note = el("div", "callout warn");
    note.innerHTML = svg("info") + "<div><b>Live deployment requirement:</b> Real builds and public URLs require a reachable deployment server, a VPS, domain/DNS and provider credentials. Until connected, Codeskys's simulator is clearly labelled and does not publish real websites.</div>";
    setView(view(head, intro, grid, note));
  });

  // ---------------------------------------------------------------- BOOT
  (async function boot() {
    let me;
    try { me = await Api.init(); }
    catch (_) { location.assign("/login"); return; }
    if (!me.user) { location.assign("/login"); return; }
    State.user = me.user;
    initChrome();
    try { State.status = await Api.get("/api/platform/status"); } catch (_) { State.status = {}; }
    buildSidebar();
    // Keep regular users' screens free of internal warnings (see softenWarnings).
    let softenQueued = false;
    new MutationObserver(() => { if (softenQueued) return; softenQueued = true; requestAnimationFrame(() => { softenQueued = false; softenWarnings(document.body); }); })
      .observe(document.body, { childList: true, subtree: true });
    window.addEventListener("hashchange", () => { stopPoll(); K.render(); });
    await K.render();
    refreshNotifBadge();
    setInterval(refreshNotifBadge, 60000);
  })();
})();
