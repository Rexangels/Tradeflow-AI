"""Fast O(N) multi-playbook backtester & out-of-sample strategy edge screener.

Tests 4 structurally distinct, zero-lookahead playbooks across watched pairs:
1. trend_pullback         - EMA20/50 value-zone rejection in trending regime
2. donchian_breakout      - 20-bar range breakout in trending regime
3. london_session_breakout - Asian box (00-07 UTC) breakout during London/NY
4. range_mean_reversion   - Bollinger + RSI exhaustion fade in ranging regime only

Anti-overfitting discipline:
- Evaluates strictly on real broker candles (rejects synthetic_demo).
- Splits every series into 60% In-Sample + 40% Locked Out-of-Sample.
- Ranks only on discovery data. Validates at most one candidate per symbol.
"""

from __future__ import annotations

from .fills import bracket, conversion, base_units, bar_costs, carry_cost, track_excursion, midpoint_bar
from hashlib import sha256
import json
from datetime import datetime, timezone as dt_timezone
from typing import Any, Optional

from .market_data import (
    FOREX_SPREADS_PIPS,
    SYNTHETIC_SOURCE,
    candle_data_source,
    format_display_symbol,
    get_candles,
    normalize_symbol,
)
from .trend_breakout import (
    _bollinger,
    _calculate_atr,
    _calculate_ema,
    _calculate_rsi,
    _macd,
    classify_symbol,
)

PLAYBOOKS = (
    {
        "id": "trend_pullback",
        "name": "Trend Pullback",
        "regime": "trending",
        "description": "Enters on EMA20/50 pullback rejection in the direction of the EMA200 trend.",
    },
    {
        "id": "donchian_breakout",
        "name": "Donchian-20 Breakout",
        "regime": "trending",
        "description": "Enters on clean 20-bar range breakouts aligned with the EMA200 macro trend.",
    },
    {
        "id": "london_session_breakout",
        "name": "London/NY Asian-Box Breakout",
        "regime": "session",
        "description": "Marks each day's Asian session high/low (00:00–07:00 UTC) and trades clean breakouts during London/NY (07:00–16:00 UTC).",
    },
    {
        "id": "range_mean_reversion",
        "name": "Range Mean-Reversion",
        "regime": "ranging",
        "description": "Only active in ranging/chop regimes; fades Bollinger Band + RSI exhaustion back toward the mean.",
    },
)


def _parse_utc_dt(raw: str) -> datetime:
    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=dt_timezone.utc)
    return dt.astimezone(dt_timezone.utc)


def _is_nan(v: float) -> bool:
    return v != v


