"""FINSWING API (FastAPI). All logic lives in app/service.py; this file only maps HTTP to those functions.

Interactive API docs: http://127.0.0.1:8000/docs
"""
import os
from typing import Any, Dict, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import config

if not os.getenv("FINSWING_NO_DOTENV"):
    config.load_env()

from . import core, service  # noqa: E402  (imported after .env is loaded)

DESCRIPTION = """
FINSWING research desk: four independent Claude analysts (ATLAS macro, NEXUS fundamentals, VECTOR technicals,
SENTINEL risk with veto) coordinated by an AI Desk Manager. Research only: no trade execution.

**Auth:** `POST /auth/register` (first user becomes admin) then `POST /auth/login`; send
`Authorization: Bearer <token>` on every other call. Errors are always `{"error": "..."}`.
"""

app = FastAPI(title="FINSWING API", version=config.VERSION, description=DESCRIPTION)
_origins = [o.strip() for o in (os.getenv("FINSWING_ORIGINS") or "").split(",") if o.strip()]
if _origins:  # the dashboard is served by this app (same origin), so CORS is only needed for other front-ends
    app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"])
core.init_db()


@app.exception_handler(core.AppError)
async def _app_error(_: Request, e: core.AppError):
    return JSONResponse({"error": e.message}, status_code=e.status)


@app.exception_handler(HTTPException)
async def _http_error(_: Request, e: HTTPException):
    return JSONResponse({"error": str(e.detail)}, status_code=e.status_code)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, e: RequestValidationError):
    first = (e.errors() or [{}])[0]
    where = ".".join(str(x) for x in first.get("loc", []) if x != "body")
    return JSONResponse({"error": f"Invalid request: {where} {first.get('msg', '')}".strip()}, status_code=422)


def _d(m):
    return (getattr(m, "model_dump", None) or m.dict)()


def me(authorization: Optional[str]):
    return service.user_from_header(authorization)


class Cred(BaseModel):
    email: str
    password: str


class JournalIn(BaseModel):
    asset: str
    side: str
    entry: float
    exit: Optional[float] = None
    notes: str = ""


class JournalUpdate(BaseModel):
    exit: Optional[float] = None
    notes: Optional[str] = None


class ReportIn(BaseModel):
    asset: str
    market: str
    decision: str
    body: str


class Limits(BaseModel):
    equity: float
    risk_pct: float
    daily_pct: float
    dd_pct: float
    min_rr: float


class Role(BaseModel):
    role: str


class TradeCheck(BaseModel):
    direction: str
    entry: float
    stop: float
    target: Optional[float] = None
    leverage: Optional[float] = None
    risk_pct: Optional[float] = None
    equity: Optional[float] = None


class AgentRequest(BaseModel):
    prompt: Optional[str] = None
    mode: Optional[str] = "chat"            # chat (prose) | report (structured JSON)
    asset: Optional[str] = None              # e.g. BTCUSDT, EURUSD, RELIANCE
    market: Optional[str] = None             # crypto | forex | india
    timeframe: Optional[str] = None          # 15m | 1h | 4h | 1d
    context: Optional[Dict[str, Any]] = None  # your own notes/observations (treated as unverified)
    trade: Optional[Dict[str, Any]] = None   # direction, entry, stop, target, leverage, risk_pct, equity
    fetch_market_data: Optional[bool] = True
    chart_image: Optional[Dict[str, str]] = None  # {"media_type": "image/jpeg", "data": "<base64>"} (VECTOR only)


class SourcesCheck(BaseModel):
    include_claude: Optional[bool] = False


# ---------- dashboard ----------

@app.get("/", include_in_schema=False)
def dashboard():
    path = config.ROOT / "frontend" / "index.html"
    if not path.is_file():
        raise HTTPException(404, "Dashboard file frontend/index.html is missing.")
    return FileResponse(str(path), media_type="text/html")


# ---------- public ----------

@app.get("/health", tags=["system"], summary="Health check and Claude-key status")
def health():
    return service.health()


@app.post("/auth/register", tags=["auth"], summary="Register (first user becomes admin)")
def register(c: Cred):
    return service.register(_d(c))


@app.post("/auth/login", tags=["auth"], summary="Log in and receive a bearer token")
def login(c: Cred):
    return service.login(_d(c))


@app.get("/auth/google-config", tags=["auth"], summary="Public Google sign-in client configuration")
def google_config():
    return service.google_client_config()


@app.post("/auth/google", tags=["auth"], summary="Verify Google Identity Services credential and sign in")
def google_auth(body: Dict[str, Any]):
    return service.google_login(body)


@app.get("/auth/me", tags=["auth"], summary="Who am I")
def whoami(authorization: Optional[str] = Header(None)):
    return me(authorization)


# ---------- journal ----------

@app.get("/journal", tags=["journal"])
def journal(authorization: Optional[str] = Header(None)):
    return service.journal_list(me(authorization))


