"""AI Desk Manager orchestration.

Flow (6 Claude calls minimum):
  1. ATLAS, NEXUS, VECTOR run in parallel on the same real market data (VECTOR also gets a chart image if supplied).
  2. DESK MANAGER compares their reports and lists the disagreements.
  3. SENTINEL receives the reports, the disagreements, the user's limits and the deterministic risk check.
  4. DESK MANAGER consolidates everything into the final report.
  5. Code-enforced guardrails: SENTINEL's veto and data-quality rules can downgrade LONG/SHORT. The manager cannot
     override them.
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import agents, config, core, market, risk

log = logging.getLogger("finswing.desk")
_RUNS, _RUNS_LOCK = {}, threading.Lock()

DECISIONS = {"LONG": "LONG", "SHORT": "SHORT", "WAIT": "WAIT", "NO_TRADE": "NO TRADE", "NO TRADE": "NO TRADE",
             "NOTRADE": "NO TRADE"}
VERDICTS = {"APPROVED": "APPROVED", "APPROVED_WITH_REDUCED_RISK": "APPROVED WITH REDUCED RISK",
            "APPROVED WITH REDUCED RISK": "APPROVED WITH REDUCED RISK", "REJECTED": "REJECTED"}


def _rate_limit(uid):
    limit = config.env_int("FINSWING_DESK_RUNS_PER_HOUR", 20)
    with _RUNS_LOCK:
        recent = [t for t in _RUNS.get(uid, []) if time.time() - t < 3600]
        if len(recent) >= limit:
            raise core.AppError(429, f"Desk run limit reached ({limit} per hour) to protect your Claude spending. "
                                     "Raise FINSWING_DESK_RUNS_PER_HOUR if needed.")
        recent.append(time.time())
        _RUNS[uid] = recent


def reset_rate_limits():
    with _RUNS_LOCK:
        _RUNS.clear()


def build_context(uid, req):
    """Assemble the context every employee sees. Returns (context, market_data_or_None, has_data)."""
    limits = core.get_limits({"id": uid})
    ctx = {"asset": req.get("asset"), "market": req.get("market"), "timeframe": req.get("timeframe"),
           "configured_risk_limits": limits}
    notes = req.get("context")
    if notes:
        ctx["user_notes"] = notes
    data = None
    if req.get("asset") and req.get("market") and req.get("fetch_market_data", True):
        try:
            data = market.fetch_candles(req["market"], req["asset"], req.get("timeframe") or "1h")
            ctx["market_data"] = market.compact(data)
        except core.AppError as e:
            ctx["market_data"] = {"status": "UNAVAILABLE", "reason": e.message,
                                  "instruction": "No candles or prices exist for you. Do not invent any."}
    else:
        ctx["market_data"] = {"status": "NOT_REQUESTED"}
    trade = req.get("trade")
    check = risk.check_trade(limits, trade) if trade else None
    if trade:
        ctx["trade_plan"] = trade
        ctx["computed_risk_check"] = check
    has_data = bool(data or notes or req.get("chart_image"))
    return ctx, data, check, has_data


def _brief(result):
    """What downstream agents see of an upstream report: structured JSON if valid, else the raw text."""
    return result["structured"] if result.get("parse_ok") else {"unparsed_raw_text": result["response"]}


def _decision(v):
    return DECISIONS.get(str(v or "").strip().upper().replace("-", "_"))


def _verdict(v):
    return VERDICTS.get(str(v or "").strip().upper().replace(" ", "_")) or VERDICTS.get(str(v or "").strip().upper())


def apply_guardrails(final, sentinel, risk_check, has_data):
    """Return (final_decision, data_quality, overrides). Pure function; unit-tested."""
    overrides = []
    decision = _decision((final or {}).get("final_decision")) if final else None
    quality = (final or {}).get("data_quality") if final else None
    if decision is None:
        decision = "WAIT"
        overrides.append("Desk Manager gave no valid decision; defaulted to WAIT.")
    verdict = _verdict((sentinel or {}).get("verdict")) if sentinel else None
    trade_call = decision in ("LONG", "SHORT")
    if trade_call and (verdict == "REJECTED" or (risk_check and risk_check["status"] == risk.REJECTED)):
        decision = "NO TRADE"
        why = "SENTINEL verdict REJECTED" if verdict == "REJECTED" else "the computed risk check REJECTED the trade plan"
        overrides.append(f"Veto applied: {why}, so the desk cannot issue a trade call.")
    elif trade_call and verdict is None:
        decision = "WAIT"
        overrides.append("SENTINEL's verdict could not be read, so no trade call is allowed.")
    elif trade_call and not has_data:
        decision = "WAIT"
        overrides.append("No market data, chart or user observations were available, so no trade call is allowed.")
    elif trade_call and str(quality or "").lower() == "insufficient":
        decision = "WAIT"
        overrides.append("Desk Manager rated data quality Insufficient, so no trade call is allowed.")
    if not has_data and str(quality or "").lower() != "insufficient":
        quality = "Insufficient"
        overrides.append("Data quality set to Insufficient: no market data was available.")
    return decision, quality or "Insufficient", overrides


def _fmt(v):
    return "n/a" if v is None else (f"{v:,.6g}" if isinstance(v, (int, float)) else str(v))


def render_report(run):
    """Human-readable consolidated report built by code from the agents' structured outputs."""
    L = [f"FINSWING DESK REPORT — {run['asset'] or 'n/a'} ({run['market'] or 'n/a'}, {run['timeframe'] or 'n/a'})"]
    fin = run.get("final") or {}
    L += [f"FINAL DECISION: {run['decision']}   Confidence: {_fmt(fin.get('confidence'))}   "
          f"Data quality: {run['data_quality']}"]
    if fin.get("executive_summary"):
        L += ["", fin["executive_summary"]]
    for o in run.get("overrides", []):
        L.append("• GUARDRAIL: " + o)
    md = run.get("market_data")
    L += ["", "DATA: " + (f"{md['source']} · {md['symbol']} {md['timeframe']} · fetched {md['fetched_at']} · "
                           f"last price {_fmt(md['last_price'])}" if md else "no market data was available")]
    for key in agents.DESK_KEYS + ("risk",):
        r = run["agents"].get(key)
        if not r:
            continue
        s = r["structured"] or {}
        L += ["", f"{r['agent']} — {r['role']}", s.get("summary") or r["response"][:600]]
        if key == "risk":
            L.append(f"Verdict: {_verdict(s.get('verdict')) or 'unreadable'}" +
                     (f" — {s['veto_reason']}" if s.get("veto_reason") else ""))
        else:
            L.append(f"Bias: {s.get('bias', 'n/a')}   Confidence: {_fmt(s.get('confidence'))}")
    d = (run.get("disagreements") or {}).get("disagreements") or []
    L += ["", "DISAGREEMENTS" + ("" if d else ": none identified")]
    for x in d:
        L.append(f"• [{x.get('severity', '?')}] {x.get('topic', '')}: {x.get('why_it_matters', '')}")
    for label, k in (("BULLISH SCENARIO", "bullish_scenario"), ("BEARISH SCENARIO", "bearish_scenario"),
                     ("RISK SUMMARY", "risk_summary")):
        if fin.get(k):
            L += ["", label + ": " + str(fin[k])]
    if fin.get("open_questions"):
        L += ["", "OPEN QUESTIONS:"] + ["• " + str(q) for q in fin["open_questions"]]
    return "\n".join(L)


