from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from django.conf import settings
from django.utils import timezone

try:
    from google import genai
except ImportError:  # pragma: no cover
    genai = None

from platform_api.defaults import DEFAULT_AGENT
from platform_api.models import (
    Agent,
    AISignal,
    BacktestRun,
    ChatMessage,
    ChatThread,
    ForexPairConfig,
    TradeLog,
    UsageEvent,
)
from platform_api.presenters import serialize_backtest, serialize_chat_message
from .backtests import run_backtest
from .indicators import analyze_forex_confluence
from .market_data import (
    format_display_symbol,
    get_candles,
    get_forex_quote,
    latest_price,
    normalize_symbol,
)
from .order_execution import OrderExecutionService
from .risk_manager import RiskManager

logger = logging.getLogger(__name__)

FOREX_PAIRS_SET = {
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD", "NZDUSD",
    "EURGBP", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "EURAUD", "EURCAD",
    "GBPAUD", "GBPCAD",
}


@dataclass
class ToolContext:
    name: str
    content: str


WATCH_KEYWORDS = (
    "set a timer", "set timer", "track when", "track this", "track it",
    "alert me", "notify me", "remind me", "watch this", "watch the",
    "keep watching", "monitor this", "let me know when",
)


def _handle_watch_intents(user, thread: Any, message: str) -> Optional[dict[str, Any]]:
    """Chat-created tracking watches. Feeds the scan_markets scheduler.

    Triggers on: 'set a timer', 'track when we should trade it', 'alert me', ...
    Stores in AppSetting(tracking_watches) + ensures ForexPairConfig watched.
    """
    msg = (message or "").lower().strip()
    if not any(k in msg for k in WATCH_KEYWORDS):
        return None
    # 'stop tracking X' / 'cancel watch' removes instead of creating.
    is_remove = any(k in msg for k in ("stop tracking", "cancel watch", "remove watch", "untrack"))

    symbol = _guess_symbol_from_text(message)
    if not symbol and thread is not None:
        try:
            symbol = _get_last_discussed_symbol(thread)
        except Exception:
            symbol = None
    if not symbol:
        return {
            "action": "watch_needs_symbol",
            "summary": "Tell me which pair to track (e.g. 'track GBP/USD') and I'll watch its M15 flip.",
        }

    from platform_api.models import AppSetting, ForexPairConfig

    disp_sym = format_display_symbol(symbol)
    try:
        raw = AppSetting.objects.filter(key="tracking_watches").first()
        watches = dict(raw.value) if raw and isinstance(raw.value, dict) else {}
    except Exception:
        watches = {}

    if is_remove:
        watches.pop(disp_sym, None)
        AppSetting.objects.update_or_create(key="tracking_watches", defaults={"value": watches})
        return {
            "action": "watch_removed",
            "symbol": disp_sym,
            "summary": f"Stopped tracking {disp_sym}. It will no longer raise flip alerts.",
        }

    watches[disp_sym] = {
        "condition": "M15 aligns with H4/H1 into full TRADEABLE (False->True flip)",
        "created_at": timezone.now().isoformat(),
        "status": "watching",
    }
    AppSetting.objects.update_or_create(key="tracking_watches", defaults={"value": watches})
    # Ensure the scheduler scans it even if the user never added it to the watchlist.
    try:
        pair, _ = ForexPairConfig.objects.get_or_create(symbol=disp_sym)
        if not pair.is_watched:
            pair.is_watched = True
            pair.save(update_fields=["is_watched", "updated_at"])
    except Exception as exc:
        logger.warning("Could not mark %s watched: %s", disp_sym, exc)

    return {
        "action": "watch_created",
        "symbol": disp_sym,
        "summary": (
            f"Tracking {disp_sym}: condition = M15 aligns with H4/H1 into full TRADEABLE. "
            f"Scheduler checks every 15 min on M15 close and posts to AI Signals on a False->True flip."
        ),
    }


def handle_chat(user, payload: dict[str, Any]) -> dict[str, Any]:
    thread = _resolve_thread(user, payload)
    user_msg = payload["message"]
    message_record = ChatMessage.objects.create(thread=thread, role="user", content=user_msg)

    # 1a. Check for tracking/watch intent first (e.g. "set a timer to track GBP/USD")
    watch_result = _handle_watch_intents(user, thread, user_msg)
    if watch_result and watch_result.get("action") not in ("watch_needs_symbol",):
        ChatMessage.objects.create(
            thread=thread,
            role="tool",
            content=watch_result["summary"],
            metadata={"tool": "watch_tracker", "result": watch_result},
        )
    elif watch_result:
        ChatMessage.objects.create(
            thread=thread,
            role="tool",
            content=watch_result["summary"],
            metadata={"tool": "watch_tracker", "result": watch_result},
        )

    # 1b. Check for explicit trade execution intent (e.g., "buy EUR/USD", "close position", "let buy it")
    execution_result = _handle_trade_intents(user, thread, user_msg, intent_key=str(message_record.id))
    if execution_result:
        ChatMessage.objects.create(
            thread=thread,
            role="tool",
            content=execution_result["summary"],
            metadata={"tool": "order_execution", "result": execution_result},
        )

    # 2. Collect rich market, technical, risk, and account contexts
    contexts = _collect_contexts(user, payload, thread=thread)
    if watch_result:
        contexts.insert(0, ToolContext(name="watch_tracker", content=watch_result["summary"]))
    if execution_result:
        contexts.insert(0, ToolContext(name="order_execution_result", content=execution_result["summary"]))

    for context in contexts:
        if context.name == "order_execution_result":
            continue  # Already saved to ChatMessage above to avoid duplicate messages!
        ChatMessage.objects.create(
            thread=thread,
            role="tool",
            content=context.content,
            metadata={"tool": context.name},
        )

    # 3. Generate AI response (using Gemini if configured, or synthesized research brief)
    reply = _generate_reply(thread, user_msg, contexts)
    reply_message = ChatMessage.objects.create(thread=thread, role="assistant", content=reply)
    if execution_result is None:
        proposal = _extract_last_proposed_plan(thread)
        if proposal:
            reply_message.metadata = {
                "trade_proposal": {
                    key: proposal.get(key, "units")
                    for key in ("symbol", "side", "stop_loss", "take_profit", "qty", "quantity_unit")
                }
            }
            reply_message.save(update_fields=["metadata"])

    UsageEvent.objects.create(
        owner=user,
        category="ai_message",
        reference_id=str(thread.id),
        quantity=1,
        metadata={"threadId": str(thread.id)},
    )

    messages = [serialize_chat_message(message) for message in thread.messages.order_by("created_at")]
    return {"threadId": str(thread.id), "reply": reply, "messages": messages}


