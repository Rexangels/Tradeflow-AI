import logging
from typing import Any, Optional

from django.conf import settings
from django.utils import timezone

from platform_api.models import Agent, TradeLog
from .alpaca_client import AlpacaAPIError, get_alpaca_client
from .market_data import format_display_symbol, latest_price, normalize_symbol

logger = logging.getLogger(__name__)


class TradeMonitorService:
    """
    Monitors and manages open positions with automated protections:
    - Trailing stop-loss orders (Alpaca native trailing_stop)
    - Break-even protection (moves stop to entry + spread-covered pip buffer)
    - Take-profit limit orders
    - Partial profit taking (25%, 50%)
    - AI-assisted risk diagnosis & dynamic trailing adjustments
    """

    @classmethod
    def compute_breakeven_stop(
        cls,
        symbol: str,
        side: str,
        avg_entry: float,
        decimals: int,
        is_crypto: bool = False,
        is_jpy: bool = False,
    ) -> float:
        """
        Computes a spread-aware breakeven stop-loss (entry +/- [live_spread + 1.0 pip])
        instead of a hardcoded 0.05% of price (which pushed GBP/USD BE 6.4 pips deep and
        GBP/JPY BE 10.4 pips deep, prematurely choking +1.7R winners).
        """
        is_long = side.lower() in ("buy", "long")
        if is_crypto:
            return round(avg_entry * (1.0008 if is_long else 0.9992), decimals)

        pip_size = 0.01 if is_jpy else 0.0001
        spread_pips = 1.2
        try:
            from .market_data import get_forex_quote

            q = get_forex_quote(format_display_symbol(symbol))
            raw_sp = q.get("spread_pips")
            if raw_sp is not None and float(raw_sp) > 0:
                spread_pips = min(4.0, max(0.5, float(raw_sp)))
        except Exception:
            pass

        buffer = (spread_pips + 1.0) * pip_size
        return round((avg_entry + buffer) if is_long else (avg_entry - buffer), decimals)

    @classmethod
    def get_position_details(cls, symbol: str) -> dict[str, Any]:
        """
        Retrieves full position metrics, active Alpaca protective orders,
        breakeven benchmarks, and trailing stop recommendations.
        """
        clean_sym = normalize_symbol(symbol)
        disp_sym = format_display_symbol(symbol)
        clean_key = clean_sym.replace("/", "").replace("m", "").replace("c", "").upper()

        # 1. Check MetaTrader 5 Gateway first
        from .order_execution import OrderExecutionService
        active_broker = OrderExecutionService.get_active_broker()
        try:
            from .mt5_client import get_mt5_client
            mt5_client = get_mt5_client()
            mt5_positions = mt5_client.get_open_positions()
            matching_mt5 = None
            for p in mt5_positions:
                p_sym_clean = normalize_symbol(p.get("symbol", "")).replace("/", "").replace("m", "").replace("c", "").upper()
                p_raw_clean = p.get("raw_symbol", "").replace("/", "").replace("m", "").replace("c", "").upper()
                if clean_key in (p_sym_clean, p_raw_clean) or symbol == p.get("symbol") or str(p.get("ticket")) == str(symbol):
                    matching_mt5 = p
                    break

            if matching_mt5:
                qty = float(matching_mt5.get("qty", 0.01))
                side = matching_mt5.get("side", "buy").lower()
                avg_entry = float(matching_mt5.get("avg_entry_price", matching_mt5.get("entry_price", 0.0)))
                current_px = float(matching_mt5.get("current_price", avg_entry))
                market_val = float(matching_mt5.get("market_value", qty * current_px))
                unrealized_pl = float(matching_mt5.get("unrealized_pnl", 0.0))
                unrealized_plpc = float(matching_mt5.get("unrealized_pnl_pct", 0.0))
                sl = matching_mt5.get("stop_loss")
                tp = matching_mt5.get("take_profit")
                ticket = matching_mt5.get("ticket")

                is_crypto = any(c in clean_key for c in ("BTC", "ETH", "SOL", "XRP", "LTC", "DOGE", "ADA", "BNB")) or current_px > 500
                is_jpy = "JPY" in clean_key
                decimals = 2 if (is_crypto and current_px >= 10.0) else (4 if is_crypto else (3 if is_jpy else 5))

                breakeven_price = cls.compute_breakeven_stop(
                    disp_sym, side, avg_entry, decimals, is_crypto=is_crypto, is_jpy=is_jpy
                )
                is_protected = bool(sl)

                trailing_presets = {
                    "conservative_3pct": {
                        "pct": 3.0,
                        "stop_price": round(current_px * 0.97 if side in ("buy", "long") else current_px * 1.03, decimals),
                        "guaranteed_pnl": round(((current_px * 0.97) - avg_entry) * qty if side in ("buy", "long") else (avg_entry - (current_px * 1.03)) * qty, 2),
                    },
                    "balanced_5pct": {
                        "pct": 5.0,
                        "stop_price": round(current_px * 0.95 if side in ("buy", "long") else current_px * 1.05, decimals),
                        "guaranteed_pnl": round(((current_px * 0.95) - avg_entry) * qty if side in ("buy", "long") else (avg_entry - (current_px * 1.05)) * qty, 2),
                    },
                    "swing_8pct": {
                        "pct": 8.0,
                        "stop_price": round(current_px * 0.92 if side in ("buy", "long") else current_px * 1.08, decimals),
                        "guaranteed_pnl": round(((current_px * 0.92) - avg_entry) * qty if side in ("buy", "long") else (avg_entry - (current_px * 1.08)) * qty, 2),
                    },
                }

                risk_alert = None
                if not is_protected and unrealized_plpc > 10.0:
                    risk_alert = (
                        f"HIGH RISK: Position is up {unrealized_plpc:.1f}% (+${unrealized_pl:,.2f}) with NO STOP LOSS. "
                        f"A sudden market drawdown could erase your profits. Lock in break-even or activate a trailing stop."
                    )
                elif not is_protected:
                    risk_alert = "CAUTION: No stop-loss order is currently active for this position."

                return {
                    "success": True,
                    "broker": "mt5",
                    "broker_name": "MetaTrader 5 (Exness Demo)",
                    "ticket": ticket,
                    "symbol": matching_mt5.get("symbol", disp_sym),
                    "display_symbol": disp_sym,
                    "asset_class": "crypto" if is_crypto else "forex",
                    "side": side,
                    "qty": qty,
                    "avg_entry_price": avg_entry,
                    "current_price": current_px,
                    "market_value": market_val,
                    "unrealized_pnl": unrealized_pl,
                    "unrealized_pnl_pct": round(unrealized_plpc, 2),
                    "breakeven_price": breakeven_price,
                    "is_protected": is_protected,
                    "risk_alert": risk_alert,
                    "active_protection": {
                        "trailing_stop": None,
                        "stop_loss": {"id": str(ticket), "stop_price": sl, "qty": qty} if sl else None,
                        "take_profit": {"id": str(ticket), "limit_price": tp, "qty": qty} if tp else None,
                    },
                    "trailing_presets": trailing_presets,
                }
        except Exception as exc:
            logger.warning(f"Could not check MT5 positions for {symbol}: {exc}")

        # 2. Fallback to Alpaca
        client = get_alpaca_client()

        # Fetch live position from Alpaca
        try:
            pos = client.get_position(clean_sym)
        except AlpacaAPIError:
            try:
                pos = client.get_position(disp_sym)
            except AlpacaAPIError as exc:
                return {"success": False, "error": f"Position not found: {exc}"}

        qty = float(pos.get("qty", 0.0))
        side = pos.get("side", "long").lower()
        avg_entry = float(pos.get("avg_entry_price", 0.0))
        current_px = float(pos.get("current_price", avg_entry))
        market_val = float(pos.get("market_value", 0.0))
        unrealized_pl = float(pos.get("unrealized_pl", 0.0))
        unrealized_plpc = float(pos.get("unrealized_plpc", 0.0)) * 100.0
        asset_class = pos.get("asset_class", "us_equity")

        # Fetch active open orders for this symbol
        open_orders = client.get_orders(symbols=pos.get("symbol"), status="open")
        active_trailing_stop = None
        active_stop_loss = None
        active_take_profit = None

        for o in open_orders:
            o_type = o.get("type")
            if o_type == "trailing_stop":
                active_trailing_stop = {
                    "id": o.get("id"),
                    "trail_percent": float(o.get("trail_percent") or 0.0),
                    "trail_price": float(o.get("trail_price") or 0.0),
                    "stop_price": float(o.get("stop_price") or 0.0),
                    "hwm": float(o.get("hwm") or current_px),
                    "qty": float(o.get("qty") or qty),
                }
            elif o_type in ("stop", "stop_limit"):
                active_stop_loss = {
                    "id": o.get("id"),
                    "stop_price": float(o.get("stop_price") or 0.0),
                    "qty": float(o.get("qty") or qty),
                }
            elif o_type == "limit":
                active_take_profit = {
                    "id": o.get("id"),
                    "limit_price": float(o.get("limit_price") or 0.0),
                    "qty": float(o.get("qty") or qty),
                }

        is_protected = bool(active_trailing_stop or active_stop_loss)

        # Calculate dynamic protection levels
        breakeven_price = round(avg_entry * (1.001 if side == "long" else 0.999), 2)
        
        # Trailing stop options based on current price
        trailing_presets = {
            "conservative_3pct": {
                "pct": 3.0,
                "stop_price": round(current_px * 0.97 if side == "long" else current_px * 1.03, 2),
                "guaranteed_pnl": round(((current_px * 0.97) - avg_entry) * qty if side == "long" else (avg_entry - (current_px * 1.03)) * qty, 2),
            },
            "balanced_5pct": {
                "pct": 5.0,
                "stop_price": round(current_px * 0.95 if side == "long" else current_px * 1.05, 2),
                "guaranteed_pnl": round(((current_px * 0.95) - avg_entry) * qty if side == "long" else (avg_entry - (current_px * 1.05)) * qty, 2),
            },
            "swing_8pct": {
                "pct": 8.0,
                "stop_price": round(current_px * 0.92 if side == "long" else current_px * 1.08, 2),
                "guaranteed_pnl": round(((current_px * 0.92) - avg_entry) * qty if side == "long" else (avg_entry - (current_px * 1.08)) * qty, 2),
            },
        }

        # Danger assessment: if in high profit without protection
        risk_alert = None
        if not is_protected and unrealized_plpc > 10.0:
            risk_alert = (
                f"HIGH RISK: Position is up {unrealized_plpc:.1f}% (+${unrealized_pl:,.2f}) with NO STOP LOSS. "
                f"A sudden market drawdown could erase your profits. Lock in break-even or activate a trailing stop."
            )
        elif not is_protected:
            risk_alert = "CAUTION: No stop-loss order is currently active for this position."

        return {
            "success": True,
            "broker": "alpaca",
            "broker_name": "Alpaca Paper Trading",
            "symbol": pos.get("symbol"),
            "display_symbol": disp_sym,
            "asset_class": asset_class,
            "side": side,
            "qty": qty,
            "avg_entry_price": avg_entry,
            "current_price": current_px,
            "market_value": market_val,
            "unrealized_pnl": unrealized_pl,
            "unrealized_pnl_pct": round(unrealized_plpc, 2),
            "breakeven_price": breakeven_price,
            "is_protected": is_protected,
            "risk_alert": risk_alert,
            "active_protection": {
                "trailing_stop": active_trailing_stop,
                "stop_loss": active_stop_loss,
                "take_profit": active_take_profit,
            },
            "trailing_presets": trailing_presets,
        }

    @classmethod
    def apply_protection(
        cls,
        symbol: str,
        protect_type: str,  # "trailing_stop" | "stop_loss" | "breakeven" | "bracket"
        trail_percent: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        *,
        mt5_ticket: Optional[int] = None,
    ) -> dict[str, Any]:
        """
        Cancels any existing stop/trailing orders on the position and applies the new protection.
        """
        clean_sym = normalize_symbol(symbol)
        disp_sym = format_display_symbol(symbol)
        clean_key = clean_sym.replace("/", "").replace("m", "").replace("c", "").upper()

        # Check MT5 Gateway first
        try:
            from .mt5_client import get_mt5_client
            mt5_client = get_mt5_client()
            mt5_positions = mt5_client.get_open_positions()
            matching_mt5 = None
            for p in mt5_positions:
                if mt5_ticket is not None and str(p.get("ticket")) != str(mt5_ticket):
                    continue
                p_sym_clean = normalize_symbol(p.get("symbol", "")).replace("/", "").replace("m", "").replace("c", "").upper()
                p_raw_clean = p.get("raw_symbol", "").replace("/", "").replace("m", "").replace("c", "").upper()
                if clean_key in (p_sym_clean, p_raw_clean) or symbol == p.get("symbol") or str(p.get("ticket")) == str(symbol):
                    matching_mt5 = p
                    break

            if matching_mt5:
                ticket = matching_mt5["ticket"]
                side = matching_mt5.get("side", "buy").lower()
                avg_entry = float(matching_mt5.get("avg_entry_price", matching_mt5.get("entry_price", 0.0)))
                current_px = float(matching_mt5.get("current_price", avg_entry))
                is_crypto = any(c in clean_key for c in ("BTC", "ETH", "SOL", "XRP", "LTC")) or current_px > 500
                is_jpy = "JPY" in clean_key
                decimals = 2 if (is_crypto and current_px >= 10.0) else (4 if is_crypto else (3 if is_jpy else 5))

                new_sl = None
                new_tp = take_profit or matching_mt5.get("take_profit")

                existing_sl = matching_mt5.get("stop_loss")
                if protect_type == "trailing_stop":
                    pct = trail_percent or 5.0
                    if side in ("buy", "long"):
                        candidate = round(current_px * (1.0 - (pct / 100.0)), decimals)
                        # Monotonic ratchet: never widen an existing tighter stop-loss
                        new_sl = max(candidate, float(existing_sl)) if existing_sl else candidate
                    else:
                        candidate = round(current_px * (1.0 + (pct / 100.0)), decimals)
                        new_sl = min(candidate, float(existing_sl)) if existing_sl else candidate
                elif protect_type == "breakeven":
                    candidate = cls.compute_breakeven_stop(
                        disp_sym, side, avg_entry, decimals, is_crypto=is_crypto, is_jpy=is_jpy
                    )
                    if side in ("buy", "long"):
                        new_sl = max(candidate, float(existing_sl)) if existing_sl else candidate
                    else:
                        new_sl = min(candidate, float(existing_sl)) if existing_sl else candidate
                elif protect_type in ("stop_loss", "bracket") or stop_loss:
                    new_sl = stop_loss

                if mt5_ticket is not None and new_sl is not None:
                    new_sl = round(new_sl, decimals)
                    if existing_sl and (new_sl <= existing_sl if side in ("buy", "long") else new_sl >= existing_sl):
                        return {"success": False, "error": "Existing stop is already as protective"}
                res = mt5_client.update_protection(
                    ticket=ticket,
                    stop_loss=new_sl or matching_mt5.get("stop_loss", 0.0),
                    take_profit=new_tp,
                )
                if res.get("success"):
                    return {
                        "success": True,
                        "broker": "mt5",
                        "symbol": disp_sym,
                        "protection_type": protect_type,
                        "placed_orders": [{"type": protect_type, "stop_price": new_sl, "limit_price": new_tp, "id": str(ticket)}],
                        "cancelled_orders": [],
                        "message": f"Protection ({protect_type}) active on MetaTrader 5 (Ticket #{ticket}, SL: {new_sl}).",
                    }
                else:
                    return {"success": False, "error": res.get("error", "MT5 protection update failed")}
        except Exception as exc:
            logger.warning(f"Could not apply MT5 protection for {symbol}: {exc}")
            if mt5_ticket is not None:
                return {"success": False, "error": str(exc)}
        if mt5_ticket is not None:
            return {"success": False, "error": "MT5 ticket no longer open for this symbol"}

        client = get_alpaca_client()

        # 1. Look up position to determine size and side
        try:
            pos = client.get_position(clean_sym)
        except AlpacaAPIError:
            try:
                pos = client.get_position(disp_sym)
            except AlpacaAPIError:
                return {"success": False, "error": f"Position '{symbol}' not found on active brokers."}

        qty = float(pos.get("qty", 0.0))
        side = pos.get("side", "long").lower()
        avg_entry = float(pos.get("avg_entry_price", 0.0))
        current_px = float(pos.get("current_price", avg_entry))
        alpaca_sym = pos.get("symbol")

        # Opposite side to exit the position
        exit_side = "sell" if side == "long" else "buy"

        # 2. Cancel ALL existing conflicting open orders for this symbol to free up position quantity
        existing_orders = client.get_orders(symbols=alpaca_sym, status="open")
        cancelled_orders = []
        for o in existing_orders:
            try:
                client.cancel_order(o["id"])
                cancelled_orders.append(o["id"])
            except Exception as exc:
                logger.warning(f"Could not cancel order {o['id']}: {exc}")

        placed_orders = []

        try:
            # 3. Apply requested protection
            if protect_type == "trailing_stop":
                pct = trail_percent or 5.0
                order_res = client._request(
                    "POST",
                    "/v2/orders",
                    data={
                        "symbol": alpaca_sym,
                        "qty": str(qty),
                        "side": exit_side,
                        "type": "trailing_stop",
                        "trail_percent": str(pct),
                        "time_in_force": "gtc",
                    },
                )
                placed_orders.append({"type": "trailing_stop", "trail_percent": pct, "id": order_res.get("id")})

            elif protect_type == "breakeven":
                # Set stop price slightly beyond entry to cover fees/spread
                be_price = round(avg_entry * (1.002 if side == "long" else 0.998), 2)
                order_res = client._request(
                    "POST",
                    "/v2/orders",
                    data={
                        "symbol": alpaca_sym,
                        "qty": str(qty),
                        "side": exit_side,
                        "type": "stop",
                        "stop_price": str(be_price),
                        "time_in_force": "gtc",
                    },
                )
                placed_orders.append({"type": "stop_loss", "stop_price": be_price, "id": order_res.get("id")})

            elif (protect_type == "bracket" or (stop_loss and take_profit)):
                # Use Alpaca OCO (One-Cancels-Other) so position quantity is shared
                sl_val = round(stop_loss, 2) if stop_loss else round(avg_entry, 2)
                tp_val = round(take_profit, 2) if take_profit else round(current_px * 1.10, 2)
                order_res = client._request(
                    "POST",
                    "/v2/orders",
                    data={
                        "symbol": alpaca_sym,
                        "qty": str(qty),
                        "side": exit_side,
                        "type": "limit",
                        "limit_price": str(tp_val),
                        "time_in_force": "gtc",
                        "order_class": "oco",
                        "take_profit": {"limit_price": str(tp_val)},
                        "stop_loss": {"stop_price": str(sl_val)},
                    },
                )
                placed_orders.append({"type": "oco_bracket", "stop_price": sl_val, "limit_price": tp_val, "id": order_res.get("id")})

            elif protect_type == "stop_loss" or stop_loss:
                sl_val = round(stop_loss, 2) if stop_loss else round(avg_entry, 2)
                order_res = client._request(
                    "POST",
                    "/v2/orders",
                    data={
                        "symbol": alpaca_sym,
                        "qty": str(qty),
                        "side": exit_side,
                        "type": "stop",
                        "stop_price": str(sl_val),
                        "time_in_force": "gtc",
                    },
                )
                placed_orders.append({"type": "stop_loss", "stop_price": sl_val, "id": order_res.get("id")})

            elif take_profit:
                tp_val = round(take_profit, 2)
                order_res = client._request(
                    "POST",
                    "/v2/orders",
                    data={
                        "symbol": alpaca_sym,
                        "qty": str(qty),
                        "side": exit_side,
                        "type": "limit",
                        "limit_price": str(tp_val),
                        "time_in_force": "gtc",
                    },
                )
                placed_orders.append({"type": "take_profit", "limit_price": tp_val, "id": order_res.get("id")})

            return {
                "success": True,
                "symbol": alpaca_sym,
                "protection_type": protect_type,
                "placed_orders": placed_orders,
                "cancelled_orders": cancelled_orders,
                "message": f"Protection successfully applied to {alpaca_sym}.",
            }
        except AlpacaAPIError as exc:
            logger.error(f"Alpaca protection error: {exc}")
            return {
                "success": False,
                "error": str(exc),
                "symbol": alpaca_sym,
                "placed_orders": placed_orders,
                "cancelled_orders": cancelled_orders,
            }

    @classmethod
    def close_partial(cls, symbol: str, percentage: Optional[float] = None, qty: Optional[float] = None) -> dict[str, Any]:
        """
        Closes a fraction of the open position (e.g. 25%, 50%) to bank profit.
        """
        clean_sym = normalize_symbol(symbol)
        disp_sym = format_display_symbol(symbol)
        clean_key = clean_sym.replace("/", "").replace("m", "").replace("c", "").upper()

        # 1. Check MT5 Gateway first
        try:
            from .mt5_client import get_mt5_client
            mt5_client = get_mt5_client()
            mt5_positions = mt5_client.get_open_positions()
            matching_mt5 = None
            for p in mt5_positions:
                p_sym_clean = normalize_symbol(p.get("symbol", "")).replace("/", "").replace("m", "").replace("c", "").upper()
                p_raw_clean = p.get("raw_symbol", "").replace("/", "").replace("m", "").replace("c", "").upper()
                if clean_key in (p_sym_clean, p_raw_clean) or symbol == p.get("symbol") or str(p.get("ticket")) == str(symbol):
                    matching_mt5 = p
                    break

            if matching_mt5:
                ticket = matching_mt5["ticket"]
                res = mt5_client.close_position(ticket)
                if res.get("success"):
                    return {
                        "success": True,
                        "broker": "mt5",
                        "symbol": disp_sym,
                        "closed_qty": matching_mt5.get("qty", 0.01),
                        "remaining_qty": 0.0,
                        "details": res,
                    }
                return {"success": False, "error": res.get("error", "MT5 close failed")}
        except Exception as exc:
            logger.warning(f"Could not close MT5 position for {symbol}: {exc}")

        client = get_alpaca_client()

        try:
            pos = client.get_position(clean_sym)
        except AlpacaAPIError:
            try:
                pos = client.get_position(disp_sym)
            except AlpacaAPIError:
                return {"success": False, "error": f"Position '{symbol}' not found on active brokers."}

        total_qty = float(pos.get("qty", 0.0))
        target_qty = qty
        if percentage and not target_qty:
            target_qty = round(total_qty * (percentage / 100.0), 2)

        if not target_qty or target_qty <= 0 or target_qty > total_qty:
            return {"success": False, "error": f"Invalid partial quantity: {target_qty} of total {total_qty}"}

        # Use alpaca close_position with qty
        try:
            res = client.close_position(pos.get("symbol"), qty=target_qty)
            return {
                "success": True,
                "symbol": pos.get("symbol"),
                "closed_qty": target_qty,
                "remaining_qty": round(total_qty - target_qty, 2),
                "details": res,
            }
        except AlpacaAPIError as exc:
            return {"success": False, "error": str(exc)}

    @classmethod
    def get_ai_advice(cls, symbol: str) -> dict[str, Any]:
        """
        Generates tactical advice using Gemini AI to evaluate position risk,
        momentum, and optimal trailing stop settings.
        """
        details = cls.get_position_details(symbol)
        if not details.get("success"):
            return details

        # Try to call Gemini
        advice_text = ""
        suggested_trail_pct = 5.0
        suggested_stop_loss = details["trailing_presets"]["balanced_5pct"]["stop_price"]
        suggested_take_profit = round(details["current_price"] * 1.10, 2)

        try:
            from google import genai
            if settings.GEMINI_API_KEY:
                client = genai.Client(api_key=settings.GEMINI_API_KEY)
                prompt = (
                    f"You are the TradeFlow AI Guardian. Provide actionable trade management advice for an active open position.\n\n"
                    f"Position Details:\n"
                    f"- Symbol: {details['symbol']} ({details['asset_class']})\n"
                    f"- Side: {details['side'].upper()}\n"
                    f"- Size: {details['qty']} units\n"
                    f"- Entry Price: ${details['avg_entry_price']:,.2f}\n"
                    f"- Current Market Price: ${details['current_price']:,.2f}\n"
                    f"- Market Value: ${details['market_value']:,.2f}\n"
                    f"- Unrealized P&L: +${details['unrealized_pnl']:,.2f} (+{details['unrealized_pnl_pct']:.2f}%)\n"
                    f"- Active Protection: {'YES' if details['is_protected'] else 'NONE - AT RISK'}\n\n"
                    f"Task:\n"
                    f"1. Give a 2-sentence assessment of the current profit situation and risk of giveback.\n"
                    f"2. Explain why moving to Break-Even or activating a Trailing Stop protects capital without capping upside.\n"
                    f"3. Provide exact recommended actions: (A) Suggested Trailing Stop % (e.g., 5%), (B) Suggested Stop Loss Price, (C) Suggested Take-Profit Target."
                )
                response = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
                if getattr(response, "text", None):
                    advice_text = response.text
        except Exception as exc:
            logger.warning(f"AI advice generation error: {exc}")

        if not advice_text:
            advice_text = (
                f"Your position in {details['symbol']} is currently up +{details['unrealized_pnl_pct']}%, representing +${details['unrealized_pnl']:,.2f} in unrealized profit. "
                f"Because no protective order is attached, an abrupt market reversal could jeopardize these gains.\n\n"
                f"Recommendation:\n"
                f"1. Immediately activate an AI Trailing Stop at 5.0% (around ${suggested_stop_loss:,.2f}). This locks in over ${details['trailing_presets']['balanced_5pct']['guaranteed_pnl']:,.2f} in minimum profit while letting you participate in further upside.\n"
                f"2. Consider taking 25% or 50% partial profit off the table to reduce overall portfolio exposure."
            )

        return {
            "success": True,
            "symbol": details["symbol"],
            "details": details,
            "ai_advice": advice_text,
            "suggested_trail_percent": suggested_trail_pct,
            "suggested_stop_loss": suggested_stop_loss,
            "suggested_take_profit": suggested_take_profit,
            "breakeven_price": details["breakeven_price"],
        }

    @classmethod
    def auto_manage_open_positions(cls, breakeven_trigger_r: Optional[float] = None) -> dict[str, Any]:
        """
        Automated in-flight position guardian:
        Checks all open positions and promotes Stop-Loss to Zero-Risk Spread-Covered Breakeven
        once unrealized favorable excursion reaches the unified `breakeven_trigger_r` (default 1.25R).
        """
        from .order_execution import OrderExecutionService
        from .risk_manager import RiskManager

        try:
            positions = OrderExecutionService.get_open_positions()
        except Exception as exc:
            logger.warning("auto_manage_open_positions could not fetch positions: %s", exc)
            return {"checked": 0, "promoted_to_breakeven": [], "error": str(exc)}

        # Optional Daily Profit Target basket close ("close_all_and_lock" mode)
        rules = RiskManager.get_all_rules()
        effective_trigger_r = float(
            breakeven_trigger_r
            if breakeven_trigger_r is not None
            else rules.get("breakeven_trigger_r", 1.25)
        )
        daily_profit_target_usd = float(rules.get("daily_profit_target_usd") or 0.0)
        daily_profit_target_mode = str(rules.get("daily_profit_target_mode") or "pause_entries")
        if daily_profit_target_usd > 0 and daily_profit_target_mode == "close_all_and_lock" and positions:
            pnl_snapshot = RiskManager.get_daily_pnl_snapshot(positions)
            if pnl_snapshot["net_usd"] >= daily_profit_target_usd:
                closed_for_target: list[dict[str, Any]] = []
                for pos in positions:
                    disp_sym = format_display_symbol(pos.get("symbol", ""))
                    if not disp_sym:
                        continue
                    close_res = OrderExecutionService.close_position(disp_sym)
                    closed_for_target.append({
                        "symbol": disp_sym,
                        "success": bool(close_res.get("success")),
                        "unrealized_pnl": float(pos.get("unrealized_pnl") or 0.0),
                        "error": close_res.get("error"),
                    })
                logger.info(
                    "Daily profit target ($%.2f) reached (net $%.2f). Closed %d open position(s).",
                    daily_profit_target_usd,
                    pnl_snapshot["net_usd"],
                    len(closed_for_target),
                )
                return {
                    "checked": len(positions),
                    "promoted_to_breakeven": [],
                    "skipped": [],
                    "daily_profit_target_hit": True,
                    "daily_profit_target_usd": daily_profit_target_usd,
                    "net_daily_pnl": pnl_snapshot["net_usd"],
                    "closed_for_daily_target": closed_for_target,
                }

        promoted: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        for pos in positions:
            sym = pos.get("symbol", "")
            disp_sym = format_display_symbol(sym)
            side = (pos.get("side") or "buy").lower()
            is_long = side in ("buy", "long")
            entry_px = float(pos.get("avg_entry_price") or pos.get("entry_price") or 0.0)
            curr_px = float(pos.get("current_price") or entry_px)
            pos_sl = pos.get("stop_loss")

            if entry_px <= 0 or curr_px <= 0:
                continue

            # Find open TradeLog (preferring exact broker ticket ID) to preserve immutable initial_stop_loss for accurate 1R math
            pos_ticket = pos.get("ticket") or pos.get("id")
            trade_log = None
            if pos_ticket:
                trade_log = (
                    TradeLog.objects.filter(alpaca_order_id=f"MT5-{pos_ticket}", status="open")
                    .order_by("-created_at")
                    .first()
                )
            target = {"mt5_ticket": pos["ticket"]} if pos.get("ticket") else {}
            if trade_log is None and not target:
                trade_log = (
                    TradeLog.objects.filter(symbol=disp_sym, status="open")
                    .order_by("-created_at")
                    .first()
                )
            current_sl = float(pos_sl) if pos_sl else (float(trade_log.stop_loss) if (trade_log and trade_log.stop_loss) else 0.0)
            initial_sl = (
                float(trade_log.initial_stop_loss)
                if (trade_log and trade_log.initial_stop_loss)
                else current_sl
            )
            if initial_sl <= 0:
                skipped.append({"symbol": disp_sym, "reason": "no_stop_loss_reference"})
                continue

            sl_dist = abs(entry_px - initial_sl)
            if sl_dist <= 0:
                continue

            favorable_move = (curr_px - entry_px) if is_long else (entry_px - curr_px)
            current_r = favorable_move / sl_dist

            if target and trade_log and trade_log.initial_stop_loss and pos.get("current_price"):
                # Sample the broker position, independently of any stop update.
                sample = round(current_r, 4)
                if trade_log.mfe_r is None or sample > trade_log.mfe_r or sample < (trade_log.mae_r or 0):
                    try:
                        from django.db.models.functions import Coalesce, Greatest, Least
                        TradeLog.objects.filter(pk=trade_log.pk, status="open").update(
                            mfe_r=Greatest(Coalesce("mfe_r", 0.0), sample),
                            mae_r=Least(Coalesce("mae_r", 0.0), sample),
                        )
                    except Exception:
                        logger.exception("Failed to record guardian sample for %s", disp_sym)

            # Check if stop-loss is already at or above breakeven
            already_be = (is_long and current_sl >= entry_px) or (not is_long and 0 < current_sl <= entry_px)
            # A fast move can cross both thresholds between polls. Try the tighter
            # stop immediately on a matched MT5 ticket, then fall back to breakeven.
            if already_be or (target and trade_log and trade_log.initial_stop_loss):
                if current_r >= max(effective_trigger_r + 0.5, 1.6):
                    trail_target = (curr_px - sl_dist * 0.75) if is_long else (curr_px + sl_dist * 0.75)
                    improves_sl = (is_long and trail_target > current_sl) or (not is_long and trail_target < current_sl)
                    if improves_sl:
                        res = cls.apply_protection(disp_sym, protect_type="stop_loss", stop_loss=trail_target, **target)
                        if res.get("success"):
                            trail_target = (res.get("placed_orders") or [{}])[0].get("stop_price") or trail_target
                            if trade_log:
                                trade_log.stop_loss = float(trail_target)
                                trade_log.save(update_fields=["stop_loss", "updated_at"])
                            promoted.append({
                                "symbol": disp_sym,
                                "side": side,
                                "action": "trailing_ratchet",
                                "current_r": round(current_r, 2),
                                "new_stop_loss": trail_target,
                            })
                            continue
                        if already_be:
                            skipped.append({"symbol": disp_sym, "reason": res.get("error", "trail_failed")})
                            continue
                if already_be:
                    skipped.append({"symbol": disp_sym, "reason": "already_at_breakeven"})
                    continue

            if current_r >= effective_trigger_r:
                res = cls.apply_protection(disp_sym, protect_type="breakeven", **target)
                if res.get("success"):
                    new_sl = None
                    placed = res.get("placed_orders") or []
                    if placed:
                        new_sl = placed[0].get("stop_price")
                    if trade_log and new_sl:
                        update_fields = ["stop_loss", "updated_at"]
                        if trade_log.initial_stop_loss is None:
                            trade_log.initial_stop_loss = initial_sl
                            update_fields.append("initial_stop_loss")
                        trade_log.stop_loss = float(new_sl)
                        trade_log.save(update_fields=update_fields)
                    promoted.append({
                        "symbol": disp_sym,
                        "side": side,
                        "entry_price": entry_px,
                        "current_price": curr_px,
                        "current_r": round(current_r, 2),
                        "new_stop_loss": new_sl,
                    })
                else:
                    skipped.append({"symbol": disp_sym, "reason": res.get("error", "protection_failed")})
            else:
                skipped.append({
                    "symbol": disp_sym,
                    "current_r": round(current_r, 2),
                    "reason": f"below_{effective_trigger_r}R_threshold",
                })

        return {
            "checked": len(positions),
            "promoted_to_breakeven": promoted,
            "skipped": skipped,
        }
