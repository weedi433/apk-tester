"""Tester for one persona on one emulator: goes through the WHOLE app.

A robot (no model) opens every screen and presses every control once, depth first:
on each screen it presses what it has not pressed yet, scrolls to find more, then goes
Back. It stops when nothing new is left, or when the step budget is used up.
The AI looks at each NEW screen once (screenshot + control list) and reports what looks
wrong for this persona, so the free model limits last much longer than with one call per tap.
Every issue is saved together with the screenshot it was seen on, and every screen is kept.

Usage: python3 tester/agent.py --persona anna --package com.example.app --out results/anna
Optional env: NOTES (what to look out for), SKIP_WORDS (never press controls with these words)
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tester"))

SEVERITIES = ("blocker", "major", "minor")
ELEMENT = re.compile(r'^- (field|button|text) "(.*)" centre=\((-?\d+),(-?\d+)\)$')

# The robot never presses a control whose name says it destroys, pays or signs out (several languages).
DANGER = [
    "delete", "remove", "erase", "clear data", "reset", "factory", "unpair", "forget", "uninstall", "install",
    "pay", "buy", "purchase", "subscribe", "upgrade", "checkout", "order now",
    "sign out", "log out", "logout", "deactivate", "close account",
    "eliminar", "borrar", "supprimer", "effacer", "löschen", "entfernen", "excluir", "remover", "apagar",
    "sil", "kaldır", "удалить", "حذف", "削除", "삭제", "हटाएं", "मिटाएं",
    "comprar", "acheter", "kaufen", "satın", "купить", "شراء", "購入",
    "cerrar sesión", "déconnexion", "abmelden", "çıkış", "выйти", "تسجيل الخروج", "ログアウト",
]

SYSTEM = """You are a mobile app tester playing a person. You see one screenshot of an Android phone (half size) and a numbered list of the controls on it.
Look at it like this person would, and report what looks wrong for THIS person: cut-off or overlapping text, controls off screen or too small, unreadable contrast, missing labels, confusing wording, jargon, dead-looking buttons, errors, spinners that never end, untranslated text, layout broken by large text.
Only report what you can actually see on this screenshot. Do not invent problems. Do NOT report: the Android system UI or keyboard, a missing dark mode, ads or 'Test Ad' labels (emulators always show test ads), or a 'Not connected' state that only says no device is connected.