def run_agent_cycle(user, agent: Optional[Agent] = None, symbol: Optional[str] = None, auto_trade: bool = False) -> dict[str, Any]:
    """
    Automated decision cycle:
    1. Observe: scan watched forex pairs & Alpaca account state
    2. Analyze: compute technical confluence (RSI, MACD, EMA, ATR, BB)
    3. Assess Risk: evaluate risk rules, compute suggested position size & SL/TP
    4. Decide: log AISignal
    5. Execute: place bracket trade on Alpaca if auto_trade=True and confidence >= 60%
    """
    if not agent:
        agent = Agent.objects.filter(owner=user).first()
        if not agent:
            agent = Agent.objects.create(
                owner=user,
                name="Alpha Trend Agent",
                type="trend_following",
                reward_style="sharpe",
                risk_tolerance=0.02,
                holding_behavior="swing",
                strategies=[{"name": "Forex Confluence", "enabled": True}],
            )

    client_mode = OrderExecutionService.get_account_overview()
    symbols_to_scan = [symbol] if symbol else [p.symbol for p in ForexPairConfig.objects.filter(is_watched=True)]
    if not symbols_to_scan:
        symbols_to_scan = ["EUR/USD", "GBP/USD", "USD/JPY"]

    cycle_signals = []
    executed_trades = []

    from .multi_timeframe import MultiTimeframeService
    from .economic_calendar import EconomicCalendarService
    from .session_filter import SessionFilterService
    from .trade_monitor import TradeMonitorService

    # Auto-manage existing open positions (unified spread-covered breakeven lock) at start of cycle
    protection_summary = TradeMonitorService.auto_manage_open_positions()
    session_info = SessionFilterService.get_current_session_info()

    for sym in symbols_to_scan:
        mtf = MultiTimeframeService.analyze_top_down(sym)
        is_aligned = mtf["is_aligned"]
        direction = "long" if mtf["macro_bias_4h"] == "BULLISH" and is_aligned else ("short" if mtf["macro_bias_4h"] == "BEARISH" and is_aligned else "neutral")
        confidence = mtf["composite_score"] / 100.0
        suggested_side = mtf["suggested_side"]

        # Check news shield (fail closed on unverified feed when auto-trading)
        is_news_blocked, news_reason, news_event = EconomicCalendarService.is_news_blocked(
            sym, fail_closed_on_unverified=bool(auto_trade)
        )

        reasoning_parts = [
            f"4H Macro: {mtf['macro_bias_4h']}",
            f"Alignment: {mtf['confluence_quality']}",
            f"Session: {session_info['primary_session']} ({session_info['liquidity_rating']})",
        ]
        if mtf.get("rejection_reason"):
            reasoning_parts.append(mtf["rejection_reason"])
        if is_news_blocked:
            reasoning_parts.append(f"NEWS SHIELD ACTIVE: {news_reason}")

        # Record AISignal in database
        sig_record = None
        if agent:
            sig_record = AISignal.objects.create(
                agent=agent,
                symbol=sym,
                timeframe="4h+1h+15m",
                direction=direction,
                confidence=confidence,
                reasoning=" | ".join(reasoning_parts),
                indicators={
                    "macro_bias_4h": mtf["macro_bias_4h"],
                    "confluence_quality": mtf["confluence_quality"],
                    "h4_rsi": mtf["h4"]["rsi"],
                    "h1_rsi": mtf["h1"]["rsi"],
                    "m15_rsi": mtf["m15"]["rsi"],
                    "composite_score": mtf["composite_score"],
                    "news_blocked": is_news_blocked,
                },
                acted_on=False,
            )

        cycle_signals.append({
            "symbol": sym,
            "direction": direction,
            "confidence": confidence,
            "confidence_pct": round(mtf["composite_score"], 1),
            "macro_bias_4h": mtf["macro_bias_4h"],
            "confluence_quality": mtf["confluence_quality"],
            "is_aligned": is_aligned,
            "suggested_side": suggested_side,
            "current_price": mtf["entry_price"],
            "stop_loss": mtf["stop_loss"],
            "take_profit": mtf["take_profit"],
            "rr_ratio": mtf["rr_ratio"],
            "news_blocked": is_news_blocked,
            "reasons": reasoning_parts,
        })

        # Autonomous execution trigger: Requires Top-Down alignment + No news block + Asset-aware session
        session_ok, _session_reason = SessionFilterService.is_symbol_tradeable_in_session(sym, session_info)
        can_auto_trade = (
            auto_trade
            and is_aligned
            and direction in {"long", "short"}
            and confidence >= 0.65
            and not is_news_blocked
            and session_ok
        )

        if can_auto_trade and suggested_side:
            qty = RiskManager.calculate_position_size(
                symbol=sym,
                side=suggested_side,
                current_price=float(mtf["entry_price"] or 0.0),
                stop_loss=mtf["stop_loss"],
                account_data=client_mode,
            )
            order_res = OrderExecutionService.execute_order(
                symbol=sym,
                side=suggested_side,
                qty=qty,
                stop_loss=mtf["stop_loss"],
                take_profit=mtf["take_profit"],
                agent=agent,
                ai_reasoning=(
                    f"Top-Down Institutional Cycle ({mtf['confluence_quality']}, {round(mtf['composite_score'], 1)}% score): "
                    f"4H {mtf['macro_bias_4h']} bias confirmed on M15 trigger. Session: {session_info['primary_session']}."
                ),
                origin="agent",
                signal_id=str(sig_record.id) if sig_record else None,
            )
            if order_res.get("success"):
                executed_trades.append(order_res)
                if sig_record:
                    sig_record.acted_on = True
                    trade_log_id = order_res.get("trade_log_id")
                    if trade_log_id:
                        sig_record.trade_log = TradeLog.objects.filter(id=trade_log_id).first()
                    sig_record.save()

    return {
        "timestamp": timezone.now().isoformat(),
        "account": client_mode,
        "scanned_pairs_count": len(symbols_to_scan),
        "signals": cycle_signals,
        "executed_trades": executed_trades,
    }


def _get_scan_universe(limit: int = 16) -> list[str]:
    """Return watched pairs from DB merged with default active universe + Gold/Crypto (deduped)."""
    from .alignment_scanner import DEFAULT_SCAN_UNIVERSE

    watched: list[str] = []
    try:
        watched = list(
            ForexPairConfig.objects.filter(is_watched=True)
            .order_by("symbol")
            .values_list("symbol", flat=True)
        )
    except Exception:
        watched = []

    seen: set[str] = set()
    universe: list[str] = []
    priority_extras = ["XAU/USD", "BTC/USD", "ETH/USD"]
    for raw in watched + priority_extras + list(DEFAULT_SCAN_UNIVERSE):
        disp = format_display_symbol(raw)
        if disp not in seen:
            seen.add(disp)
            universe.append(disp)
        if len(universe) >= limit:
            break
    return universe


def _wants_intraday_mode(message: str) -> bool:
    msg = (message or "").lower()
    return any(
        k in msg
        for k in (
            "intraday", "15 to 1hr", "15 to 1h", "15m to 1h", "15-1h",
            "15 min to 1", "15min to 1", "1h time", "1hr time", "1 hour time",
            "15 min", "15m", "m15", "scalp",
        )
    )


def _scan_watchlist_opportunities(
    symbols: Optional[list[str]] = None,
    mode: str = "swing",
) -> list[dict[str, Any]]:
    """Scan watched pairs for live TRADEABLE setups respecting regime, news, and session gates."""
    from .economic_calendar import EconomicCalendarService
    from .multi_timeframe import MultiTimeframeService
    from .session_filter import SessionFilterService

    universe = symbols or _get_scan_universe()
    session_info = SessionFilterService.get_current_session_info()
    rows: list[dict[str, Any]] = []

    for sym in universe:
        try:
            mtf = MultiTimeframeService.analyze_top_down(sym, mode=mode)
            news_blocked, news_reason, _ = EconomicCalendarService.is_news_blocked(sym)
            session_ok, session_reason = SessionFilterService.is_symbol_tradeable_in_session(sym, session_info)
            tradeable = bool(mtf.get("is_aligned")) and bool(mtf.get("suggested_side")) and not news_blocked and session_ok
            status = (
                "TRADEABLE"
                if tradeable
                else (
                    "NEWS_BLOCKED"
                    if news_blocked
                    else ("SESSION_CLOSED" if not session_ok else str(mtf.get("confluence_quality") or "WAITING"))
                )
            )
            rows.append({
                "symbol": sym,
                "mode": mode,
                "tradeable": tradeable,
                "status": status,
                "score": float(mtf.get("composite_score") or 0.0),
                "macro_bias_4h": mtf.get("macro_bias_4h"),
                "intraday_bias_1h": mtf.get("intraday_bias_1h"),
                "regime": mtf.get("regime"),
                "h1_direction": mtf.get("h1", {}).get("direction"),
                "m15_direction": mtf.get("m15", {}).get("direction"),
                "m15_trigger": mtf.get("m15", {}).get("trigger_type", "none"),
                "suggested_side": mtf.get("suggested_side"),
                "entry_price": mtf.get("entry_price"),
                "stop_loss": mtf.get("stop_loss"),
                "take_profit": mtf.get("take_profit"),
                "rr_ratio": mtf.get("rr_ratio"),
                "rejection_reason": news_reason or session_reason or mtf.get("rejection_reason"),
                "mtf": mtf,
            })
        except Exception as exc:
            logger.debug("Watchlist scan skipped %s: %s", sym, exc)

    rows.sort(key=lambda r: (0 if r["tradeable"] else 1, -r["score"]))
    return rows


def _guess_symbol_from_text(message: str) -> Optional[str]:
    if not message:
        return None
    clean_msg = message.strip()
    STOP_WORDS = {
        "IT", "THIS", "THAT", "THE", "NOW", "TRADE", "ORDER", "POSITION",
        "LOT", "LOTS", "UNITS", "SOME", "MORE", "PAIR", "FOR", "ON", "AT", "IN",
        "GOOD", "OK", "YES", "NO", "BUY", "SELL", "LONG", "SHORT", "HERE", "PLEASE"
    }
    if clean_msg.upper() in STOP_WORDS:
        return None

    # Check slashed format and known tickers in order of earliest appearance in text
    # so mentioning an existing open position ("Your existing BTC/USD position...") never
    # hijacks the primary symbol being discussed or proposed.
    upper_msg = clean_msg.upper()
    candidates: list[tuple[int, str]] = []

    crypto_alias_map = {
        "BITCOIN": "BTC/USD",
        "BTC": "BTC/USD",
        "ETHEREUM": "ETH/USD",
        "ETH": "ETH/USD",
        "SOLANA": "SOL/USD",
        "SOL": "SOL/USD",
        "RIPPLE": "XRP/USD",
        "XRP": "XRP/USD",
        "DOGECOIN": "DOGE/USD",
        "DOGE": "DOGE/USD",
        "LITECOIN": "LTC/USD",
        "LTC": "LTC/USD",
        "CARDANO": "ADA/USD",
        "ADA": "ADA/USD",
        "BNB": "BNB/USD",
        "GOLD": "XAU/USD",
        "XAU": "XAU/USD",
        "SILVER": "XAG/USD",
        "XAG": "XAG/USD",
    }

    for m in re.finditer(r"\b([A-Z]{3,4})/([A-Z]{3})\b", upper_msg):
        candidates.append((m.start(), f"{m.group(1)}/{m.group(2)}"))

    for pair in FOREX_PAIRS_SET:
        slashed = format_display_symbol(pair)
        for pat in (rf"\b{re.escape(slashed)}\b", rf"\b{pair}\b"):
            m = re.search(pat, upper_msg)
            if m:
                candidates.append((m.start(), slashed))

    for kw, target in crypto_alias_map.items():
        m = re.search(rf"\b{kw}\b", upper_msg)
        if m:
            candidates.append((m.start(), target))

    for ticker in ("AAPL", "TSLA", "NVDA", "MSFT", "AMZN", "GOOGL", "META", "SPY", "QQQ"):
        m = re.search(rf"\b{ticker}\b", upper_msg)
        if m:
            candidates.append((m.start(), ticker))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    # Fallback: check open positions only if no explicit symbol appeared above
    try:
        from .order_execution import OrderExecutionService
        open_pos = OrderExecutionService.get_open_positions()
        for p in open_pos:
            if p["symbol"].lower() in clean_msg.lower():
                return p["symbol"]
    except Exception:
        pass

    return None


