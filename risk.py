"""Deterministic risk check (no AI). Mirrors the dashboard's Sentinel calculator so numbers are never guessed by a model.

Statuses: APPROVED, APPROVED WITH REDUCED RISK, REJECTED.
Limits come from core.get_limits(). Daily-loss and drawdown tracking need realised P&L, which the journal does not
record, so those two limits are enforced only as per-trade caps here.
"""
import math

from . import core

APPROVED, REDUCED, REJECTED = "APPROVED", "APPROVED WITH REDUCED RISK", "REJECTED"


def _num(v):
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def check_trade(limits, trade):
    """Return a result dict, or None when no trade plan was supplied at all."""
    if not trade:
        return None
    equity = _num(trade.get("equity")) or _num(limits.get("equity"))
    req_pct = _num(trade.get("risk_pct"))
    if req_pct is None:
        req_pct = _num(limits.get("risk_pct"))
    entry, stop, target = _num(trade.get("entry")), _num(trade.get("stop")), _num(trade.get("target"))
    lev = _num(trade.get("leverage")) or 1.0
    direction = str(trade.get("direction", "")).strip().lower()
    long_side = direction in ("long", "buy")
    reasons, missing = [], []
    if direction not in ("long", "short", "buy", "sell"):
        missing.append("direction (Long or Short)")
    if not equity or equity <= 0:
        missing.append("account equity")
    if not req_pct or req_pct <= 0:
        missing.append("risk per trade")
    if entry is None:
        missing.append("entry")
    if stop is None:
        missing.append("stop-loss")
    if missing:
        return dict(status=REJECTED, reasons=["Essential information missing: " + ", ".join(missing) + "."])
    dist = entry - stop if long_side else stop - entry
    if dist <= 0:
        return dict(status=REJECTED,
                    reasons=["Stop-loss is on the wrong side of entry. No trade without valid invalidation."])
    cap = min(req_pct, limits["risk_pct"])
    risk_amount = equity * cap / 100
    size = risk_amount / dist
    notional = size * entry
    margin = notional / lev
    rr = None
    if target is not None:
        rr = ((target - entry) if long_side else (entry - target)) / dist
    status = APPROVED
    if req_pct > limits["risk_pct"]:
        status = REDUCED
        reasons.append(f"Requested {req_pct:g}% exceeds your {limits['risk_pct']:g}% limit. Sized at {cap:g}%.")
    if rr is None:
        status = REJECTED
        reasons.append("No target given, so reward/risk cannot be judged.")
    elif rr < limits["min_rr"]:
        status = REJECTED
        reasons.append(f"Reward/risk {rr:.2f} is below the minimum {limits['min_rr']:g}.")
    if margin > equity:
        status = REJECTED
        reasons.append("Required margin exceeds account equity.")
    if cap > limits["daily_pct"]:
        status = REJECTED
        reasons.append("Risk exceeds the daily loss limit.")
    return dict(status=status, reasons=reasons, equity=equity, capped_risk_pct=cap, risk_amount=risk_amount,
                position_size_units=size, notional=notional, margin=margin, leverage=lev,
                reward_risk=rr, reward_potential=(risk_amount * rr if rr is not None else None),
                stop_distance=dist)
