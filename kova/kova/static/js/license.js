/* Project license: get a key, verify it, replace a lost one (kova/licenses.py). Used by the public page /license and by the
   License page of a project (#/projects/<slug>/license). The key is shown once and is never stored in the browser. */
(function () {
  "use strict";
  const svg = window.Icons.svg;
  const VIEWS = [["get", "Get a license"], ["verify", "Verify"], ["recover", "Lost key"]];
  const LINES = ["Project detected", "Team pass fetched successfully", "Server connection active", "Project verified"];
  const wait = (ms) => new Promise((r) => setTimeout(r, matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : ms));
  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    Object.entries(props || {}).forEach(([k, v]) => { if (v == null || v === false) return; if (k === "html") n.innerHTML = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? "" : v); });
    n.append(...kids.filter((x) => x != null)); return n;
  }
  const icon = (name) => h("span", { html: svg(name), style: "display:contents" });
  const callout = (kind, name, title, text) => h("div", { class: "callout " + kind, role: kind === "bad" ? "alert" : "status" }, icon(name), h("div", {}, h("b", {}, title), text || null));

  const day = (s) => new Date(s).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });

  function mount(root, opts) {
    opts = opts || {};
    const mine = h("div");
    root.append(mine);
    let url = opts.url || "", github = opts.github || "", busy = false;
    const id = "lic-url", tabs = h("div", { class: "lic-tabs", role: "tablist", "aria-label": "Project license" }), body = h("div", { class: "lic-body", role: "tabpanel" });
    root.append(h("section", { class: "card lic" }, tabs, body));

    function open(view) {
      if (busy) return;
      tabs.replaceChildren(...VIEWS.map(([k, label]) => h("button", { type: "button", role: "tab", "aria-selected": String(k === view), onclick: () => open(k) }, label)));
      const out = h("div", { class: "lic-out", "aria-live": "polite" });
      const input = h("input", { class: "input", id, type: "text", inputmode: "url", autocomplete: "url", autocapitalize: "off", spellcheck: "false", placeholder: "https://my-project.example.com", maxlength: 300 });
      input.value = url;
      const repo = h("input", { class: "input", id: "lic-github", type: "text", inputmode: "url", autocapitalize: "off", spellcheck: "false", placeholder: "https://github.com/your-name/your-project", maxlength: 300 });
      repo.value = github;
      const text = { get: ["Enter your live project and its GitHub repository. We check the running project and its server connection, then issue your license key. One key works for up to 5 projects, once each project is verified.", "Get license"],
        verify: ["After you add the key to your project configuration and deploy again, verify that your live project carries it.", "Verify"],
        recover: ["Enter the address of your live project. We send a 4-digit code to the email address of your account, and the code creates a new key. Your running projects stay licensed.", "Send code"] }[view];
      const button = h("button", { class: "btn accent lg", type: "submit" }, text[1]);
      const form = h("form", { class: "lic-form", novalidate: true }, h("div", { class: "field" }, h("label", { for: id }, view === "get" ? "Live project" : "Project URL"), input), view === "get" ? h("div", { class: "field" }, h("label", { for: "lic-github" }, "GitHub repository"), repo) : null, button);
      if (view === "get") form.classList.add("lic-two");
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (busy) return;
        url = input.value.trim();
        if (!url) { out.replaceChildren(callout("bad", "alert", "Enter the address of your live project first.")); input.focus(); return; }
        github = repo.value.trim();
        if (view === "get" && !github) { out.replaceChildren(callout("bad", "alert", "Enter the GitHub repository of your project too.")); repo.focus(); return; }
        busy = true; button.disabled = input.disabled = repo.disabled = true; button.textContent = view === "get" ? "Checking…" : view === "verify" ? "Verifying…" : "Sending…";
        try { await { get, verify, recover }[view](out); }
        catch (err) { out.append(callout("bad", "alert", err.message)); }
        finally { busy = false; button.disabled = input.disabled = repo.disabled = false; button.textContent = text[1]; }
      });
      body.replaceChildren(h("p", {}, text[0]), form, out);
    }

    async function get(out) {
      const rows = LINES.map((t) => h("li", {}, h("span", { class: "dot" }), t));
      out.replaceChildren(h("ul", { class: "lic-lines" }, ...rows));
      rows[0].className = "run";
      let d;
      try { d = await window.Api.post("/api/license/check", { url, github }); } catch (e) { rows[0].className = ""; throw e; }
      for (let i = 0; i < rows.length; i++) {
        const line = (d.lines || [])[i] || { text: LINES[i], ok: false };
        rows[i].className = "run"; await wait(450);
        rows[i].className = line.ok ? "ok" : "bad";
        rows[i].replaceChildren(icon(line.ok ? "check" : "x"), line.text);
        if (!line.ok) break;
      }
      if (!d.ok) {
        const step = (d.lines || []).findIndex((l) => !l.ok);
        out.append(callout("bad", "alert", d.message || "Project validation incomplete",
          ["Check the address and that your project is live. If it was asleep, open it once in the browser and try again.",
            "Your live project does not carry the Team Pass it was connected with. Check its environment settings and deploy again.",
            "Your live project has not contacted its server recently. Start it again and retry.", ""][step] || ""));
        return;
      }
      const k = await window.Api.post("/api/license/issue", { url, github });
      if (!k.existing) return showKey(out, k);
      const lost = h("button", { class: "btn", type: "button", onclick: () => open("recover") }, "I lost my key");
      out.append(callout("live", "check", "This project is ready for your license key", "You already have a key. The same key works for this project too."), steps(false),
        h("div", { class: "lic-acts" }, h("button", { class: "btn accent", type: "button", onclick: () => open("verify") }, "I have added the key, open Verify"), lost));
    }
    async function recover(out) {
      out.replaceChildren();
      const d = await window.Api.post("/api/license/recover", { url });
      const code = h("input", { class: "input lic-code", id: "lic-code", type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: 4, placeholder: "0000" });
      const go = h("button", { class: "btn accent lg", type: "submit" }, "Create new key"), msg = h("div", { class: "lic-out", "aria-live": "polite" });
      const form = h("form", { class: "lic-form", novalidate: true }, h("div", { class: "field" }, h("label", { for: "lic-code" }, "4-digit code"), code), go);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (go.disabled) return;
        go.disabled = true; msg.replaceChildren();
        try { const k = await window.Api.post("/api/license/recover-finish", { url, code: code.value.trim() }); out.replaceChildren(); showKey(out, k); }
        catch (err) { msg.replaceChildren(callout("bad", "alert", err.message)); code.select(); }
        finally { go.disabled = false; }
      });
      out.append(callout("info", "info", "Code sent to " + d.email, "It works for " + d.minutes + " minutes. Check the spam folder too."), form, msg);
      setTimeout(() => code.focus(), 0);
    }
    async function verify(out) {
      out.replaceChildren();
      const d = await window.Api.post("/api/license/confirm", { url });
      showMine();
      out.append(callout("live", "check", d.message || "License active", (d.until ? "Active until " + day(d.until) + ". " : "") + "License ID " + (d.license_id || "") + ". Restart your project to see it at once; otherwise it appears within about 3 hours."));
    }
    function steps(fresh) {
      const env = h("li", {}, (fresh ? "Add it" : "Add your key") + " to your project configuration as ", h("code", {}, "PROJECT_LICENSE_KEY"));
      if (opts.envHref) env.append(" in ", h("a", { href: opts.envHref }, "Environment variables"));
      env.append(".");
      return h("ol", { class: "lic-next" }, fresh ? h("li", {}, "Copy the key and keep it safe. Use the same key for your next projects.") : null, env, h("li", {}, "Deploy the project again."), h("li", {}, "Open Verify and confirm the license."));
    }
    function showKey(out, d) {
      const copy = h("button", { class: "btn", type: "button", onclick: async () => {
        try { await navigator.clipboard.writeText(d.license_key); copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy key"; }, 2000); }
        catch (_) { copy.textContent = "Select the key and copy it"; }
      } }, "Copy key");
      out.append(h("div", { class: "lic-key" }, h("span", {}, "Your license key. Copy it now: it is shown only once."), h("div", {}, h("code", {}, d.license_key), copy)),
        steps(true),
        h("button", { class: "btn accent", type: "button", onclick: () => open("verify") }, "I have added the key, open Verify"));
    }

    async function showMine() {
      let d;
      try { d = await window.Api.get("/api/license/account"); } catch (_) { return; }
      if (!d.linked) { mine.replaceChildren(); return; }
      const title = d.active ? "License active" : "Your license is not active";
      const line = !d.active ? "Your plan has ended. After you renew it, the same license key works again." : !d.until ? "Active with your plan, with no end date."
        : d.plan ? "Active until " + day(d.until) + ", with your plan." : "Active until " + day(d.until) + ". To keep it active after that, choose a plan.";
      mine.replaceChildren(h("section", { class: "card lic-mine" }, h("header", {}, h("b", {}, title), h("span", {}, d.projects.length + " of " + d.project_limit + " projects")), h("p", {}, line),
        d.projects.length ? h("ul", {}, ...d.projects.map((p) => h("li", {}, h("b", {}, p.project), h("span", {}, p.url.replace(/^https?:\/\//, "")), h("span", {}, p.license_id)))) : null));
    }

    open("get");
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
    K.setView(K.view(K.pageHead("Project license", "Get or verify the license of your project, or replace a lost key. Your project can be hosted on any platform."), host));
    mount(host, { url: links[0] || "", github: links[1] || "" });
  });
  K.route("projects/:slug/license", (a) => K.projectShell(a.slug, "license", async (p, body) => {
    const live = p.production && p.production.status === "ready" && !p.production.is_simulated && p.live_url;
    const address = !live ? "" : p.primary_domain ? "https://" + p.primary_domain : new URL(p.live_url, location.origin).href;
    body.append(K.el("div", "", "<h2 style='margin:0 0 6px'>Project license</h2><p class='muted' style='margin:0;max-width:62ch'>Get or verify the license of this project, or replace a lost key. " +
      (address ? "The address below is this project's live link; you can also enter another one." : "Deploy the project first, or enter the address where it is live.") + "</p>"));
    const host = K.el("div"); body.append(host);
    mount(host, { url: address, envHref: "#/projects/" + p.slug + "/env" });
  }));
})();
