/* Project license: detect the live project, add three variables, connect, get the key (kova/licenses.py). Used by the public page
   /license, by License in the main menu and by the License page of a project. The variables and the key stay in this page's memory
   only: nothing is stored in the browser. The waiting times are the owner's wish; every line on the screen is a real check. */
(function () {
  "use strict";
  const svg = window.Icons.svg;
  const PACE = window.LICENSE_PACE || 1;      // the automatic test runs faster
  const DETECT_SECONDS = 30, CONNECT_SECONDS = 75, WAKE_TRIES = 12;
  const DETECT = ["Live project", "Project identity", "Server connection", "License request"];
  const CONNECT = ["Secure connection", "Team Pass verification", "Server request code", "Project connection", "Live project validation", "License issuance"];
  const HELP = {
    TEAM_PASS: ["Enter your Team Pass", () => "The Team Pass you received for this project."],
    SERVER_CODE: ["Enter your server request code", (n) => "The server request code from Task " + n + "."],
    SECRET_KEY: ["Enter 8 letters or numbers", (_, old) => old ? "The secret key you created with your first project." : "Create your own 8 letters or numbers, not a password. You need it if you ever lose your license key."],
  };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms * PACE));
  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    Object.entries(props || {}).forEach(([k, v]) => { if (v == null || v === false) return; if (k === "html") n.innerHTML = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? "" : v); });
    n.append(...kids.filter((x) => x != null)); return n;
  }
  const icon = (name) => h("span", { html: svg(name), style: "display:contents" });
  const callout = (kind, name, title, text) => h("div", { class: "callout " + kind, "data-keep": "", role: kind === "bad" ? "alert" : "status" }, icon(name), h("div", {}, h("b", {}, title), text || null));

  const day = (s) => new Date(s).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });

  function mount(root, opts) {
    opts = opts || {};
    const mine = h("div"), step = h("p", { class: "lic-step", "aria-live": "polite" }), body = h("div", { class: "lic-flow" }), foot = h("p", { class: "lic-more" });
    root.append(mine, h("div", { class: "lic-wrap" }, step, body, foot));
    let url = opts.url || "", github = opts.github || "", found = {}, values = {}, run = 0;

    const card = (...kids) => h("section", { class: "card lic lic-card" }, ...kids);
    const button = (text, cls, onclick) => h("button", { class: "btn " + cls, type: onclick ? "button" : "submit", onclick }, text);
    const link = (text, onclick) => h("button", { class: "lic-link", type: "button", onclick }, text);
    const field = (id, label, input) => h("div", { class: "field" }, h("label", { for: id }, label), input);
    const text = (id, value, placeholder, more) => { const i = h("input", { class: "input", id, type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder, maxlength: 300, ...more }); i.value = value; return i; };
    const urlField = () => text("lic-url", url, "https://my-project.example.com", { inputmode: "url", autocomplete: "url" });
    function show(where, ...kids) { run++; step.textContent = where; body.replaceChildren(...kids); foot.replaceChildren(); return run; }
    function form(kids, submit) {
      const out = h("div", { class: "lic-out", "aria-live": "polite" }), f = h("form", { class: "lic-form lic-two", novalidate: true }, ...kids), go = f.querySelector("button[type=submit]"), label = go.textContent;
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (go.disabled) return;
        go.disabled = true; out.replaceChildren();
        try { await submit(out, (t) => { go.textContent = t; }); }
        catch (err) { out.replaceChildren(callout("warn", "alert", err.message)); }
        finally { go.disabled = false; go.textContent = label; }
      });
      return [f, out];
    }
    /** A run, like a deployment: each check with its state and its real duration. to(i) moves on to check i; stop(i) marks it as failed. */
    function progress(title, badge, texts) {
      const bar = h("i"), state = h("span", { class: "lic-badge run" }, badge), clock = h("span", { class: "lic-clock" }, "0s"), note = h("p", { class: "lic-note" }), began = Date.now(), at = [];
      const rows = texts.map((t) => { const s = h("span", {}, "Queued"), d = h("time", {}, ""); return { li: h("li", {}, h("b", {}, t), s, d), s, d }; });
      const el = card(h("header", { class: "lic-run" }, h("b", {}, title), state, clock), h("div", { class: "lic-bar" }, bar), h("ul", { class: "lic-checks" }, ...rows.map((x) => x.li)), note);
      const secs = (ms) => { const n = Math.round(ms / 1000); return n < 60 ? n + "s" : Math.floor(n / 60) + "m " + (n % 60) + "s"; };
      const tick = setInterval(() => { if (!el.isConnected && at.length) return clearInterval(tick); clock.textContent = secs(Date.now() - began); }, 500);
      const mark = (i, cls, word) => { rows[i].li.className = cls; rows[i].s.textContent = word; if (cls !== "run") rows[i].d.textContent = secs((at[i + 1] || Date.now()) - (at[i] || began)); };
      return { el, note,
        to(i) { at[i] = Date.now(); rows.forEach((x, n) => { if (n < i && x.li.className !== "ok") mark(n, "ok", "Completed"); }); if (i < rows.length) mark(i, "run", "In progress"); bar.style.width = (100 * i / rows.length) + "%"; },
        stop(i) { mark(i, "bad", "Failed"); state.className = "lic-badge bad"; state.textContent = "Failed"; clearInterval(tick); },
        done(word) { clearInterval(tick); clock.textContent = secs(Date.now() - began); state.className = "lic-badge ok"; state.textContent = word; note.textContent = ""; } };
    }
    const projectCard = () => h("section", { class: "card lic lic-found" }, h("div", {}, h("b", {}, found.project || "Your project"), h("span", {}, url.replace(/^https?:\/\//, "")), h("span", {}, github.replace(/^https?:\/\//, ""))),
      h("em", { class: "lic-badge ok" }, "Project detected"));

    // ---------------------------------------------------------------- 1. the project
    function start(problem) {
      const live = urlField(), repo = text("lic-github", github, "https://github.com/your-name/your-project", { inputmode: "url" });
      const [f, out] = form([field("lic-url", "Live project", live), field("lic-github", "GitHub repository", repo), button("Initialize project", "accent lg")], async (o) => {
        url = live.value.trim(); github = repo.value.trim();
        if (!url) { o.replaceChildren(callout("warn", "alert", "Enter the address of your live project first.")); live.focus(); return; }
        if (!github) { o.replaceChildren(callout("warn", "alert", "Enter the GitHub repository of your project too.")); repo.focus(); return; }
        if (!/^[a-z]+:\/\//i.test(url)) url = "https://" + url;
        try { const u = new URL(url); url = u.origin + u.pathname.replace(/\/+$/, ""); } catch (_) { /* the server answers with the reason */ }
        await detect();
      });
      show("", card(f, out));
      if (problem) out.append(problem);
      foot.append("Already have a key? ", link("Check my license", () => check()), " or ", link("I lost my key", lost), ".");
    }
    async function detect() {
      const list = progress("Project initialization", "Running", DETECT), mineRun = show("", list.el), part = DETECT_SECONDS * 1000 / DETECT.length;
      list.to(0);
      const ask = async () => {      // a free host may need a few minutes until the project is awake
        for (let i = 0; ; i++) {
          const d = await window.Api.post("/api/license/check", { url, github });
          if (d.ok || d.reachable || i >= WAKE_TRIES || run !== mineRun) return d;
          list.note.textContent = "Your project is starting on its hosting platform. This can take a few minutes.";
          await wait(8000);
        }
      };
      let d;
      try { [d] = await Promise.all([ask(), wait(part)]); }
      catch (err) { if (run === mineRun) start(callout("warn", "alert", err.message)); return; }
      const bad = (d.lines || []).findIndex((l) => !l.ok);
      list.note.textContent = "";
      for (let i = d.ok || bad > 0 ? 1 : 0; i < DETECT.length; i++) {
        if (run !== mineRun) return;
        if (!d.ok && i >= Math.min(bad < 0 ? 0 : bad, DETECT.length - 1)) {
          list.stop(i); await wait(1500);
          if (run === mineRun) start(callout("warn", "alert", d.message || "Project validation incomplete", ["Check the address and that your project is live. If it was asleep, open it once in the browser and try again.",
            "Your live project does not carry the Team Pass it was connected with. Check its environment settings and deploy again.",
            "Your live project has not contacted its server recently. Start it again and retry.", ""][bad] || ""));
          return;
        }
        list.to(i); await wait(part);
      }
      if (run !== mineRun) return;
      list.to(DETECT.length); found = d; values = {};
      variables();
    }

    // ---------------------------------------------------------------- 2. the variables
    function variables(notice) {
      const names = (found.variables || []).filter((n) => HELP[n]), missing = names.filter((n) => !values[n]);
      const rows = names.map((n) => h("li", {}, h("code", {}, n), h("span", { class: values[n] ? "" : "none" }, values[n] ? "••••••••" : "Not added"), values[n] ? link("Edit", () => add(n)) : h("span")));
      const go = button("Save and connect", "accent lg", connect); go.disabled = missing.length > 0;
      const out = h("div", { class: "lic-out", "aria-live": "polite" }); if (notice) out.append(notice);
      show("", projectCard(), card(h("header", { class: "lic-vars" }, h("div", {}, h("h2", {}, "Variables"), h("p", {}, "Fetched " + names.length + " variables from your project server.")),
        missing.length ? button("Add variable", "", () => add(missing[0])) : null), h("ul", { class: "lic-list" }, ...rows), out, go));
      return { go, out };
    }
    function add(name) {
      const type = h("select", { class: "select", id: "lic-type" }, ...(found.variables || []).filter((n) => HELP[n]).map((n) => h("option", { value: n }, n))), hint = h("p", { class: "hint" }), problem = h("p", { class: "lic-wrong", role: "alert" });
      const value = text("lic-value", "", "", { maxlength: 100 });
      type.value = name;
      const tell = () => { value.placeholder = HELP[type.value][0]; hint.textContent = HELP[type.value][1](found.server_task || 13, found.has_key); problem.textContent = ""; };
      const f = h("form", { method: "dialog", novalidate: true }, h("h2", {}, "Add variable"), field("lic-type", "Type", type), h("div", { class: "field" }, h("label", { for: "lic-value" }, "Value"), value, hint, problem),
        h("div", { class: "lic-end" }, button("Cancel", "", () => box.close()), button("Add", "accent")));
      const box = h("dialog", { class: "modal lic-box", "aria-label": "Add variable" }, f);
      type.addEventListener("change", () => { value.value = ""; tell(); value.focus(); });
      f.addEventListener("submit", (e) => {
        e.preventDefault();
        const v = value.value.trim();
        if (!v) { problem.textContent = "Enter a value."; value.focus(); return; }
        if (type.value === "SECRET_KEY" && !/^[A-Za-z0-9]{8}$/.test(v)) { problem.textContent = "Use exactly 8 letters or numbers."; value.focus(); return; }
        values[type.value] = v; box.close(); variables();
      });
      box.addEventListener("close", () => box.remove());
      tell(); document.body.append(box); box.showModal(); value.focus();
    }
    async function connect() {
      const { go, out } = variables();
      go.disabled = true; go.textContent = "Connecting…";
      const now = run, no = (title, more) => { if (run === now) variables(callout("warn", "alert", title, more)); };
      let d;
      try { d = await window.Api.post("/api/license/connect", { url, team_pass: values.TEAM_PASS, server_code: values.SERVER_CODE, secret_key: values.SECRET_KEY }); }
      catch (err) { return no("Connection rejected.", err.message); }
      if (!d.ok) return no("Connection rejected.", d.message);
      go.textContent = "Save and connect";
      out.replaceChildren(callout("live", "check", "Connection successful.", "All variables match. Opening the server connection…"));
      await wait(3500);
      if (run === now) await connection();
    }

    // ---------------------------------------------------------------- 3. the connection, 4. the key
    async function connection() {
      const list = progress("Server connection", "Running", CONNECT);
      list.note.textContent = "Keep this page open. Your license key is issued when the connection is complete.";
      const now = show("", projectCard(), list.el), part = CONNECT_SECONDS * 1000 / CONNECT.length;
      for (let i = 0; i < 4; i++) { list.to(i); await wait(part); if (run !== now) return; }
      list.to(4);
      let k;
      try { [k] = await Promise.all([window.Api.post("/api/license/issue", { url, github }), wait(part)]); }
      catch (err) { if (run === now) variables(callout("warn", "alert", "The server connection stopped.", err.message)); return; }
      if (run !== now) return;
      list.to(5); await wait(part);
      list.to(6); list.el.classList.add("done"); list.done("Connected"); values = {};
      body.append(k.existing ? card(h("h2", {}, "Your project is connected"), h("p", { class: "lic-say" }, "You already have a license key. Use the same key for this project."), steps(), h("div", { class: "lic-acts" }, button("Check my license", "accent lg", () => check(true)), button("I lost my key", "lg", lost)))
        : keyCard(k));
      body.lastChild.scrollIntoView({ block: "nearest" });
    }
    function steps() {
      const where = h("li", {}, "Open your hosting platform and go to your project's environment variables.");
      if (opts.envHref) where.append(" If it runs here: ", h("a", { href: opts.envHref }, "Environment variables"), ".");
      return h("ol", { class: "lic-next" }, where, h("li", {}, "Add ", h("code", {}, "PROJECT_LICENSE_KEY"), " and paste the key as its value."), h("li", {}, "Save and deploy the project again."));
    }
    function keyCard(d) {
      const copy = button("Copy", "", async () => {
        try { await navigator.clipboard.writeText(d.license_key); copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 2000); }
        catch (_) { copy.textContent = "Select the key and copy it"; }
      });
      return card(h("h2", {}, "Your license key"), h("p", { class: "lic-say" }, "Shown once. Copy it now and keep it safe."), h("div", { class: "lic-key" }, h("code", {}, d.license_key), copy), steps(),
        h("div", { class: "lic-acts" }, button("I have deployed, check my license", "accent lg", () => check(true))));
    }

    // ---------------------------------------------------------------- check, lost key
    async function check(at_once) {
      const live = urlField(), back = () => start();
      const [f, out] = form([field("lic-url", "Live project", live), button("Check my license", "accent lg")], async (o, say) => {
        url = live.value.trim(); say("Checking…");
        let d;
        try { d = await window.Api.post("/api/license/confirm", { url }); }
        catch (err) { o.replaceChildren(callout("warn", "alert", err.message, err.message === "Project validation incomplete" ? "Check that PROJECT_LICENSE_KEY is saved on your hosting platform and that the project was deployed again. Then try once more." : "")); return; }
        show("", card(callout("live", "check", "License active.", "Your live project carries a valid license and can be shared with employers."),
          h("dl", { class: "lic-facts" }, h("dt", {}, "License ID"), h("dd", {}, d.license_id || ""), d.until ? h("dt", {}, "Active until") : null, d.until ? h("dd", {}, day(d.until)) : null),
          h("p", { class: "lic-say" }, "If the notice is still visible in your project, restart it once."), h("a", { class: "btn accent lg", href: "/#/new" }, "Create project page")));
        showMine();
      });
      show("Check your license", card(f, out)); foot.append(link("Back", back));
      if (at_once) f.requestSubmit();
    }
    function lost() {
      const live = urlField(), secret = text("lic-secret", "", "The 8 characters you created", { maxlength: 8 });
      const [f, out] = form([field("lic-url", "Live project", live), field("lic-secret", "Secret key", secret), button("Create new key", "accent lg")], async (o, say) => {
        url = live.value.trim();
        if (!url || !secret.value.trim()) { o.replaceChildren(callout("warn", "alert", "Enter your live project and your secret key.")); return; }
        say("Checking…");
        const k = await window.Api.post("/api/license/recover", { url, secret_key: secret.value.trim() });
        show("New license key", keyCard(k));
      });
      show("Replace a lost key", card(h("p", { class: "lic-say" }, "Your secret key creates a new license key. Your running projects stay licensed."), f, out));
      foot.append(link("I do not have my secret key", emailed), " · ", link("Back", () => start()));
    }
    function emailed() {
      const live = urlField();
      const [f, out] = form([field("lic-url", "Live project", live), button("Send code", "accent lg")], async (o, say) => {
        url = live.value.trim(); say("Sending…");
        const d = await window.Api.post("/api/license/recover-code", { url }), code = text("lic-code", "", "0000", { class: "input lic-code", inputmode: "numeric", autocomplete: "one-time-code", maxlength: 4 });
        const [g, msg] = form([field("lic-code", "4-digit code", code), button("Create new key", "accent lg")], async () => show("New license key", keyCard(await window.Api.post("/api/license/recover-finish", { url, code: code.value.trim() }))));
        show("Replace a lost key", card(callout("info", "info", "Code sent to " + d.email, "It works for " + d.minutes + " minutes. Check the spam folder too."), g, msg)); code.focus();
      });
      show("Replace a lost key", card(h("p", { class: "lic-say" }, "We send a 4-digit code to the email address of your account."), f, out)); foot.append(link("Back", lost));
    }

    async function showMine() {
      let d;
      try { d = await window.Api.get("/api/license/account"); } catch (_) { return; }
      if (!d.linked || !d.projects.length) { mine.replaceChildren(); return; }
      const title = d.active ? "License active" : "Your license is not active";
      const line = !d.active ? "Your plan has ended. After you renew it, the same license key works again." : !d.until ? "Active with your plan, with no end date."
        : d.plan ? "Active until " + day(d.until) + ", with your plan." : "Active until " + day(d.until) + ". To keep it active after that, choose a plan.";
      mine.replaceChildren(h("section", { class: "card lic-mine" }, h("header", {}, h("b", {}, title), h("span", {}, d.projects.length + " of " + d.project_limit + " projects")), h("p", {}, line),
        d.projects.length ? h("ul", {}, ...d.projects.map((p) => h("li", {}, h("b", {}, p.project), h("span", {}, p.url.replace(/^https?:\/\//, "")), h("span", {}, p.license_id)))) : null));
    }

    start();
    showMine();
    window.Api.get("/api/license/health").then((s) => {
      if (!s.available) root.prepend(h("div", { style: "margin-bottom:16px;max-width:680px" }, callout("warn", "alert", "Licensing is not available right now.", s.reason ? "Administrator: " + s.reason + "." : "Please try again later.")));
    }).catch(() => {});
  }

  const page = document.getElementById("license");
  if (!window.Codeskys) {      // the page /license: signed in, or only the invitation to log in
    try { document.documentElement.setAttribute("data-theme", localStorage.getItem("kova-theme") || "dark"); } catch (_) {}
    window.Api.init().catch(() => {}).then(() => { if (page) mount(page); });      // the session token that every write needs
    return;
  }
  const K = window.Codeskys;
  // In the main menu too: a person without a project here can still get the license of a project hosted anywhere.
  K.route("license", async () => {
    K.setNav("license"); K.setCrumbs([{ label: "License" }]);
    let links = [];
    try { links = JSON.parse(sessionStorage.getItem("codeskys-license") || "[]"); sessionStorage.removeItem("codeskys-license"); } catch (_) {}
    const host = K.el("div");
    K.setView(K.view(K.pageHead("Project license", "Get the license of your project, check it, or replace a lost key. Your project can be hosted on any platform."), host));
    mount(host, { url: links[0] || "", github: links[1] || "" });
  });
  K.route("projects/:slug/license", (a) => K.projectShell(a.slug, "license", async (p, body) => {
    const live = p.production && p.production.status === "ready" && !p.production.is_simulated && p.live_url;
    const address = !live ? "" : p.primary_domain ? "https://" + p.primary_domain : new URL(p.live_url, location.origin).href;
    body.append(K.el("div", "", "<h2 style='margin:0 0 6px'>Project license</h2><p class='muted' style='margin:0;max-width:62ch'>Get the license of this project, check it, or replace a lost key. " +
      (address ? "The address below is this project's live link; you can also enter another one." : "Deploy the project first, or enter the address where it is live.") + "</p>"));
    const host = K.el("div"); body.append(host);
    mount(host, { url: address, envHref: "#/projects/" + p.slug + "/env" });
  }));
  // Account menu > AI Assistant: the public guide, inside the application
  async function assistant(name) {
    K.setNav(""); K.setCrumbs([{ label: "AI Assistant" }]);
    const host = K.el("div", "guide-host"); K.setView(K.view(host));
    try {
      host.innerHTML = await (await fetch("/help/" + (name === "github" ? "github" : "license") + "?part=1")).text(); window.LicenseGuide(host);
      host.querySelectorAll("a[data-guide]").forEach((a) => { a.href = "#/assistant" + (a.dataset.guide === "github" ? "/github" : ""); });
    } catch (_) { host.textContent = "The guide could not be loaded. Please try again."; }
  }
  K.route("assistant", () => assistant("license"));
  K.route("assistant/:name", (a) => assistant(a.name));
})();
