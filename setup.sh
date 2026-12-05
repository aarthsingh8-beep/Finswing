#!/usr/bin/env bash
# FINSWING one-time setup (Android Termux, Linux or macOS). Safe to run again.
set -u
cd "$(dirname "$0")"
say() { printf '\n== %s ==\n' "$1"; }

say "1/5 Checking Python"
if command -v pkg >/dev/null 2>&1 && [ -n "${PREFIX:-}" ]; then
  echo "Termux detected: installing Python and build helpers (this can take a few minutes)..."
  pkg install -y python openssl libffi >/dev/null 2>&1 || pkg install -y python
  pkg install -y python-pydantic >/dev/null 2>&1 || true   # prebuilt pydantic if your Termux repo has it
fi
PY=$(command -v python3 || command -v python || true)
if [ -z "$PY" ]; then echo "Python 3 not found. On Termux run: pkg install python"; exit 1; fi
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' || { echo "Python 3.10+ is required."; exit 1; }
echo "Using $($PY --version)"

say "2/5 Virtual environment"
if [ ! -d .venv ]; then "$PY" -m venv --system-site-packages .venv 2>/dev/null || echo "(venv unavailable, using system Python)"; fi
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi

say "3/5 Installing dependencies"
"$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
if ! "$PY" -m pip install -r requirements.txt; then
  echo "Standard install failed (common on Android because pydantic v2 needs Rust). Trying the pure-Python fallback..."
  "$PY" -m pip install -r requirements-legacy.txt || { echo "Dependency install failed. See the messages above and README.md > Troubleshooting."; exit 1; }
fi
"$PY" -c 'import fastapi, uvicorn, pydantic; print("fastapi", fastapi.__version__, "| pydantic", pydantic.VERSION, "| uvicorn", uvicorn.__version__)' || exit 1

say "4/5 Configuration and database"
"$PY" scripts/envtool.py init
"$PY" scripts/init_db.py

say "5/5 Self-test (local mocks, free, no keys needed)"
if "$PY" scripts/selftest.py; then echo "Self-test passed."; else echo "Self-test reported problems (see above). The app may still run; check README > Troubleshooting."; fi

cat <<'MSG'

Setup finished.  Next:
  1. ./finswing.sh set-key        paste your Anthropic API key (input is hidden)
  2. ./finswing.sh start          then open  http://127.0.0.1:8000  in Chrome on this phone
  3. ./finswing.sh verify-live    optional: real test of Claude + live market feeds with your keys
MSG
