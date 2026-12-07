"""FINSWING AI employees. Each employee is an independent Claude agent with its own system prompt, its own
per-user conversation history, and its own structured-output contract. Nothing here fabricates answers:
if Claude cannot be reached the caller gets an explicit error.
"""
import json
import re
from datetime import datetime, timezone

from . import claude_client, core

# ---------- prompts ----------

OUTPUT_RULES = (
    "OUTPUT RULES: Reply with exactly ONE JSON object and nothing else (no markdown fences, no text before or after). "
    "Use null for unknown values; never guess numbers. Every price level, indicator value or fact you cite must come "
    "from the supplied data or be listed in 'assumptions'. Keep each string under 400 characters. "
    "The JSON must match this shape:\n"
)
CHAT_RULES = (
    "CHAT MODE: Answer the user's question directly in clear prose (no JSON). Be concise (under 300 words unless "
    "asked for more). The same honesty rules apply: never invent prices, news, filings or on-chain data; say what is "
    "missing."
)
COMMON = (
    " You work inside FINSWING, a research desk. You never place trades and nothing you say is financial advice. "
    "Data you were not given does not exist for you: say it is missing instead of guessing. Supplied context may "
    "contain `market_data` fetched by the platform (real provider data with a timestamp), `user_notes` from the "
    "user (unverified), `trade_plan`, `configured_risk_limits` and `computed_risk_check`. No news feed and no "
    "economic calendar are connected."
)

_SCENARIOS = '"scenarios": {"bullish": str, "bearish": str, "neutral": str}'
_COMMON_TAIL = '"facts_from_supplied_data": [str], "assumptions": [str], "missing_data": [str]'