def _get_last_discussed_symbol(thread: Optional[ChatThread]) -> Optional[str]:
    if not thread:
        return None
    try:
        recent = thread.messages.order_by("-created_at")[:12]
        for msg in recent:
            s = _guess_symbol_from_text(msg.content)
            if s:
                return s
    except Exception:
        pass
    return None


def _extract_last_proposed_plan(thread: Optional[ChatThread]) -> dict[str, Any]:
    """
    Extract a plan only from the latest assistant message and only when its action,
    symbol, stop, target, and size form one unambiguous proposal.
    """
    if not thread:
        return {}
    try:
        proposal_message = thread.messages.filter(role="assistant").order_by("-created_at").first()
        if not proposal_message:
            return {}
        metadata = proposal_message.metadata or {}
        structured = metadata.get("trade_proposal") if isinstance(metadata, dict) else None
        if isinstance(structured, dict):
            required = ("symbol", "side", "stop_loss", "take_profit", "qty")
            if all(structured.get(key) is not None for key in required):
                return {
                    **structured,
                    "message_id": str(proposal_message.id),
                    "created_at": proposal_message.created_at.isoformat(),
                }

        text = proposal_message.content or ""
        anchor_patterns = (
            re.compile(
                r"\b(?:execute|initiate|place|enter)\s+(?:a\s+)?(BUY|SELL)\s+(?:order|trade)\b[^\n]*?\b([A-Z]{3,4}/[A-Z]{3})\b",
                re.IGNORECASE,
            ),
            re.compile(r"\b([A-Z]{3,4}/[A-Z]{3})\s+(?:Intraday\s+)?(BUY|SELL)\s+Opportunity\b", re.IGNORECASE),
            re.compile(r"\b([A-Z]{3,4}/[A-Z]{3})\s+Institutional\s+Analysis\s*:\s*(BUY|SELL)\b", re.IGNORECASE),
        )
        anchors: list[tuple[int, int, str, str]] = []
        for pattern_index, pattern in enumerate(anchor_patterns):
            for match in pattern.finditer(text):
                if pattern_index == 0:
                    raw_side, raw_symbol = match.group(1), match.group(2)
                else:
                    raw_symbol, raw_side = match.group(1), match.group(2)
                anchors.append((match.start(), match.end(), format_display_symbol(raw_symbol), raw_side.lower()))
        if not anchors:
            return {}
        anchors.sort(key=lambda item: item[0])
        symbols = {item[2] for item in anchors}
        actions = {(item[2], item[3]) for item in anchors}
        if len(symbols) != 1 or len(actions) != 1:
            return {}

        start, end, symbol, side = anchors[-1]
        block_end = len(text)
        for next_symbol in re.finditer(r"\b[A-Z]{3,4}/[A-Z]{3}\b", text[end:], re.IGNORECASE):
            if format_display_symbol(next_symbol.group(0)) != symbol:
                block_end = end + next_symbol.start()
                break
        block = text[start:block_end]
        # Include the immediately following lines for the common heading + detail format,
        # but never cross into another symbol's proposal.
        if not re.search(r"(?:Stop[\s-]*Loss(?:\s*\(SL\))?|SL)\s*:\s*[\d.]+", block, re.IGNORECASE):
            following = text[end:block_end]
            block = text[start:end] + "\n" + following[:1200]

        sl_match = re.search(r"(?:Stop[\s-]*Loss(?:\s*\(SL\))?|SL)\s*:\s*\*{0,2}([\d.]+)", block, re.IGNORECASE)
        tp_match = re.search(r"(?:Take[\s-]*Profit(?:\s*\(TP\))?|TP)\s*:\s*\*{0,2}([\d.]+)", block, re.IGNORECASE)
        size_match = re.search(r"(?:Quantity|Size)\s*:\s*\*{0,2}([\d,.]+)|\b([\d,.]+)\s*lots?\b", block, re.IGNORECASE)
        if not sl_match or not tp_match or not size_match:
            return {}
        qty_value = size_match.group(1) or size_match.group(2)
        return {
            "symbol": symbol,
            "side": side,
            "stop_loss": float(sl_match.group(1)),
            "take_profit": float(tp_match.group(1)),
            "quantity_unit": "lots" if size_match.group(2) else "units",
            "qty": float(qty_value.replace(",", "")),
            "message_id": str(proposal_message.id),
            "created_at": proposal_message.created_at.isoformat(),
        }
    except Exception:
        logger.exception("Could not extract a symbol-bound chat trade proposal")
    return {}


