#!/usr/bin/env python3
"""APK tester: a small local web page. Upload an APK, it is tested on several
emulators on GitHub's free runners, and the report (issues with screenshots)
comes back to this page.

    python3 tool.py setup owner/name   # once: makes the GitHub repo and the secrets
    python3 tool.py                    # opens the page in your browser

Needs python3 and the GitHub CLI (gh, logged in). Nothing else is installed.
Your APK is encrypted before it leaves this computer.
"""
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("APK_TESTER_HOME") or Path.home() / ".apk-tester")
GH = os.environ.get("APK_TESTER_GH", "gh")
MAX_APK = 300 * 1024 * 1024
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-f0-9]{4}$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
POLL = float(os.environ.get("APK_TESTER_POLL", "15"))
WORKFLOW = "apk-test.yml"
RUNS = {}          # run id -> state dict, also kept in HOME/runs/<id>/state.json


# ---------- helpers ----------
def cfg():
    p = HOME / "config.json"
    if not p.exists():
        sys.exit("Not set up yet. Run once:  python3 tool.py setup owner/name")
    return json.loads(p.read_text())


def gh(*args, check=True, timeout=300):
    r = subprocess.run([GH, *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def openssl(mode, src, dst, passphrase):
    flag = "-e" if mode == "enc" else "-d"
    r = subprocess.run(["openssl", "enc", flag, "-aes-256-cbc", "-pbkdf2", "-in", str(src), "-out", str(dst),
                        "-pass", "env:APK_TESTER_PASS"], capture_output=True, text=True,
                       env={**os.environ, "APK_TESTER_PASS": passphrase})
    if r.returncode:
        raise RuntimeError("encryption step failed: " + r.stderr.strip()[:200])


def android_personas():
    return [p for p in json.loads((HERE / "personas.json").read_text()) if p.get("platform") == "android"]


def save_state(rid):
    d = HOME / "runs" / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(RUNS[rid]))


def update(rid, **kw):
    RUNS[rid].update(kw)
    save_state(rid)


# ---------- setup ----------
def setup(repo):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        sys.exit("Give the repo as owner/name, for example  yourname/apk-tester")
    HOME.mkdir(parents=True, exist_ok=True)
    exists = subprocess.run([GH, "repo", "view", repo], capture_output=True).returncode == 0
    if not exists:
        print(f"Making the public repo {repo} (GitHub's emulators are free for public repos)")
        gh("repo", "create", repo, "--public")
    with tempfile.TemporaryDirectory() as t:
        shutil.copytree(HERE, t, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", "*.command"))
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", "commit", "-q", "-m", "APK tester"],
                    ["git", "remote", "add", "origin", f"https://github.com/{repo}.git"]):
            subprocess.run(cmd, cwd=t, check=True)
        r = subprocess.run(["git", "push", "-q", "-f", "origin", "main"], cwd=t)
        if r.returncode:
            sys.exit("Push failed. Run  gh auth login  first (allow the 'workflow' permission).")
    pw = secrets.token_hex(32)
    old = HOME / "config.json"
    if old.exists() and json.loads(old.read_text()).get("repo") == repo:
        pw = json.loads(old.read_text())["passphrase"]
    subprocess.run([GH, "secret", "set", "ARTIFACT_PASSPHRASE", "--repo", repo], input=pw, text=True, check=True)
    old.write_text(json.dumps({"repo": repo, "passphrase": pw}))
    old.chmod(0o600)
    print(f"""
Done. The tool needs at least ONE free AI key in the repo's secrets. Make a key
(free) and store it - the command asks you to paste it:
    gh secret set GEMINI_API_KEY      --repo {repo}    (aistudio.google.com)
    gh secret set OPENROUTER_API_KEY  --repo {repo}    (openrouter.ai)
    gh secret set GROQ_API_KEY        --repo {repo}    (console.groq.com)
More keys = when one hits its limit, the next one takes over.
Then:  python3 tool.py""")


# ---------- one test run ----------
def start_run(apk_bytes, name, personas, steps, notes="", skip=""):
    rid = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    RUNS[rid] = {"id": rid, "name": name, "personas": personas, "state": "starting", "message": "Encrypting the APK",
                 "created": time.time(), "done": 0, "total": len(personas)}
    save_state(rid)
    d = HOME / "runs" / rid
    (d / "tmp").mkdir(parents=True, exist_ok=True)
    (d / "tmp" / "app.apk").write_bytes(apk_bytes)
    threading.Thread(target=run_worker, args=(rid, personas, steps, notes, skip), daemon=True).start()
    return rid


def run_worker(rid, personas, steps, notes="", skip=""):
    c = cfg()
    repo, pw = c["repo"], c["passphrase"]
    d = HOME / "runs" / rid
    tmp = d / "tmp"
    tag = "run-" + rid
    removed = []

    def remove_release():              # the encrypted APK is not needed once the run is over
        if not removed:
            removed.append(1)
            try:
                gh("release", "delete", tag, "--repo", repo, "--cleanup-tag", "-y", check=False)
            except Exception:
                pass

    try:
        openssl("enc", tmp / "app.apk", tmp / "app.apk.enc", pw)
        (tmp / "app.apk").unlink()          # no plain copy is kept
        update(rid, message="Uploading the encrypted APK")
        gh("release", "create", tag, str(tmp / "app.apk.enc"), "--repo", repo, "--title", tag,
           "--notes", "encrypted test APK, removed after the run")
        (tmp / "app.apk.enc").unlink()
        started = time.time()
        update(rid, message="Starting the emulators")
        gh("workflow", "run", WORKFLOW, "--repo", repo, "-f", f"release_tag={tag}",
           "-f", "personas=" + ",".join(personas), "-f", f"max_steps={steps}",
           "-f", "notes=" + notes, "-f", "skip=" + skip)
        run_id = find_run(repo, started)
        update(rid, gh_run=run_id, state="running", message="Phones are testing")
        while True:
            time.sleep(POLL)
            v = json.loads(gh("run", "view", str(run_id), "--repo", repo, "--json", "status,conclusion,jobs"))
            jobs = [j for j in v.get("jobs", []) if j["name"].startswith("test")]
            done = sum(1 for j in jobs if j["status"] == "completed")
            update(rid, done=done, total=max(len(personas), len(jobs)),
                   message=f"{done} of {max(len(personas), len(jobs))} phones finished")
            if v["status"] == "completed":
                break
        remove_release()
        update(rid, message="Downloading the results")
        fetch_results(repo, pw, run_id, d)
        update(rid, state="done", message="Report is ready", conclusion=v.get("conclusion"))
    except Exception as e:                      # shown on the page, never a silent failure
        update(rid, state="failed", message=str(e)[:400])
    finally:
        remove_release()
        for f in tmp.glob("*"):
            f.unlink(missing_ok=True)


def find_run(repo, started):
    for _ in range(40):
        time.sleep(min(POLL, 5))
        runs = json.loads(gh("run", "list", "--repo", repo, "--workflow", WORKFLOW, "--limit", "5",
                             "--json", "databaseId,createdAt,event"))
        for r in runs:
            t = datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")).timestamp()
            if r["event"] == "workflow_dispatch" and t >= started - 10:
                return r["databaseId"]
    raise RuntimeError("The test run did not start on GitHub. Is the workflow file in the repo?")


def fetch_results(repo, pw, run_id, d):
    raw = d / "raw"
    raw.mkdir(exist_ok=True)
    gh("run", "download", str(run_id), "--repo", repo, "-D", str(raw), check=False)
    out = d / "results"
    out.mkdir(exist_ok=True)
    for enc in raw.glob("*/*.tgz.enc"):
        tgz = raw / (enc.stem)
        openssl("dec", enc, tgz, pw)
        subprocess.run(["tar", "xzf", str(tgz), "-C", str(out)], check=True)
        tgz.unlink()
    chk = raw / "model-check" / "model-check.txt"
    if chk.exists():
        (d / "model-check.txt").write_text(chk.read_text()[:3000])
    for f in raw.rglob("*"):
        if f.is_file():
            f.unlink()


# ---------- report ----------
SEV_COLOR = {"blocker": "#c0392b", "major": "#d68910", "minor": "#5d6d7e"}
CSS = """body{font:15px/1.5 system-ui,sans-serif;max-width:980px;margin:24px auto;padding:0 16px;color:#1c2833}
h1{font-size:22px}h2{font-size:18px;margin-top:28px}.card{border:1px solid #d5d8dc;border-radius:10px;padding:12px;margin:10px 0;display:flex;gap:14px}
.card img{width:120px;border:1px solid #ccc;border-radius:6px;cursor:zoom-in}.sev{color:#fff;border-radius:4px;padding:1px 7px;font-size:12px}
.meta{color:#707b7c;font-size:13px}table{border-collapse:collapse}td,th{border:1px solid #d5d8dc;padding:4px 10px;text-align:left}
a{color:#1f618d}.big{position:fixed;inset:0;background:#000d;display:none;align-items:center;justify-content:center}.big img{max-height:95vh}"""


def report_html(rid):
    d = HOME / "runs" / rid
    st = RUNS.get(rid) or json.loads((d / "state.json").read_text())
    reports = []
    for f in sorted((d / "results").glob("*/report.json")):
        try:
            reports.append((f.parent.name, json.loads(f.read_text())))
        except ValueError:
            pass
    e = html.escape
    out = [f"<!doctype html><meta charset=utf-8><title>Report {e(rid)}</title><style>{CSS}</style>",
           f"<h1>Test report: {e(st.get('name', ''))}</h1><p class=meta>{e(rid)}</p>"]
    check = d / "model-check.txt"
    chk_text = check.read_text() if check.exists() else ""
    no_model = bool(re.search(r"\b0 of \d+ models usable", chk_text))
    blind = [n for n, r in reports if r.get("screens") and not r.get("coverage", {}).get("ai_reviewed")]
    if no_model or blind or not reports:
        out.append("<div style='background:#fdedec;border:1px solid #c0392b;border-radius:8px;padding:10px;margin:12px 0'>"
                   "<b>The AI could not do its work</b>, so this report does NOT show what the AI would find in your app: "
                   "only the robot's checks ran (screens opened, crashes, accessibility).")
        if chk_text:
            out.append(f"<pre style='white-space:pre-wrap'>{e(chk_text)}</pre>")
        for n, r in reports:
            if n in blind and r.get("ai_note"):
                out.append(f"<div class=meta>{e(n)}: {e(r['ai_note'])}</div>")
        out.append("</div>")
    if not reports:
        out.append("<p>No phone produced a report. Open the run in GitHub (Actions tab) to see why.</p>")
    out.append("<table><tr><th>Phone</th><th>Screens seen</th><th>Controls pressed</th><th>Ended because</th><th>Blocker</th><th>Major</th><th>Minor</th></tr>")
    for name, r in reports:
        n = {s: sum(1 for i in r["issues"] if i["severity"] == s) for s in SEV_COLOR}
        cv = r.get("coverage", {})
        out.append(f"<tr><td>{e(name)}</td><td>{cv.get('screens', '?')}</td><td>{cv.get('pressed', '?')}</td><td>{e(str(r['stopped']))}</td>"
                   f"<td>{n['blocker']}</td><td>{n['major']}</td><td>{n['minor']}</td></tr>")
    out.append("</table>")
    for name, r in reports:
        out.append(f"<h2>{e(name)}</h2>")
        for i in r["issues"]:
            shot = i.get("screenshot") or ""
            img = f"<img src='/files/{rid}/{e(name)}/{e(shot)}?t={Handler.token}' onclick='big(this)'>" if shot and SAFE_NAME.match(name) else ""
            col = SEV_COLOR.get(i["severity"], "#5d6d7e")
            out.append(f"<div class=card>{img}<div><span class=sev style='background:{col}'>{e(i['severity'])}</span> "
                       f"<b>{e(i['title'])}</b><div>{e(i['detail'])}</div>"
                       f"<div class=meta>step {i['step']} · found by {e(str(i['source']))}</div></div></div>")
        if not r["issues"]:
            out.append("<p class=meta>No issues seen on this phone.</p>")
        cv = r.get("coverage", {})
        if cv.get("skipped"):
            out.append(f"<p class=meta>Not pressed on purpose (destructive or skipped by you): {e(', '.join(cv['skipped']))}</p>")
        if r.get("ai_note") and name not in blind:
            out.append(f"<p class=meta>{e(r['ai_note'])}</p>")
        shots = [x for x in r.get("screens", []) if SAFE_NAME.match(name) and x.get("screenshot")]
        if shots:
            out.append(f"<details><summary>All {len(shots)} screens this phone saw</summary><div style='display:flex;flex-wrap:wrap;gap:10px;margin:10px 0'>")
            for x in shots:
                out.append(f"<figure style='margin:0;width:120px'><img style='width:120px;border:1px solid #ccc;border-radius:6px;cursor:zoom-in' "
                           f"src='/files/{rid}/{e(name)}/{e(x['screenshot'])}?t={Handler.token}' onclick='big(this)'>"
                           f"<figcaption class=meta>step {x['step']}: {e(x['title'])}</figcaption></figure>")
            out.append("</div></details>")
        if r.get("actions"):
            out.append("<details><summary>What the robot pressed, step by step</summary><pre class=meta style='white-space:pre-wrap'>"
                       + e("\n".join(r["actions"])) + "</pre></details>")
    out.append("<p class=meta>The AI can be wrong or miss things: check each issue on its screenshot before acting on it.</p>"
               "<div class=big onclick=this.style.display='none'><img></div>"
               "<script>function big(i){var b=document.querySelector('.big');b.firstChild.src=i.src;b.style.display='flex'}</script>")
    return "\n".join(out)


# ---------- web page ----------
def page(token):
    boxes = "".join(
        f"<label><input type=checkbox value='{html.escape(p['id'])}' {'checked' if p['id'] in ('anna', 'malik') else ''}> "
        f"<b>{html.escape(p['id'])}</b> <span class=meta>{html.escape(p['device']['name'])}, {html.escape(p.get('locale', ''))}, "
        f"text x{p['device'].get('font_scale', 1)}, {html.escape(p['device'].get('theme', ''))}</span></label><br>"
        for p in android_personas())
    return f"""<!doctype html><meta charset=utf-8><title>APK tester</title><style>{CSS}
.drop{{border:2px dashed #85929e;border-radius:12px;padding:28px;text-align:center}}button{{font-size:16px;padding:8px 18px}}
</style><h1>APK tester</h1>
<div class=drop><input type=file id=f accept=.apk></div>
<h2>Phones</h2>{boxes}<h2>Instructions (optional)</h2>
<p class=meta>Tell the tester what the app is and what to look out for. It presses every control it finds on its own.</p>
<textarea id=n rows=3 style="width:100%" placeholder="Example: an app that connects to a car. Check the Home, Control and Map tabs."></textarea>
<p class=meta>Never press controls with these words (comma separated; delete, pay, sign out and similar are always skipped):</p>
<input id=k style="width:100%" placeholder="Example: factory reset, unpair, buy">
<p>Steps per phone: <input id=s type=number value=60 min=5 max=200 style=width:70px>
<span class=meta>Each step is one screen look. More steps = more of the app is covered (and a longer run).</span></p>
<p><button id=go>Test this APK</button> <span id=msg class=meta></span></p>
<h2>Earlier runs</h2><div id=runs class=meta>loading</div>
<script>
const T={json.dumps(token)};
async function runs(){{const r=await fetch('/api/runs',{{headers:{{'X-Token':T}}}});const a=await r.json();
 document.getElementById('runs').innerHTML=a.map(x=>`<div>${{x.id}} · ${{x.name||''}} · <b>${{x.state}}</b> · ${{x.message||''}}
 ${{x.state=='done'?` · <a href="/report/${{x.id}}?t=${{T}}" target=_blank>open report</a>`:''}}</div>`).join('')||'none yet'}}
document.getElementById('go').onclick=async()=>{{
 const f=document.getElementById('f').files[0];if(!f)return msg('Choose an APK first');
 const p=[...document.querySelectorAll('input[type=checkbox]:checked')].map(c=>c.value);if(!p.length)return msg('Choose a phone');
 msg('Sending...');const r=await fetch('/api/run',{{method:'POST',body:f,headers:{{'X-Token':T,'X-Name':encodeURIComponent(f.name),
 'X-Personas':p.join(','),'X-Steps':document.getElementById('s').value,
 'X-Notes':encodeURIComponent(document.getElementById('n').value),'X-Skip':encodeURIComponent(document.getElementById('k').value)}}}});const j=await r.json();
 msg(r.ok?'Started: '+j.id+'. It takes 10-30 minutes; you can close this page and come back.':(j.error||'failed'));runs()}};
function msg(t){{document.getElementById('msg').textContent=t}}
runs();setInterval(runs,10000);
</script>"""


class Handler(BaseHTTPRequestHandler):
    token = ""
    port = 0

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype="text/html; charset=utf-8"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def json(self, code, obj):
        self.reply(code, json.dumps(obj), "application/json")

    def allowed(self):
        """Only this computer's own page may talk to the tool (stops other websites)."""
        if self.headers.get("Host", "") not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            return False
        qs = self.path.split("?t=", 1)[1] if "?t=" in self.path else ""
        tok = self.headers.get("X-Token") or qs.split("&")[0]
        return secrets.compare_digest(tok, self.token)

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, "forbidden")
        path = self.path.split("?")[0]
        if path == "/":
            return self.reply(200, page(self.token))
        if path == "/api/runs":
            for f in (HOME / "runs").glob("*/state.json"):
                rid = f.parent.name
                if rid not in RUNS and RUN_ID.match(rid):
                    RUNS[rid] = json.loads(f.read_text())
            return self.json(200, sorted(RUNS.values(), key=lambda r: r["created"], reverse=True)[:30])
        m = re.fullmatch(r"/report/([^/]+)", path)
        if m and RUN_ID.match(m[1]) and (HOME / "runs" / m[1]).exists():
            return self.reply(200, report_html(m[1]))
        m = re.fullmatch(r"/files/([^/]+)/([^/]+)/shots/([^/]+\.png)", path)
        if m and RUN_ID.match(m[1]) and SAFE_NAME.match(m[2]) and SAFE_NAME.match(m[3]):
            f = HOME / "runs" / m[1] / "results" / m[2] / "shots" / m[3]
            if f.is_file():
                return self.reply(200, f.read_bytes(), "image/png")
        self.reply(404, "not found")

    def do_POST(self):
        if not self.allowed() or self.path != "/api/run":
            return self.reply(403, "forbidden")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= MAX_APK:
                return self.json(400, {"error": "APK is empty or bigger than 300 MB"})
            data = self.rfile.read(n)
            if data[:2] != b"PK":
                return self.json(400, {"error": "This is not an APK file"})
            valid = {p["id"] for p in android_personas()}
            personas = [x for x in self.headers.get("X-Personas", "").split(",") if x in valid]
            if not personas:
                return self.json(400, {"error": "Choose at least one phone"})
            steps = max(5, min(200, int(self.headers.get("X-Steps", "60") or 60)))
            from urllib.parse import unquote
            name = unquote(self.headers.get("X-Name", "app.apk"))[:80]
            clean = lambda t, n: "".join(c for c in unquote(t) if c == " " or c.isprintable())[:n]
            notes, skip = clean(self.headers.get("X-Notes", ""), 600), clean(self.headers.get("X-Skip", ""), 200)
            cfg()
            self.json(200, {"id": start_run(data, name, personas, steps, notes, skip)})
        except (ValueError, SystemExit) as e:
            self.json(400, {"error": str(e) or "bad request"})


def serve(port=8765, open_browser=True):
    cfg()
    (HOME / "runs").mkdir(parents=True, exist_ok=True)
    Handler.token, Handler.port = secrets.token_urlsafe(16), port
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/?t={Handler.token}"
    print("APK tester is open at", url, "\nPress Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return srv


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "setup":
        setup(sys.argv[2])
    elif len(sys.argv) == 1:
        serve()
    else:
        sys.exit(__doc__)