def _run_specialist(uid, key, prompt, ctx, image):
    return agents.run_agent(uid, key, prompt, ctx, mode="report", image=image if key == "chart" else None)


def run_desk(uid, req):
    """req: dict(asset, market, timeframe, prompt, context, trade, chart_image, fetch_market_data)."""
    _rate_limit(uid)
    if not agents.claude_client.is_configured():
        raise core.AppError(503, "Claude is not connected. Add your ANTHROPIC_API_KEY "
                                 "(run ./finswing.sh set-key) and restart FINSWING.")
    ctx, data, check, has_data = build_context(uid, req)
    prompt = (req.get("prompt") or "").strip() or (
        f"Produce your structured research report on {req.get('asset') or 'the requested asset'} "
        f"({req.get('market') or 'unspecified market'}, {req.get('timeframe') or 'unspecified timeframe'}).")
    image = req.get("chart_image")
    run = dict(status="completed", asset=req.get("asset"), market=req.get("market"), timeframe=req.get("timeframe"),
               prompt=prompt, market_data=market.summary(data) if data else None, risk_check=check,
               agents={}, errors={}, disagreements=None, final=None, overrides=[], decision=None,
               data_quality=None, final_report="", usage_total={"input_tokens": 0, "output_tokens": 0},
               claude_calls=0)

    def tally(r):
        run["claude_calls"] += r["claude_calls"]
        for k in ("input_tokens", "output_tokens"):
            run["usage_total"][k] += r["usage"].get(k) or 0

    # 1) specialists in parallel
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {k: pool.submit(_run_specialist, uid, k, prompt, ctx, image) for k in agents.DESK_KEYS}
        for k, f in futs.items():
            try:
                run["agents"][k] = f.result()
                tally(run["agents"][k])
            except core.AppError as e:
                run["errors"][k] = e.message
            except Exception as e:  # never leak internals; log for the operator
                log.exception("specialist %s crashed", k)
                run["errors"][k] = f"Unexpected error ({type(e).__name__})."
    if run["errors"]:
        run["status"] = "incomplete"
        run["decision"], run["data_quality"] = None, None
        run["final_report"] = ("Desk run INCOMPLETE — no consolidated report was produced. Failed employees: " +
                               "; ".join(f"{k}: {v}" for k, v in run["errors"].items()))
        return _persist(uid, run)

    briefs = {agents.AGENTS[k]["name"]: _brief(run["agents"][k]) for k in agents.DESK_KEYS}
    base_ctx = {"original_request": prompt, "asset": req.get("asset"), "market": req.get("market"),
                "timeframe": req.get("timeframe")}
    try:
        # 2) disagreements
        m1 = agents.run_agent(uid, "manager", "Compare the three specialist reports. Identify agreement and every "
                              "meaningful disagreement, and list the questions SENTINEL must answer.",
                              dict(base_ctx, specialist_reports=briefs), mode="report", task="disagreements")
        tally(m1)
        run["agents"]["manager_disagreements"] = m1
        run["disagreements"] = m1["structured"] if m1["parse_ok"] else {"unparsed_raw_text": m1["response"],
                                                                         "disagreements": []}
        # 3) SENTINEL
        risk_ctx = dict(base_ctx, specialist_reports=briefs, desk_manager_findings=run["disagreements"],
                        configured_risk_limits=ctx["configured_risk_limits"])
        if "trade_plan" in ctx:
            risk_ctx["trade_plan"], risk_ctx["computed_risk_check"] = ctx["trade_plan"], check
        s = agents.run_agent(uid, "risk", "Review the specialist reports and the Desk Manager's disagreement list. "
                             "Challenge assumptions and give your independent risk verdict.", risk_ctx,
                             mode="report")
        tally(s)
        run["agents"]["risk"] = s
        # 4) final consolidation
        fin_ctx = dict(base_ctx, specialist_reports=briefs, disagreements=run["disagreements"],
                       sentinel_report=_brief(s), computed_risk_check=check,
                       data_available={"market_data": bool(data), "user_notes": bool(req.get("context")),
                                       "chart_image": bool(image)})
        m2 = agents.run_agent(uid, "manager", "Consolidate the desk's work into the final decision and report.",
                              fin_ctx, mode="report", task="final")
        tally(m2)
        run["agents"]["manager_final"] = m2
    except core.AppError as e:
        run["status"] = "incomplete"
        run["errors"]["desk_manager_or_sentinel"] = e.message
        run["final_report"] = ("Desk run INCOMPLETE after the specialist reports — " + e.message +
                               " The individual reports above are real and saved.")
        return _persist(uid, run)

    # 5) guardrails + report
    run["final"] = m2["structured"] if m2["parse_ok"] else None
    run["decision"], run["data_quality"], run["overrides"] = apply_guardrails(
        run["final"], s["structured"] if s["parse_ok"] else None, check, has_data)
    if not m2["parse_ok"]:
        run["status"] = "completed_with_warnings"
        run["overrides"].append("Desk Manager's final report could not be parsed as JSON; raw text kept in the manager "
                                "conversation.")
    if any(not run["agents"][k]["parse_ok"] for k in agents.DESK_KEYS + ("risk",)):
        run["status"] = "completed_with_warnings"
    run["final_report"] = render_report(run)
    return _persist(uid, run)