def _handle_trade_intents(user, thread: Any, message: str, intent_key=None) -> Optional[dict[str, Any]]:
    """
    Parses natural language execution commands like:
    - 'buy 1000 EUR/USD'
    - 'buy 0.01 SOL/USD'
    - 'let buy it'
    - 'execute' / 'execute trade' / 'proceed' / 'yes'
    - 'close position'
    """
    agent = thread.agent if isinstance(thread, ChatThread) else thread
    chat_thread = thread if isinstance(thread, ChatThread) else None
    msg = message.lower().strip()

    # Close positions intent
    if "close all" in msg or "liquidate all" in msg:
        client = OrderExecutionService.get_open_positions()
        closed_count = 0
        for p in client:
            result = OrderExecutionService.close_position(str(p.get("ticket") or p["symbol"]))
            if result.get("status") == "closed":
                closed_count += 1
        return {
            "action": "close_all",
            "summary": f"Confirmed {closed_count} of {len(client)} closes. Check the broker for remaining positions.",
        }

    # Trailing Stop intent: e.g. "trail AAPL by 5%" or "trailing stop AAPL 5%"
    trail_match = re.search(r"(?:trail|trailing\s*stop)\s+([a-zA-Z]{1,6}(?:/[a-zA-Z]{3})?)(?:\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*%?)?", msg)
    if trail_match:
        from .trade_monitor import TradeMonitorService
        t_sym = trail_match.group(1).upper()
        t_pct = float(trail_match.group(2)) if trail_match.group(2) else 5.0
        res = TradeMonitorService.apply_protection(t_sym, protect_type="trailing_stop", trail_percent=t_pct)
        if res.get("success"):
            return {
                "action": "trailing_stop",
                "summary": f"Activated AI {t_pct}% Trailing Stop on {t_sym}. Broker will dynamically trail price to lock in profits.",
            }
        return {"action": "trailing_stop", "summary": f"Could not set trailing stop on {t_sym}: {res.get('error')}"}

    # Breakeven / Protect intent: e.g. "protect AAPL" or "breakeven AAPL"
    if any(k in msg for k in ("breakeven", "break-even", "protect", "shield")):
        from .trade_monitor import TradeMonitorService
        try:
            open_pos = OrderExecutionService.get_open_positions()
            target = next((p["symbol"] for p in open_pos if p["symbol"].lower() in msg), None)
            if target:
                res = TradeMonitorService.apply_protection(target, protect_type="breakeven")
                if res.get("success"):
                    return {
                        "action": "breakeven",
                        "summary": f"Protected {target} with Zero-Risk Breakeven Stop! Stop loss moved above entry price to guarantee zero loss.",
                    }
                return {"action": "breakeven", "summary": f"Could not protect {target}: {res.get('error')}"}
        except Exception:
            pass

    close_match = re.search(r"close\s+([a-zA-Z]{1,6}(?:/[a-zA-Z]{3})?)", msg)
    if close_match:
        target_sym = close_match.group(1).replace(" ", "").upper()
        STOP_WORDS = {"IT", "THIS", "POSITION", "TRADE", "NOW"}
        if target_sym in STOP_WORDS:
            target_sym = _get_last_discussed_symbol(chat_thread) or "BTC/USD"
        res = OrderExecutionService.close_position(target_sym)
        if res.get("success"):
            return {
                "action": "close_position",
                "summary": f"Close for {target_sym} confirmed at {res.get('closed_at_price')}." if res.get("status") == "closed" else f"Close for {target_sym} awaiting broker confirmation.",
            }
        return {"action": "close_position", "summary": f"Could not close position for {target_sym}: {res.get('error')}"}

    # Bare confirmation ("execute", "execute trade", "proceed", "yes, do it", "confirm") after a proposal.
    if re.match(r"^(execute|proceed|confirm|yes|ok|okay|do it|go ahead|place it|take it|execute it|execute now|send it)\b", msg) and not re.search(r"\b(buy|sell|long|short)\b", msg):
        proposed = _extract_last_proposed_plan(chat_thread)
        explicit_symbol = _guess_symbol_from_text(message)
        if not proposed.get("symbol"):
            return {
                "action": "confirm_needs_trade_details",
                "summary": "No single symbol-specific trade proposal is pending. State the symbol and direction (for example, 'buy BTC/USD') so I can build and validate a fresh plan.",
            }
        proposal_time = datetime.fromisoformat(proposed["created_at"])
        if timezone.is_naive(proposal_time):
            proposal_time = timezone.make_aware(proposal_time)
        if (timezone.now() - proposal_time).total_seconds() > 10 * 60:
            return {
                "action": "confirm_proposal_expired",
                "summary": f"No order placed: the {format_display_symbol(proposed['symbol'])} proposal is more than 10 minutes old. Request a fresh plan before confirming.",
            }
        if explicit_symbol and format_display_symbol(explicit_symbol) != format_display_symbol(proposed["symbol"]):
            return {
                "action": "confirm_symbol_mismatch",
                "summary": (
                    f"No order placed: this confirmation names {format_display_symbol(explicit_symbol)}, "
                    f"but the pending proposal is for {format_display_symbol(proposed['symbol'])}. Request a fresh plan for the intended symbol."
                ),
            }
        last_sym = explicit_symbol or proposed["symbol"]
        disp_sym = format_display_symbol(last_sym)
        from .multi_timeframe import MultiTimeframeService

        try:
            mtf = MultiTimeframeService.analyze_top_down(disp_sym, mode="swing")
            # If swing isn't aligned (e.g. assistant proposed an intraday 1H+15M setup), also check intraday
            if not mtf.get("is_aligned"):
                intra_mtf = MultiTimeframeService.analyze_top_down(disp_sym, mode="intraday")
                if intra_mtf.get("is_aligned"):
                    mtf = intra_mtf
        except Exception as exc:
            return {"action": "confirm_failed", "summary": f"No order placed: market read failed ({exc})."}
        proposed_matches_symbol = format_display_symbol(proposed.get("symbol", "")) == disp_sym
        fresh_side = (mtf.get("suggested_side") or "").lower()
        if fresh_side and proposed_matches_symbol and fresh_side != proposed.get("side"):
            return {
                "action": "confirm_plan_changed",
                "summary": f"No order placed: the latest {disp_sym} analysis now points {fresh_side.upper()}, which differs from the pending {proposed.get('side', '').upper()} proposal. Request a fresh proposal.",
            }
        side = (fresh_side or (proposed.get("side") if proposed_matches_symbol else None) or "").lower()
        if not side or (not mtf.get("is_aligned") and not proposed_matches_symbol):
            return {
                "action": "confirm_no_setup",
                "summary": (
                    f"No order placed: {disp_sym} is {mtf.get('confluence_quality', 'not aligned')} "
                    f"({mtf.get('rejection_reason') or 'no M15 confirmation'}). "
                    f"Say e.g. 'buy 0.01 {disp_sym}' or 'sell 0.01 {disp_sym}' to force a directional ticket anyway, or set a watch."
                ),
            }
        # Prefer fresh live-anchored SL/TP from aligned MTF read so minor price drift since the
        # proposal message never drops the realized R:R below 1.5R; fall back to proposed SL/TP.
        stop_loss = mtf.get("stop_loss") or (proposed.get("stop_loss") if proposed_matches_symbol else None)
        take_profit = mtf.get("take_profit") or (proposed.get("take_profit") if proposed_matches_symbol else None)
        live_ref_px = mtf.get("entry_price")
        if live_ref_px is None:
            try:
                q = get_forex_quote(disp_sym)
                live_ref_px = q.get("ask") if side == "buy" else q.get("bid")
            except Exception:
                live_ref_px = latest_price(normalize_symbol(disp_sym))
        # Re-anchor TP to preserve >= 2.0R if price moved slightly since the proposal was printed
        if stop_loss is not None and live_ref_px:
            sl_dist = abs(float(live_ref_px) - float(stop_loss))
            if sl_dist > 0 and (
                take_profit is None
                or abs(float(take_profit) - float(live_ref_px)) / sl_dist < 1.6
            ):
                is_jpy = "JPY" in normalize_symbol(disp_sym)
                decimals = 2 if float(live_ref_px) > 500 else (3 if is_jpy else 5)
                take_profit = round(
                    float(live_ref_px) + sl_dist * 2.0 if side == "buy" else float(live_ref_px) - sl_dist * 2.0,
                    decimals,
                )
        qty = (proposed.get("qty") if proposed_matches_symbol else None) or RiskManager.calculate_position_size(
            symbol=disp_sym,
            side=side,
            current_price=float(live_ref_px or 0.0),
            stop_loss=stop_loss,
        )
        res = OrderExecutionService.execute_order(
            symbol=disp_sym, side=side, qty=qty,
            stop_loss=stop_loss, take_profit=take_profit,
            intent_key=proposed.get("message_id") or intent_key,
            origin="chat", quantity_unit=proposed.get("quantity_unit", "units") if proposed_matches_symbol else "units",
            agent=agent, ai_reasoning=f"Chat confirmation ('{message}') on {disp_sym}.",
            execution_audit={"proposal_message_id": proposed.get("message_id"), "proposal_symbol": proposed.get("symbol")},
        )
        if res.get("status") in ("accepted", "submitted", "partial", "unprotected", "uncertain"):
            return {"action": "order_reconciliation", "details": res,
                    "summary": f"Order {res.get('order_id')} is {res['status']}. Check broker fills and protection before retrying."}
        if res.get("success"):
            if res.get("protection_verified") is False:
                emergency = res.get("emergency_close") or {}
                close_note = "The broker position was immediately closed." if emergency.get("success") else "Emergency close did not succeed; check the broker terminal immediately."
                return {
                    "action": "execute_order_protection_failure",
                    "summary": (
                        f"URGENT: {side.upper()} {disp_sym} filled as ticket #{res.get('ticket') or res.get('order_id')}, "
                        f"but the broker stop/target could not be verified. {close_note}"
                    ),
                    "details": res,
                }
            return {
                "action": "execute_order",
                "summary": (
                    f"PLACED {side.upper()} {res.get('volume', qty)} of {disp_sym} on "
                    f"{res.get('broker', 'broker')} at ~{res.get('entry_price')}. "
                    f"SL {res.get('stop_loss')}, TP {res.get('take_profit')}. "
                    f"Ticket/Order #{res.get('ticket') or res.get('order_id')}."
                ),
                "details": res,
            }
        return {
            "action": "execute_order_rejected",
            "summary": f"No order placed: {res.get('error')}",
            "details": res,
        }

    # Guard against pure inquiry / analytical phrases so we don't accidentally execute when user asks questions
    question_phrases = (
        "see if", "check if", "can we", "could we", "should we", "is it good",
        "is it safe", "can our ai", "can you", "what if", "how to", "why", "when to",
        "what crypto", "which pair",
    )
    is_question = "?" in msg or any(p in msg for p in question_phrases)
    is_pure_analysis = any(p in msg for p in ("analyse", "analyze"))
    has_explicit_cmd = any(
        k in msg
        for k in (
            "now execute", "please execute", "go ahead and execute", "execute now",
            "and execute", "execute a ", "execute the ", "execute trade", "execute order",
            "place order now", "place a trade", "take a trade",
            "let buy", "let's buy", "lets buy", "buy it",
        )
    )
    if (is_question and not any(k in msg for k in ("now execute", "please execute", "go ahead and execute", "execute now", "place order now"))) or (is_pure_analysis and not has_explicit_cmd):
        return None

    # Check for trade execution intent
    # 1. Direct explicit buy/sell (e.g. "buy 0.01 lot EUR/USD", "buy eur/usd", "sell 0.01 EUR/USD", "let buy it", "buy it")
    trade_match = re.search(r"\b(buy|sell|long|short)\b(?:\s+([\d,.]+)\s*(?:lot|lots|units)?)?(?:\s+([a-zA-Z]{1,6}(?:/[a-zA-Z]{3})?))?", msg)
    # 2. General execution intent (matches both "execute trade" and "look for profitable trades ... and execute")
    exec_match = (
        re.search(r"\b(execute|place|enter|open|take)\b.*?\b(trade|trades|order|position)\b", msg)
        or re.search(r"\b(trade|trades|setup|setups|opportunity|opportunities)\b.*?\b(and\s+execute|execute\s+it|execute\s+now|execute)\b", msg)
    )

    if trade_match or exec_match:
        side = None
        raw_qty = None
        raw_sym = None

        STOP_WORDS = {
            "IT", "THIS", "THAT", "THE", "NOW", "TRADE", "ORDER", "POSITION",
            "LOT", "LOTS", "UNITS", "SOME", "MORE", "PAIR", "FOR", "ON", "AT", "IN",
            "GOOD", "OK", "YES", "NO", "BUY", "SELL", "LONG", "SHORT", "HERE", "PLEASE"
        }

        if trade_match:
            raw_side = trade_match.group(1).lower()
            side = "buy" if raw_side in ("buy", "long") else "sell"
            raw_qty = trade_match.group(2)
            matched_sym = trade_match.group(3)
            if matched_sym and matched_sym.upper() in STOP_WORDS:
                matched_sym = None
            raw_sym = (_guess_symbol_from_text(matched_sym) if matched_sym else None) or _guess_symbol_from_text(message)
        else:
            raw_sym = _guess_symbol_from_text(message)

        # Open-ended execution request (e.g. "analyse and execute a possible trade on 15m"):
        # scan the ENTIRE watchlist to find the highest-confluence TRADEABLE setup instead of
        # blindly failing on a single conflicted chart pair.
        open_ended_exec = exec_match is not None and not raw_sym and not side
        mtf = None
        if open_ended_exec:
            scan_mode = "intraday" if _wants_intraday_mode(message) else "swing"
            scanned = _scan_watchlist_opportunities(mode=scan_mode)
            best = next((r for r in scanned if r["tradeable"]), None)
            # If user asked for intraday and none aligned, also check swing (and vice versa if swing empty on intraday ask)
            if not best and scan_mode == "intraday":
                swing_scanned = _scan_watchlist_opportunities(mode="swing")
                best = next((r for r in swing_scanned if r["tradeable"]), None)
            if not best:
                summary_lines = [
                    f"{r['symbol']}: {r['status']} (4H {r['macro_bias_4h']}, 1H {(r['h1_direction'] or 'neutral').upper()}, 15M {(r['m15_direction'] or 'neutral').upper()})"
                    for r in scanned[:10]
                ]
                return {
                    "action": "execute_order_no_aligned_setup",
                    "summary": (
                        f"No order placed: scanned {len(scanned)} watched pairs ({scan_mode} mode) and found 0 aligned TRADEABLE setups "
                        f"passing regime, news, and session gates. Watchlist snapshot: "
                        + " | ".join(summary_lines)
                    ),
                    "scanned_count": len(scanned),
                }
            raw_sym = best["symbol"]
            side = str(best["suggested_side"]).lower()
            mtf = best["mtf"]

        if not raw_sym and chat_thread:
            raw_sym = _get_last_discussed_symbol(chat_thread)

        if not raw_sym:
            open_pos = OrderExecutionService.get_open_positions()
            raw_sym = open_pos[0]["symbol"] if open_pos else "BTC/USD"

        disp_sym = format_display_symbol(raw_sym)
        active_broker = OrderExecutionService.get_active_broker()

        # If side is not specified (e.g. "execute trade on EUR/USD"), infer from top-down confluence:
        from .multi_timeframe import MultiTimeframeService
        if mtf is None:
            mtf = MultiTimeframeService.analyze_top_down(disp_sym)

        if not side:
            if mtf.get("suggested_side"):
                side = mtf["suggested_side"].lower()
            else:
                return {
                    "action": "execute_order_needs_direction",
                    "summary": (
                        f"Cannot auto-execute {disp_sym}: Multi-timeframe confluence is {mtf['confluence_quality']} "
                        f"({mtf.get('rejection_reason', 'Neutral alignment')}). "
                        f"To execute anyway, please explicitly specify side, e.g. 'buy 0.01 {disp_sym}' or 'sell 0.01 {disp_sym}'."
                    ),
                }

        # Parse optional explicit SL / TP from prompt
        sl_match = re.search(r"(?:sl|stop\s*loss)[:\s]+([\d.]+)", msg)
        tp_match = re.search(r"(?:tp|take\s*profit)[:\s]+([\d.]+)", msg)

        sl = float(sl_match.group(1)) if sl_match else None
        tp = float(tp_match.group(1)) if tp_match else None

        # If not provided in prompt, use tight calculated SL / TP from top-down / ATR
        if not sl:
            sl = mtf.get("stop_loss")
            tp = tp or mtf.get("take_profit")
            if not sl:
                confluence = analyze_forex_confluence(disp_sym)
                sl = confluence.get("stop_loss")
                tp = tp or confluence.get("take_profit")

        # Fetch live price for geometry & fallback calculations
        norm_sym = normalize_symbol(disp_sym)
        curr_px = mtf.get("entry_price") or latest_price(norm_sym)

        # Parse lot / qty (or compute dynamic risk-based size when user didn't specify a fixed size):
        lot_match = re.search(r"([\d,.]+)\s*(?:lot|lots)", msg)
        if lot_match:
            qty = float(lot_match.group(1))
        elif raw_qty:
            qty = float(raw_qty.replace(",", ""))
        else:
            qty = RiskManager.calculate_position_size(
                symbol=disp_sym,
                side=side,
                current_price=float(curr_px or 0.0),
                stop_loss=sl,
            )

        # Dynamic fallback SL & TP if neither prompt nor confluence provided them:
        if not sl and curr_px:
            is_crypto = any(c in norm_sym for c in ("BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB")) or curr_px > 500
            is_jpy = "JPY" in norm_sym
            decimals = 2 if (is_crypto and curr_px >= 10.0) else (4 if is_crypto else (3 if is_jpy else 5))
            
            # Safe institutional stop distance: 1.2% for crypto, 30 pips for JPY, 25 pips for forex/gold
            if is_crypto:
                sl_dist = round(curr_px * 0.012, decimals)
            elif is_jpy:
                sl_dist = 0.30
            else:
                sl_dist = 0.0025

            tp_dist = round(sl_dist * 2.0, decimals)  # Strict 2.0R reward-to-risk ratio

            if side == "buy":
                sl = round(curr_px - sl_dist, decimals)
                tp = tp or round(curr_px + tp_dist, decimals)
            else:
                sl = round(curr_px + sl_dist, decimals)
                tp = tp or round(curr_px - tp_dist, decimals)

        # Sanity check stop loss & take profit geometry against live price to prevent risk engine rejection
        if sl is not None and curr_px:
            if side == "buy" and sl >= curr_px:
                sl = round(curr_px * 0.985, 2 if curr_px > 10 else 4)
            elif side == "sell" and sl <= curr_px:
                sl = round(curr_px * 1.015, 2 if curr_px > 10 else 4)

        if tp is not None and curr_px:
            if side == "buy" and tp <= curr_px:
                tp = round(curr_px * 1.03, 2 if curr_px > 10 else 4)
            elif side == "sell" and tp >= curr_px:
                tp = round(curr_px * 0.97, 2 if curr_px > 10 else 4)

        res = OrderExecutionService.execute_order(
            symbol=disp_sym,
            side=side,
            qty=qty,
            stop_loss=sl,
            take_profit=tp,
            agent=agent,
            intent_key=intent_key, origin="chat" if trade_match else "scanner", quantity_unit="lots" if lot_match else "units",
            ai_reasoning=f"Chat execution requested by user: '{message}'",
        )

        broker_name = res.get("broker") or ("MetaTrader 5 (Exness Demo)" if active_broker == "mt5" else "Alpaca Paper")
        vol_label = f"{res.get('volume', qty)} lot" if active_broker == "mt5" else f"{qty} units"

        if res.get("status") in ("accepted", "submitted", "partial", "unprotected", "uncertain"):
            return {"action": "order_reconciliation", "details": res,
                    "summary": f"Order {res.get('order_id')} is {res['status']}. Check broker fills and protection before retrying."}
        if res.get("success"):
            if res.get("protection_verified") is False:
                emergency = res.get("emergency_close") or {}
                close_note = "The broker position was immediately closed." if emergency.get("success") else "Emergency close did not succeed; check the broker terminal immediately."
                return {
                    "action": "execute_order_protection_failure",
                    "summary": (
                        f"URGENT: {side.upper()} {disp_sym} filled as ticket #{res.get('ticket') or res.get('order_id')}, "
                        f"but the broker stop/target could not be verified. {close_note}"
                    ),
                    "details": res,
                }
            order_id = res.get("order_id") or res.get("ticket")
            fill_px = res.get("entry_price")
            return {
                "action": "execute_order",
                "summary": (
                    f"Successfully placed {side.upper()} order for {vol_label} of {disp_sym} on {broker_name} "
                    f"at ~{fill_px}. Attached Stop-Loss: {sl}, Take-Profit: {tp}. Ticket/Order ID: #{order_id}."
                ),
                "details": res,
            }
        else:
            return {
                "action": "execute_order_rejected",
                "summary": f"Order for {disp_sym} on {broker_name} was rejected: {res.get('error')}",
                "details": res,
            }

    return None


