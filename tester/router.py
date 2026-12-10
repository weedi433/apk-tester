"""Free-model router: asks vision models from several free providers and moves
to the next one when a provider hits its limit (HTTP 429), is down, or answers
badly. Standard library only.

Providers are read from tester/providers.json. Each one needs an API key in an
environment variable (set as a GitHub secret in the workflow). Providers without
a key are skipped, so you can start with one and add more later.

Every provider must speak the OpenAI "chat/completions" format with image input
(Gemini, OpenRouter and Groq all do).
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_providers(path=None):
    path = Path(path or os.environ.get("PROVIDERS_FILE") or HERE / "providers.json")
    entries = json.loads(path.read_text())
    out = []
    for e in entries:
        key = os.environ.get(e["key_env"], "").strip()
        if not key:
            continue
        for model in e["models"]:
            out.append({"name": f'{e["name"]}:{model}', "url": e["url"], "key": key,
                        "model": model, "extra_headers": e.get("headers", {})})
    return out


class AllBusy(Exception):
    pass


def _why(e):
    """Short reason of an HTTP error, with the provider's own message when it gives one."""
    try:
        body = e.read().decode("utf-8", "replace")
        msg = json.loads(body)
        msg = msg[0] if isinstance(msg, list) else msg
        msg = msg.get("error", msg)
        msg = msg.get("message", msg) if isinstance(msg, dict) else msg
    except Exception:
        msg = ""
    return f"HTTP {e.code}" + (f" ({' '.join(str(msg).split())[:220]})" if msg else "")


class Router:
    def __init__(self, providers=None, cooldown=65, max_wait=300, timeout=90, log=None):
        self.providers = providers if providers is not None else load_providers()
        self.cooldown = cooldown        # seconds a limited provider rests
        self.max_wait = max_wait        # longest we wait when every provider rests
        self.timeout = timeout
        self.rest_until = {}            # provider name -> time it may be used again
        self.last_error = {}            # provider name -> why it last failed
        self.stats = {}                 # provider name -> calls ok
        self.log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        if not self.providers:
            raise AllBusy("no provider has an API key: set GEMINI_API_KEY, OPENROUTER_API_KEY or GROQ_API_KEY")

    def _call(self, p, messages, max_tokens):
        body = json.dumps({"model": p["model"], "messages": messages, "max_tokens": max_tokens,
                           "temperature": 0.2}).encode()
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + p["key"], **p["extra_headers"]}
        req = urllib.request.Request(p["url"], data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read())
        text = data["choices"][0]["message"]["content"]
        if isinstance(text, list):
            text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
        if not text or not text.strip():
            raise ValueError("empty answer")
        return text

    def chat(self, messages, max_tokens=700, validate=None):
        """Returns (text, provider name). `validate(text)` may raise to reject a bad answer."""
        deadline = time.time() + self.max_wait
        while True:
            now = time.time()
            ready = [p for p in self.providers if self.rest_until.get(p["name"], 0) <= now]
            if not ready:
                soonest = min(self.rest_until.values())
                if soonest > deadline:
                    why = "; ".join(f"{k}: {v}" for k, v in self.last_error.items())[:600]
                    raise AllBusy("every provider is at its limit or refused the key. " + why)
                wait = max(1, soonest - now)
                self.log(f"[router] all providers resting, waiting {wait:.0f}s")
                time.sleep(wait)
                continue
            for p in ready:
                try:
                    text = self._call(p, messages, max_tokens)
                    if validate:
                        validate(text)
                    self.stats[p["name"]] = self.stats.get(p["name"], 0) + 1
                    return text, p["name"]
                except urllib.error.HTTPError as e:
                    self.last_error[p["name"]] = _why(e)
                    retry = e.headers.get("Retry-After") if e.headers else None
                    rest = float(retry) if retry and retry.replace(".", "").isdigit() else self.cooldown
                    if e.code in (401, 403, 404):   # bad key / model gone: do not retry soon
                        rest = 3600
                    self.rest_until[p["name"]] = time.time() + rest
                    self.log(f"[router] {p['name']} {self.last_error[p['name']]}, resting {rest:.0f}s, next provider")
                except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                    self.rest_until[p["name"]] = time.time() + 30
                    self.last_error[p["name"]] = f"network error ({e})"[:220]
                    self.log(f"[router] {p['name']} network error ({e}), next provider")
                except (ValueError, KeyError, IndexError) as e:   # bad or rejected answer
                    self.log(f"[router] {p['name']} bad answer ({e}), next provider")
            # every ready provider failed this round: loop, the resting ones are skipped


def image_part(png_path):
    b64 = base64.b64encode(Path(png_path).read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}


if __name__ == "__main__":
    r = Router()
    msg = [{"role": "user", "content": "Reply with the single word: ok"}]
    print(r.chat(msg, max_tokens=20))