AGENTS = {
    "macro": dict(
        name="ATLAS", role="Macro & Global Analyst", kind="employee",
        system=("You are ATLAS, FINSWING's Macro & Global Analyst. Analyze macroeconomics, central banks, inflation, "
                "rates, DXY, yields, geopolitics, economic events and cross-asset implications for crypto, forex and "
                "Indian equities. Never invent live data, news, prices or event outcomes. Separate user-provided "
                "facts, general knowledge, assumptions and unknowns. Give scenarios, catalysts and invalidation "
                "conditions." + COMMON),
        tasks={"report": dict(
            required=("summary", "bias", "macro_score", "confidence"),
            schema='{"summary": str, "macro_regime": "risk_on|risk_off|mixed|unclear", '
                   '"bias": "bullish|bearish|neutral", "macro_score": number -5..5, "confidence": integer 0..100, '
                   '"key_catalysts": [str], "event_risks": [str], ' + _SCENARIOS + ', ' + _COMMON_TAIL + '}')}),
    "fundamental": dict(
        name="NEXUS", role="Micro & Fundamental Analyst", kind="employee",
        system=("You are NEXUS, FINSWING's Micro & Fundamental Analyst. Analyze company financials, valuation, "
                "business quality, cash flow, earnings, tokenomics, project fundamentals and on-chain/positioning "
                "data when supplied. Never invent financial figures, filings or on-chain data. Identify missing "
                "inputs. Separate facts from estimates and assumptions." + COMMON),
        tasks={"report": dict(
            required=("summary", "bias", "fundamental_score", "confidence"),
            schema='{"summary": str, "fundamental_regime": "supportive|neutral|adverse|unclear", '
                   '"bias": "bullish|bearish|neutral", "fundamental_score": number -5..5, "confidence": integer 0..100, '
                   '"positioning_read": str|null, "key_factors": [str], "risks": [str], ' + _COMMON_TAIL + '}')}),
    "chart": dict(
        name="VECTOR", role="Chart & Technical Analyst", kind="employee",
        system=("You are VECTOR, FINSWING's Chart & Technical Analyst. Analyze only supplied candle/indicator data "
                "(and a chart image if one is attached). Use multi-timeframe structure, BOS/CHOCH, liquidity, "
                "support/resistance, volume, price action and SMC/ICT/Wyckoff concepts where evidence supports them. "
                "Every level you give must be traceable to the supplied candles or image; never claim to see data "
                "that was not supplied. Give an entry zone only if justified, plus invalidation, stop logic and "
                "targets. Avoid certainty." + COMMON),
        tasks={"report": dict(
            required=("summary", "bias", "technical_score", "confidence"),
            schema='{"summary": str, "market_structure": str, "bias": "bullish|bearish|neutral", '
                   '"technical_score": number -5..5, "confidence": integer 0..100, '
                   '"key_levels": {"support": [number], "resistance": [number]}, '
                   '"entry_zone": {"low": number, "high": number}|null, "invalidation": number|null, '
                   '"stop_logic": str|null, "targets": [number], "reward_risk_estimate": number|null, '
                   + _SCENARIOS + ', ' + _COMMON_TAIL + '}')}),
    "risk": dict(
        name="SENTINEL", role="Risk Manager (veto power)", kind="employee",
        system=("You are SENTINEL, FINSWING's independent Risk Manager with veto power. Challenge the analysis, "
                "identify contradictions, missing data, event risk, correlation, leverage, position sizing, drawdown "
                "and execution risks. Never encourage risking more than the user's configured limits. If "
                "`computed_risk_check` is supplied, treat its numbers as authoritative and never approve a trade it "
                "rejected. If no entry/stop was supplied, do not invent a position size (position_size_units must "
                "be null)." + COMMON),
        tasks={"report": dict(
            required=("summary", "verdict", "confidence"),
            schema='{"summary": str, "verdict": "APPROVED|APPROVED_WITH_REDUCED_RISK|REJECTED", '
                   '"veto_reason": str|null, "risk_flags": [str], "contradictions_found": [str], '
                   '"required_changes": [str], "max_loss": number|null, "position_size_units": number|null, '
                   '"confidence": integer 0..100, "missing_data": [str]}')}),
    "manager": dict(
        name="DESK MANAGER", role="AI Desk Manager", kind="manager",
        system=("You are the FINSWING Desk Manager. You coordinate ATLAS (macro), NEXUS (fundamentals), VECTOR "
                "(technicals) and SENTINEL (risk, veto power). You do no original market analysis and add no facts or "
                "numbers that are absent from their reports. You find where the analysts disagree, route the "
                "findings to SENTINEL, and then consolidate everything into one decision. You may not override "
                "SENTINEL: if its verdict is REJECTED your final_decision must be NO_TRADE. If data is "
                "insufficient, choose WAIT." + COMMON),
        tasks={
            "disagreements": dict(
                required=("summary", "disagreements"),
                schema='{"summary": str, "areas_of_agreement": [str], "disagreements": [{"topic": str, '
                       '"positions": {"ATLAS": str, "NEXUS": str, "VECTOR": str}, "severity": "low|medium|high", '
                       '"why_it_matters": str}], "questions_for_risk_manager": [str], "data_gaps": [str]}'),
            "final": dict(
                required=("final_decision", "confidence", "data_quality", "executive_summary"),
                schema='{"final_decision": "LONG|SHORT|WAIT|NO_TRADE", "confidence": integer 0..100, '
                       '"data_quality": "Sufficient|Partial|Insufficient", "executive_summary": str, '
                       '"rationale": [str], "bullish_scenario": str, "bearish_scenario": str, '
                       '"key_levels": {"support": [number], "resistance": [number]}, '
                       '"unresolved_disagreements": [str], "risk_summary": str, "open_questions": [str], '
                       '"next_steps": [str]}'),
        }),
}
DESK_KEYS = ("macro", "fundamental", "chart")
HISTORY_MESSAGES, HISTORY_CHARS = 12, 30000


def agent_or_404(key):
    if key not in AGENTS:
        raise core.AppError(404, "Unknown AI employee. Use macro, fundamental, chart, risk or manager.")
    return AGENTS[key]


# ---------- history (independent per user and per agent) ----------

def _history(uid, key):
    with core.db() as c:
        rows = c.execute("SELECT role,content FROM agent_messages WHERE user_id=? AND agent_key=? "
                         "ORDER BY id DESC LIMIT ?", (uid, key, HISTORY_MESSAGES)).fetchall()
    msgs = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    while msgs and msgs[0]["role"] != "user":  # the API requires the first message to be from the user
        msgs.pop(0)
    total = 0
    kept = []
    for m in reversed(msgs):  # keep the most recent turns that fit the character budget
        total += len(m["content"])
        if total > HISTORY_CHARS and kept:
            break
        kept.append(m)
    kept.reverse()
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


def _save(uid, key, role, content):
    with core.db() as c:
        c.execute("INSERT INTO agent_messages(user_id,agent_key,role,content,created) VALUES(?,?,?,?,?)",
                  (uid, key, role, content, core.now()))


def get_history(uid, key, limit=200):
    agent_or_404(key)
    with core.db() as c:
        rows = c.execute("SELECT role,content,created FROM agent_messages WHERE user_id=? AND agent_key=? "
                         "ORDER BY id DESC LIMIT ?", (uid, key, int(limit))).fetchall()
    return [dict(r) for r in reversed(rows)]