def precompute_features(candles: list[dict], symbol: str) -> dict[str, Any]:
    """Precompute all indicator & session arrays once in O(N) time (zero lookahead)."""
    n = len(candles)
    opens = [float(c["open"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    closes = [float(c["close"]) for c in candles]
    dts = [_parse_utc_dt(c["time"]) for c in candles]
    hours = [dt.hour for dt in dts]
    days = [dt.date() for dt in dts]

    spec = classify_symbol(symbol, closes[0] if closes else 1.0)
    ema20 = _calculate_ema(closes, 20)
    ema50 = _calculate_ema(closes, 50)
    ema200 = _calculate_ema(closes, min(200, max(2, n - 1)))
    rsi14 = _calculate_rsi(closes, 14)
    _, _, macd_hist = _macd(closes)
    atr14 = _calculate_atr(candles, 14)
    bb_mid, bb_upper, bb_lower = _bollinger(closes, 20, 2.0)

    # Precompute 20-bar prior Donchian channel (strictly prior bars [i-20:i])
    dc_high = [float("nan")] * n
    dc_low = [float("nan")] * n
    for i in range(20, n):
        dc_high[i] = max(highs[i - 20 : i])
        dc_low[i] = min(lows[i - 20 : i])

    # Precompute daily Asian session range (00:00 - 07:00 UTC) with zero lookahead
    asian_high: list[Optional[float]] = [None] * n
    asian_low: list[Optional[float]] = [None] * n
    cur_day = None
    day_hi: Optional[float] = None
    day_lo: Optional[float] = None
    for i in range(n):
        if days[i] != cur_day:
            cur_day = days[i]
            day_hi = None
            day_lo = None
        if hours[i] < 7:
            day_hi = highs[i] if day_hi is None else max(day_hi, highs[i])
            day_lo = lows[i] if day_lo is None else min(day_lo, lows[i])
        else:
            asian_high[i] = day_hi
            asian_low[i] = day_lo

    # Precompute regime per bar (trending vs ranging vs volatility_expansion)
    regimes = ["ranging"] * n
    pip_size = float(spec["pip_size"])
    valid_atrs: list[float] = []
    for i in range(n):
        a = atr14[i]
        if not _is_nan(a) and a > 0:
            valid_atrs.append(a)
        if i < 55 or _is_nan(a) or a <= 0:
            continue
        tail = valid_atrs[-100:]
        med_atr = sorted(tail)[len(tail) // 2] if tail else a
        if med_atr > 0 and a >= med_atr * 1.65:
            regimes[i] = "volatility_expansion"
            continue
        slope_pips = (ema50[i] - ema50[i - 5]) / pip_size if pip_size > 0 else 0.0
        adx_proxy = abs(ema20[i] - ema50[i]) / a * 10.0
        up_stack = closes[i] > ema200[i] and ema50[i] >= ema200[i]
        dn_stack = closes[i] < ema200[i] and ema50[i] <= ema200[i]
        if (up_stack or dn_stack) and (abs(slope_pips) >= 1.5 or adx_proxy >= 18.0):
            regimes[i] = "trending"
        else:
            regimes[i] = "ranging"

    return {
        "n": n,
        "bars": candles,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "times": [c["time"] for c in candles],
        "hours": hours,
        "days": days,
        "spec": spec,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "rsi14": rsi14,
        "macd_hist": macd_hist,
        "atr14": atr14,
        "bb_mid": bb_mid,
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "dc_high": dc_high,
        "dc_low": dc_low,
        "asian_high": asian_high,
        "asian_low": asian_low,
        "regimes": regimes,
    }


def _playbook_signal_at(playbook_id: str, feat: dict[str, Any], i: int, session_filter: str) -> Optional[str]:
    """Return 'buy', 'sell', or None on completed bar i using precomputed arrays."""
    is_crypto = feat["spec"]["is_crypto"]
    hour = feat["hours"][i]

    # Session filter for FX (London + NY liquid hours: 07:00 - 20:00 UTC)
    if session_filter == "london_ny" and not is_crypto and not (7 <= hour < 20):
        return None
    # Always avoid bank rollover (21:00 - 23:00 UTC) for FX
    if not is_crypto and 21 <= hour < 23:
        return None

    regime = feat["regimes"][i]
    if regime == "volatility_expansion":
        return None

    c = feat["closes"][i]
    o = feat["opens"][i]
    e20 = feat["ema20"][i]
    e50 = feat["ema50"][i]
    e200 = feat["ema200"][i]
    rsi = feat["rsi14"][i]
    mh = feat["macd_hist"][i]
    if _is_nan(rsi):
        return None

    if playbook_id == "trend_pullback":
        if regime != "trending" or i < 3:
            return None
        rec_low = min(feat["lows"][i], feat["lows"][i - 1], feat["lows"][i - 2])
        rec_high = max(feat["highs"][i], feat["highs"][i - 1], feat["highs"][i - 2])
        if (
            c > e200
            and e20 >= e50
            and c > e20
            and c > o
            and 40 <= rsi <= 68
            and mh > 0
            and rec_low <= e20 * 1.0015
            and rec_low >= e50 * 0.997
        ):
            return "buy"
        if (
            c < e200
            and e20 <= e50
            and c < e20
            and c < o
            and 32 <= rsi <= 60
            and mh < 0
            and rec_high >= e20 * 0.9985
            and rec_high <= e50 * 1.003
        ):
            return "sell"
        return None

    if playbook_id == "donchian_breakout":
        if regime != "trending":
            return None
        dch = feat["dc_high"][i]
        dcl = feat["dc_low"][i]
        if _is_nan(dch) or _is_nan(dcl):
            return None
        if c > dch and c > e50 and c > e200 and mh > 0:
            return "buy"
        if c < dcl and c < e50 and c < e200 and mh < 0:
            return "sell"
        return None

    if playbook_id == "london_session_breakout":
        if not (7 <= hour < 16):
            return None
        ah = feat["asian_high"][i]
        al = feat["asian_low"][i]
        if ah is None or al is None or ah <= al:
            return None
        prev_c = feat["closes"][i - 1]
        if c > ah and prev_c <= ah and c > e50:
            return "buy"
        if c < al and prev_c >= al and c < e50:
            return "sell"
        return None

    if playbook_id == "range_mean_reversion":
        if regime != "ranging":
            return None
        bbu = feat["bb_upper"][i]
        bbl = feat["bb_lower"][i]
        if _is_nan(bbu) or _is_nan(bbl):
            return None
        prev_l = feat["lows"][i - 1]
        prev_h = feat["highs"][i - 1]
        # Fade oversold dip below lower band with bullish reversal bar
        if (feat["lows"][i] <= bbl or prev_l <= bbl) and rsi <= 34 and c > o:
            return "buy"
        # Fade overbought spike above upper band with bearish reversal bar
        if (feat["highs"][i] >= bbu or prev_h >= bbu) and rsi >= 66 and c < o:
            return "sell"
        return None

    return None




def qualified(stats):
    return (not stats.get("signalErrors") and stats["totalTrades"] >= 40 and stats["losses"] > 0 and stats["expectancy"] > 0
            and stats["profitFactor"] >= 1.25 and stats["maxDrawdownPct"] <= 15)


def simulate_playbook_fast(
    feat: dict[str, Any],
    symbol: str,
    playbook_id: str,
    *,
    start_idx: int,
    end_idx: int,
    starting_balance: float = 500.0,
    risk_pct: float = 0.01,
    atr_mult: float = 1.5,
    rr_mult: float = 2.0,
    breakeven_at_1r: bool = True,
    session_filter: str = "london_ny",
    position_size_fraction: float = .95,
    instrument_contract: dict | None = None,
) -> dict[str, Any]:
    """O(N) simulation over feat[start_idx:end_idx] with spread, slippage, SL-first intrabar exits."""
    spec = feat["spec"]
    norm = normalize_symbol(symbol)
    account = norm[-4:] if norm.endswith(("USDT", "USDC")) else "USD"
    is_crypto = spec["is_crypto"]
    fee_rate = 0.001 if is_crypto else 0.0
    slip_rate = 0.0005 if is_crypto else 0.0001
    spread_pips = float(FOREX_SPREADS_PIPS.get(norm, 1.2))
    half_spread = (spread_pips / 2.0) if is_crypto else (spread_pips * spec["pip_size"]) / 2.0

    # Range mean-reversion uses slightly tighter 1.5R target toward the mean
    eff_rr = min(rr_mult, 1.5) if playbook_id == "range_mean_reversion" else rr_mult

    cash = float(starting_balance)
    peak = cash
    max_dd = 0.0
    pos: Optional[dict[str, Any]] = None
    profits: list[float] = []
    traded_asian_days: set[tuple[Any, str]] = set()

    if not 0 < position_size_fraction <= 1:
        raise ValueError("Invalid capital allocation")
    defaults = half_spread, slip_rate, fee_rate
    signal_errors = 0
    terminal_exits = 0
    begin = max(55, start_idx)
    stop_i = min(feat["n"] - 1, end_idx)

    for sig_idx in range(begin, stop_i):
        exe_idx = sig_idx + 1
        exe_open = feat["opens"][exe_idx]
        exe_high = feat["highs"][exe_idx]
        exe_low = feat["lows"][exe_idx]
        exe_close = feat["closes"][exe_idx]

        bar = feat["bars"][exe_idx]
        half_spread, slip_rate, fee_rate = bar_costs(bar, *defaults)
        if bar.get("priceBasis") == "bid":
            bar = midpoint_bar(bar, half_spread)
            exe_open, exe_high, exe_low, exe_close = (bar[k] for k in ("open", "high", "low", "close"))
        if pos:
            pos["financing"] += carry_cost(bar, pos["side"], pos["qty"])
        # 1. Check new signal on completed bar sig_idx -> enter at exe_open
        if pos is None and cash > 0:
            try:
                side = _playbook_signal_at(playbook_id, feat, sig_idx, session_filter)
            except (ArithmeticError, ValueError, IndexError):
                signal_errors += 1
                side = None
            if side is not None:
                if playbook_id == "london_session_breakout":
                    day_key = (feat["days"][sig_idx], side)
                    if day_key in traded_asian_days:
                        side = None
                    else:
                        traded_asian_days.add(day_key)
            if side is not None:
                atr = feat["atr14"][sig_idx]
                if _is_nan(atr) or atr <= 0:
                    atr = spec["default_atr"]
                sl_dist = max(atr * atr_mult, spec["min_sl_distance"])
                # Enforce spread-to-SL filter (20% max, matching live RiskManager)
                if sl_dist > 0 and ((half_spread * 2.0) / sl_dist) <= 0.20:
                    entry_px = (
                        exe_open + half_spread + exe_open * slip_rate
                        if side == "buy"
                        else exe_open - half_spread - exe_open * slip_rate
                    )
                    if entry_px > 0:
                        risk_budget = cash * risk_pct
                        rate = conversion(norm, entry_px, bar, account)
                        qty = base_units(risk_budget, cash * position_size_fraction, entry_px, sl_dist, rate, instrument_contract)
                        if qty > 0:
                            entry_fee = qty * entry_px * fee_rate * rate
                            sl = entry_px - sl_dist if side == "buy" else entry_px + sl_dist
                            tp = entry_px + sl_dist * eff_rr if side == "buy" else entry_px - sl_dist * eff_rr
                            pos = {
                                "side": side,
                                "qty": qty,
                                "entry": entry_px,
                                "sl": sl,
                                "tp": tp,
                                "sl_dist": sl_dist,
                                "entry_fee": entry_fee,
                                "mfe": 0.0, "financing": 0.0,
                                "be_moved": False,
                            }

        # 2. Manage open position (SL-first intrabar ordering)
        if pos is not None:
            exited_px, _ = bracket(pos, exe_open, exe_high, exe_low, half_spread, slip_rate)
            track_excursion(pos, bar, exited_px)
            if exited_px is None and sig_idx == stop_i - 1:
                terminal_exits += 1
                direction = 1 if pos["side"] == "buy" else -1
                exited_px = exe_close - direction * (half_spread + exe_close * slip_rate)
            if exited_px is not None:
                qty = pos["qty"]
                gross = (exited_px - pos["entry"]) * qty if pos["side"] == "buy" else (pos["entry"] - exited_px) * qty
                exit_fee = abs(qty * exited_px) * fee_rate
                net = (gross - exit_fee) * conversion(norm, exited_px, bar, account) - pos["entry_fee"] - pos["financing"]
                cash += net
                profits.append(net)
                pos = None
            elif breakeven_at_1r and not pos["be_moved"] and pos["mfe"] >= pos["sl_dist"]:
                if pos["side"] == "buy":
                    pos["sl"] = max(pos["sl"], pos["entry"] + half_spread + pos["entry"] * slip_rate)
                else:
                    pos["sl"] = min(pos["sl"], pos["entry"] - half_spread - pos["entry"] * slip_rate)
                pos["be_moved"] = True

        # Mark-to-market drawdown
        eq = cash
        if pos is not None:
            sign = 1 if pos["side"] == "buy" else -1
            eq += sign * (exe_close - pos["entry"]) * pos["qty"] * conversion(norm, exe_close, bar, account) - pos["entry_fee"] - pos["financing"]
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, ((peak - eq) / peak) * 100.0)

    total_trades = len(profits)
    wins = [p for p in profits if p > 0]
    losses = [p for p in profits if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)
    net_profit = cash - starting_balance
    return_pct = (net_profit / starting_balance) * 100.0 if starting_balance > 0 else 0.0
    expectancy = (net_profit / total_trades) if total_trades > 0 else 0.0
    win_rate = (len(wins) / total_trades) * 100.0 if total_trades > 0 else 0.0

    return {
        "signalErrors": signal_errors,
        "terminalExits": terminal_exits,
        "totalTrades": total_trades,
        "wins": len(wins),
        "losses": len(losses),
        "winRatePct": round(win_rate, 1),
        "netProfit": round(net_profit, 2),
        "returnPct": round(return_pct, 2),
        "profitFactor": round(min(pf, 9.99), 2),
        "expectancy": round(expectancy, 2),
        "maxDrawdownPct": round(max_dd, 2),
    }


def discovery_rank(row):
    stats = row["full"]
    return qualified(stats), stats["profitFactor"], stats["returnPct"], stats["totalTrades"]


def screen_strategy_edge(
    symbols: list[str],
    *,
    timeframe: str = "15m",
    limit: int = 1500,
    starting_balance: float = 500.0,
    risk_pct: float = 0.01,
    atr_mult: float = 1.5,
    rr_mult: float = 2.0,
    breakeven_at_1r: bool = True,
    session_filter: str = "london_ny",
    candles_by_symbol: Optional[dict[str, list[dict]]] = None,
) -> dict[str, Any]:
    """Rank on discovery data and test only the selected candidate on the holdout."""
    results: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for raw_sym in symbols:
        disp_sym = format_display_symbol(raw_sym)
        norm_sym = normalize_symbol(raw_sym)
        try:
            candles = (
                candles_by_symbol.get(disp_sym) or candles_by_symbol.get(norm_sym)
                if candles_by_symbol
                else get_candles(norm_sym, timeframe=timeframe, limit=limit)
            )
            if not candles or len(candles) < 160:
                skipped.append({"symbol": disp_sym, "reason": "Fewer than 160 bars available."})
                continue
            src = candle_data_source(candles)
            if src == SYNTHETIC_SOURCE:
                skipped.append({"symbol": disp_sym, "reason": "Synthetic demo candles rejected."})
                continue

            from .backtests import validate_candles
            from .market_data_quality import series_quality
            candles = validate_candles(candles)
            quality = series_quality(candles, norm_sym, timeframe)
            if not candles_by_symbol and (not quality["current"] or len(candles) < limit):
                raise ValueError("Stale or incomplete provider window")
            if not quality["completed"]:
                raise ValueError("Incomplete candle in screening window")
            split = int(len(candles) * .6)
            discovery = precompute_features(candles[:split], norm_sym)
            params = dict(starting_balance=starting_balance, risk_pct=risk_pct, atr_mult=atr_mult,
                          rr_mult=rr_mult, breakeven_at_1r=breakeven_at_1r, session_filter=session_filter)
            candidates = []
            for pb in PLAYBOOKS:
                stats = simulate_playbook_fast(discovery, norm_sym, pb["id"], start_idx=55,
                                               end_idx=split-1, **params)
                candidates.append({
                    "symbol": disp_sym, "timeframe": timeframe, "dataSource": src, "barsChecked": split,
                    "playbookId": pb["id"], "playbookName": pb["name"], "playbookRegime": pb["regime"],
                    "dataQuality": quality,
                    "verdict": "MARGINAL" if quality["researchEligible"] and qualified(stats) else "FAIL",
                    "full": stats, "outOfSample": None,
                })
            winner = max(candidates, key=discovery_rank)
            if qualified(winner["full"]) and quality["researchEligible"]:
                frozen = [norm_sym, timeframe, winner["playbookId"], params, candles[split]["time"]]
                winner["configHash"] = sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()
                validation = simulate_playbook_fast(precompute_features(candles, norm_sym), norm_sym,
                    winner["playbookId"], start_idx=split-1, end_idx=len(candles)-1, **params)
                winner["outOfSample"] = validation
                winner["verdict"] = "PASS" if qualified(validation) else "FAIL"
            results.extend(candidates)
        except Exception as exc:
            skipped.append({"symbol": disp_sym, "reason": str(exc)})

    results.sort(key=discovery_rank, reverse=True)

    pass_rows = [r for r in results if r["verdict"] == "PASS"]
    marginal_rows = [r for r in results if r["verdict"] == "MARGINAL"]
    recommended_pairs = list(dict.fromkeys(r["symbol"] for r in pass_rows))

    return {
        "timeframe": timeframe,
        "barsRequested": limit,
        "sessionFilter": session_filter,
        "breakevenAt1R": breakeven_at_1r,
        "playbooks": list(PLAYBOOKS),
        "symbolsScanned": len(symbols) - len(skipped),
        "passCount": len(pass_rows),
        "marginalCount": len(marginal_rows),
        "recommendedPairs": recommended_pairs,
        "leaderboard": results,
        "skipped": skipped,
    }