def _persist(uid, run):
    created = core.now()
    with core.db() as c:
        cur = c.execute("INSERT INTO desk_runs(user_id,asset,market,timeframe,status,decision,result,created) "
                        "VALUES(?,?,?,?,?,?,?,?)", (uid, run["asset"], run["market"], run["timeframe"], run["status"],
                                                    run["decision"], json.dumps(run, default=str), created))
        run_id = cur.lastrowid
    run["id"], run["created"] = run_id, created
    if run["status"] != "incomplete":
        core.add("reports", {"id": uid, "role": "analyst"}, ["asset", "market", "decision", "body", "run_id"],
                 [run["asset"] or "", run["market"] or "", run["decision"] or "", run["final_report"], run_id])
    core.audit(uid, "desk_run", f"run {run_id}: {run['status']} {run['decision'] or ''}".strip())
    return run


def list_runs(uid, limit=50):
    with core.db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id,asset,market,timeframe,status,decision,created FROM desk_runs WHERE user_id=? "
            "ORDER BY id DESC LIMIT ?", (uid, int(limit)))]


def get_run(uid, run_id):
    with core.db() as c:
        r = c.execute("SELECT * FROM desk_runs WHERE id=? AND user_id=?", (run_id, uid)).fetchone()
    if not r:
        raise core.AppError(404, "No such desk run.")
    out = json.loads(r["result"])
    out["id"], out["created"] = r["id"], r["created"]
    return out
