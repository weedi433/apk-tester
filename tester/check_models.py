"""Before any emulator starts: asks every provider one tiny question WITH a tiny
picture, so a wrong key, a retired model or a model that cannot see images is
found in seconds, with the provider's own reason, instead of after 10 emulators.

Writes model-check.txt (and the GitHub step summary). Exit code 1 when no provider works.
"""
import base64
import os
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import router

def make_png(w=64, h=64, rgb=(220, 30, 30)):
    """A solid-colour PNG built with the standard library only (always valid)."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    row = b"\x00" + bytes(rgb) * w
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))


RED = make_png()


def check(providers):
    lines, ok = [], 0
    msg = [{"role": "user", "content": [
        {"type": "text", "text": "What color is this picture? Answer with one word."},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(RED).decode()}}]}]
    for p in providers:
        r = router.Router([p], cooldown=1, max_wait=0, timeout=40, log=lambda m: None)
        try:
            text, _ = r.chat(msg, max_tokens=10)
            ok += 1
            lines.append(f"OK    {p['name']}: sees images, answered: {text.strip()[:30]}")
        except router.AllBusy as e:
            lines.append(f"FAIL  {p['name']}: {str(e).split('. ', 1)[-1][:220]}")
        except Exception as e:   # anything unexpected is still a clear line, never a crash
            lines.append(f"FAIL  {p['name']}: {type(e).__name__} {str(e)[:150]}")
    return ok, lines


def main():
    providers = router.load_providers()
    if not providers:
        lines, ok = ["FAIL  no API key found. Set GEMINI_API_KEY, OPENROUTER_API_KEY or GROQ_API_KEY as repo secrets."], 0
    else:
        ok, lines = check(providers)
    text = "\n".join(lines) + f"\n\n{ok} of {len(providers)} models usable\n"
    Path("model-check.txt").write_text(text)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("### AI model check\n```\n" + text + "```\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
