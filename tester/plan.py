"""Builds the job matrix of the workflow: one emulator per chosen Android persona.
Usage: python3 tester/plan.py anna,malik     (or: all)"""
import json, sys
from pathlib import Path

def plan(wanted, path=None):
    people = [p for p in json.loads(Path(path or Path(__file__).resolve().parent.parent / "personas.json").read_text())
              if p.get("platform") == "android"]
    ids = [x.strip() for x in wanted.split(",") if x.strip()]
    chosen = people if ids == ["all"] else [p for p in people if p["id"] in ids]
    unknown = sorted(set(ids) - {p["id"] for p in people} - {"all"})
    if unknown:
        raise SystemExit("unknown Android persona(s): " + ", ".join(unknown))
    if not chosen:
        raise SystemExit("no persona chosen")
    out = []
    for p in chosen:
        d = p.get("device", {})
        geo = p.get("geo") or [0, 0]
        out.append({"persona": p["id"], "api": d.get("android_api", 34), "profile": d.get("profile", "pixel_6"),
                    "font_scale": d.get("font_scale", 1.0), "theme": d.get("theme", "light"),
                    "locale": p.get("locale", "en-US"), "lat": geo[0], "lng": geo[1]})
    return out

if __name__ == "__main__":
    print(json.dumps(plan(sys.argv[1] if len(sys.argv) > 1 else "anna,malik")))