def _resolve_thread(user, payload: dict[str, Any]) -> ChatThread:
    agent = None
    if payload.get("agentId"):
        agent = Agent.objects.filter(owner=user, id=payload["agentId"]).first()

    if payload.get("threadId"):
        return ChatThread.objects.get(id=payload["threadId"], owner=user)

    return ChatThread.objects.create(owner=user, agent=agent, title=payload["message"][:80])


def _collect_contexts(user, payload: dict[str, Any], thread: Optional[ChatThread] = None) -> list[ToolContext]:
    message = payload["message"].lower()
    contexts: list[ToolContext] = []

    # Priority: message symbol > thread symbol > payload symbol
    msg_sym = _guess_symbol_from_text(payload["message"])
    thread_sym = _get_last_discussed_symbol(thread) if (not msg_sym and thread) else None
    symbol = msg_sym or thread_sym or payload.get("symbol") or "BTC/USD"
    timeframe = payload.get("timeframe") or "1h"
    backtest_id = payload.get("backtestId")

    # 1. Live Active Broker Account & Risk Guardrails Context
    try:
        acc = OrderExecutionService.get_account_overview()
        active_broker = OrderExecutionService.get_active_broker()
        broker_label = "MetaTrader 5 (Exness Demo)" if active_broker == "mt5" else f"Alpaca ({acc.get('mode', 'paper').upper()})"
        rules = RiskManager.get_all_rules()
        positions = OrderExecutionService.get_open_positions()
        equity_val = acc.get("equity") or acc.get("balance") or 0.0
        free_margin = acc.get("marginFree") or acc.get("buying_power") or 0.0
        leverage_val = acc.get("leverage", 2000)
        is_connected = acc.get("connected", True)
        conn_status = (
            "CONNECTED (Live Broker IPC Ready)"
            if is_connected
            else f"STANDBY / DISCONNECTED ({acc.get('statusNote') or 'Open and log into Exness MT5 desktop terminal to route live orders'})"
        )

        contexts.append(
            ToolContext(
                name="active_broker_and_account",
                content=(
                    f"Active Broker Gateway: {broker_label} [{conn_status}]. "
                    f"Account Balance: ${acc.get('balance', equity_val):,.2f}, Equity: ${equity_val:,.2f}, "
                    f"Free Margin / Buying Power: ${free_margin:,.2f}, Leverage: 1:{leverage_val}. "
                    f"Open positions count: {len(positions)}. "
                    f"Enforced Risk Rules: Max Risk/Trade: {rules.get('max_risk_pct')}%, "
                    f"Daily Loss Limit: {rules.get('daily_loss_limit_pct')}%, "
                    f"Min R:R: {rules.get('min_rr_ratio')}R, Mandatory Stop-Loss: {rules.get('require_stop_loss')}."
                ),
            )
        )
        if positions:
            pos_summary = ", ".join(
                f"{p['symbol']} ({p['side'].upper()} {p.get('qty', p.get('volume'))}, entry {p.get('avg_entry_price', p.get('entry_price'))}, unrealized PnL: ${p['unrealized_pnl']:.2f})"
                for p in positions[:4]
            )
            contexts.append(ToolContext(name="open_positions", content=f"Current open positions: {pos_summary}"))
    except Exception as exc:
        logger.warning(f"Could not gather account context: {exc}")

    # 2. Forex & Crypto Market Data & Institutional Multi-Timeframe Confluence Context
    crypto_kws = ("crypto", "btc", "eth", "sol", "xrp", "doge", "ltc", "ada", "bnb", "bitcoin", "ethereum", "gold", "silver")
    all_kws = ("forex", "eur", "gbp", "jpy", "usd", "market", "price", "signal", "pair", "trade", "long", "short") + crypto_kws
    active_mtf_aligned: Optional[bool] = None
    if symbol or any(kw in message for kw in all_kws):
        target_sym = symbol or "BTC/USD"
        try:
            quote = get_forex_quote(target_sym)
            quote_source = quote.get("source") or "fallback/cached"
            contexts.append(
                ToolContext(
                    name="forex_market_quote",
                    content=(
                        f"Live Quote for {quote['symbol']} [Source: {quote_source}]: "
                        f"Bid: {quote['bid']}, Ask: {quote['ask']}, Mid: {quote['mid']}, "
                        f"Spread: {quote['spread_pips']}."
                    ),
                )
            )

            from .multi_timeframe import MultiTimeframeService
            from .economic_calendar import EconomicCalendarService
            from .session_filter import SessionFilterService

            mtf = MultiTimeframeService.analyze_top_down(target_sym)
            active_mtf_aligned = bool(mtf.get("is_aligned"))
            is_news_blocked, news_reason, news_event = EconomicCalendarService.is_news_blocked(target_sym)
            session_info = SessionFilterService.get_current_session_info()
            session_ok, session_block_reason = SessionFilterService.is_symbol_tradeable_in_session(target_sym, session_info)

            atr_text = mtf["m15"].get("atr_display") or f"{mtf['m15']['atr_pips']} pips"
            suggested_size_str = ""
            if mtf.get("suggested_side") and mtf.get("entry_price") and mtf.get("stop_loss"):
                dyn_size = RiskManager.calculate_position_size(
                    symbol=target_sym,
                    side=mtf["suggested_side"],
                    current_price=float(mtf["entry_price"]),
                    stop_loss=mtf["stop_loss"],
                )
                unit_lbl = "units"
                suggested_size_str = f", Suggested Risk-Sized Qty: {dyn_size} {unit_lbl}"

            plan_str = (
                f"Suggested Side: {mtf['suggested_side'].upper()}, Calculated Entry: {mtf['entry_price']}, "
                f"Stop-Loss: {mtf['stop_loss']}, Take-Profit: {mtf['take_profit']} (R:R {mtf['rr_ratio']}R){suggested_size_str}."
                if mtf.get("suggested_side") else
                f"Suggested Side: HOLD. Actionable Plan: STAND DOWN (No entry permitted due to {mtf['confluence_quality']} alignment)."
            )

            regime_name = mtf.get("regime", "unknown")
            m15_trigger = mtf.get("m15", {}).get("trigger_type", "none")
            contexts.append(
                ToolContext(
                    name="top_down_institutional_confluence",
                    content=(
                        f"Top-Down Multi-Timeframe Confluence for {target_sym} (Regime: {regime_name}): "
                        f"4H Macro Bias: {mtf['macro_bias_4h']} (RSI: {mtf['h4']['rsi']}, EMA200: {mtf['h4']['ema200']}). "
                        f"1H Structure: {mtf['h1']['direction'].upper()} (RSI: {mtf['h1']['rsi']}, MACD Hist: {mtf['h1'].get('macd_histogram', 0.0)}). "
                        f"15M Trigger: {mtf['m15']['direction'].upper()} [{m15_trigger}] (RSI: {mtf['m15']['rsi']}, ATR: {atr_text}). "
                        f"Alignment Status: {mtf['confluence_quality']} (Composite Score: {mtf['composite_score']}/100, Aligned: {mtf['is_aligned']}). "
                        f"Analysis Note: {mtf.get('rejection_reason') or 'Institutional multi-timeframe alignment confirmed'}. "
                        f"{plan_str}"
                    ),
                )
            )

            contexts.append(
                ToolContext(
                    name="economic_news_shield",
                    content=(
                        f"High-Impact News Shield: {'BLOCKED (High Risk)' if is_news_blocked else 'CLEAR (Safe to Trade)'}. "
                        f"Details: {news_reason}."
                    ),
                )
            )

            contexts.append(
                ToolContext(
                    name="session_liquidity_clock",
                    content=(
                        f"Global Trading Session: {session_info['primary_session']} "
                        f"(Active: {', '.join(session_info.get('active_sessions', []))}). "
                        f"Liquidity Rating: {session_info['liquidity_rating']}. "
                        f"Symbol Session Gate: {'OPEN' if session_ok else f'BLOCKED ({session_block_reason})'}. "
                        f"Session Note: {session_info.get('advice') or session_info.get('note', '')}. "
                        f"Rollover Spread Warning: {session_info['is_rollover']}."
                    ),
                )
            )

            # Timeframe-specific view: if the user explicitly asks about 1H or 15M
            # (or intraday), also compute the 1H-anchored intraday read so the
            # reply can contrast intraday vs full 4H-anchored swing system.
            wants_single_tf = any(
                k in message
                for k in (
                    "1h", "1 hour", "one hour", "15m", "15 min", "15-min", "m15",
                    "intraday", "hourly", "go short", "go long",
                )
            )
            if wants_single_tf:
                try:
                    intra = MultiTimeframeService.analyze_top_down(target_sym, mode="intraday")
                    contexts.append(
                        ToolContext(
                            name="requested_timeframe_view",
                            content=(
                                f"User asked about the lower-timeframe (1H/15M intraday) view for {target_sym}. "
                                f"Intraday 1H anchor: {intra.get('intraday_bias_1h')} "
                                f"(1H {intra['h1']['direction']}, RSI {intra['h1']['rsi']}). "
                                f"M15 trigger: {intra['m15']['direction']} (RSI {intra['m15']['rsi']}). "
                                f"Intraday alignment: {intra['confluence_quality']} "
                                f"(score {intra['composite_score']}/100, aligned={intra['is_aligned']}, "
                                f"side={intra['suggested_side']}). "
                                f"4H context (no veto in intraday mode): {intra.get('macro_bias_4h')}. "
                                f"{intra.get('h4_contra_warning') or ''} "
                                f"Full swing verdict for contrast: {mtf['confluence_quality']} "
                                f"(H4 {mtf['macro_bias_4h']}, regime={regime_name}, aligned={mtf['is_aligned']})."
                            ),
                        )
                    )
                except Exception as exc:
                    logger.warning(f"Intraday timeframe view failed: {exc}")

        except Exception as exc:
            contexts.append(ToolContext(name="market_status", content=f"Market analysis for {target_sym} unavailable: {exc}"))

    # Explicit model questions trigger a bounded research run over validated candles.
    # This is analysis only: it does not create an order or promote a strategy.
    model_question = any(
        keyword in message
        for keyword in ("model signal", "model analysis", "model prediction", "model forecast", "probability up", "probability down")
    )
    if model_question and not backtest_id:
        try:
            model_candles = get_candles(target_sym, timeframe, limit=500)
            model_result = run_backtest(
                {
                    "symbol": target_sym,
                    "timeframe": timeframe,
                    "agent": DEFAULT_AGENT.copy(),
                    "settings": {},
                },
                model_candles,
            )
            model_context = _model_analysis_context(target_sym, model_result.get("modelAnalysis"))
            if model_context:
                contexts.append(model_context)
        except Exception as exc:
            logger.warning("On-demand model analysis failed for %s %s: %s", target_sym, timeframe, exc)

    # Multi-pair watchlist opportunity scanner:
    # Triggers on explicit scan queries OR whenever the user asks for a possible trade / setup
    # without naming a specific symbol (or when the default chart pair is conflicted/unaligned).
    scan_kws = (
        "other pair", "which pair", "what can we trade", "what else", "any setup",
        "promising to trade", "any pair", "what crypto", "what forex", "any gold",
        "best pair", "best trade", "scan all", "scan pairs", "scan the market",
        "possible trade", "any trade", "find a trade", "find trade", "opportunity",
        "opportunities", "trade right now", "what to trade", "setup right now",
    )
    wants_scan = any(k in message for k in scan_kws) or (
        not msg_sym
        and active_mtf_aligned is False
        and any(k in message for k in ("execute", "trade", "setup", "entry", "signal", "15 min", "15m"))
    )
    if wants_scan:
        scan_mode = "intraday" if _wants_intraday_mode(message) else "swing"
        scanned = _scan_watchlist_opportunities(mode=scan_mode)
        tradeable_rows = [r for r in scanned if r["tradeable"]]
        # Also run swing scan when user asked intraday so both 4H-anchored and 1H-anchored setups are visible
        swing_bonus = []
        if scan_mode == "intraday":
            swing_bonus = [r for r in _scan_watchlist_opportunities(mode="swing") if r["tradeable"]]
        scan_results = []
        active_broker = OrderExecutionService.get_active_broker()
        unit_lbl = "units"
        for r in scanned:
            size_str = ""
            if r["tradeable"] and r.get("entry_price") and r.get("stop_loss") and r.get("suggested_side"):
                dyn_qty = RiskManager.calculate_position_size(
                    symbol=r["symbol"],
                    side=r["suggested_side"],
                    current_price=float(r["entry_price"]),
                    stop_loss=r["stop_loss"],
                )
                size_str = f", Size: {dyn_qty} {unit_lbl}"
            entry_str = f", Entry: {r['entry_price']}" if r.get("entry_price") else ""
            sl_str = f", SL: {r['stop_loss']}" if r.get("stop_loss") else ""
            tp_str = f", TP: {r['take_profit']}" if r.get("take_profit") else ""
            anchor_label = f"1H-Bias {r['intraday_bias_1h']}" if scan_mode == "intraday" and r.get("intraday_bias_1h") else f"4H {r['macro_bias_4h']} ({r['regime']})"
            scan_results.append(
                f"- {r['symbol']} [{r['status']} / {scan_mode.upper()}]: {anchor_label} | "
                f"4H {r['macro_bias_4h']} | 1H {(r['h1_direction'] or 'neutral').upper()} | "
                f"15M {(r['m15_direction'] or 'neutral').upper()} ({r['m15_trigger']}) | "
                f"Score: {r['score']}/100 | Side: {(r['suggested_side'] or 'HOLD').upper()}"
                f"{entry_str}{sl_str}{tp_str}{size_str}"
            )
        for r in swing_bonus:
            if not any(t["symbol"] == r["symbol"] for t in tradeable_rows):
                scan_results.insert(
                    0,
                    f"- {r['symbol']} [TRADEABLE / SWING 4H+1H+15M]: 4H {r['macro_bias_4h']} ({r['regime']}) | "
                    f"1H {(r['h1_direction'] or 'neutral').upper()} | 15M {(r['m15_direction'] or 'neutral').upper()} | "
                    f"Score: {r['score']}/100 | Side: {(r['suggested_side'] or 'HOLD').upper()}, "
                    f"Entry: {r['entry_price']}, SL: {r['stop_loss']}, TP: {r['take_profit']}"
                )
        all_tradeable = tradeable_rows + [r for r in swing_bonus if not any(t["symbol"] == r["symbol"] for t in tradeable_rows)]
        if scan_results:
            headline = (
                f"TOP TRADEABLE SETUP ({all_tradeable[0]['mode'].upper()}): {all_tradeable[0]['symbol']} {all_tradeable[0]['suggested_side'].upper()} "
                f"(Score {all_tradeable[0]['score']}/100, {len(all_tradeable)} of {len(scanned)} pairs aligned)."
                if all_tradeable
                else f"ZERO TRADEABLE SETUPS across all {len(scanned)} watched pairs right now ({scan_mode} mode)."
            )
            contexts.append(
                ToolContext(
                    name="market_scanner_overview",
                    content=(
                        f"Full Watchlist Opportunity Scan ({scan_mode.upper()} mode) — {headline}\n"
                        + "\n".join(scan_results)
                    ),
                )
            )

    # 3. Backtest Context
    if backtest_id:
        run = (
            BacktestRun.objects.filter(id=backtest_id, owner=user)
            .select_related("agent", "snapshot")
            .prefetch_related("trades")
            .first()
        )
        if run:
            backtest_payload = serialize_backtest(run)
            contexts.extend(_saved_backtest_contexts(backtest_payload))

            selected_trade_id = payload.get("tradeId")
            if selected_trade_id:
                selected_trade = run.trades.filter(id=selected_trade_id).first()
                if selected_trade:
                    paired_trade = (
                        run.trades.filter(executed_at__gte=selected_trade.executed_at)
                        .exclude(id=selected_trade.id)
                        .order_by("executed_at")
                        .first()
                    )
                    trade_side = selected_trade.type.upper()
                    trade_content = (
                        f"This {trade_side} happened here because {selected_trade.reason or 'the strategy generated an entry/exit signal at this point in the replay.'} "
                        f"Recorded fill: {selected_trade.quantity:g} units of {run.symbol} at {selected_trade.price:g} "
                        f"on {selected_trade.executed_at.isoformat()}."
                    )
                    replay_time = payload.get("replayTime")
                    playback_index = payload.get("playbackIndex")
                    if replay_time:
                        trade_content += f" Replay cursor: {replay_time}."
                    if playback_index is not None:
                        trade_content += f" Replay candle index: {playback_index}."
                    if paired_trade:
                        trade_content += (
                            f" paired trade: {paired_trade.type.upper()} at {paired_trade.price:g} "
                            f"on {paired_trade.executed_at.isoformat()}"
                        )
                        if paired_trade.profit is not None:
                            trade_content += f", recorded P&L {paired_trade.profit:+.2f}"
                        trade_content += "."
                    contexts.append(ToolContext(name="selected_backtest_trade", content=trade_content))

    return contexts


