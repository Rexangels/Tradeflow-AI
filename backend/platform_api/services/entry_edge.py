"""Fail-closed eligibility from previously completed shadow months only."""
from collections import defaultdict


def qualifies(history):
    # history consists of (month, net R after stressed costs)
    if len(history) < 20:
        return False
    months = defaultdict(float)
    gains = losses = 0.
    for month, pnl in history:
        months[month] += pnl
        gains += max(0, pnl)
        losses += max(0, -pnl)
    return (sum(v > 0 for v in months.values()) >= 3
            and gains > 1.25 * losses
            and gains - losses > max(months.values()))


def eligible(history, month, pair, session, volatility, trend):
    prior = [row for row in history if row[0] < month]
    market = [(m, r) for m,p,s,v,t,r in prior if (p,s) == (pair,session)]
    regime = [(m, r) for m,p,s,v,t,r in prior if (v,t) == (volatility,trend)]
    return qualifies(market) and qualifies(regime)


def allows_entry(path, mode, symbol, review, now):
    """Optional scan policy. Broker clock offset must be supplied explicitly."""
    import json
    import os
    from datetime import datetime, timezone
    from pathlib import Path

    if mode != 'swing' or not isinstance(review, dict):
        return False
    try:
        offset = int(os.environ['TRADEFLOW_MT5_UTC_HOURS'])
        bar_end = int(review['mt5_bar']) + 900
        if abs(offset) > 14 or not 0 <= now.timestamp() + offset*3600 - bar_end < 900:
            return False
        broker = datetime.fromtimestamp(bar_end, timezone.utc)
        if symbol not in ("EURUSD", "USDCAD") or not 15 <= broker.hour < 19:
            return False
        session = '09-12' if broker.hour < 12 else '12-15' if broker.hour < 15 else '15-19'
        policy = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if not isinstance(policy, dict):
            return False
        markets = policy.get(broker.strftime('%Y-%m'))
        return isinstance(markets, list) and f'{symbol} {session}' in markets
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        return False

TRIAL = "cent-swing-dec26-v1"


def trial_status(now):
    import json
    import os
    from datetime import timedelta
    from pathlib import Path
    from platform_api.models import TradeLog

    path = os.getenv("TRADEFLOW_EDGE_POLICY")
    if not path:
        return None
    try:
        clock = now + timedelta(hours=int(os.environ["TRADEFLOW_MT5_UTC_HOURS"]))
        month = clock.strftime("%Y-%m")
        markets = json.loads(Path(path).read_text(encoding="utf-8-sig")).get(month)
        if not isinstance(markets, list):
            markets = []
    except (ValueError, OSError, AttributeError, KeyError, OverflowError):
        clock, month, markets = None, "", []
    pairs = [s for s in ("EUR/USD", "USD/CAD") if s.replace("/", "")+" 15-19" in markets]
    rows = list(TradeLog.objects.filter(strategy_version=TRIAL, mode="mt5_live"))
    outcomes = [t.realized_pnl - (t.fee_paid or 0) for t in rows
                if t.status == "closed" and t.realized_pnl is not None]
    return {"pairs": pairs, "month": month, "brokerTime": clock.strftime("%H:%M") if clock else None,
            "windowOpen": bool(pairs and 15 <= clock.hour < 19),
            "open": sum(t.status == "open" for t in rows), "closed": len(outcomes),
            "pending": sum(t.status == "closed" and t.realized_pnl is None for t in rows),
            "wins": sum(v > 0 for v in outcomes), "losses": sum(v < 0 for v in outcomes),
            "netUsd": round(sum(outcomes), 4)}