@app.post("/journal", tags=["journal"])
def journal_add(j: JournalIn, authorization: Optional[str] = Header(None)):
    return service.journal_add(me(authorization), _d(j))


@app.put("/journal/{rid}", tags=["journal"], summary="Update exit price or notes")
def journal_update(rid: int, j: JournalUpdate, authorization: Optional[str] = Header(None)):
    return service.journal_update(me(authorization), rid, {k: v for k, v in _d(j).items() if v is not None})


@app.delete("/journal/{rid}", tags=["journal"])
def journal_delete(rid: int, authorization: Optional[str] = Header(None)):
    return service.journal_delete(me(authorization), rid)


# ---------- reports ----------

@app.get("/reports", tags=["reports"], summary="List research reports (body truncated)")
def reports(authorization: Optional[str] = Header(None)):
    return service.reports_list(me(authorization))


@app.get("/reports/{rid}", tags=["reports"], summary="Full report")
def report_get(rid: int, authorization: Optional[str] = Header(None)):
    return service.reports_get(me(authorization), rid)


@app.post("/reports", tags=["reports"])
def reports_add(r: ReportIn, authorization: Optional[str] = Header(None)):
    return service.reports_add(me(authorization), _d(r))


# ---------- risk ----------

@app.get("/limits", tags=["risk"])
def limits(authorization: Optional[str] = Header(None)):
    return service.limits_get(me(authorization))


@app.put("/limits", tags=["risk"])
def limits_set(v: Limits, authorization: Optional[str] = Header(None)):
    return service.limits_set(me(authorization), _d(v))


@app.post("/risk/check", tags=["risk"], summary="Deterministic position-size / risk check (no AI)")
def risk_check(t: TradeCheck, authorization: Optional[str] = Header(None)):
    return service.risk_check(me(authorization), _d(t))


# ---------- market data & sources ----------

@app.get("/market-data", tags=["data"], summary="Real candles + indicators from a live provider")
def market_data(market: str = Query(...), asset: str = Query(...), timeframe: str = Query("1h"),
                limit: int = Query(60), authorization: Optional[str] = Header(None)):
    return service.market_data(me(authorization), market, asset, timeframe, limit)


@app.get("/data-sources", tags=["data"], summary="Honest status of every data source")
def data_sources(authorization: Optional[str] = Header(None)):
    return service.data_sources(me(authorization))


@app.post("/data-sources/check", tags=["data"], summary="Admin: run a real request against each provider")
def data_sources_check(body: Optional[SourcesCheck] = None, authorization: Optional[str] = Header(None)):
    return service.data_sources_check(me(authorization), _d(body) if body else {})


# ---------- AI employees & desk ----------

@app.get("/agents", tags=["agents"], summary="The five AI employees with activity")
def list_agents(authorization: Optional[str] = Header(None)):
    return service.agents_list(me(authorization))


@app.post("/agents/{agent_key}/run", tags=["agents"],
          summary="Ask one employee (macro, fundamental, chart, risk, manager)")
def run_agent(agent_key: str, body: AgentRequest, authorization: Optional[str] = Header(None)):
    return service.agent_run(me(authorization), agent_key, _d(body))


@app.get("/agents/{agent_key}/history", tags=["agents"], summary="That employee's own conversation history")
def agent_history(agent_key: str, authorization: Optional[str] = Header(None)):
    return service.agent_history(me(authorization), agent_key)


@app.delete("/agents/{agent_key}/history", tags=["agents"], summary="Clear that employee's history")
def agent_clear(agent_key: str, authorization: Optional[str] = Header(None)):
    return service.agent_clear(me(authorization), agent_key)


@app.post("/desk/run", tags=["desk"], summary="Full desk analysis: 3 analysts, manager, SENTINEL, final report")
def desk_run(body: AgentRequest, authorization: Optional[str] = Header(None)):
    return service.desk_run(me(authorization), _d(body))


@app.get("/desk/runs", tags=["desk"])
def desk_runs(authorization: Optional[str] = Header(None)):
    return service.desk_runs(me(authorization))


@app.get("/desk/runs/{rid}", tags=["desk"], summary="Full saved run: every employee's report")
def desk_run_get(rid: int, authorization: Optional[str] = Header(None)):
    return service.desk_run_get(me(authorization), rid)


# ---------- admin ----------

@app.get("/users", tags=["admin"])
def users(authorization: Optional[str] = Header(None)):
    return service.users_list(me(authorization))


@app.put("/users/{uid}/role", tags=["admin"])
def role(uid: int, r: Role, authorization: Optional[str] = Header(None)):
    return service.user_role(me(authorization), uid, _d(r))


@app.get("/audit", tags=["admin"])
def audit(authorization: Optional[str] = Header(None)):
    return service.audit(me(authorization))
