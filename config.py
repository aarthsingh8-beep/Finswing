"""Configuration helpers: .env loading without extra dependencies, placeholder-safe lookups."""
import os
from pathlib import Path

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_PREFIXES = ("your-", "your_", "replace-with", "changeme", "xxx")


def load_env(path=None):
    """Load KEY=VALUE lines from .env into os.environ. Real environment variables win."""
    p = Path(path) if path else ROOT / ".env"
    if not p.is_file():
        return False
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        os.environ.setdefault(k, v)
    return True


def env(name, default=None):
    """Return an env var, treating empty values and template placeholders as unset."""
    v = os.getenv(name)
    if v is None:
        return default
    v = v.strip()
    if not v or v.lower().startswith(PLACEHOLDER_PREFIXES):
        return default
    return v


def env_int(name, default):
    try:
        return int(env(name, default))
    except (TypeError, ValueError):
        return default


def env_float(name, default):
    try:
        return float(env(name, default))
    except (TypeError, ValueError):
        return default


def db_path():
    p = Path(env("FINSWING_DB", "data/finswing.db"))
    return p if p.is_absolute() else ROOT / p