def _generate_reply(thread: ChatThread, user_message: str, contexts: list[ToolContext]) -> str:
    history_msgs = thread.messages.exclude(role="tool").order_by("-created_at")[:6]
    history = "\n".join(
        f"{message.role.upper()}: {message.content[:400]}"
        for message in reversed(list(history_msgs))
    )
    tool_context = "\n".join(
        f"{context.name}: {context.content}" for context in contexts
    ) or "No tool data needed."
    system_prompt = _system_prompt_for_contexts(contexts)
    gemini_unavailable = False

    if settings.GEMINI_API_KEY and genai is not None:
        try:
            client = genai.Client(api_key=settings.GEMINI_API_KEY)
            prompt = (
                f"{system_prompt}\n\n"
                f"Current UTC time: {timezone.now().isoformat()}\n"
                f"Recent conversation:\n{history}\n\n"
                f"Live Tool & Market Context:\n{tool_context}\n\n"
                f"User Request: {user_message}"
            )
            preferred_model = getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")
            candidate_models = [
                preferred_model,
                "gemini-2.5-flash",
                "gemini-2.0-flash",
                "gemini-3.5-flash",
                "gemini-3.8-flash",
                "gemini-3.7-flash",
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
            ]
            models_to_try = []
            for model_name in candidate_models:
                if model_name and model_name not in models_to_try:
                    models_to_try.append(model_name)

            for model_name in models_to_try:
                try:
                    response = client.models.generate_content(model=model_name, contents=prompt)
                    response_text = getattr(response, "text", None)
                    if response_text and response_text.strip():
                        logger.info("Generated TradeFlow AI reply using model: %s", model_name)
                        return response_text.strip()
                    gemini_unavailable = True
                except Exception as model_error:
                    gemini_unavailable = True
                    logger.warning("Gemini model %s failed: %s. Falling back.", model_name, model_error)
        except Exception as exc:
            gemini_unavailable = True
            logger.warning("Gemini client initialization failed; using research synthesis.", exc_info=exc)

    fallback = _fallback_reply(contexts, user_message)
    if gemini_unavailable:
        return (
            "Gemini is unavailable right now. This response is based on backend tool results.\n\n"
            + fallback
        )
    return fallback


