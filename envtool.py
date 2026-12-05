#!/usr/bin/env python3
"""Edit the project's .env safely (used by setup.sh / finswing.sh so you never edit files by hand).

  envtool.py init                 create .env from .env.example and generate FINSWING_SECRET if missing
  envtool.py set-stdin KEY        read the value from stdin (keeps secrets out of the process list)
  envtool.py status               show which settings are present (values masked)
"""
import os
import secrets
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"
PLACEHOLDERS = ("your-", "your_", "replace-with", "changeme", "xxx")


def read():
    return ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []


def write(lines):
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV, stat.S_IRUSR | stat.S_IWUSR)  # owner-only
    except OSError:
        pass


def get(lines, key):
    for ln in lines:
        if ln.startswith(key + "="):
            return ln.split("=", 1)[1].strip().strip("'\"")
    return ""


def put(lines, key, value):
    for i, ln in enumerate(lines):
        if ln.startswith(key + "="):
            lines[i] = f"{key}={value}"
            return lines
    return lines + [f"{key}={value}"]


def real(v):
    return bool(v) and not v.lower().startswith(PLACEHOLDERS)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "init":
        lines = read() or (EXAMPLE.read_text(encoding="utf-8").splitlines() if EXAMPLE.exists() else [])
        if len(get(lines, "FINSWING_SECRET")) < 32 or not real(get(lines, "FINSWING_SECRET")):
            lines = put(lines, "FINSWING_SECRET", secrets.token_urlsafe(48))
            print("Generated a new FINSWING_SECRET.")
        write(lines)
        print(".env ready (owner-only permissions).")
    elif cmd == "set-stdin" and len(argv) > 2:
        value = sys.stdin.read().strip()
        if not value:
            print("Nothing entered; nothing changed.")
            return 1
        write(put(read(), argv[2], value))
        print(f"Saved {argv[2]}.")
    elif cmd == "status":
        lines = read()
        for k in ("ANTHROPIC_API_KEY", "FINSWING_SECRET", "TWELVEDATA_API_KEY"):
            v = get(lines, k)
            print(f"{k}: {'set (' + str(len(v)) + ' chars)' if real(v) else 'NOT SET'}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