Answer with ONE JSON object and nothing else:
{"issues": [{"title": "short", "severity": "blocker|major|minor", "detail": "what you see and where"}]}
"issues" is [] when nothing is wrong."""


def sh(*args, raw=False, timeout=60):
    r = subprocess.run(list(args), capture_output=True, timeout=timeout)
    return r.stdout if raw else r.stdout.decode("utf-8", "replace")


class Device:
    """The real phone, through adb. Tests replace it with a fake."""

    def __init__(self, package, shots):
        self.package, self.shots = package, Path(shots)
        self.w = self.h = 0

    def capture(self, n):
        out = sh("python3", str(ROOT / "scripts/android/screen.py"), str(self.shots), f"{n:02d}", timeout=120)
        m = re.search(r"screen (\d+)x(\d+)", out)
        if m:
            self.w, self.h = int(m.group(1)), int(m.group(2))
        elements, extra = [], []
        for line in out.splitlines()[1:]:
            e = ELEMENT.match(line)
            if e:
                elements.append({"kind": e[1], "label": e[2], "x": int(e[3]), "y": int(e[4])})
            elif line.strip():
                extra.append(line)
        return {"png": self.shots / f"{n:02d}.png", "elements": elements, "extra": "\n".join(extra)}

    def tap(self, x, y):
        sh("adb", "shell", "input", "tap", str(x), str(y))

    def swipe(self, direction):
        w, h = self.w or 1080, self.h or 1920
        cx, cy = w // 2, h // 2
        d = {"up": (cx, h * 2 // 3, cx, h // 3), "down": (cx, h // 3, cx, h * 2 // 3),
             "left": (w * 3 // 4, cy, w // 4, cy), "right": (w // 4, cy, w * 3 // 4, cy)}[direction]
        sh("adb", "shell", "input", "swipe", *map(str, d), "300")

    def type(self, text):
        sh("python3", str(ROOT / "scripts/android/type.py"), text)

    def back(self):
        sh("adb", "shell", "input", "keyevent", "KEYCODE_BACK")

    def launch(self):
        sh("adb", "shell", "monkey", "-p", self.package, "-c", "android.intent.category.LAUNCHER", "1")

    def foreground_ok(self):
        out = sh("adb", "shell", "dumpsys", "window", "windows")
        focus = [l for l in out.splitlines() if "mCurrentFocus" in l or "mFocusedApp" in l]
        return (not focus) or any(self.package in l for l in focus)


def extract_json(text):
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            depth += (text[i] == "{") - (text[i] == "}")
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except ValueError:
                    break
        start = text.find("{", start + 1)
    raise ValueError("no JSON in answer")


def check_review(text):
    d = extract_json(text)
    if not isinstance(d, dict) or not isinstance(d.get("issues", []), list):
        raise ValueError("no issues list")
    return d


def norm(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


class Report:
    def __init__(self, persona):
        self.persona, self.issues, self.seen, self.steps, self.stopped = persona, [], set(), 0, "finished"
        self.screens, self.actions, self.coverage, self.ai_note = [], [], {}, ""

    def add(self, title, severity, detail, shot, source, step):
        key = norm(title)
        if not key or key in self.seen:
            return
        self.seen.add(key)
        sev = severity if severity in SEVERITIES else "minor"
        self.issues.append({"title": title[:120], "severity": sev, "detail": detail[:600],
                            "screenshot": shot, "source": source, "step": step})

    def save(self, out):
        order = {s: i for i, s in enumerate(SEVERITIES)}
        self.issues.sort(key=lambda i: (order[i["severity"]], i["step"]))
        data = {"persona": self.persona, "steps": self.steps, "stopped": self.stopped, "issues": self.issues,
                "screens": self.screens, "coverage": self.coverage, "ai_note": self.ai_note,
                "actions": self.actions[:400]}
        (Path(out) / "report.json").write_text(json.dumps(data, indent=1))
        return data


def screen_signature(cap):
    labels = sorted({re.sub(r"\d+", "#", e["label"]) for e in cap["elements"] if e["label"]})
    return hashlib.md5("|".join(labels).encode()).hexdigest()


def key_of(e):
    if e["label"]:
        return f'{e["kind"]}:{e["label"].strip().lower()}'
    return f'{e["kind"]}:@{e["x"] // 40},{e["y"] // 40}'


def dangerous(label, extra=()):
    low = label.lower()
    return any(w in low for w in list(DANGER) + [x for x in extra if x])


def field_text(label):
    low = label.lower()
    if "mail" in low:
        return "tester@example.com"
    if any(k in low for k in ("phone", "tel", "mobile", "number")):
        return "5551234567"
    if "pass" in low:
        return "Test1234!"
    if "name" in low or "nom" in low:
        return "Alex Tester"
    return "test"


def build_prompt(persona, settings, cap, notes):
    els = "\n".join(f'{i}. {e["kind"]} "{e["label"]}"' for i, e in enumerate(cap["elements"], 1)) or "(no readable controls)"
    signals = f"\nSystem signals:\n{cap['extra'][:800]}" if cap["extra"] else ""
    about = f"\nAbout the app / what to look out for: {notes[:600]}" if notes else ""
    return (f"Persona: {persona['profile']}\nGoal of this person: {persona['goal']}\nPhone: {settings}{about}\n\n"
            f"Controls on screen:\n{els}{signals}\n\nWhat is wrong on this screen for this person?")


def run(persona, device, router, out, max_steps=60, sleep=2.0, notes="", skip=(), max_ai_calls=60):
    from router import AllBusy, image_part
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rep = Report(persona["id"])
    dv = persona.get("device", {})
    settings = (f'{dv.get("name", "phone")}, font scale x{dv.get("font_scale", 1.0)}, theme {dv.get("theme", "light")}, '
                f'language {persona.get("locale", "en-US")}')
    device.launch()
    time.sleep(sleep * 2)
    seen, tried, skipped = {}, set(), []
    ai = {"reviewed": 0, "skipped": 0, "fails": 0, "off": False}
    idle = scroll_run = 0
    last = "start"
    stopped = None
    for step in range(1, max_steps + 1):
        rep.steps = step
        cap = device.capture(step)
        shot = str(Path(cap["png"]).relative_to(out)) if str(cap["png"]).startswith(str(out)) else Path(cap["png"]).name

        # Signals that need no model. The phone's own system apps log crashes too (systemui, Google app):
        # only a crash that names the app under test counts.
        cut = cap["extra"].find("ERRORS SINCE LAST SCREENSHOT")
        a11y_text = (cap["extra"] if cut < 0 else cap["extra"][:cut]).strip()
        errors = "" if cut < 0 else cap["extra"][cut:]
        pkg = getattr(device, "package", "")
        if errors and pkg and pkg in errors:
            rep.add("App crash or error in the log", "blocker", errors[:500], shot, "log", step)
        else:
            errors = ""
        cap["extra"] = (a11y_text + "\n" + errors).strip()
        if a11y_text and sum(1 for i in rep.issues if i["source"] == "a11y") < 8:
            rep.add(f"Accessibility check failed (screen {step})", "minor", a11y_text[:500], shot, "a11y", step)

        if not device.foreground_ok():
            if last.startswith("tap "):     # a button took us out of the app (an ad, a link, or a crash)
                rep.add(f"Pressing {last[4:]} left the app", "minor",
                        "After this press the app was no longer in front (another app opened, or the app closed).",
                        shot, "robot", step)
            rep.actions.append(f"{step}: app not in front, started again")
            device.launch()
            time.sleep(sleep * 2)
            last = "relaunch"
            continue

        sig = screen_signature(cap)
        if sig not in seen:
            seen[sig] = len(seen) + 1
            title = next((e["label"] for e in cap["elements"] if e["label"]), "(no text)")
            rep.screens.append({"step": step, "screenshot": shot, "title": title[:60], "controls": len(cap["elements"])})
            if ai["off"] or ai["reviewed"] >= max_ai_calls:
                ai["skipped"] += 1
            else:
                try:
                    text, provider = router.chat(
                        [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": [{"type": "text", "text": build_prompt(persona, settings, cap, notes)},
                                                      image_part(cap["png"])]}],
                        max_tokens=600, validate=check_review)
                    ai["reviewed"] += 1
                    ai["fails"] = 0
                    for it in (check_review(text).get("issues") or [])[:6]:
                        if isinstance(it, dict) and it.get("title"):
                            rep.add(str(it["title"]), str(it.get("severity", "minor")).lower(), str(it.get("detail", "")),
                                    shot, provider, step)
                except AllBusy as e:
                    ai["skipped"] += 1
                    ai["fails"] += 1
                    if ai["fails"] >= 3:
                        ai["off"] = True
                        rep.ai_note = f"The AI stopped reviewing screens after repeated failures. {e}"[:600]

        # The robot: press the next control that was not pressed yet
        fresh = []
        for e in cap["elements"]:
            if e["kind"] in ("button", "field") and key_of(e) not in tried:
                if dangerous(e["label"], skip):
                    tried.add(key_of(e))
                    skipped.append(e["label"])
                else:
                    fresh.append(e)
        if fresh:
            e = fresh[0]
            tried.add(key_of(e))
            device.tap(e["x"], e["y"])
            note = f'{e["kind"]} "{e["label"][:40]}"' if e["label"] else f'{e["kind"]} at {e["x"]},{e["y"]}'
            if e["kind"] == "field":
                time.sleep(0.5)
                device.type(field_text(e["label"]))
                note += " (typed a test value)"
            rep.actions.append(f"{step}: {note}")
            last = f'tap {note}'
            idle = scroll_run = 0
        else:
            idle += 1
            if idle >= 8:
                stopped = "finished: everything reachable was pressed"
                break
            if scroll_run < 3:
                device.swipe("up")
                scroll_run += 1
                rep.actions.append(f"{step}: scrolled to look for more")
                last = "scroll"
            else:
                device.back()
                rep.actions.append(f"{step}: Back")
                last = "back"
        time.sleep(sleep)
    rep.stopped = stopped or f"reached the step limit ({max_steps}); more may be left to press"
    rep.coverage = {"screens": len(seen), "pressed": len(tried) - len(skipped), "skipped": sorted(set(skipped))[:30],
                    "ai_reviewed": ai["reviewed"], "ai_skipped": ai["skipped"]}
    if ai["skipped"] and not rep.ai_note:
        rep.ai_note = f"The AI could not review {ai['skipped']} screen(s) (limit reached or AI call budget used)."
    return rep.save(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--persona", required=True)
    ap.add_argument("--package", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-steps", type=int, default=60)
    a = ap.parse_args()
    from router import Router
    import random
    time.sleep(random.uniform(0, 20))      # many phones must not hit the same free key in the same second
    persona = next(p for p in json.loads((ROOT / "personas.json").read_text()) if p["id"] == a.persona)
    out = Path(a.out)
    (out / "shots").mkdir(parents=True, exist_ok=True)
    skip = [w.strip().lower() for w in os.environ.get("SKIP_WORDS", "").split(",") if w.strip()]
    rep = run(persona, Device(a.package, out / "shots"), Router(max_wait=45), out, a.max_steps,
              notes=os.environ.get("NOTES", ""), skip=skip)
    print(json.dumps({k: rep[k] for k in ("persona", "steps", "stopped", "coverage")}), len(rep["issues"]), "issues")


if __name__ == "__main__":
    main()