def _fallback_reply(contexts: list[ToolContext], user_message: str) -> str:
    order_exec = next((context.content for context in contexts if context.name == "order_execution_result"), None)
    if order_exec:
        return f"### Order Execution Update\n\n{order_exec}"

    watch = next((context.content for context in contexts if context.name == "watch_tracker"), None)
    if watch:
        mtf_ctx = next((context.content for context in contexts if context.name == "top_down_institutional_confluence"), None)
        return (
            f"### Tracking On\n\n{watch}\n\n"
            f"Current state: {(mtf_ctx or 'waiting for alignment')[:400]}\n\n"
            "Keep this app open — the AI Signals feed polls every 10s and highlights the flip."
        )

    selected_trade = next((context.content for context in contexts if context.name == "selected_backtest_trade"), None)
    saved_summary = next((context.content for context in contexts if context.name == "saved_backtest_summary"), None)
    model_context = next((context.content for context in contexts if context.name == "model_analysis"), None)

    if selected_trade:
        return (
            "### Backtest Replay Explanation\n\n"
            + selected_trade
            + (f"\n\n{saved_summary}" if saved_summary else "")
        )

    if saved_summary:
        return (
            "### Saved Backtest Review\n\n"
            + saved_summary
            + (f"\n\n{model_context}" if model_context else "")
            + "\n\nThis is historical research, not a live trade instruction. Review out-of-sample performance and execution assumptions before promoting the strategy."
        )

    if model_context:
        return (
            "### Model Signal Review\n\n"
            + model_context
            + "\n\nTreat this as a research signal, not a verified trading edge. No order placed."
        )

    market_status = next((context.content for context in contexts if context.name == "market_status"), None)
    quote_ctx = next((context.content for context in contexts if context.name == "forex_market_quote"), None)
    mtf_ctx = next((context.content for context in contexts if context.name == "top_down_institutional_confluence"), None)
    scan_ctx = next((context.content for context in contexts if context.name == "market_scanner_overview"), None)
    if market_status and not quote_ctx and not mtf_ctx and not scan_ctx:
        return (
            "### Market Data Unavailable\n\n"
            "Real market data is currently unavailable. I will not substitute synthetic prices for a trade assessment. "
            "No actionable signal can be verified and no order was placed. This response uses backend tool results only."
        )

    news_ctx = next((context.content for context in contexts if context.name == "economic_news_shield"), None)
    session_ctx = next((context.content for context in contexts if context.name == "session_liquidity_clock"), None)
    broker_ctx = next((context.content for context in contexts if context.name == "active_broker_and_account"), None)

    if scan_ctx:
        return (
            f"### Watchlist Opportunity Scan\n\n"
            f"{scan_ctx}\n\n"
            f"**Guardrails:** {(news_ctx or 'News Shield Clear')[:160]} | "
            f"{(session_ctx or 'Standard session')[:160]}"
        )

    if mtf_ctx:
        tf_ctx = next((context.content for context in contexts if context.name == "requested_timeframe_view"), None)
        tf_line = f"\n\n**Asked timeframe:** {tf_ctx[:400]}" if tf_ctx else ""
        return (
            f"### TradeFlow Verdict\n\n"
            f"{mtf_ctx[:500]}"
            f"{tf_line}\n\n"
            f"**Guardrails:** {(news_ctx or 'News Shield Clear')[:160]} | "
            f"{(session_ctx or 'Standard session')[:160]}\n\n"
            f"Reply **'execute trade'** to route to {broker_ctx or 'the configured broker'}."
        )

    if broker_ctx:
        return f"### Account & Risk Overview\n\n{broker_ctx}"
    return "I analyzed your request against available backend data and risk rules. No order was placed."