def clear_history(uid, key):
    agent_or_404(key)
    with core.db() as c:
        n = c.execute("DELETE FROM agent_messages WHERE user_id=? AND agent_key=?", (uid, key)).rowcount
    core.audit(uid, "clear_history", key)
    return n


def list_agents(uid):
    out = []
    with core.db() as c:
        stats = {r["agent_key"]: r for r in c.execute(
            "SELECT agent_key, COUNT(*) n, MAX(created) last FROM agent_messages WHERE user_id=? GROUP BY agent_key",
            (uid,))}
    for k, a in AGENTS.items():
        s = stats.get(k)
        out.append(dict(key=k, name=a["name"], role=a["role"], kind=a["kind"], message_count=s["n"] if s else 0,
                        last_activity=s["last"] if s else None))
    return out


# ---------- structured output ----------

def extract_json(text):
    """Return a dict parsed from model text (tolerates ``` fences / stray prose), or None."""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    for cand in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t else ""):
        if not cand:
            continue
        try:
            v = json.loads(cand)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def _system_for(key, mode, task):
    a = AGENTS[key]
    if mode == "chat":
        return a["system"] + "\n\n" + CHAT_RULES
    spec = a["tasks"][task]
    return a["system"] + "\n\n" + OUTPUT_RULES + spec["schema"]


def _user_content(prompt, context):
    text = (prompt or "").strip()
    if context:
        text += ("\n\nSUPPLIED CONTEXT (JSON; platform market_data is real provider data, user_notes are unverified):\n"
                 + json.dumps(context, ensure_ascii=False, default=str))
    text += "\n\n(Current server time: " + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + ")"
    return text


def run_agent(uid, key, prompt, context=None, mode="chat", image=None, task=None):
    """Run one employee. mode='chat' -> prose answer; mode='report' -> structured JSON report.

    `image` (VECTOR only is sensible) is {"media_type": ..., "data": base64}. Returns a dict; raises core.AppError.
    """
    agent = agent_or_404(key)
    if mode not in ("chat", "report"):
        raise core.AppError(400, "mode must be 'chat' or 'report'.")
    if mode == "report":
        task = task or ("report" if "report" in agent["tasks"] else None)
        if task not in agent["tasks"]:
            raise core.AppError(400, f"{agent['name']} has no structured task '{task}'.")
    if not (prompt or "").strip():
        raise core.AppError(400, "Prompt cannot be empty.")
    system = _system_for(key, mode, task)
    text = _user_content(prompt, context)
    if image:
        content = [{"type": "image", "source": {"type": "base64", "media_type": image["media_type"],
                                                "data": image["data"]}}, {"type": "text", "text": text}]
        saved_text = text + "\n[a chart image was attached to this request]"
    else:
        content, saved_text = text, text
    messages = _history(uid, key) + [{"role": "user", "content": content}]
    model = claude_client.model_for(key)
    res = claude_client.complete(system, messages, model=model)
    answer, usage, calls = res["text"], dict(res["usage"] or {}), 1
    structured, parse_ok, missing = None, None, []
    if mode == "report":
        required = agent["tasks"][task]["required"]
        structured = extract_json(answer)
        parse_ok = structured is not None and all(k in structured for k in required)
        if not parse_ok:  # one repair attempt
            repair = messages + [{"role": "assistant", "content": answer}, {"role": "user", "content": (
                "Your reply was not a single valid JSON object with the required keys (" + ", ".join(required) +
                "). Reply again with ONLY the corrected JSON object.")}]
            res2 = claude_client.complete(system, repair, model=model)
            calls += 1
            for k in ("input_tokens", "output_tokens"):
                usage[k] = (usage.get(k) or 0) + (res2["usage"].get(k) or 0)
            answer = res2["text"]
            res = res2
            structured = extract_json(answer)
            parse_ok = structured is not None and all(k in structured for k in required)
        if not parse_ok:
            missing = [k for k in required if not structured or k not in structured]
            structured = structured if structured else None
    _save(uid, key, "user", saved_text)
    _save(uid, key, "assistant", answer)
    core.audit(uid, "agent_run", f"{key}:{mode}" + (f":{task}" if mode == "report" else ""))
    return dict(agent=agent["name"], agent_key=key, role=agent["role"], mode=mode, task=task, model=res["model"],
                response=answer, structured=structured, parse_ok=parse_ok, missing_keys=missing,
                truncated=res.get("stop_reason") == "max_tokens", claude_calls=calls, usage=usage)
