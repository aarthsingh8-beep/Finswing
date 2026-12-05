#!/usr/bin/env bash
# FINSWING launcher.   ./finswing.sh help
cd "$(dirname "$0")"
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python; command -v "$PY" >/dev/null 2>&1 || PY=python

case "${1:-start}" in
  start)
    [ -f .env ] || { echo "No .env yet. Run ./setup.sh first."; exit 1; }
    HOST=$(grep -E '^FINSWING_HOST=' .env 2>/dev/null | cut -d= -f2); HOST=${FINSWING_HOST:-${HOST:-127.0.0.1}}
    PORT=$(grep -E '^FINSWING_PORT=' .env 2>/dev/null | cut -d= -f2); PORT=${FINSWING_PORT:-${PORT:-8000}}
    command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock   # keep running with the screen off
    "$PY" scripts/envtool.py status
    echo; echo "Open  http://127.0.0.1:$PORT  in your browser   (API docs: /docs)   Ctrl+C to stop"
    exec "$PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
    ;;
  set-key)
    printf 'Paste your Anthropic API key (hidden), then press Enter: '
    read -r -s KEY; echo
    printf '%s' "$KEY" | "$PY" scripts/envtool.py set-stdin ANTHROPIC_API_KEY
    ;;
  set-twelvedata-key)
    printf 'Paste your Twelve Data API key (hidden), then press Enter: '
    read -r -s KEY; echo
    printf '%s' "$KEY" | "$PY" scripts/envtool.py set-stdin TWELVEDATA_API_KEY
    ;;
  status)      "$PY" scripts/envtool.py status ;;
  check)       "$PY" scripts/selftest.py ;;
  verify-live) shift; "$PY" scripts/verify_live.py "$@" ;;
  test)        FINSWING_NO_DOTENV=1 "$PY" -m unittest discover -s tests -t . -p "test_*.py" -v ;;
  help|*)
    cat <<'MSG'
./finswing.sh start                 run FINSWING (dashboard + API) on http://127.0.0.1:8000
./finswing.sh set-key               store your Anthropic API key (hidden input)
./finswing.sh set-twelvedata-key    optional: store a Twelve Data key
./finswing.sh status                show which keys are set (values never printed)
./finswing.sh check                 start the real server and run the HTTP self-test (free, mocked Claude)
./finswing.sh verify-live [--desk]  REAL test with your keys: Claude, live market feeds, optionally a full desk run
./finswing.sh test                  run the unit test suite
MSG
    ;;
esac