def _system_prompt_for_contexts(contexts: list[ToolContext]) -> str:
    return (
        "You are TradeFlow AI, an institutional-grade algorithmic trading copilot connected directly to "
        "MetaTrader 5 (Exness Demo Account) and Alpaca Paper Trading. "
        "You operate with the precision, rigor, and discipline of an elite institutional portfolio manager.\n\n"
        "CAPABILITIES & BROKER ROUTING:\n"
        "1. Spot Forex (EUR/USD, GBP/USD, USD/JPY, etc.) and 24/7 Crypto (BTC/USD, ETH/USD, XRP/USD, LTC/USD, SOL/USD, etc.) are routed directly to MetaTrader 5 (Exness) supporting 0.01 micro-lot sizing and ultra-tight spreads.\n"
        "2. US Equities are routed to Alpaca Paper Trading.\n"
        "3. You can AUTOMATICALLY EXECUTE trades directly when instructed by the user in the chat interface (e.g., 'buy 0.01 lot EUR/USD', 'buy 0.01 ETH/USD', 'execute trade', 'close BTC/USD').\n"
        "4. You CAN set tracking watches. If a `watch_tracker` context is present, a watch was just created/removed in the backend — confirm it explicitly, state the pair + condition (M15 into full TRADEABLE False->True flip, checked every 15 min on M15 close, alert in AI Signals feed). Never say you cannot set timers.\n\n"
        "INSTITUTIONAL ANALYSIS FRAMEWORK:\n"
        "When analyzing any currency or crypto pair for a potential trade:\n"
        "- Synthesize ONCE in professional Markdown. Do NOT repeat the tool blocks verbatim — "
        "the UI already shows raw tool data separately. State each number only once.\n"
        "- Present 4 concise sections (keep the whole reply under ~240 words unless the user asks for detail):\n"
        "  1. **Market Snapshot & Session**: Quote source (live MT5 vs fallback), Bid/Ask, Spread, session — one line.\n"
        "  2. **Top-Down Confluence (4H -> 1H -> 15M)**: Always report ALL THREE timeframes (4H bias + regime, 1H structure + RSI, 15M trigger type + RSI) and whether aligned or why blocked.\n"
        "  3. **Institutional Guardrails**: News Shield + rollover + session gate — one line.\n"
        "  4. **Actionable Trading Plan**: YES or NO verdict with exact side/entry/SL/TP/dynamic risk-sized qty only if YES.\n"
        "- If a `market_scanner_overview` context is present, ALWAYS summarize the full watchlist scan: lead with the top TRADEABLE pair(s) (side, entry, SL, TP, risk-sized qty), or explicitly confirm that 0 of N watched pairs are aligned right now and briefly note the closest WATCH/PENDING pair.\n"
        "- If a `requested_timeframe_view` context is present, the user asked about a lower timeframe (1H or 15M). "
        "Lead with that timeframe's signal (e.g. '15M/1H intraday view is LONG'), then contrast with the full 4H-anchored swing gate "
        "(e.g. 'but the swing system stands down because 4H is bearish/ranging'). Never repeat the identical "
        "WAITING paragraph twice — explain what would flip the setup.\n"
        "- Vary your phrasing across turns; do not reuse the previous reply's sentences.\n"
        "- Conclude with a clear instruction on how to execute: e.g. 'To execute this trade immediately on your Exness MT5 demo account, simply type: **\"execute trade\"** or **\"buy 0.01 ETH/USD\"**.'\n\n"
        "If an order execution was just performed (see order_execution_result context):\n"
        "- Announce the successful trade execution clearly with Ticket Number, Broker (Exness MT5), Fill Price, SL, and TP.\n"
        "- Confirm that position protection and risk guardrails are active.\n"
        "EXECUTION HONESTY (hard rule, never break):\n"
        "- NEVER output <execute_trade>, <order>, or any XML/tag execution syntax. Those tags place nothing.\n"
        "- A real order exists ONLY when an `order_execution_result` context with a ticket/order_id is present. "
        "Quote that ticket. If it is absent, state plainly 'No order placed' and why — never 'submitted', "
        "'awaiting broker confirmation', or 'will notify you'.\n"
        "- A bare 'proceed / yes / confirm' is handled server-side as a real confirmation; do not narrate a second placement.\n"
        "Always be concise, authoritative, and focused on capital preservation."
    )




def _model_analysis_context(symbol: str, model_analysis: Optional[dict[str, Any]]) -> Optional[ToolContext]:
    if not isinstance(model_analysis, dict) or model_analysis.get("available") is False:
        return None

    signal = model_analysis.get("signal") or {}
    performance = model_analysis.get("performance") or {}
    explanation = model_analysis.get("explanation") or {}
    action = str(signal.get("action", "hold")).upper()
    details = [f"action {action}"]
    probability_up = signal.get("probabilityUpPct")
    confidence = signal.get("confidencePct")
    accuracy = performance.get("testAccuracyPct")
    if probability_up is not None:
        details.append(f"probability up {float(probability_up):.2f}%")
    if confidence is not None:
        details.append(f"confidence {float(confidence):.2f}%")
    if accuracy is not None:
        details.append(f"out-of-sample test accuracy {float(accuracy):.2f}%")

    content = f"Model analysis for {symbol}: " + "; ".join(details) + ". It is a short-horizon forecast. "
    if explanation.get("summary"):
        content += f" {explanation['summary']}"
    return ToolContext(name="model_analysis", content=content)


def _saved_backtest_contexts(backtest: dict[str, Any]) -> list[ToolContext]:
    metrics = backtest.get("metrics") or {}
    symbol = backtest.get("symbol", "unknown symbol")
    timeframe = backtest.get("timeframe", "unknown timeframe")
    total_return = float(metrics.get("totalReturnPct", 0.0) or 0.0)
    sharpe = float(metrics.get("sharpeRatio", 0.0) or 0.0)
    drawdown = float(metrics.get("maxDrawdownPct", 0.0) or 0.0)
    win_rate = float(metrics.get("winRate", 0.0) or 0.0)
    trade_count = int(metrics.get("totalTrades", 0) or 0)

    content = (
        f"Saved backtest for {symbol} ({timeframe}): "
        f"Return: {total_return:.2f}%, Sharpe: {sharpe:.2f}, "
        f"Drawdown: {drawdown:.2f}%, Win Rate: {win_rate:.2f}%, "
        f"Total Trades: {trade_count}."
    )
    benchmark = metrics.get("benchmarkReturnPct")
    excess = metrics.get("excessReturnPct")
    if benchmark is not None:
        content += f" Buy-and-hold benchmark return: {float(benchmark):.2f}%."
    if excess is not None:
        excess_value = float(excess)
        if excess_value < 0:
            content += f" The strategy lagged by {abs(excess_value):.2f} percentage points versus the benchmark."
        elif excess_value > 0:
            content += f" The strategy outperformed the benchmark by {excess_value:.2f} percentage points."
        else:
            content += " The strategy matched the benchmark."

    walk_forward = backtest.get("walkForward") or {}
    if walk_forward.get("available"):
        content += (
            f" Walk-forward verdict: {walk_forward.get('verdict', 'unknown')}; "
            f"benchmark beat rate {float(walk_forward.get('benchmarkBeatRatePct', 0.0) or 0.0):.2f}%."
        )

    contexts = [ToolContext(name="saved_backtest_summary", content=content)]
    model_context = _model_analysis_context(symbol, backtest.get("modelAnalysis"))
    if model_context:
        contexts.append(model_context)
    return contexts
