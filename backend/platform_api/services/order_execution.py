import logging
import math
from datetime import timedelta
from typing import Any, Optional

from django.conf import settings
from django.utils import timezone

from platform_api.models import Agent, TradeLog
from .alpaca_client import AlpacaAPIError, get_alpaca_client
from .market_data import SYNTHETIC_SOURCE, candle_data_source, format_display_symbol, get_candles, latest_price, normalize_symbol
from .risk_manager import RiskManager
from .approval import approved, fingerprint
from .lifecycle import positive, transition, reconcile_entry, reconcile_exit
from uuid import uuid4

logger = logging.getLogger(__name__)


class OrderExecutionService:
    """
    Coordinates order placement, modifications, position liquidation,
    risk management verification, and trade audit logging.
    """

    @classmethod
    def get_active_broker(cls) -> str:
        from platform_api.models import RiskRule
        import os
        rule = RiskRule.objects.filter(key="primary_broker").first()
        if rule and rule.value:
            if isinstance(rule.value, dict) and "value" in rule.value:
                return str(rule.value["value"]).lower()
            return str(rule.value).lower()
        return os.getenv("BROKER_PRIMARY", "alpaca").lower()

    @classmethod
    def set_active_broker(cls, broker: str) -> str:
        from platform_api.models import RiskRule
        broker_clean = broker.lower().strip()
        if broker_clean not in ("alpaca", "mt5"):
            broker_clean = "alpaca"
        rule, _ = RiskRule.objects.get_or_create(key="primary_broker")
        rule.value = {"value": broker_clean}
        rule.save()
        return broker_clean

    @classmethod
    def get_account_overview(cls) -> dict[str, Any]:
        """
        Fetches active broker metrics (Alpaca or MT5 Exness Demo/Cent).
        """
        active_broker = cls.get_active_broker()

        if active_broker == "mt5":
            from .mt5_client import get_mt5_client
            mt5_client = get_mt5_client()
            overview = mt5_client.get_account_overview()
            overview["active_broker"] = "mt5"
            return overview

        # Default: Alpaca
        client = get_alpaca_client()
        acc = client.get_account()
        mode = client.mode

        return {
            "broker": "alpaca",
            "active_broker": "alpaca",
            "brokerName": f"Alpaca {mode.capitalize()} Trading",
            "mode": mode,
            "account_id": acc.get("id"),
            "status": acc.get("status"),
            "currency": acc.get("currency", "USD"),
            "equity": float(acc.get("equity", 0.0)),
            "cash": float(acc.get("cash", 0.0)),
            "buying_power": float(acc.get("buying_power", 0.0)),
            "portfolio_value": float(acc.get("portfolio_value", 0.0)),
            "pattern_day_trader": acc.get("pattern_day_trader", False),
            "trading_blocked": acc.get("trading_blocked", False),
            "transfers_blocked": acc.get("transfers_blocked", False),
            "shorting_enabled": acc.get("shorting_enabled", True),
        }

    @classmethod
    def get_open_positions(cls) -> list[dict[str, Any]]:
        """
        Fetches all active open positions from the active broker, formatted with live P&L.
        """
        active_broker = cls.get_active_broker()
        if active_broker == "mt5":
            from .mt5_client import get_mt5_client
            return get_mt5_client().get_open_positions()

        client = get_alpaca_client()
        raw_positions = client.get_positions()
        formatted = []

        for p in raw_positions:
            sym = p.get("symbol", "")
            qty = float(p.get("qty", 0.0))
            avg_entry = float(p.get("avg_entry_price", 0.0))
            current_px = float(p.get("current_price", avg_entry))
            unrealized_pl = float(p.get("unrealized_pl", 0.0))
            unrealized_plpc = float(p.get("unrealized_plpc", 0.0)) * 100.0
            side = p.get("side", "long")

            formatted.append(
                {
                    "symbol": format_display_symbol(sym),
                    "raw_symbol": sym,
                    "qty": qty,
                    "side": side,
                    "avg_entry_price": avg_entry,
                    "current_price": current_px,
                    "market_value": float(p.get("market_value", 0.0)),
                    "cost_basis": float(p.get("cost_basis", 0.0)),
                    "unrealized_pnl": unrealized_pl,
                    "unrealized_pnl_pct": round(unrealized_plpc, 2),
                    "change_today": float(p.get("change_today", 0.0)),
                }
            )

        return formatted

    @classmethod
    def execute_order(
        cls,
        symbol: str,
        side: str,  # "buy" | "sell"
        qty: float,
        order_type: str = "market",  # "market" | "limit"
        limit_price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        agent: Optional[Agent] = None,
        ai_reasoning: str = "",
        origin: str = "manual",
        quantity_unit: str = "units",
        intent_key: Optional[str] = None,
        signal_id: Optional[str] = None,
        edge_review: Optional[dict] = None,
        execution_audit: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Executes a real order after validating through RiskManager.
        AI/auto paths must pass signal_id so TradeLog links to AISignal.
        """
        from platform_api.models import AISignal, AppSetting
        from .entry_edge import TRIAL
        from .trend_breakout import STRATEGY_VERSION
        norm_sym = normalize_symbol(symbol)
        disp_sym = format_display_symbol(symbol)
        broker = cls.get_active_broker()
        if (normalize_symbol(disp_sym) != norm_sym or origin not in ("manual", "chat", "scanner", "agent") or side not in ("buy", "sell")
                or not positive(qty) or not positive(stop_loss) or not positive(take_profit)
                or quantity_unit not in ("units", "lots") or order_type not in ("market", "limit")
                or (order_type == "limit" and (not positive(limit_price) or broker == "mt5"))
                or (order_type == "market" and limit_price is not None)):
            return {"success": False, "error": "Invalid order, units or missing protection"}
        requested_qty = qty = float(qty)
        strategy_version = f"manual/{origin}"
        if origin in ("scanner", "agent") or signal_id or edge_review is not None:
            signal = AISignal.objects.filter(pk=signal_id, agent=agent, acted_on=False).first() if signal_id else None
            if (not signal or normalize_symbol(signal.symbol) != norm_sym
                    or signal.direction != ("long" if side == "buy" else "short")):
                return {"success": False, "error": "Missing matching research signal"}
            strategy_version = TRIAL if edge_review is not None else f"trend-breakout-v1/{STRATEGY_VERSION}"
            params = {"strategies": agent.strategies, "risk": agent.risk_tolerance,
                      "holding": agent.holding_behavior, "origin": origin, "broker": broker,
                      "mode": signal.indicators.get("mode", "swing"),
                      "profile": AppSetting.objects.filter(key="active_strategy_profile").values_list("value", flat=True).first()}
            if not approved(strategy_version, norm_sym, signal.timeframe, params):
                return {"success": False, "error": "No independent approval for this strategy configuration"}
            intent_key = str(signal_id)
        if edge_review is not None and broker != "mt5":
            return {"success": False, "error": "Trial requires MT5."}
        if broker == "mt5":
            from .mt5_client import get_mt5_client, normalise_mt5_volume, mt5_intent_comment, economic_contract_size
            mt5_client = get_mt5_client()
            try:
                sizing_account = mt5_client.get_account_overview()
                info = mt5_client.instrument(disp_sym)
                contract = economic_contract_size(info, sizing_account)
                if quantity_unit == "lots":
                    qty *= contract
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
        elif quantity_unit != "units":
            return {"success": False, "error": "This broker requires base units"}

        # A demo price must never be allowed to route an order. This applies to
        # manual, AI-assisted, and autonomous paths alike.
        try:
            market_candles = get_candles(norm_sym, timeframe="1m", limit=2)
        except ValueError as exc:
            return {"success": False, "error": f"Order rejected: {exc}"}
        if candle_data_source(market_candles) in {SYNTHETIC_SOURCE, "unknown", "mixed"}:
            return {
                "success": False,
                "error": "Order rejected: current market data is synthetic demo data, not a broker/provider quote.",
            }
        # Use live broker bid/ask quote for risk & R:R evaluation so stale 1m candle
        # closes never cause phantom R:R mismatches against MT5 fill prices.
        curr_price = limit_price
        if curr_price is None:
            try:
                from .market_data import get_forex_quote
                live_q = get_forex_quote(disp_sym)
                live_px = live_q.get("ask") if side.lower() == "buy" else live_q.get("bid")
                if live_px and float(live_px) > 0:
                    curr_price = float(live_px)
            except Exception:
                curr_price = None
        if not positive(curr_price):
            return {"success": False, "error": "No valid quote for independent risk review"}

        # 1b. Journal snapshot (best-effort, never blocks the order).
        journal = cls._journal_snapshot(disp_sym)

        # 1. Risk Evaluation (AI is narrator/watchdog: it can never bypass this).
        assessment = RiskManager.assess_order(
            symbol=disp_sym,
            side=side,
            qty=qty,
            current_price=curr_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )
        if not assessment["approved"]:
            logger.warning(f"Order rejected by RiskManager: {assessment['reason']}")
            return {
                "success": False,
                "error": assessment["reason"],
                "risk_assessment": assessment,
            }
        allowed = positive(assessment.get("suggested_qty"))
        if not allowed or allowed > qty or broker != cls.get_active_broker():
            return {"success": False, "error": "Invalid risk approval or broker changed"}
        qty = allowed
        if broker == "mt5":
            mt5_overview = mt5_client.get_account_overview()
            if any(sizing_account.get(k) != mt5_overview.get(k)
                   for k in ("accountNumber", "server", "currency", "mode")):
                return {"success": False, "error": "MT5 account changed during sizing"}
            if mt5_overview.get("mode") not in ("demo", "live"):
                return {"success": False, "error": "Unknown MT5 account mode"}
            mt5_mode = "mt5_live" if mt5_overview.get("mode") == "live" else "mt5_demo"
            if not mt5_overview.get("accountNumber") or mt5_overview.get("currency") not in ("USD", "USC"):
                return {"success": False, "error": "Unverified account or unsupported currency"}
            risk_rules = RiskManager.get_all_rules()
            try:
                vol = normalise_mt5_volume(qty / contract, info)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            if edge_review is not None:
                import os
                from .entry_edge import TRIAL, allows_entry
                account = mt5_client.get_account_overview()
                if (account.get("mode") != "live" or account.get("currency") != "USC"
                        or not allows_entry(os.getenv("TRADEFLOW_EDGE_POLICY"), "swing",
                                            norm_sym, edge_review, timezone.now())):
                    return {"success": False, "error": "Cent account or entry window not verified."}
                strategy_version = TRIAL
        else:
            client = get_alpaca_client()
        key = fingerprint([origin, intent_key or str(uuid4())])[:40]
        audit = {**(execution_audit or {}), "origin": origin, "requested": requested_qty,
                 "quantity_unit": quantity_unit, "approved_units": qty, "risk_assessment": assessment,
                 "signal_id": signal_id, "reference_price": curr_price}
        if signal_id:
            audit.update(approval_hash=fingerprint([strategy_version, norm_sym, signal.timeframe, params]),
                         timeframe=signal.timeframe)
        if broker == "mt5":
            audit.update(contract_size=contract, nominal_contract_size=info.trade_contract_size, account=mt5_overview.get("accountNumber"),
                         server=mt5_overview.get("server"),
                         broker_comment=mt5_intent_comment(key),
                         broker_symbol=info.name, lots=vol)
        if TradeLog.objects.filter(status__in=["intent", "submitting", "uncertain", "unprotected", "partial", "closing", "accepted", "submitted"]).exists():
            return {"success": False, "error": "Reconcile outstanding orders before opening exposure"}
        trade_log, created = TradeLog.objects.get_or_create(intent_key=key, defaults=dict(
            agent=agent, symbol=disp_sym, side=side, qty=0, status="intent",
            initial_stop_loss=stop_loss, stop_loss=stop_loss, take_profit=take_profit,
            mode=mt5_mode if broker == "mt5" else client.mode, strategy_version=strategy_version,
            ai_reasoning=ai_reasoning or assessment.get("reason", ""), execution_audit=audit,
            regime=journal.get("regime", ""), votes=journal.get("votes", {}),
            session=journal.get("session", ""), news_state=journal.get("news_state", ""),
            spread_pips=journal.get("spread_pips")))
        if not created:
            return {"success": False, "error": "Duplicate intent", "trade_log_id": str(trade_log.pk)}
        transition(trade_log, "submitting")
        if broker == "mt5":
            mt5_res = mt5_client.execute_order(
                contract_size=info.trade_contract_size, account_number=mt5_overview.get("accountNumber"),
                expected_mode=mt5_overview["mode"], expected_server=mt5_overview.get("server"),
                symbol=disp_sym,
                side=side,
                volume=vol,
                stop_loss=stop_loss,
                take_profit=take_profit,
                comment=mt5_intent_comment(key),
                max_risk_pct=min(float(risk_rules.get("max_risk_pct", 2.0)), assessment["max_risk_pct"]),
                require_stop_loss=bool(risk_rules.get("require_stop_loss", True)),
                min_rr_ratio=float(risk_rules.get("min_rr_ratio", 0.0)),
            )
            if not mt5_res.get("success"):
                transition(trade_log, "uncertain" if mt5_res.get("uncertain") else "rejected",
                           reason=mt5_res.get("error"))
                return {
                    "success": False,
                    "broker": f"MetaTrader 5 ({mt5_overview.get('brokerName', 'Exness')})",
                    "error": mt5_res.get("error", "MT5 execution failed"),
                    "risk_assessment": assessment,
                    "risk_audit": mt5_res.get("risk_audit"),
                }
            ticket = mt5_res.get("ticket")
            fill_price = positive(mt5_res.get("entry_price"))
            if not ticket or not fill_price or not positive(mt5_res.get("volume")):
                transition(trade_log, "uncertain")
                return {"success": False, "error": "Unverified fill. Reconcile with MT5."}
            vol = mt5_res["volume"]
            logged_qty = vol * contract
            protection_audit = mt5_res.get("protection_audit") or {}
            emergency_close = protection_audit.get("emergency_close") or {}
            trade_log.execution_audit.update(broker_risk=mt5_res.get("risk_audit"), broker_protection=protection_audit,
                broker_symbol=mt5_res.get("symbol"), broker_volume=vol, broker_ticket=ticket,
                broker_result=mt5_res.get("broker_result"), partial=mt5_res.get("partial", False))
            trade_log.alpaca_order_id = f"MT5-{ticket}"
            trade_log.qty, trade_log.entry_price = logged_qty, fill_price
            transition(trade_log, "closed" if emergency_close.get("success") else
                       ("open" if mt5_res.get("protection_verified") else "unprotected"),
                       partial=mt5_res.get("partial", False), units=logged_qty, price=fill_price)
            if emergency_close.get("success"):
                trade_log.exit_price = emergency_close.get("closed_price")
                trade_log.realized_pnl = emergency_close.get("profit")
                trade_log.fee_paid = emergency_close.get("fee_paid")
                trade_log.pnl_source = emergency_close.get("pnl_source", "protection_failure_close")
                trade_log.exit_reason = "protection_fail"
                trade_log.closed_at = timezone.now()
                trade_log.save(update_fields=["exit_price", "realized_pnl", "fee_paid", "pnl_source", "exit_reason", "closed_at", "updated_at"])
            cls._link_signal(signal_id, trade_log)
            return {
                "success": True,
                "broker": f"MetaTrader 5 ({mt5_overview.get('brokerName', 'Exness')})",
                "order_id": f"MT5-{ticket}",
                "ticket": ticket,
                "volume": vol,
                "trade_log_id": str(trade_log.id),
                "symbol": disp_sym,
                "side": side,
                "qty": logged_qty,
                "entry_price": fill_price,
                "status": "closed_after_protection_failure" if emergency_close.get("success") else (("partially_filled" if mt5_res.get("partial") else "filled") if mt5_res.get("protection_verified") else "filled_protection_unverified"),
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "protection_verified": bool(mt5_res.get("protection_verified")),
                "warning": mt5_res.get("warning"),
                "emergency_close": emergency_close or None,
                "risk_audit": mt5_res.get("risk_audit"),
                "risk_assessment": assessment,
                "mt5_response": mt5_res,
            }

        try:
            response = client.place_order(symbol=disp_sym, qty=qty, side=side, order_type=order_type,
                time_in_force="gtc", limit_price=limit_price, stop_loss_price=stop_loss,
                take_profit_price=take_profit, client_order_id=key)
            trade_log = reconcile_entry(trade_log.pk, response)
            if trade_log.qty:
                trade_log = reconcile_entry(trade_log.pk, client.bracket_snapshot(response["id"]))
        except (AlpacaAPIError, ValueError, KeyError) as exc:
            trade_log.refresh_from_db()
            transition(trade_log, "uncertain", reason=str(exc))
            return {"success": False, "error": f"Broker error, refusing unprotected fallback: {exc}"}
        cls._link_signal(signal_id, trade_log)
        return {"success": trade_log.status in ("accepted", "submitted", "open"),
                "error": None if trade_log.status in ("accepted", "submitted", "open") else
                    f"Order {trade_log.status}. Check broker fills and protection before retrying.",
                "stop_loss": stop_loss, "take_profit": take_profit,
                "order_id": trade_log.alpaca_order_id, "trade_log_id": str(trade_log.pk),
                "symbol": disp_sym, "side": side, "qty": trade_log.qty,
                "status": trade_log.status, "entry_price": trade_log.entry_price,
                "protection_verified": trade_log.execution_audit.get("protection_verified"),
                "risk_assessment": assessment}

    @classmethod
    def _journal_snapshot(cls, disp_sym: str) -> dict:
        """Best-effort regime/votes/session/news/spread at fill time. Never raises."""
        snap: dict = {"regime": "", "votes": {}, "session": "", "news_state": "", "spread_pips": None}
        try:
            from .economic_calendar import EconomicCalendarService
            from .market_data import get_forex_quote
            from .multi_timeframe import MultiTimeframeService
            from .session_filter import SessionFilterService

            mtf = MultiTimeframeService.analyze_top_down(disp_sym)
            snap["regime"] = mtf.get("macro_bias_4h", "")
            snap["votes"] = {
                "quality": mtf.get("confluence_quality"),
                "score": mtf.get("composite_score"),
                "side": mtf.get("suggested_side"),
                "h1": mtf.get("h1", {}).get("direction"),
                "m15": mtf.get("m15", {}).get("direction"),
            }
            blocked, _, _ = EconomicCalendarService.is_news_blocked(disp_sym)
            snap["news_state"] = "BLOCKED" if blocked else "CLEAR"
            snap["session"] = SessionFilterService.get_current_session_info().get("primary_session", "")
            snap["spread_pips"] = get_forex_quote(disp_sym).get("spread_pips")
        except Exception as exc:
            logger.warning("Journal snapshot failed for %s: %s", disp_sym, exc)
        return snap

    @staticmethod
    def _journal_close_time(trade, result):
        # Compare clocks for this ticket only. Broker epochs can encode server wall time.
        closed = result.get("closed_at")
        opened = result.get("broker_entry_at")
        if opened and closed:
            skew = (opened - trade.created_at).total_seconds()
            offset = round(skew / 900) * 900
            if abs(offset) <= 14 * 3600 and abs(skew - offset) <= 120:
                closed -= timedelta(seconds=offset)
        now = timezone.now()
        if not closed or not trade.created_at <= closed <= now:
            logger.warning("Invalid broker close time for %s, using reconciliation time", trade.id)
            return now
        return closed

    @classmethod
    def _excursion_for_trade(cls, trade) -> dict:
        """Observed extremes in initial risk units, including entry and exit fills."""
        try:
            entry = trade.entry_price
            ref_sl = trade.initial_stop_loss
            if not entry or not ref_sl or entry == ref_sl:
                return {}
            direction = 1 if trade.side.lower() in ("buy", "long") else -1
            risk = abs(entry - ref_sl)
            moves = [0.0]
            if trade.exit_price:
                moves.append(direction * (trade.exit_price - entry) / risk)
            if trade.mode.startswith("mt5"):
                # Guardian samples use the broker's executable position price.
                # Never mix server-clock hourly bars with UTC journal timestamps.
                moves.extend([trade.mfe_r or 0.0, trade.mae_r or 0.0])
            else:
                from django.utils.dateparse import parse_datetime
                from .market_data import get_candles

                end = trade.closed_at or timezone.now()
                candles = get_candles(normalize_symbol(trade.symbol), timeframe="1h", limit=500)
                for candle in candles:
                    start = parse_datetime(candle.get("time", ""))
                    if start and timezone.is_aware(start) and trade.created_at <= start and start + timedelta(hours=1) <= end:
                        moves.extend(direction * (float(candle[k]) - entry) / risk for k in ("high", "low"))
            if len(moves) == 1:
                return {}
            return {"mfe_r": round(max(moves), 4), "mae_r": round(min(moves), 4)}
        except Exception as exc:
            logger.warning("Excursion calc failed for trade %s: %s", getattr(trade, "id", "?"), exc)
            return {}

    @classmethod
    def review_trade(cls, trade_id: str, followed_plan=None, lesson_tag: str = "", human_note: str = "") -> dict:
        from platform_api.models import LESSON_TAG_CHOICES

        allowed = {c[0] for c in LESSON_TAG_CHOICES}
        trade = TradeLog.objects.filter(id=trade_id).first()
        if not trade:
            return {"success": False, "error": "Trade not found."}
        if lesson_tag and lesson_tag not in allowed:
            return {"success": False, "error": f"Invalid lesson_tag. Allowed: {sorted(allowed)}"}
        if followed_plan is not None:
            trade.followed_plan = bool(followed_plan)
        if lesson_tag:
            trade.lesson_tag = lesson_tag
        if human_note:
            trade.human_note = human_note[:140]
        trade.save()
        return {"success": True, "id": str(trade.id)}

    @classmethod
    def _link_signal(cls, signal_id: Optional[str], trade_log) -> None:
        if not signal_id:
            return
        try:
            from platform_api.models import AISignal

            sig = AISignal.objects.filter(id=signal_id).first()
            if sig:
                # Keep the decision that generated the order, even if a later
                # snapshot has changed or defaulted to a different timeframe.
                info = sig.indicators or {}
                if info.get("source") == "scan_markets" and "composite_score" in info:
                    trade_log.votes = {
                        "mode": info.get("mode"), "side": trade_log.side,
                        "quality": info.get("confluence_quality"), "score": info["composite_score"],
                        **{k: info.get(k) for k in ("h1", "m15", "trigger", "rsi", "entry_review")},
                    }
                    trade_log.regime = info.get("macro_bias_4h") or trade_log.regime
                    trade_log.save(update_fields=["votes", "regime"])
                sig.acted_on = True
                sig.trade_log = trade_log
                sig.save(update_fields=["acted_on", "trade_log", "updated_at"])
        except Exception as exc:
            logger.warning("Could not link signal %s to trade %s: %s", signal_id, trade_log.id, exc)

    @classmethod
    def close_position(cls, symbol: str, qty: Optional[float] = None, exit_reason: str = "manual") -> dict[str, Any]:
        """
        Close one identifiable position. Do not cancel protective legs on a failed close.
        """
        disp_sym = format_display_symbol(symbol)
        clean_sym = normalize_symbol(symbol)

        if cls.get_active_broker() == "mt5":
            from .mt5_client import get_mt5_client
            mt5_client = get_mt5_client()
            overview = mt5_client.get_account_overview()
            positions = mt5_client.get_open_positions()
            target_ticket = None
            if str(symbol).startswith("MT5-"):
                target_ticket = int(str(symbol).replace("MT5-", ""))
            elif str(symbol).isdigit():
                target_ticket = int(symbol)
            else:
                matches = [p for p in positions if normalize_symbol(p["symbol"]) == clean_sym]
                if len(matches) == 1:
                    target_ticket = matches[0]["ticket"]
            if qty is not None:
                return {"success": False, "error": "MT5 quantity closes require broker reconciliation"}
            if target_ticket:
                identity = (overview.get("accountNumber"), overview.get("server"), overview.get("mode"))
                if not all(identity) or identity[2] not in ("demo", "live"):
                    return {"success": False, "error": "Unverified MT5 account"}
                row = TradeLog.objects.filter(alpaca_order_id=f"MT5-{target_ticket}").first()
                if row:
                    audit = row.execution_audit
                    if (audit.get("account") != identity[0] or audit.get("server", identity[1]) != identity[1]
                            or row.mode != f"mt5_{identity[2]}"):
                        return {"success": False, "error": "MT5 account mismatch"}
                    if row.status not in ("open", "unprotected", "closing"):
                        return {"success": False, "error": "Reconcile MT5 ticket before closing"}
                    if row.status == "closing":
                        return {"success": False, "error": "Close already requested"}
                    if not TradeLog.objects.filter(pk=row.pk, status=row.status).update(status="closing"):
                        return {"success": False, "error": "Close already requested"}
                    transition(row, "closing", ticket=target_ticket)
                close_res = mt5_client.close_position(target_ticket, expected_identity=identity)
                if row and not close_res.get("success"):
                    transition(row, "closing", details=close_res)
                if not close_res.get("success"):
                    return close_res
                if row:
                    t = row
                    t.status = "closed"
                    t.exit_price = close_res.get("closed_price")
                    t.realized_pnl = close_res.get("profit")
                    t.fee_paid = close_res.get("fee_paid")
                    t.pnl_source = close_res.get("pnl_source", "unknown")
                    t.exit_reason = exit_reason
                    t.closed_at = timezone.now()
                    exc = cls._excursion_for_trade(t)
                    if exc:
                        t.mfe_r = exc.get("mfe_r")
                        t.mae_r = exc.get("mae_r")
                    t.save()
                return {**close_res, "status": "closed", "closed_at_price": close_res.get("closed_price")}
            return {"success": False, "error": f"No open MT5 position found for {symbol}"}

        client = get_alpaca_client()

        rows = list(TradeLog.objects.filter(mode=client.mode, symbol=disp_sym, status="open")[:2])
        if len(rows) != 1 or not rows[0].entry_price:
            return {"success": False, "error": "A single verified position is required"}
        row = rows[0]
        if qty is not None and (not positive(qty) or qty > row.qty):
            return {"success": False, "error": "Invalid close quantity"}
        try:
            position = client.get_position(clean_sym)
            if (abs(float(position["qty"])) != row.qty
                    or position["side"] != ("long" if row.side == "buy" else "short")):
                return {"success": False, "error": "Position mismatch"}
            if not TradeLog.objects.filter(pk=row.pk, status="open").update(status="closing"):
                return {"success": False, "error": "Close already requested"}
            row.execution_audit.update(close_units=row.qty, target_units=qty or row.qty,
                                       prior_pnl=row.realized_pnl or 0, closed_units=0, close_id=None)
            row.exit_reason = exit_reason
            transition(row, "closing")
            response = client.close_position(clean_sym, qty=qty or row.qty)
            row.execution_audit["close_id"] = response.get("id")
            row.save(update_fields=["execution_audit"])
            row = reconcile_exit(row.pk, response)
            return {"success": row.status in ("closed", "closing"), "status": row.status,
                    "closed_at_price": row.exit_price, "details": response,
                    "error": "Verify remaining position at broker" if row.status == "unprotected" else None}
        except AlpacaAPIError as exc:
            return {"success": False, "error": str(exc)}

    @classmethod
    def cancel_order(cls, order_id: str) -> dict[str, Any]:
        """
        Cancels a pending order in Alpaca.
        """
        client = get_alpaca_client()
        try:
            row = TradeLog.objects.filter(alpaca_order_id=order_id, mode=client.mode,
                status__in=["accepted", "submitted", "partial"]).first()
            if not row:
                return {"success": False, "error": "No pending entry for this broker"}
            resp = client.cancel_order(order_id)
            reconcile_entry(row.pk, client.bracket_snapshot(order_id))
            return {"success": True, "order_id": order_id, "details": resp}
        except AlpacaAPIError as exc:
            return {"success": False, "error": str(exc)}

    @classmethod
    def get_trade_logs(cls, limit: int = 50) -> list[dict[str, Any]]:
        """
        Retrieves internal trade audit history.
        """
        logs = TradeLog.objects.all().order_by("-created_at")[:limit]
        return [
            {
                "id": str(t.id),
                "alpaca_order_id": t.alpaca_order_id,
                "agent_id": str(t.agent.id) if t.agent else None,
                "agent_name": t.agent.name if t.agent else "Manual/Direct",
                "symbol": t.symbol,
                "side": t.side,
                "qty": t.qty,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price,
                "initial_stop_loss": t.initial_stop_loss,
                "stop_loss": t.stop_loss,
                "take_profit": t.take_profit,
                "realized_pnl": t.realized_pnl,
                "pnl_source": t.pnl_source,
                "closed_at": t.closed_at.isoformat() if t.closed_at else None,
                "status": t.status,
                "ai_reasoning": t.ai_reasoning,
                "mode": t.mode,
                "created_at": t.created_at.isoformat(),
                "strategy_version": t.strategy_version,
                "regime": t.regime,
                "votes": t.votes,
                "session": t.session,
                "news_state": t.news_state,
                "spread_pips": t.spread_pips,
                "fee_paid": t.fee_paid,
                "mfe_r": t.mfe_r,
                "mae_r": t.mae_r,
                "exit_reason": t.exit_reason,
                "followed_plan": t.followed_plan,
                "lesson_tag": t.lesson_tag,
                "human_note": t.human_note,
                "execution_audit": t.execution_audit,
            }
            for t in logs
        ]

    @classmethod
    def sync_closed_mt5_trade_logs(cls, *, client=None, scoped_rows=None) -> dict[str, Any]:
        """Reconcile MT5 SL/TP/manual closes that happened outside the app."""
        from datetime import timedelta
        from . import mt5_client as mt5_adapter
        from .mt5_client import MT5_AVAILABLE, get_mt5_client

        if client is None:
            client = get_mt5_client()
        if not MT5_AVAILABLE or not client.is_connected():
            return {"connected": False, "synced": 0}

        before = client.get_account_overview()
        positions = mt5_adapter.mt5.positions_get()
        if positions is None:
            # Attempt a single forced IPC reconnect if terminal restarted
            if client.connect(force=True).get("success"):
                positions = mt5_adapter.mt5.positions_get()
        if positions is None:
            return {"connected": False, "synced": 0, "complete": False}

        overview = client.get_account_overview()
        active_mt5_mode = (
            "mt5_live"
            if overview.get("mode") == "live"
            else ("mt5_demo" if overview.get("mode") == "demo" else None)
        )

        if active_mt5_mode is None or any(
                before.get(k) != overview.get(k) for k in ("mode", "accountNumber", "server", "currency")):
            return {"connected": False, "synced": 0, "complete": False}

        open_tickets = {
            int(position_id): position
            for position in positions
            for position_id in (getattr(position, "ticket", None), getattr(position, "identifier", None))
            if position_id is not None
        }
        synced = 0
        archived_orphans = 0
        stale_cutoff = timezone.now() - timedelta(hours=24)

        rows = scoped_rows if scoped_rows is not None else TradeLog.objects.all()
        for trade in rows.filter(mode__in=("mt5_demo", "mt5_live"),
                                              status__in=["open", "closing", "unprotected", "submitting", "uncertain"]):
            audit = trade.execution_audit
            if audit.get("server") and overview.get("server") != audit["server"]:
                continue
            if audit.get("account") and overview.get("accountNumber") != audit["account"]:
                continue
            if trade.intent_key and not trade.alpaca_order_id and trade.mode == active_mt5_mode:
                # Older clients sent up to 31 characters. Preserve their exact match.
                comment = audit.get("broker_comment") or trade.intent_key[:31]
                matches = [p for p in positions if getattr(p, "comment", "") == comment
                           and p.symbol == audit.get("broker_symbol") and getattr(p, "magic", 0) == 100200]
                if len(matches) != 1:
                    continue
                pos = matches[0]
                trade.alpaca_order_id = f"MT5-{pos.ticket}"
                trade.qty = pos.volume * audit["contract_size"]
                trade.entry_price = pos.price_open
                audit.update(broker_ticket=pos.ticket, broker_volume=pos.volume)
                # A recovered fill still needs independent stop risk verification.
                transition(trade, "unprotected", recovered=True)
                continue
            try:
                ticket = int((trade.alpaca_order_id or "").removeprefix("MT5-"))
            except (TypeError, ValueError):
                ticket = None

            if ticket is not None and ticket in open_tickets and (active_mt5_mode is None or trade.mode == active_mt5_mode):
                # A split exit leaves the ticket open. Preserve entry volume for history.
                pos = open_tickets[ticket]
                volume = positive(getattr(pos, "volume", None))
                contract = positive(audit.get("contract_size"))
                if (trade.mode == active_mt5_mode and audit.get("account")
                        and audit.get("broker_symbol") == getattr(pos, "symbol", None)
                        and audit.get("broker_symbol") and volume and contract
                        and 0 < volume * contract < trade.qty - 1e-10):
                    audit["remaining_volume"] = volume
                    # Don't overwrite a concurrent close or a newer reduction.
                    TradeLog.objects.filter(pk=trade.pk, status=trade.status, qty=trade.qty).update(
                        qty=volume * contract, execution_audit=audit)
                continue

            result = client.get_closed_position_summary(ticket) if (
                ticket is not None and (active_mt5_mode is None or trade.mode == active_mt5_mode)
            ) else None
            if result:
                trade.status = "closed"
                trade.exit_price = result["closed_price"]
                trade.realized_pnl = result["profit"]
                trade.fee_paid = result["fee_paid"]
                trade.pnl_source = result["pnl_source"]
                trade.exit_reason = result["exit_reason"]
                trade.closed_at = cls._journal_close_time(trade, result)
                exc = cls._excursion_for_trade(trade)
                if exc:
                    trade.mfe_r = exc.get("mfe_r")
                    trade.mae_r = exc.get("mae_r")
                trade.save()
                synced += 1
                continue

            # Archive cross-account-mode or >24h-old orphaned rows that are confirmed absent
            # from open MT5 positions and unavailable in current account deal history.
            is_cross_mode_orphan = active_mt5_mode is not None and trade.mode != active_mt5_mode and trade.created_at < stale_cutoff
            is_stale_missing_ticket = active_mt5_mode is not None and trade.mode == active_mt5_mode and trade.created_at < stale_cutoff
            if is_cross_mode_orphan or is_stale_missing_ticket:
                trade.status = "uncertain"
                trade.pnl_source = "unverified_orphan"
                trade.exit_reason = trade.exit_reason or "broker-close"
                trade.closed_at = None
                if not trade.human_note:
                    trade.human_note = "Archived stale MT5 ticket absent from open positions and current account history."[:140]
                trade.save()
                archived_orphans += 1

        return {"connected": True, "synced": synced, "archived_orphans": archived_orphans, "complete": True}
