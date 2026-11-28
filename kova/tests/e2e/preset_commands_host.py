"""Run preset fixtures with the exact install/build/start commands Codeskys generates — on the HOST, no Docker.

A quick check that a preset's commands work, for machines without Docker or registry access. It does NOT
replace tests/e2e/framework_builds.py (real image build + hardened container). Needs python3 with the
preset's packages installable (pip) and node/npm on PATH. Run from kova/:

    python tests/e2e/preset_commands_host.py fastapi streamlit gradio nestjs vite
"""
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2])); sys.path.insert(0, str(Path(__file__).resolve().parent))
from kova import dockerfiles, analyzer  # noqa: E402
import framework_builds as fb  # noqa: E402
VENV = os.path.dirname(sys.executable)
WORK = tempfile.mkdtemp(prefix="cs-preset-")
results = {}
for fw in sys.argv[1:] or ["fastapi", "streamlit", "gradio", "nestjs", "vite"]:
    marker = f"CODESKYS-FW-{fw.upper()}-OK"
    app = os.path.join(WORK, fw)
    files = fb.fixtures(marker)[fw]
    for rel, content in files.items():
        os.makedirs(os.path.dirname(os.path.join(app, rel)), exist_ok=True)
        open(os.path.join(app, rel), "w").write(content)
    detected = analyzer.analyze({k: v for k, v in files.items()})["primary"]
    text, port = dockerfiles.generate({"framework": fw, "node_version": "20.x"})
    cmds = [json.loads(l[4:])[2] for l in text.splitlines() if l.startswith("RUN [")]
    cmds = [c for c in cmds if not c.startswith(("useradd", "chown")) and "printf" not in c and "/site" not in c]
    start = json.loads([l for l in text.splitlines() if l.startswith("CMD ")][0][4:])[2] if "CMD [" in text else None
    env = {**os.environ, "PATH": VENV + ":" + os.environ["PATH"], "PORT": str(port), "HOST": "127.0.0.1"}
    ok, detail = True, ""
    for c in cmds:
        r = subprocess.run(["/bin/sh", "-c", c], cwd=app, env=env, capture_output=True, text=True, timeout=600)
        if r.returncode:
            ok, detail = False, f"'{c}' failed: {(r.stdout + r.stderr)[-300:]}"; break
    if ok and start:
        port_used = port
        proc = subprocess.Popen(["/bin/sh", "-c", start], cwd=app, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        body, deadline = "", time.time() + 90
        while time.time() < deadline:
            try:
                body = urllib.request.urlopen(f"http://127.0.0.1:{port_used}/", timeout=3).read().decode("utf-8", "replace"); break
            except Exception: time.sleep(1)
        proc.terminate(); proc.wait(5)
        ok = bool(body) and (marker in body or fw in ("streamlit",) and "streamlit" in body.lower())
        detail = f"HTTP 200, marker {'found' if marker in body else 'not in initial HTML (rendered client-side)' if body else 'no response'}"
    elif ok:  # static: check built output has index.html with marker
        out = os.path.join(app, dockerfiles.settings({"framework": fw})["output"] or ".", "index.html")
        ok = os.path.isfile(out) and marker in open(out).read(); detail = f"built {out.replace(app + '/', '')}, marker {'found' if ok else 'missing'}"
    results[fw] = ok
    print(f"{'PASS' if ok else 'FAIL'} {fw:10} detected={detected and detected['framework']} {detail}", flush=True)
print(json.dumps(results))
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(0 if all(results.values()) else 1)
