"""Minimal Anthropic Messages API client built on the standard library.

Why no SDK: the official SDK pulls in compiled dependencies (pydantic-core, jiter) that are painful to build on
Android/Termux. The Messages API is a single HTTPS POST, so this module talks to it directly.
It never fabricates output: every failure raises core.AppError with an honest message.
"""
import http.client
import json
import socket
import time
import urllib.error
import urllib.request

from . import config, core

API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5-5"
RETRYABLE = (429, 500, 502, 503, 504, 529)


def is_configured():
    return bool(config.env("ANTHROPIC_API_KEY"))


def model_for(agent_key=None):
    """ANTHROPIC_MODEL_<AGENTKEY> overrides ANTHROPIC_MODEL, which overrides the default."""
    if agent_key:
        specific = config.env("ANTHROPIC_MODEL_" + agent_key.upper())
        if specific:
            return specific
    return config.env("ANTHROPIC_MODEL", DEFAULT_MODEL)


def _provider_detail(err):
    try:
        data = json.loads(err.read().decode("utf-8", "replace"))
        msg = (data.get("error") or {}).get("message") or ""
    except Exception:
        msg = ""
    return msg[:240]


def _map_http_error(code, detail):
    suffix = f" Provider said: {detail}" if detail else ""
    if code in (401, 403):
        return core.AppError(502, f"Claude rejected the API key (HTTP {code}). Check ANTHROPIC_API_KEY." + suffix)
    if code == 404:
        return core.AppError(502, "Claude model not found (HTTP 404). Check ANTHROPIC_MODEL against your Anthropic console." + suffix)
    if code == 429:
        return core.AppError(429, "Claude rate limit or spending cap reached (HTTP 429). Wait and retry." + suffix)
    if code in (500, 502, 503, 504, 529):
        return core.AppError(502, f"Claude is temporarily unavailable (HTTP {code}). Try again shortly." + suffix)
    return core.AppError(502, f"Claude request was refused (HTTP {code})." + suffix)


def _sleep(attempt, retry_after=None):
    base = config.env_float("ANTHROPIC_RETRY_BASE", 1.0)
    delay = base * (2 ** attempt)
    if retry_after:
        try:
            delay = max(delay, min(float(retry_after), 30.0))
        except ValueError:
            pass
    if delay > 0:
        time.sleep(delay)


def complete(system, messages, *, model=None, max_tokens=None, timeout=None):
    """Call POST /v1/messages and return {text, model, stop_reason, usage}.

    `messages` is a list of {"role": "user"|"assistant", "content": str | [content blocks]}.
    """
    key = config.env("ANTHROPIC_API_KEY")
    if not key:
        raise core.AppError(503, "Claude is not connected. Add your ANTHROPIC_API_KEY "
                                 "(run ./finswing.sh set-key) and restart FINSWING.")
    base = config.env("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
    model = model or model_for()
    max_tokens = max_tokens or config.env_int("ANTHROPIC_MAX_TOKENS", 2500)
    timeout = timeout or config.env_float("ANTHROPIC_TIMEOUT", 120)
    body = json.dumps({"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}).encode("utf-8")
    headers = {"content-type": "application/json", "x-api-key": key, "anthropic-version": API_VERSION,
               "user-agent": "finswing/" + config.VERSION}
    attempts = 1 + max(0, config.env_int("ANTHROPIC_RETRIES", 2))
    payload = None
    for i in range(attempts):
        last = i == attempts - 1
        req = urllib.request.Request(base + "/v1/messages", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            detail = _provider_detail(e)
            if e.code in RETRYABLE and not last:
                _sleep(i, e.headers.get("retry-after") if e.headers else None)
                continue
            raise _map_http_error(e.code, detail)
        except (socket.timeout, TimeoutError):
            if not last:
                _sleep(i)
                continue
            raise core.AppError(504, "Claude took too long to answer (timeout). Try again or raise ANTHROPIC_TIMEOUT.")
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                if not last:
                    _sleep(i)
                    continue
                raise core.AppError(504, "Claude took too long to answer (timeout). Try again or raise ANTHROPIC_TIMEOUT.")
            if not last:
                _sleep(i)
                continue
            raise core.AppError(502, "Could not reach the Claude API. Check the phone's internet connection.")
        except (http.client.HTTPException, OSError):  # connection dropped mid-response, reset, etc.
            if not last:
                _sleep(i)
                continue
            raise core.AppError(502, "The connection to Claude was interrupted. Check the internet connection and retry.")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise core.AppError(502, "Claude returned an unreadable response.")
    blocks = payload.get("content") if isinstance(payload, dict) else None
    text = "".join(b.get("text", "") for b in (blocks or []) if isinstance(b, dict) and b.get("type") == "text").strip()
    if not text:
        raise core.AppError(502, "Claude returned an empty response.")
    return {"text": text, "model": payload.get("model") or model, "stop_reason": payload.get("stop_reason"),
            "usage": payload.get("usage") or {}}
