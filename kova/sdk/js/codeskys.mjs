// Codeskys JavaScript SDK — a small client for the versioned API (/api/v1). Node 18+ or a browser (global fetch).
//
//   import { Codeskys } from "./codeskys.mjs";
//   const cs = new Codeskys("https://codeskys.com", process.env.CODESKYS_TOKEN);
//   const dep = await cs.deploy("my-app"); console.log((await cs.wait(dep.id)).status);
//
// Every method maps to one documented endpoint (see /api/openapi.json). Errors throw CodeskysError.

export const VERSION = "1.0.0";

export class CodeskysError extends Error {
  constructor(status, message) { super(`HTTP ${status}: ${message}`); this.status = status; this.serverMessage = message; }
}

export class Codeskys {
  constructor(baseUrl, token, { timeoutMs = 30000 } = {}) {
    this.base = baseUrl.replace(/\/$/, "") + "/api/v1";
    this.token = token;
    this.timeoutMs = timeoutMs;
  }

  async request(method, path, body) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), this.timeoutMs);
    try {
      const res = await fetch(this.base + path, {
        method, signal: ctrl.signal, body: body === undefined ? undefined : JSON.stringify(body),
        headers: { Authorization: "Bearer " + this.token, "Content-Type": "application/json" },
      });
      const text = await res.text();
      const data = text ? JSON.parse(text) : null;
      if (!res.ok) throw new CodeskysError(res.status, (data && (data.error && data.error.message || data.error)) || res.statusText);
      return data;
    } finally { clearTimeout(timer); }
  }

  async projects() { return (await this.request("GET", "/projects")).projects; }
  async project(slug) { return (await this.request("GET", `/projects/${slug}`)).project; }
  async deploy(slug, branch) { return (await this.request("POST", `/projects/${slug}/deploy`, branch ? { branch } : {})).deployment; }
  async deployment(id) { return (await this.request("GET", `/deployments/${id}`)).deployment; }
  async wait(id, { timeoutMs = 900000, everyMs = 3000 } = {}) {
    const end = Date.now() + timeoutMs;
    while (Date.now() < end) {
      const d = await this.deployment(id);
      if (!["queued", "building"].includes(d.status)) return d;
      await new Promise((r) => setTimeout(r, everyMs));
    }
    throw new Error(`deployment ${id} still running`);
  }
  async env(slug) { return (await this.request("GET", `/projects/${slug}/env`)).env; }
  async setEnv(slug, key, value, secret = true) { return this.request("POST", `/projects/${slug}/env`, { key, value, secret }); }
  async runPipeline(slug, branch) { return (await this.request("POST", `/projects/${slug}/pipelines/runs`, branch ? { branch } : {})).run; }
  async pipelineRun(slug, id) { return (await this.request("GET", `/projects/${slug}/pipelines/runs/${id}`)).run; }
  async validatePipeline(slug, yaml) { return this.request("POST", `/projects/${slug}/pipelines/validate`, { yaml }); }
  async volumes(slug) { return (await this.request("GET", `/projects/${slug}/volumes`)).volumes; }
  async monitoring(slug, range = "24h") { return this.request("GET", `/projects/${slug}/monitoring?range=${range}`); }
  async usage() { return this.request("GET", "/account/usage"); }
}
