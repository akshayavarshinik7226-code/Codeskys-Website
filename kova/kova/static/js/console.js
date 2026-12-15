/* Project console pages backed by kova/projectdata.py: Data & storage (#/projects/<slug>/storage) and Reviews
   (#/projects/<slug>/reviews), plus the data table every console section uses (search, filters, sortable columns,
   pagination, expandable rows). Every number shown comes from the API; when the server has no data for something,
   the page says so instead of drawing a placeholder. */
(function () {
  "use strict";
  const K = window.Codeskys;
  const { el, esc, svg, timeAgo, dateTime, duration, toast } = K;
  const size = (b) => b == null ? "—" : b >= 1073741824 ? (b / 1073741824).toFixed(2) + " GB" : b >= 1048576 ? (b / 1048576).toFixed(2) + " MB" : b >= 1024 ? (b / 1024).toFixed(1) + " KB" : b + " B";
  const num = (n) => n == null ? "—" : Number(n).toLocaleString();
  const SEV = ["critical", "high", "medium", "low", "info"];
  const SEV_TONE = { critical: "bad", high: "bad", medium: "warn", low: "info", info: "" };
  const sevBadge = (s) => "<span class='badge " + SEV_TONE[s] + " sev-" + s + "'>" + esc(s) + "</span>";

  // ------------------------------------------------------------------ data table
  // columns: [{ key, label, render(row) -> html, sort(row) -> value, cls, width }]
  // filters: [{ key, label, options: [[value, label]], match(row, value) }]
  function dataTable({ columns, rows, searchText, filters = [], pageSize = 25, expand, empty = "Nothing to show.", initialSort, toolbar }) {
    const wrap = el("div", "dt");
    const bar = el("div", "dt-bar");
    const q = el("input", "input dt-search"); q.type = "search"; q.placeholder = "Search"; q.setAttribute("aria-label", "Search");
    if (searchText) bar.append(q);
    const fsel = filters.map((f) => {
      const s = el("select", "input dt-filter"); s.setAttribute("aria-label", f.label);
      s.innerHTML = "<option value=''>" + esc(f.label) + ": all</option>" + f.options.map(([v, l]) => "<option value='" + esc(v) + "'>" + esc(l) + "</option>").join("");
      bar.append(s); return s;
    });
    const count = el("span", "muted small dt-count"); bar.append(el("span", "spacer"), count);
    if (toolbar) bar.append(toolbar);
    const scroller = el("div", "dt-scroll");
    const table = el("table", "table dt-table");
    const pager = el("div", "dt-pager");
    scroller.append(table); wrap.append(bar, scroller, pager);
    let sort = initialSort || null, page = 0;
    const open = new Set();

    function visible() {
      const term = q.value.trim().toLowerCase();
      let out = rows.filter((r) => (!term || searchText(r).toLowerCase().includes(term)) &&
        filters.every((f, i) => !fsel[i].value || f.match(r, fsel[i].value)));
      if (sort) {
        const col = columns.find((c) => c.key === sort.key);
        const val = col.sort || ((r) => r[col.key]);
        out = out.slice().sort((a, b) => { const x = val(a), y = val(b); const c = x == null ? 1 : y == null ? -1 : x < y ? -1 : x > y ? 1 : 0; return sort.dir * c; });
      }
      return out;
    }
    function draw() {
      const list = visible();
      const pages = Math.max(1, Math.ceil(list.length / pageSize));
      page = Math.min(page, pages - 1);
      const slice = list.slice(page * pageSize, (page + 1) * pageSize);
      count.textContent = list.length === rows.length ? num(rows.length) + " item" + (rows.length === 1 ? "" : "s") : num(list.length) + " of " + num(rows.length);
      table.innerHTML = "";
      const head = el("tr");
      if (expand) head.append(el("th", "dt-x"));
      columns.forEach((c) => {
        const th = el("th", (c.cls || "") + (c.sortable === false ? "" : " dt-sort"), esc(c.label) + (sort && sort.key === c.key ? (sort.dir > 0 ? " ▲" : " ▼") : ""));
        if (c.width) th.style.width = c.width;
        if (c.sortable !== false) { th.tabIndex = 0; th.setAttribute("role", "button");
          th.onclick = th.onkeydown = (e) => { if (e.type === "keydown" && e.key !== "Enter") return; sort = sort && sort.key === c.key ? { key: c.key, dir: -sort.dir } : { key: c.key, dir: 1 }; draw(); }; }
        head.append(th);
      });
      const thead = el("thead"); thead.append(head); table.append(thead);
      const tb = el("tbody");
      if (!slice.length) { const tr = el("tr"); const td = el("td", "muted dt-empty", esc(empty)); td.colSpan = columns.length + (expand ? 1 : 0); tr.append(td); tb.append(tr); }
      slice.forEach((r, i) => {
        const id = page * pageSize + i + ":" + JSON.stringify(columns.map((c) => r[c.key])).slice(0, 200);
        const tr = el("tr", expand ? "click" : "");
        if (expand) { const x = el("td", "dt-x", svg("chevron", "sm")); if (open.has(id)) x.classList.add("on"); tr.append(x); }
        columns.forEach((c) => tr.append(el("td", c.cls || "", c.render ? c.render(r) : esc(r[c.key] == null ? "—" : r[c.key]))));
        tb.append(tr);
        if (expand) {
          tr.onclick = (e) => { if (e.target.closest("a,button")) return; open.has(id) ? open.delete(id) : open.add(id); draw(); };
          if (open.has(id)) { const dr = el("tr", "dt-detail"); const td = el("td"); td.colSpan = columns.length + 1; td.append(expand(r)); dr.append(td); tb.append(dr); }
        }
      });
      table.append(tb);
      pager.innerHTML = "";
      if (pages > 1) {
        const prev = K.btn("Previous", { cls: "ghost sm", onClick: () => { page--; draw(); } }); prev.disabled = page === 0;
        const next = K.btn("Next", { cls: "ghost sm", onClick: () => { page++; draw(); } }); next.disabled = page >= pages - 1;
        pager.append(prev, el("span", "muted small", "Page " + (page + 1) + " of " + pages), next);
      }
    }
    q.oninput = () => { page = 0; draw(); };
    fsel.forEach((s) => (s.onchange = () => { page = 0; draw(); }));
    draw();
    wrap.redraw = (newRows) => { rows = newRows; draw(); };
    return wrap;
  }
  K.dataTable = dataTable;

  function tabs(slug, page, current, list) {
    const t = el("div", "tabs console-tabs");
    list.forEach(([k, label]) => { const a = el("a", k === current ? "on" : "", esc(label)); a.href = "#/projects/" + slug + "/" + page + (k ? "?tab=" + k : ""); t.append(a); });
    return t;
  }
  const kpis = (items) => { const k = el("div", "mc-kpis"); items.forEach(([l, v, f, tone]) => k.append(el("div", "mc-kpi " + (tone || ""), "<span>" + esc(l) + "</span><b>" + esc(v) + "</b><small>" + esc(f || "") + "</small>"))); return k; };
  const panel = (title, sub) => { const c = el("div", "card"); c.append(el("div", "card-head", "<div><h3>" + esc(title) + "</h3>" + (sub ? "<p>" + esc(sub) + "</p>" : "") + "</div><div class='actions'></div>")); return c; };
  const unavailable = (msg) => el("div", "callout info", svg("info") + "<div>" + esc(msg) + "</div>");

  // ------------------------------------------------------------------ Data & storage
  const STORAGE_TABS = [["", "Overview"], ["files", "Files"], ["datasets", "Datasets"], ["volumes", "Persistent volumes"], ["objects", "Object storage"], ["databases", "Databases"]];

  function historyChart(history) {
    // Cumulative bytes stored after each deployment (real archive sizes, oldest first).
    if (history.length < 2) return null;
    const w = 640, h = 140, pad = 28, max = Math.max(...history.map((x) => x.cumulative_bytes)) || 1;
    const step = (w - pad * 2) / (history.length - 1);
    const pts = history.map((x, i) => [pad + i * step, h - pad - (x.cumulative_bytes / max) * (h - pad * 2)]);
    const svgEl = "<svg class='st-chart' viewBox='0 0 " + w + " " + h + "' role='img' aria-label='Storage after each deployment'>" +
      "<polyline fill='none' stroke='currentColor' stroke-width='2' points='" + pts.map((p) => p.join(",")).join(" ") + "'/>" +
      pts.map((p, i) => "<circle cx='" + p[0] + "' cy='" + p[1] + "' r='3' fill='currentColor'><title>#" + history[i].deployment + " · " + size(history[i].cumulative_bytes) + "</title></circle>").join("") +
      "<text x='" + pad + "' y='" + (h - 6) + "' class='st-axis'>#" + history[0].deployment + "</text>" +
      "<text x='" + (w - pad) + "' y='" + (h - 6) + "' text-anchor='end' class='st-axis'>#" + history[history.length - 1].deployment + "</text>" +
      "<text x='4' y='" + (pad - 8) + "' class='st-axis'>" + size(max) + "</text></svg>";
    return el("div", "card-pad", svgEl);
  }

  async function storageOverview(p, body) {
    const o = await Api.get("/api/projects/" + p.slug + "/storage/overview");
    const d = o.disk;
    body.append(kpis([
      ["Project storage", size(o.project.used_bytes), o.project.archives + " source snapshot" + (o.project.archives === 1 ? "" : "s") + (o.project.site_files ? " · " + num(o.project.site_files) + " published files" : "")],
      ["Deployed source", o.source.files ? num(o.source.files) + " files" : "—", o.source.files ? num(o.source.directories) + " directories · " + size(o.source.unpacked_bytes) + " unpacked" : "no snapshot"],
      ["Upload limit used", o.limits.upload_used_pct == null ? "—" : o.limits.upload_used_pct + "%", "of " + size(o.limits.upload_bytes) + " · max " + num(o.limits.upload_files) + " files", o.limits.upload_used_pct > 80 ? "warn" : ""],
      ["Server disk", d ? d.used_pct + "% used" : "—", d ? size(d.free_bytes) + " free of " + size(d.total_bytes) : "not readable", d && d.used_pct > 90 ? "bad" : d && d.used_pct > 80 ? "warn" : ""],
    ]));
    if (!o.available) body.append(unavailable(o.reason));
    if (o.history.length) {
      const c = panel("Storage growth", "Source snapshot size kept after each deployment (cumulative).");
      const ch = historyChart(o.history);
      if (ch) c.append(ch); else c.append(el("div", "card-pad muted small", "One deployment so far: growth appears after the next one."));
      body.append(c);
    }
    const c = panel("Stored artifacts", "Source snapshots kept per deployment (newest 5). They are removed when the deployment expires or the project is deleted.");
    c.append(dataTable({
      rows: o.artifacts, empty: "No artifacts are stored for this project.",
      columns: [
        { key: "deployment", label: "Deployment", render: (r) => "<a class='link' href='#/projects/" + esc(p.slug) + "/deployments/" + r.id + "'>#" + r.deployment + "</a>" },
        { key: "status", label: "Status", render: (r) => K.statusChip(r.status) },
        { key: "target", label: "Target" },
        { key: "at", label: "Stored", render: (r) => esc(dateTime(r.at)) },
        { key: "bytes", label: "Size", render: (r) => esc(size(r.bytes)), cls: "num" },
        { key: "sha1", label: "SHA-1 (as uploaded)", render: (r) => "<code class='small'>" + esc((r.sha1 || "—").slice(0, 16)) + "</code>", sortable: false },
      ],
    }));
    body.append(c);
  }

  function fileExplorer(p, data) {
    const wrap = el("div", "stack");
    const files = data.files;
    const dirs = new Map();                // folder -> {files, bytes}
    files.forEach((f) => { const parts = f.path.split("/"); for (let i = 1; i < parts.length; i++) { const d = parts.slice(0, i).join("/"); const e = dirs.get(d) || { files: 0, bytes: 0 }; e.files++; e.bytes += f.bytes; dirs.set(d, e); } });
    let cwd = "";
    const crumbs = el("div", "row wrap fx-crumbs");
    const verifyOut = el("div");
    const verify = data.can_download ? K.btn("Verify integrity", { cls: "ghost sm", icon: "check", onClick: async () => {
      K.spin(verify, "Verifying…");
      try {
        const v = await Api.post("/api/projects/" + p.slug + "/storage/files/verify");
        verifyOut.innerHTML = "";
        const ok = v.archive_ok && v.matches_upload !== false;
        verifyOut.append(el("div", "callout " + (ok ? "info" : "bad"), svg(ok ? "check" : "alert") + "<div><b>" + (ok ? "Intact." : "Integrity problem.") + "</b> " +
          num(v.members_checked) + " members re-checked against their CRC-32" + (v.first_bad_member ? "; first damaged: <code>" + esc(v.first_bad_member) + "</code>" : "") +
          ". SHA-1 <code>" + esc(v.sha1.slice(0, 16)) + "…</code> " + (v.matches_upload === true ? "matches the digest recorded at upload" : v.matches_upload === false ? "<b>differs from</b> the digest recorded at upload" : "(no digest was recorded for this deployment)") +
          " · " + esc(duration(v.duration_ms)) + "</div>"));
      } catch (e) { toast(e.message, "error"); }
      K.unspin(verify);
    } }) : null;
    const listHost = el("div");
    const kinds = [...new Set(files.map((f) => f.kind))].sort();
    function rowsFor() {
      const prefix = cwd ? cwd + "/" : "";
      const sub = new Map();
      const out = [];
      files.forEach((f) => {
        if (!f.path.startsWith(prefix)) return;
        const rest = f.path.slice(prefix.length);
        if (rest.includes("/")) { const name = rest.split("/")[0]; if (!sub.has(name)) { const s = dirs.get(prefix + name); sub.set(name, true); out.push({ dir: true, name, path: prefix + name, kind: "folder", bytes: s.bytes, files: s.files }); } }
        else out.push({ ...f, name: rest });
      });
      return out;
    }
    const table = dataTable({
      rows: rowsFor(), pageSize: 50, empty: "This folder is empty.",
      searchText: (r) => r.path,
      filters: [{ key: "kind", label: "Type", options: [["folder", "folder"], ...kinds.map((k) => [k, k])], match: (r, v) => r.kind === v }],
      initialSort: { key: "name", dir: 1 },
      columns: [
        { key: "name", label: "Name", sort: (r) => (r.dir ? "0" : "1") + r.name.toLowerCase(), render: (r) => r.dir
          ? "<a class='link fx-dir' data-path='" + esc(r.path) + "'>" + svg("folder", "sm") + " " + esc(r.name) + "/</a>"
          : "<span class='mono small'>" + esc(r.name) + "</span>" },
        { key: "kind", label: "Type", render: (r) => "<span class='badge'>" + esc(r.kind) + "</span>" + (r.ext ? " <span class='muted small'>" + esc(r.ext) + "</span>" : "") },
        { key: "bytes", label: "Size", cls: "num", render: (r) => esc(size(r.bytes)) + (r.dir ? " <span class='muted small'>· " + num(r.files) + " files</span>" : "") },
        { key: "compressed_bytes", label: "Stored", cls: "num", render: (r) => r.dir ? "" : esc(size(r.compressed_bytes)) },
        { key: "modified", label: "Modified", render: (r) => r.dir ? "" : esc(r.modified ? r.modified.replace("T", " ") : "—") },
        { key: "crc32", label: "CRC-32", sortable: false, render: (r) => r.dir ? "" : "<code class='small'>" + esc(r.crc32) + "</code>" },
        { key: "mode", label: "Permissions", sortable: false, render: (r) => r.dir ? "" : esc(r.mode || "—") },
        { key: "dl", label: "", sortable: false, render: (r) => r.dir || !data.can_download ? "" :
          "<a class='btn ghost sm' download href='/api/projects/" + esc(p.slug) + "/storage/files/raw?path=" + encodeURIComponent(r.path) + "'>" + svg("download", "sm") + "</a>" },
      ],
    });
    function draw() {
      crumbs.innerHTML = "";
      const parts = cwd ? cwd.split("/") : [];
      const root = el("a", "link", esc(data.root || "project")); root.onclick = () => { cwd = ""; draw(); }; crumbs.append(root);
      parts.forEach((part, i) => { crumbs.append(el("span", "muted", "/")); const a = el("a", "link", esc(part)); a.onclick = () => { cwd = parts.slice(0, i + 1).join("/"); draw(); }; crumbs.append(a); });
      table.redraw(rowsFor());
    }
    // A search looks through every folder, not just the open one.
    const searchBox = table.querySelector(".dt-search");
    searchBox.placeholder = "Search all paths";
    searchBox.addEventListener("input", () => table.redraw(searchBox.value.trim() ? files.map((f) => ({ ...f, name: f.path })) : rowsFor()));
    table.addEventListener("click", (e) => { const a = e.target.closest(".fx-dir"); if (a) { cwd = a.dataset.path; searchBox.value = ""; draw(); } });
    const head = el("div", "row wrap");
    head.append(el("span", "muted small", "Deployment #" + data.deployment.number + " · " + num(files.length) + " files · " + num(dirs.size) + " folders"), el("span", "spacer"));
    if (verify) head.append(verify);
    listHost.append(table);
    wrap.append(head, crumbs, verifyOut, listHost);
    draw();
    wrap.go = (path) => { cwd = path; searchBox.value = ""; draw(); };      // for a directory tree next to it (modules.js)
    return wrap;
  }

  async function storageFiles(p, body) {
    const data = await Api.get("/api/projects/" + p.slug + "/storage/files");
    if (!data.available) return body.append(unavailable(data.reason));
    const c = panel("File explorer", "The deployed source as stored by Codeskys. Files open as downloads and are never run in the browser.");
    const pad = el("div", "card-pad"); pad.append(fileExplorer(p, data)); c.append(pad); body.append(c);
  }

  const VALID_TONE = { valid: "live", warning: "warn", invalid: "bad", not_checked: "" };
  async function storageDatasets(p, body) {
    const d = await Api.get("/api/projects/" + p.slug + "/storage/datasets");
    if (!d.available) return body.append(unavailable(d.reason));
    const rows = d.datasets;
    body.append(kpis([
      ["Datasets", num(rows.length), "data files in deployment #" + d.deployment.number],
      ["Total size", size(rows.reduce((a, r) => a + r.bytes, 0)), [...new Set(rows.map((r) => r.format))].slice(0, 4).join(", ") || "—"],
      ["Validation issues", num(rows.filter((r) => r.validation === "warning" || r.validation === "invalid").length), "files that do not parse cleanly", rows.some((r) => r.validation === "invalid") ? "bad" : ""],
      ["Integrity", rows.some((r) => r.integrity === "corrupt") ? "Damaged" : rows.length ? "Intact" : "—", num(rows.filter((r) => r.integrity === "ok").length) + " CRC-checked", rows.some((r) => r.integrity === "corrupt") ? "bad" : ""],
    ]));
    const c = panel("Dataset inventory", "Formats, structure and validation read from the files themselves. Versions compare the stored deployments.");
    c.append(dataTable({
      rows, empty: "This deployment contains no data files.", searchText: (r) => r.path + " " + r.format,
      filters: [{ key: "validation", label: "Validation", options: [["valid", "valid"], ["warning", "warning"], ["invalid", "invalid"], ["not_checked", "not checked"]], match: (r, v) => r.validation === v },
                { key: "format", label: "Format", options: [...new Set(rows.map((r) => r.format))].map((f) => [f, f]), match: (r, v) => r.format === v }],
      columns: [
        { key: "path", label: "Dataset", render: (r) => "<b>" + esc(r.name) + "</b><div class='muted small mono'>" + esc(r.path) + "</div>" },
        { key: "format", label: "Format" },
        { key: "bytes", label: "Size", cls: "num", render: (r) => esc(size(r.bytes)) },
        { key: "rows", label: "Rows", cls: "num", render: (r) => esc(num(r.rows)) },
        { key: "columns", label: "Columns", cls: "num", render: (r) => esc(num(r.columns)) },
        { key: "validation", label: "Validation", render: (r) => "<span class='badge " + VALID_TONE[r.validation] + "'>" + esc(r.validation.replace("_", " ")) + "</span>" },
        { key: "integrity", label: "Integrity", render: (r) => "<span class='badge " + (r.integrity === "ok" ? "live" : r.integrity === "corrupt" ? "bad" : "") + "'>" + esc(r.integrity.replace("_", " ")) + "</span>" },
        { key: "version", label: "Version", cls: "num", render: (r) => "v" + r.version },
        { key: "used_by", label: "Used by", sort: (r) => r.used_by.length, render: (r) => r.used_by.length ? num(r.used_by.length) + " file" + (r.used_by.length === 1 ? "" : "s") : "<span class='muted'>none found</span>" },
      ],
      expand: (r) => {
        const x = el("div", "dt-more");
        x.innerHTML = "<div class='kvgrid'>" +
          "<div><span>Validation</span><b>" + esc(r.detail || "—") + "</b></div>" +
          "<div><span>CRC-32</span><code>" + esc(r.crc32) + "</code></div>" +
          "<div><span>Modified</span><b>" + esc(r.modified ? r.modified.replace("T", " ") : "—") + "</b></div>" +
          "<div><span>First seen</span><b>" + (r.first_seen ? "deployment #" + r.first_seen : "—") + "</b></div></div>" +
          (r.header ? "<p class='small muted'>Columns / keys</p><div class='row wrap'>" + r.header.map((h) => "<code class='small'>" + esc(h) + "</code>").join(" ") + "</div>" : "") +
          (r.used_by.length ? "<p class='small muted'>Referenced by</p><div class='row wrap'>" + r.used_by.map((u) => "<code class='small'>" + esc(u) + "</code>").join(" ") + "</div>" : "") +
          (r.history.length ? "<p class='small muted'>Stored versions</p><table class='table'><thead><tr><th>Deployment</th><th>CRC-32</th><th>Size</th></tr></thead><tbody>" +
            r.history.map((h) => "<tr><td>#" + h.deployment + "</td><td><code>" + esc(h.crc32) + "</code></td><td>" + esc(size(h.bytes)) + "</td></tr>").join("") + "</tbody></table>" : "");
        return x;
      },
    }));
    body.append(c);
  }

  K.storagePages = { files: storageFiles, datasets: storageDatasets, explorer: fileExplorer };
  K.route("projects/:slug/storage", (a, params) => K.projectShell(a.slug, "storage", async (p, body) => {
    const tab = params.tab || "";
    body.append(tabs(p.slug, "storage", tab, STORAGE_TABS));
    if (tab === "files") return storageFiles(p, body);
    if (tab === "datasets") return storageDatasets(p, body);
    if (tab === "volumes") return body.append(await K.volumesCard(p));
    if (tab === "objects") return body.append(await K.storageCard(p));
    if (tab === "databases") return body.append(await K.databasesCard(p));
    return storageOverview(p, body);
  }));

  // ------------------------------------------------------------------ Reviews
  const sevCounts = (c) => SEV.filter((s) => c[s]).map((s) => sevBadge(s).replace(">" + s + "<", ">" + c[s] + " " + s + "<")).join(" ") || "<span class='badge live'>no findings</span>";

  function reviewDetail(p, r, body) {
    const f = r.facts || {};
    body.append(kpis(SEV.map((s) => [s, String(r.counts[s] || 0), s === "info" ? "observations" : "findings", r.counts[s] && SEV_TONE[s]])));
    const meta = panel("Review #" + r.id, "Run " + dateTime(r.created_at) + " · " + duration(r.duration_ms) + " · scope: " + r.scope.join(", ") +
      (r.source_deployment ? " · source of deployment #" + r.source_deployment.number : ""));
    const g = el("div", "card-pad kvgrid");
    const add = (k, v) => g.append(el("div", "", "<span>" + esc(k) + "</span><b>" + esc(v == null || v === "" ? "—" : v) + "</b>"));
    add("Project type", f.label); add("Framework", f.framework); add("Application root", f.root_dir ? f.root_dir + "/" : f.label ? "top of the upload" : "");
    add("Start command", f.settings && f.settings.start); add("Install", f.settings && f.settings.install); add("Runtime", f.settings && f.settings.runtime);
    add("Files", f.files != null ? num(f.files) + " (" + (f.unpacked || "") + ")" : ""); add("Services", f.services && f.services.length ? f.services.join(", ") : "none detected");
    meta.append(g); body.append(meta);
    if (r.comparison) {
      const cmp = r.comparison;
      const c = panel("Compared with review #" + cmp.against, dateTime(cmp.against_at));
      const pad = el("div", "card-pad row wrap");
      pad.append(el("span", "badge " + (cmp.new.length ? "warn" : ""), cmp.new.length + " new"), el("span", "badge live", cmp.resolved.length + " resolved"), el("span", "badge", cmp.unchanged + " unchanged"));
      c.append(pad);
      if (cmp.resolved.length) { const ul = el("ul", "card-pad small rv-resolved"); cmp.resolved.forEach((x) => ul.append(el("li", "", sevBadge(x.severity) + " " + esc(x.title)))); c.append(ul); }
      body.append(c);
    }
    const isNew = new Set(r.comparison ? r.comparison.new : []);
    const c = panel("Findings", "Each finding lists the evidence it is based on. Severities follow fixed rules.");
    c.append(dataTable({
      rows: r.findings, empty: "No findings.", pageSize: 50,
      searchText: (x) => x.title + " " + x.detail + " " + x.evidence.join(" "),
      filters: [{ key: "severity", label: "Severity", options: SEV.map((s) => [s, s]), match: (x, v) => x.severity === v },
                { key: "category", label: "Category", options: [...new Set(r.findings.map((x) => x.category))].map((x) => [x, x]), match: (x, v) => x.category === v }],
      columns: [
        { key: "severity", label: "Severity", sort: (x) => SEV.indexOf(x.severity), render: (x) => sevBadge(x.severity) },
        { key: "title", label: "Finding", render: (x) => "<b>" + esc(x.title) + "</b>" + (isNew.has(x.fingerprint) ? " <span class='badge accent'>new</span>" : "") + "<div class='muted small'>" + esc(x.detail.slice(0, 160)) + (x.detail.length > 160 ? "…" : "") + "</div>" },
        { key: "category", label: "Category" },
        { key: "evidence", label: "Evidence", sort: (x) => x.evidence.length, render: (x) => num(x.evidence.length) },
        { key: "code", label: "Rule", render: (x) => "<code class='small'>" + esc(x.code) + "</code>" },
      ],
      expand: (x) => {
        const d = el("div", "dt-more");
        d.innerHTML = "<p>" + esc(x.detail) + "</p>" +
          (x.evidence.length ? "<p class='small muted'>Evidence</p><ul class='rv-evidence'>" + x.evidence.map((e) => "<li><code>" + esc(e) + "</code></li>").join("") + "</ul>" : "") +
          (x.recommendation ? "<p class='small muted'>Recommended correction</p><p>" + esc(x.recommendation) + "</p>" : "");
        return d;
      },
    }));
    body.append(c);
    if (r.passed && r.passed.length) {
      const ok = panel("Passed checks", r.passed.length + " checks found no problem.");
      const ul = el("ul", "card-pad small rv-passed"); r.passed.forEach((x) => ul.append(el("li", "", svg("check", "sm") + " " + esc(x)))); ok.append(ul);
      body.append(ok);
    }
  }

  K.route("projects/:slug/reviews", (a, params) => K.projectShell(a.slug, "reviews", async (p, body) => {
    const list = await Api.get("/api/projects/" + p.slug + "/reviews");
    const top = el("div", "row wrap");
    top.append(el("span", "muted small", list.reviews.length ? list.reviews.length + " review" + (list.reviews.length === 1 ? "" : "s") + " recorded" : "No review has been run yet."), el("span", "spacer"));
    if (list.can_run) {
      const run = K.btn("Run review", { cls: "accent", icon: "refresh", onClick: async () => {
        K.spin(run, "Reviewing…");
        try { const r = await Api.post("/api/projects/" + p.slug + "/reviews"); toast("Review #" + r.review.id + " completed"); K.go("#/projects/" + p.slug + "/reviews?id=" + r.review.id); }
        catch (e) { toast(e.message, "error"); K.unspin(run); }
      } });
      top.append(run);
    }
    body.append(top);
    const pick = params.id ? +params.id : (list.reviews[0] && list.reviews[0].id);
    if (pick) {
      try { const r = (await Api.get("/api/projects/" + p.slug + "/reviews/" + pick)).review; reviewDetail(p, r, body); }
      catch (e) { body.append(unavailable(e.message)); }
    }
    if (list.reviews.length) {
      const c = panel("Review history");
      c.append(dataTable({
        rows: list.reviews, pageSize: 10,
        columns: [
          { key: "id", label: "Review", render: (r) => "<a class='link' href='#/projects/" + esc(p.slug) + "/reviews?id=" + r.id + "'>#" + r.id + "</a>" + (r.id === pick ? " <span class='badge accent'>shown</span>" : "") },
          { key: "status", label: "Status", render: (r) => "<span class='badge " + (r.status === "completed" ? "live" : "bad") + "'>" + esc(r.status) + "</span>" },
          { key: "created_at", label: "Run", render: (r) => esc(dateTime(r.created_at)) + " <span class='muted small'>" + esc(timeAgo(r.created_at)) + "</span>" },
          { key: "source_deployment", label: "Source", sort: (r) => r.source_deployment ? r.source_deployment.number : 0, render: (r) => r.source_deployment ? "deployment #" + r.source_deployment.number : "<span class='muted'>settings only</span>" },
          { key: "counts", label: "Findings", sortable: false, render: (r) => sevCounts(r.counts) },
          { key: "duration_ms", label: "Took", cls: "num", render: (r) => esc(duration(r.duration_ms)) },
        ],
      }));
      body.append(c);
    }
  }));
})();
