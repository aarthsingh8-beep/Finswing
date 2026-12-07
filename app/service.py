"""Service layer: every API operation as a plain function. main.py (FastAPI) is a thin wrapper around these, which
keeps the logic testable without a web framework. Validation lives here.
"""
import base64
import binascii
import math
import json
import urllib.parse
import urllib.request

from . import agents, claude_client, config, core, desk, market, risk

MAX_PROMPT = 12000
MAX_IMAGE_B64 = 5_000_000
IMAGE_MAGIC = {"image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",), "image/gif": (b"GIF87a", b"GIF89a"),
               "image/webp": (b"RIFF",)}


def _num(v, name, required=False, positive=True):
    if v is None or v == "":
        if required:
            raise core.AppError(400, f"{name} is required.")
        return None
    if isinstance(v, str):  # HTML inputs send numbers as text
        try:
            v = float(v.strip())
        except ValueError:
            raise core.AppError(400, f"{name} must be a number.")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or (positive and v <= 0):
        raise core.AppError(400, f"{name} must be a number" + (" above zero." if positive else "."))
    return float(v)


def _text(v, name, maxlen, required=True):
    v = (v or "").strip() if isinstance(v, str) or v is None else str(v).strip()
    if required and not v:
        raise core.AppError(400, f"{name} is required.")
    if len(v) > maxlen:
        raise core.AppError(413, f"{name} is too long (maximum {maxlen} characters).")
    return v


# ---------- public / auth ----------

def health():
    return {"ok": True, "version": config.VERSION, "claude_key_configured": claude_client.is_configured(),
            "model": claude_client.model_for()}


def register(body):
    return {"id": core.register(body.get("email"), body.get("password"))}


def login(body):
    return {"token": core.login(body.get("email"), body.get("password"))}



def google_client_config():
    return {"client_id": config.env("GOOGLE_CLIENT_ID")}


def google_login(body):
    client_id = config.env("GOOGLE_CLIENT_ID")
    if not client_id:
        raise core.AppError(503, "Google sign-in is not configured yet.")
    credential = _text(body.get("id_token"), "Google credential", 12000)
    url = "https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(credential, safe="")
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "FINSWING/1.0"})
        with urllib.request.urlopen(req, timeout=12) as response:
            claims = json.loads(response.read().decode("utf-8"))
    except Exception:
        raise core.AppError(401, "Google sign-in token could not be verified. Please try again.")
    if claims.get("aud") != client_id or claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise core.AppError(401, "Google sign-in token is not valid for this FINSWING app.")
    if claims.get("email_verified") not in ("true", True) or not claims.get("sub"):
        raise core.AppError(401, "Use a Google account with a verified email address.")
    uid = core.google_login(claims.get("email"), claims.get("sub"))
    return {"token": core.make_token(uid)}


def user_from_header(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise core.AppError(401, "Missing login token.")
    return core.user_from_token(authorization[7:])


# ---------- journal ----------

def journal_list(u):
    return core.rows("journal", u)


def _journal_fields(b):
    side = _text(b.get("side"), "side", 10).title()
    if side not in ("Long", "Short"):
        raise core.AppError(400, "side must be Long or Short.")
    return [_text(b.get("asset"), "asset", 40), side, _num(b.get("entry"), "entry", True),
            _num(b.get("exit"), "exit"), _text(b.get("notes"), "notes", 2000, required=False)]


def journal_add(u, b):
    return {"id": core.add("journal", u, ["asset", "side", "entry", "exit", "notes"], _journal_fields(b))}


def _own_row(table, u, rid):
    with core.db() as c:
        r = c.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?", (rid, u["id"])).fetchone()
    if not r:
        raise core.AppError(404, "Not found.")
    return dict(r)


def journal_update(u, rid, b):
    core.need_write(u)
    cur = _own_row("journal", u, rid)
    exit_ = _num(b["exit"], "exit") if "exit" in b else cur["exit"]
    notes = _text(b["notes"], "notes", 2000, required=False) if "notes" in b else cur["notes"]
    with core.db() as c:
        c.execute("UPDATE journal SET exit=?, notes=? WHERE id=? AND user_id=?", (exit_, notes, rid, u["id"]))
    core.audit(u["id"], "update_journal", str(rid))
    return {"ok": True}


def journal_delete(u, rid):
    core.need_write(u)
    _own_row("journal", u, rid)
    with core.db() as c:
        c.execute("DELETE FROM journal WHERE id=? AND user_id=?", (rid, u["id"]))
    core.audit(u["id"], "delete_journal", str(rid))
    return {"ok": True}


# ---------- reports ----------

def reports_list(u):
    out = core.rows("reports", u)
    for r in out:  # list view stays light; full text via reports_get
        r["body"] = (r["body"] or "")[:240]
    return out


def reports_get(u, rid):
    return _own_row("reports", u, rid)


def reports_add(u, b):
    return {"id": core.add("reports", u, ["asset", "market", "decision", "body"],
                           [_text(b.get("asset"), "asset", 40), _text(b.get("market"), "market", 40),
                            _text(b.get("decision"), "decision", 40), _text(b.get("body"), "body", 50000)])}


# ---------- limits & risk ----------

LIMIT_KEYS = ("equity", "risk_pct", "daily_pct", "dd_pct", "min_rr")


def limits_get(u):
    return core.get_limits(u)


def limits_set(u, b):
    v = {k: _num(b.get(k), k, required=True) for k in LIMIT_KEYS}
    for k in ("risk_pct", "daily_pct", "dd_pct"):
        if v[k] > 100:
            raise core.AppError(400, f"{k} cannot exceed 100.")
    core.set_limits(u, v)
    return {"ok": True}


def _trade(b):
    t = {k: b.get(k) for k in ("direction", "entry", "stop", "target", "leverage", "risk_pct", "equity")
         if b.get(k) not in (None, "")}
    for k in ("entry", "stop", "target", "leverage", "risk_pct", "equity"):
        if k in t:
            t[k] = _num(t[k], k)
    return t


def risk_check(u, b):
    res = risk.check_trade(core.get_limits(u), _trade(b))
    if res is None:
        raise core.AppError(400, "Provide direction, entry, stop and target.")
    return res


# ---------- market data & sources ----------

def market_data(u, mkt, asset, timeframe, limit=60):
    d = market.fetch_candles(mkt, asset, timeframe, limit=max(20, min(int(limit or 60), 300)))
    return {k: v for k, v in d.items()}


def data_sources(u):
    return market.source_status()


def data_sources_check(u, b=None):
    if u["role"] != "admin":
        raise core.AppError(403, "Admins only.")
    return market.check_sources(include_claude=bool((b or {}).get("include_claude")))


# ---------- agents & desk ----------

def _image(b):
    img = b.get("chart_image")
    if not img:
        return None
    mt, data = img.get("media_type"), img.get("data")
    if mt not in IMAGE_MAGIC or not isinstance(data, str) or not data:
        raise core.AppError(400, "chart_image needs media_type (jpeg, png, gif or webp) and base64 data.")
    if len(data) > MAX_IMAGE_B64:
        raise core.AppError(413, "Chart image is too large (maximum about 3.7 MB).")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise core.AppError(400, "chart_image data is not valid base64.")
    if not any(raw.startswith(m) for m in IMAGE_MAGIC[mt]):
        raise core.AppError(400, "chart_image content does not match its media_type.")
    return {"media_type": mt, "data": data}


def _request(b, need_prompt):
    prompt = _text(b.get("prompt"), "prompt", MAX_PROMPT, required=need_prompt)
    mkt = (b.get("market") or "").strip().lower() or None
    asset = _text(b.get("asset"), "asset", 40, required=False) or None
    if mkt and mkt not in market.MARKETS:
        raise core.AppError(400, "market must be crypto, forex or india.")
    tf = market.normalize_timeframe(b["timeframe"]) if b.get("timeframe") else None
    ctx = b.get("context")
    if ctx is not None and not isinstance(ctx, (dict, str)):
        raise core.AppError(400, "context must be an object or text.")
    trade = _trade(b["trade"]) if b.get("trade") else None
    return dict(prompt=prompt, market=mkt, asset=asset, timeframe=tf, context=ctx or None, trade=trade,
                fetch_market_data=b.get("fetch_market_data", True) is not False, chart_image=_image(b))


def agents_list(u):
    return agents.list_agents(u["id"])


def agent_run(u, key, b):
    core.need_write(u)
    agents.agent_or_404(key)
    mode = b.get("mode") or "chat"
    r = _request(b, need_prompt=True)
    ctx = {}
    if mode == "report" or r["asset"]:
        full_ctx, _, _, _ = desk.build_context(u["id"], r)
        ctx = full_ctx
    elif r["context"]:
        ctx = {"user_notes": r["context"]}
    return agents.run_agent(u["id"], key, r["prompt"], ctx or None, mode=mode,
                            image=r["chart_image"] if key == "chart" else None)


def agent_history(u, key):
    return agents.get_history(u["id"], key)


def agent_clear(u, key):
    return {"deleted": agents.clear_history(u["id"], key)}


def desk_run(u, b):
    core.need_write(u)
    r = _request(b, need_prompt=False)
    if not (r["asset"] and r["market"]) and not r["prompt"]:
        raise core.AppError(400, "Give an asset and market (or at least a prompt) for the desk to analyse.")
    return desk.run_desk(u["id"], r)


def desk_runs(u):
    return desk.list_runs(u["id"])


def desk_run_get(u, rid):
    return desk.get_run(u["id"], rid)


# ---------- admin ----------

def users_list(u):
    return core.list_users(u)


def user_role(u, uid, b):
    core.set_role(u, uid, b.get("role"))
    return {"ok": True}


def audit(u):
    return core.audit_log(u)
