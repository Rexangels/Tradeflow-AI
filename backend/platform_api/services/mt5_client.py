from __future__ import annotations

import logging
import math
import os
import time
from datetime import datetime, timezone as dt_timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

from .market_data import format_display_symbol

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    mt5 = None
    MT5_AVAILABLE = False


def account_mode(info):
    """A server name cannot establish whether funds are real."""
    mode = getattr(info, "trade_mode", None)
    if mode is not None and mode == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", None):
        return "demo"
    if mode is not None and mode == getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", None):
        return "live"
    return "unknown"


def account_identity(info):
    mode = account_mode(info)
    if mode not in ("demo", "live") or not getattr(info, "login", None) or not getattr(info, "server", None):
        return None
    return str(info.login), info.server, mode


def mt5_intent_comment(key):
    """The installed Python bridge rejects long tracking strings before submission."""
    return key[:24]


def economic_contract_size(info, overview):
    """Economic base units per lot. Cash denomination alone does not imply payout."""
    nominal = float(info.trade_contract_size)
    if overview.get("currency") == "USD":
        return nominal
    if (overview.get("currency") != "USC" or overview.get("mode") != "demo"
            or getattr(info, "currency_profit", None) != "USD"):
        raise ValueError("Unverified cent contract or profit currency")
    tick = float(getattr(info, "trade_tick_size", 0) or 0)
    loss = float(getattr(info, "trade_tick_value_loss", 0) or 0)
    if not all(math.isfinite(v) and v > 0 for v in (nominal, tick, loss)):
        raise ValueError("Unverified cent tick economics")
    # USD-quoted linear contract, loss quoted in USC per tick per lot.
    if not math.isclose(loss, tick * nominal, rel_tol=1e-6):
        raise ValueError("Unverified cent payout scale")
    return nominal / 100


def normalise_mt5_volume(requested_volume: float, symbol_info: Any = None) -> float:
    """Return a broker-valid volume rounded DOWN; never upscale to a minimum lot."""
    requested = float(requested_volume)
    if not math.isfinite(requested) or requested <= 0:
        raise ValueError("requested volume must be a finite positive number")
    minimum = float(getattr(symbol_info, "volume_min", 0.0) or 0.0) if symbol_info else 0.0
    maximum = float(getattr(symbol_info, "volume_max", 0.0) or 0.0) if symbol_info else 0.0
    step = float(getattr(symbol_info, "volume_step", 0.0) or 0.0) if symbol_info else 0.0
    if minimum > 0 and requested + 1e-12 < minimum:
        raise ValueError(f"requested volume {requested:g} is below broker minimum {minimum:g}; risk budget cannot be increased")
    if maximum > 0 and requested > maximum + 1e-12:
        raise ValueError(f"requested volume {requested:g} exceeds broker maximum {maximum:g}")
    final_volume = requested
    if step > 0:
        final_volume = math.floor((requested + 1e-12) / step) * step
    if minimum > 0 and final_volume + 1e-12 < minimum:
        raise ValueError(f"volume step would reduce the order below broker minimum {minimum:g}")
    if final_volume <= 0:
        raise ValueError("requested volume is too small for the broker volume step")
    return round(final_volume, 8)


class MT5Client:
    """
    Institutional MetaTrader 5 Gateway for Exness Demo and Cent Accounts.
    Enables micro-lot order routing, zero-latency price streams, and broker-side
    trailing stops directly through the MetaTrader 5 Windows API.
    """

    def __init__(
        self,
        login: Optional[int | str] = None,
        password: Optional[str] = None,
        server: Optional[str] = None,
        path: Optional[str] = None,
    ):
        raw_login = login if login is not None else os.getenv("MT5_LOGIN", "")
        try:
            self.login = int(raw_login) if raw_login else None
        except (ValueError, TypeError):
            self.login = None

        self.password = password if password is not None else os.getenv("MT5_PASSWORD", "")
        self.server = server if server is not None else os.getenv("MT5_SERVER", "")
        self.path = path if path is not None else os.getenv("MT5_PATH", "")
        self.force_login = os.getenv("MT5_FORCE_LOGIN", "false").lower() == "true"
        self._connected = False
        self._last_failed_at: float = 0.0
        self._last_error_result: Optional[dict[str, Any]] = None

    def connect(self, force: bool = False) -> dict[str, Any]:
        """
        Initializes the connection to the MetaTrader 5 desktop terminal.
        Caches failed IPC attempts for 10 seconds to avoid blocking multi-timeframe
        reads when the desktop terminal is closed or awaiting login.
        """
        if not MT5_AVAILABLE:
            return {
                "success": False,
                "error": "MetaTrader5 Python module not installed in current environment.",
            }
        import sys
        if "test" in sys.argv and getattr(mt5, "__name__", "") == "MetaTrader5":
            return {
                "success": False,
                "error": "Live MetaTrader5 IPC disabled during automated test runs.",
            }

        now = time.monotonic()
        if not force and not self._connected and self._last_error_result and (now - self._last_failed_at) < 30.0:
            return self._last_error_result

        # Initialize MT5 terminal
        init_kwargs = {}
        if self.path and os.path.exists(self.path):
            init_kwargs["path"] = self.path

        if not mt5.initialize(**init_kwargs):
            err_code, err_desc = mt5.last_error()
            logger.warning(f"MT5 initialize failed: {err_code} - {err_desc}")
            self._last_failed_at = now
            self._last_error_result = {
                "success": False,
                "error": f"MetaTrader 5 terminal not found or IPC failed: {err_desc} (Code: {err_code})",
                "hint": "Ensure the Exness MetaTrader 5 desktop app is opened and logged into an active account.",
            }
            return self._last_error_result

        # Check if the MT5 desktop terminal already has an active, connected session
        existing_info = mt5.account_info()
        term_info = mt5.terminal_info()
        already_connected = bool(
            existing_info is not None
            and getattr(existing_info, "login", 0) > 0
            and term_info is not None
            and getattr(term_info, "connected", False)
        )

        # Never hijack or log the user out of an already-connected MT5 desktop session
        # unless MT5_FORCE_LOGIN=true is explicitly configured.
        should_attempt_login = bool(
            self.login
            and self.server
            and self.password
            and (not already_connected or (self.force_login and existing_info.login != self.login))
        )
        if should_attempt_login:
            login_kwargs = {"login": self.login, "server": self.server, "password": self.password}
            authorized = mt5.login(**login_kwargs)
            if not authorized:
                err_code, err_desc = mt5.last_error()
                logger.warning(f"MT5 login failed for account {self.login} on {self.server}: {err_code} - {err_desc}")
                # If the desktop terminal was already logged into another valid account, keep using it
                fallback_info = mt5.account_info()
                if not (fallback_info and getattr(fallback_info, "login", 0) > 0 and getattr(mt5.terminal_info(), "connected", False)):
                    self._last_failed_at = now
                    self._last_error_result = {
                        "success": False,
                        "error": f"Login to Exness server '{self.server}' failed: {err_desc} (Code: {err_code})",
                        "login": self.login,
                        "server": self.server,
                    }
                    return self._last_error_result

        account_info = mt5.account_info()
        if account_info is None:
            self._last_failed_at = now
            self._last_error_result = {"success": False, "error": "Failed to retrieve account details from MT5."}
            return self._last_error_result

        self._connected = True
        self._last_error_result = None
        return {
            "success": True,
            "login": account_info.login,
            "server": account_info.server,
            "balance": account_info.balance,
            "equity": account_info.equity,
            "currency": account_info.currency,
            "leverage": account_info.leverage,
            "name": account_info.name,
            "trade_mode": account_mode(account_info),
        }

    def _ensure_ipc_ready(self) -> bool:
        """Verify live IPC health with terminal64.exe and transparently re-initialize on terminal restarts."""
        if not MT5_AVAILABLE:
            return False
        if self._connected:
            term_fn = getattr(mt5, "terminal_info", None)
            if callable(term_fn):
                try:
                    t_info = term_fn()
                except Exception:
                    t_info = None
                if t_info is None or not getattr(t_info, "connected", True):
                    self._connected = False
                    shutdown_fn = getattr(mt5, "shutdown", None)
                    if callable(shutdown_fn):
                        try:
                            shutdown_fn()
                        except Exception:
                            pass
                    return bool(self.connect(force=True).get("success"))
            return True
        return bool(self.connect().get("success"))

    def _reconnect_once(self) -> bool:
        """Force a clean MT5 IPC shutdown + re-init when an API call returns None."""
        self._connected = False
        if not MT5_AVAILABLE or not callable(getattr(mt5, "initialize", None)):
            return False
        shutdown_fn = getattr(mt5, "shutdown", None)
        if callable(shutdown_fn):
            try:
                shutdown_fn()
            except Exception:
                pass
        return bool(self.connect(force=True).get("success"))

    def is_connected(self) -> bool:
        return self._ensure_ipc_ready()

    def get_account_overview(self) -> dict[str, Any]:
        """
        Returns normalized account metrics for TradeFlow AI.
        """
        if not MT5_AVAILABLE:
            return self._simulated_account_overview(error="MetaTrader5 package is unavailable.")

        if not self._ensure_ipc_ready():
            err = (self._last_error_result or {}).get("error")
            return self._simulated_account_overview(error=err)

        info = mt5.account_info()
        if not info and self._reconnect_once():
            info = mt5.account_info()
        if not info:
            self._connected = False
            return self._simulated_account_overview(error="Could not query MT5 account info.")

        is_cent = "usc" in info.currency.lower() or "cent" in info.currency.lower()
        equity_usd = info.equity / 100.0 if is_cent else info.equity
        balance_usd = info.balance / 100.0 if is_cent else info.balance

        return {
            "broker": "mt5",
            "brokerName": f"Exness MT5 ({info.server})",
            "mode": account_mode(info),
            "server": info.server,
            "accountNumber": str(info.login),
            "currency": info.currency,
            "isCentAccount": is_cent,
            "balance": round(balance_usd, 2),
            "balanceRaw": info.balance,
            "equity": round(equity_usd, 2),
            "equityRaw": info.equity,
            "margin": info.margin,
            "marginFree": info.margin_free,
            "marginLevel": getattr(info, "margin_level", 0.0),
            "leverage": info.leverage,
            "connected": True,
        }

    def get_open_positions(self) -> list[dict[str, Any]]:
        """
        Retrieves all currently active open positions in the MT5 terminal.
        """
        if not MT5_AVAILABLE:
            raise RuntimeError("MetaTrader5 package is unavailable; open positions cannot be verified.")
        if not self._ensure_ipc_ready():
            err = (self._last_error_result or {}).get("error", "connection failed")
            raise RuntimeError(f"MT5 is disconnected; open positions cannot be verified: {err}")
        positions = mt5.positions_get()
        if positions is None and self._reconnect_once():
            positions = mt5.positions_get()
        if positions is None:
            self._connected = False
            raise RuntimeError("MT5 positions_get returned no data; open positions cannot be verified.")
        account_info = mt5.account_info()
        if account_info is None and self._reconnect_once():
            account_info = mt5.account_info()
        if account_info is None:
            self._connected = False
            raise RuntimeError("MT5 account currency could not be verified while reading open positions.")
        is_cent = (
            "usc" in str(getattr(account_info, "currency", "")).lower()
            or "cent" in str(getattr(account_info, "currency", "")).lower()
        )
        divisor = 100.0 if is_cent else 1.0

        result = []
        for pos in positions:
            side = "buy" if pos.type == 0 else "sell"
            entry_px = float(pos.price_open)
            curr_px = float(pos.price_current)
            qty_val = float(pos.volume)
            pnl = round(float(pos.profit) / divisor, 4 if is_cent else 2)
            cost_val = round(qty_val * entry_px, 2)
            market_val = round(qty_val * curr_px, 2)
            pnl_pct = round((pnl / cost_val) * 100.0, 2) if cost_val > 0 else 0.0

            result.append({
                "id": str(pos.ticket),
                "ticket": pos.ticket,
                "symbol": format_display_symbol(pos.symbol),
                "raw_symbol": pos.symbol,
                "side": side,
                "qty": qty_val,
                "volume": qty_val,
                "quantity_unit": "lots",
                "avg_entry_price": entry_px,
                "entry_price": entry_px,
                "current_price": curr_px,
                "market_value": market_val,
                "cost_basis": cost_val,
                "unrealized_pnl": pnl,
                "unrealized_pnl_pct": pnl_pct,
                "is_cent_account": is_cent,
                "stop_loss": float(pos.sl) if pos.sl > 0 else None,
                "take_profit": float(pos.tp) if pos.tp > 0 else None,
                "comment": pos.comment,
                "magic": pos.magic,
                "time": pos.time,
            })
        return result

    def _resolve_symbol(self, symbol: str) -> Optional[str]:
        if not MT5_AVAILABLE or not self._connected:
            return None
        clean = symbol.replace("/", "").replace("_", "").replace("-", "").strip().upper()

        alias_map = {
            "BITCOIN": "BTCUSD",
            "ETHEREUM": "ETHUSD",
            "RIPPLE": "XRPUSD",
            "SOLANA": "SOLUSD",
            "DOGECOIN": "DOGEUSD",
            "LITECOIN": "LTCUSD",
            "CARDANO": "ADAUSD",
            "GOLD": "XAUUSD",
            "SILVER": "XAGUSD",
        }
        clean = alias_map.get(clean, clean)

        candidates = [clean, clean + "m", clean + "c", clean + ".m", clean + ".c"]
        # Handle 3-4 letter crypto/metal tickers without quote currency (e.g., BTC -> BTCUSD, ETH -> ETHUSD)
        if len(clean) in (3, 4) and not clean.endswith("USD"):
            for base in [clean + "USD", clean + "USDT"]:
                candidates.extend([base, base + "m", base + "c", base + ".m", base + ".c"])

        for c in candidates:
            info = mt5.symbol_info(c)
            if info is not None:
                if not info.visible:
                    mt5.symbol_select(c, True)
                return c
        return None

    def instrument(self, symbol):
        if not MT5_AVAILABLE or not self._ensure_ipc_ready():
            raise ValueError("MT5 unavailable")
        name = self._resolve_symbol(symbol)
        info = mt5.symbol_info(name) if name else None
        for field in ("trade_contract_size", "trade_tick_size", "volume_step", "volume_min", "volume_max"):
            value = float(getattr(info, field, 0) or 0)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"Missing MT5 metadata: {field}")
        return info

    def execute_order(
        self,
        symbol: str,
        side: str,  # "buy" | "sell"
        volume: float,
        contract_size: float,
        account_number: str,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        comment: str = "TradeFlow AI",
        max_risk_pct: float = 2.0,
        require_stop_loss: bool = True,
        min_rr_ratio: float = 0.0,
        expected_mode: Optional[str] = None,
        expected_server: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Routes a market execution order directly to Exness via MT5.
        """
        if not MT5_AVAILABLE:
            return {
                "success": False,
                "error": "MetaTrader5 package is not available.",
            }

        if not self._ensure_ipc_ready():
            err = (self._last_error_result or {}).get("error")
            return {
                "success": False,
                "error": f"MT5 terminal connection failed: {err}",
            }

        actual_symbol = self._resolve_symbol(symbol)
        if not actual_symbol:
            return {
                "success": False,
                "error": f"Symbol '{symbol}' not found on Exness MT5 terminal.",
            }

        tick = mt5.symbol_info_tick(actual_symbol)
        if not tick:
            return {
                "success": False,
                "error": f"Failed to get price tick for '{actual_symbol}' on Exness MT5.",
            }

        sym_info = mt5.symbol_info(actual_symbol)
        if not sym_info:
            return {"success": False, "error": f"MT5 symbol metadata unavailable for '{actual_symbol}'."}

        try:
            existing_positions = mt5.positions_get(symbol=actual_symbol)
            if existing_positions is None and self._reconnect_once():
                existing_positions = mt5.positions_get(symbol=actual_symbol)
        except Exception as exc:
            return {"success": False, "error": f"Cannot verify existing {actual_symbol} positions: {exc}"}
        if existing_positions is None:
            return {"success": False, "error": f"Cannot verify existing {actual_symbol} positions; order rejected."}
        if existing_positions:
            return {
                "success": False,
                "error": (
                    f"An MT5 position already exists for {actual_symbol}. TradeFlow rejects additional same-symbol orders "
                    "until the existing position is closed, so each position's stop can be verified independently."
                ),
            }

        filling_mode = mt5.ORDER_FILLING_IOC
        if sym_info and hasattr(sym_info, "filling_mode"):
            if sym_info.filling_mode & 2:
                filling_mode = mt5.ORDER_FILLING_IOC
            elif sym_info.filling_mode & 1:
                filling_mode = mt5.ORDER_FILLING_FOK
            else:
                filling_mode = mt5.ORDER_FILLING_RETURN

        is_buy = side.lower() == "buy"
        if side.lower() not in {"buy", "sell"}:
            return {"success": False, "error": f"MT5 order rejected: unsupported side '{side}'."}
        order_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
        price = tick.ask if is_buy else tick.bid

        # Validate broker volume constraints without ever increasing risk.
        try:
            final_volume = normalise_mt5_volume(volume, sym_info)
        except ValueError as exc:
            return {"success": False, "error": f"MT5 order rejected: {exc}"}

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": actual_symbol,
            "volume": float(final_volume),
            "type": order_type,
            "price": float(price),
            "deviation": 20,
            "magic": 100200,
            "comment": mt5_intent_comment(comment),
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": filling_mode,
        }

        digits = int(getattr(sym_info, "digits", 5) or 5)
        point = float(getattr(sym_info, "point", 0.00001) or 0.00001)
        tick_size = float(getattr(sym_info, "trade_tick_size", 0.0) or point)
        stops_level = float(getattr(sym_info, "trade_stops_level", 0.0) or 0.0) * point

        if not math.isfinite(float(price)) or float(price) <= 0:
            return {"success": False, "error": f"MT5 returned an invalid quote for '{actual_symbol}'."}

        if require_stop_loss and stop_loss is None:
            return {"success": False, "error": "MT5 order rejected: a broker-side stop-loss is required."}

        def normalize_level(value: float) -> float:
            if not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError("stop and target prices must be finite and positive")
            aligned = round(round(float(value) / tick_size) * tick_size, digits) if tick_size > 0 else round(float(value), digits)
            if aligned <= 0:
                raise ValueError("price is invalid at this symbol's tick size")
            return aligned

        if stop_loss is not None:
            try:
                sl_val = normalize_level(stop_loss)
            except ValueError as exc:
                return {"success": False, "error": f"MT5 order rejected: invalid stop-loss: {exc}."}
            if (is_buy and sl_val >= price) or (not is_buy and sl_val <= price):
                return {
                    "success": False,
                    "error": f"MT5 order rejected: stop_loss ({sl_val}) is on wrong side of live {side.upper()} price ({price}).",
                }
            if stops_level > 0 and abs(float(price) - sl_val) < stops_level:
                return {"success": False, "error": f"MT5 order rejected: stop-loss is inside the broker minimum distance ({stops_level:g})."}
            request["sl"] = round(sl_val, digits)

        if take_profit is not None:
            try:
                tp_val = normalize_level(take_profit)
            except ValueError as exc:
                return {"success": False, "error": f"MT5 order rejected: invalid take-profit: {exc}."}
            if (is_buy and tp_val <= price) or (not is_buy and tp_val >= price):
                return {
                    "success": False,
                    "error": f"MT5 order rejected: take_profit ({tp_val}) is on wrong side of live {side.upper()} price ({price}).",
                }
            if stops_level > 0 and abs(float(price) - tp_val) < stops_level:
                return {"success": False, "error": f"MT5 order rejected: take-profit is inside the broker minimum distance ({stops_level:g})."}
            request["tp"] = round(tp_val, digits)

        if stop_loss is not None and take_profit is not None and min_rr_ratio > 0:
            risk_distance = abs(float(price) - float(request["sl"]))
            reward_distance = abs(float(request["tp"]) - float(price))
            rr_ratio = reward_distance / risk_distance if risk_distance > 0 else 0.0
            if rr_ratio < min_rr_ratio:
                return {"success": False, "error": f"MT5 order rejected: broker-price reward/risk {rr_ratio:.2f}R is below {min_rr_ratio:.2f}R."}

        account_info = mt5.account_info()
        if account_info is None or float(getattr(account_info, "equity", 0.0) or 0.0) <= 0:
            return {"success": False, "error": "MT5 order rejected: current account equity could not be verified."}
        try:
            risk_limit_pct = float(max_risk_pct)
        except (TypeError, ValueError):
            return {"success": False, "error": "MT5 order rejected: configured maximum risk percentage is invalid."}
        if not math.isfinite(risk_limit_pct) or risk_limit_pct <= 0:
            return {"success": False, "error": "MT5 order rejected: configured maximum risk percentage must be positive."}
        if stop_loss is not None:
            try:
                planned_pnl = mt5.order_calc_profit(order_type, actual_symbol, float(final_volume), float(price), float(request["sl"]))
            except Exception as exc:
                return {"success": False, "error": f"MT5 order rejected: broker risk calculation failed ({exc})."}
            if planned_pnl is None or not math.isfinite(float(planned_pnl)):
                return {"success": False, "error": "MT5 order rejected: broker could not calculate loss at the proposed stop."}
            risk_amount = abs(float(planned_pnl))
            max_risk_amount = float(account_info.equity) * risk_limit_pct / 100.0
            if risk_amount > max_risk_amount + 1e-8:
                return {
                    "success": False,
                    "error": (
                        f"MT5 order rejected: broker-calculated stop risk is {risk_amount:.2f} {account_info.currency}, "
                        f"above the {risk_limit_pct:g}% account risk limit ({max_risk_amount:.2f} {account_info.currency})."
                    ),
                    "risk_audit": {
                        "calculation": "mt5.order_calc_profit",
                        "account_currency": str(account_info.currency),
                        "risk_amount_account_currency": risk_amount,
                        "max_risk_account_currency": max_risk_amount,
                        "max_risk_pct": risk_limit_pct,
                        "volume": float(final_volume),
                        "entry_quote": float(price),
                        "stop_loss": float(request["sl"]),
                    },
                }
            risk_audit = {
                "calculation": "mt5.order_calc_profit",
                "account_currency": str(account_info.currency),
                "risk_amount_account_currency": risk_amount,
                "max_risk_account_currency": max_risk_amount,
                "max_risk_pct": risk_limit_pct,
                "volume": float(final_volume),
                "entry_quote": float(price),
                "stop_loss": float(request["sl"]),
                "symbol": actual_symbol,
            }
        else:
            risk_audit = {"calculation": "not_available", "reason": "stop-loss not supplied"}

        if (str(account_info.login) != account_number or account_info.currency not in ("USD", "USC")
                or not math.isfinite(account_info.equity) or not stop_loss
                or sym_info.trade_contract_size != contract_size or final_volume > volume + 1e-10):
            return {"success": False, "error": "MT5 account or contract mismatch"}
        margin = mt5.order_calc_margin(order_type, actual_symbol, final_volume, price)
        if (margin is None or not math.isfinite(margin) or margin <= 0
                or not math.isfinite(account_info.margin_free) or margin > account_info.margin_free):
            return {"success": False, "error": "Insufficient or unverified margin"}
        risk_audit.update(margin=margin, contract_size=contract_size)
        mode = account_mode(account_info)
        server = getattr(account_info, "server", None)
        if (mode not in ("demo", "live") or not server
                or (expected_mode and mode != expected_mode)
                or (expected_server and server != expected_server)):
            return {"success": False, "error": "Unverified or changed MT5 account mode or server"}
        if account_info.currency == "USC" and mode != "demo":
            return {"success": False, "error": "Live USC sizing requires native cent demo validation"}
        current = mt5.account_info()
        if (not current or current.login != account_info.login or current.currency != account_info.currency
                or account_mode(current) != mode or getattr(current, "server", None) != server):
            return {"success": False, "error": "MT5 account changed before submission"}
        from .quote_quality import validate_prices, tick_time
        try:
            validate_prices(tick.bid, tick.ask, tick_time(tick, server))
        except (ValueError, TypeError, OSError, OverflowError):
            return {"success": False, "error": "Cannot submit against an invalid or stale MT5 tick"}
        order_started_at = time.time()
        try:
            result = mt5.order_send(request)
        except OSError:
            return {"success": False, "uncertain": True, "error": "MT5 acknowledgement lost. Reconcile before retrying."}
        if result is None:
            err_code, err_desc = mt5.last_error()
            return {"success": False, "uncertain": True, "error": f"MT5 order_send returned None: {err_desc} ({err_code})"}

        partial = result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL
        if result.retcode != mt5.TRADE_RETCODE_DONE and not partial:
            return {
                "success": False,
                "error": f"MT5 order rejected: {result.comment} (Retcode: {result.retcode})",
                "uncertain": result.retcode in (mt5.TRADE_RETCODE_PLACED, mt5.TRADE_RETCODE_TIMEOUT,
                                                mt5.TRADE_RETCODE_CONNECTION),
                "retcode": result.retcode,
            }

        filled = float(result.volume or 0)
        if not math.isfinite(filled) or not 0 < filled <= final_volume + 1e-8:
            return {"success": False, "uncertain": True, "error": "Unverified MT5 fill volume"}
        partial = partial or filled < final_volume - 1e-8
        final_volume = filled
        position = None
        position_lookup_error = None
        for _ in range(10):
            try:
                ticket_positions = mt5.positions_get(ticket=int(result.order)) if result.order else None
                candidates = list(ticket_positions or [])
                if not candidates:
                    symbol_positions = mt5.positions_get(symbol=actual_symbol)
                    if symbol_positions is None:
                        position_lookup_error = "MT5 positions_get returned no data after fill."
                    else:
                        candidates = [
                            pos for pos in symbol_positions
                            if int(getattr(pos, "identifier", 0) or 0) == int(result.order or 0)
                            or int(getattr(pos, "ticket", 0) or 0) == int(result.order or 0)
                            or (
                                getattr(pos, "magic", None) == 100200
                                and getattr(pos, "comment", "") == mt5_intent_comment(comment)
                                and float(getattr(pos, "time", 0) or 0) >= order_started_at - 2
                            )
                        ]
                if len(candidates) == 1:
                    position = candidates[0]
                    break
                if len(candidates) > 1:
                    position_lookup_error = "More than one MT5 position matched the new order; protection could not be attributed safely."
                    break
            except Exception as exc:
                position_lookup_error = str(exc)
            time.sleep(0.1)

        expected_sl = float(request["sl"]) if "sl" in request else None
        expected_tp = float(request["tp"]) if "tp" in request else None
        actual_sl = float(getattr(position, "sl", 0.0) or 0.0) if position else None
        actual_tp = float(getattr(position, "tp", 0.0) or 0.0) if position else None
        tolerance = max(tick_size, point) + 1e-9
        actual_entry = float(getattr(position, "price_open", 0.0) or 0.0) if position else None
        actual_volume = float(getattr(position, "volume", 0.0) or 0.0) if position else None
        actual_side = "buy" if position is not None and getattr(position, "type", None) == mt5.ORDER_TYPE_BUY else "sell" if position is not None else None
        actual_symbol_found = str(getattr(position, "symbol", "")) if position else None
        volume_tolerance = 1e-7
        protection_verified = bool(
            position is not None
            and actual_symbol_found == actual_symbol
            and actual_side == side.lower()
            and actual_entry is not None
            and actual_entry > 0
            and actual_volume is not None
            and abs(actual_volume - float(final_volume)) <= volume_tolerance
        )
        if expected_sl is not None:
            protection_verified = protection_verified and actual_sl is not None and actual_sl > 0 and abs(actual_sl - expected_sl) <= tolerance
            protection_verified = protection_verified and actual_entry is not None and (
                (actual_side == "buy" and actual_sl < actual_entry)
                or (actual_side == "sell" and actual_sl > actual_entry)
            )
        if expected_tp is not None:
            protection_verified = protection_verified and actual_tp is not None and actual_tp > 0 and abs(actual_tp - expected_tp) <= tolerance
            protection_verified = protection_verified and actual_entry is not None and (
                (actual_side == "buy" and actual_tp > actual_entry)
                or (actual_side == "sell" and actual_tp < actual_entry)
            )

        post_fill_risk = None
        if position is not None and expected_sl is not None and actual_sl and actual_entry and actual_volume:
            try:
                actual_pnl_at_stop = mt5.order_calc_profit(
                    order_type, actual_symbol, actual_volume, actual_entry, actual_sl
                )
                if actual_pnl_at_stop is not None and math.isfinite(float(actual_pnl_at_stop)):
                    post_fill_risk = abs(float(actual_pnl_at_stop))
                    post_fill_limit = float(account_info.equity) * risk_limit_pct / 100.0
                    risk_audit["post_fill_risk_account_currency"] = post_fill_risk
                    risk_audit["post_fill_limit_account_currency"] = post_fill_limit
                    risk_audit["post_fill_risk_within_limit"] = post_fill_risk <= post_fill_limit + 1e-8
                    protection_verified = protection_verified and risk_audit["post_fill_risk_within_limit"]
                else:
                    protection_verified = False
            except Exception as exc:
                protection_verified = False
                risk_audit["post_fill_risk_error"] = str(exc)

        emergency_close = None
        if position is not None and not protection_verified:
            try:
                emergency_close = self.close_position(int(position.ticket), expected_identity=account_identity(account_info))
            except Exception as exc:
                emergency_close = {"success": False, "error": f"Emergency close raised an error: {exc}"}
        elif position is None and result.order:
            try:
                emergency_close = self.close_position(int(result.order), expected_identity=account_identity(account_info))
            except Exception as exc:
                emergency_close = {"success": False, "error": f"Emergency close by order ticket raised an error: {exc}"}

        protection_audit = {
            "verified": protection_verified,
            "symbol": actual_symbol,
            "position_ticket": int(position.ticket) if position else None,
            "broker_entry_price": actual_entry,
            "broker_volume": actual_volume,
            "broker_side": actual_side,
            "requested_stop_loss": expected_sl,
            "broker_stop_loss": actual_sl,
            "requested_take_profit": expected_tp,
            "broker_take_profit": actual_tp,
            "lookup_error": position_lookup_error,
            "emergency_close": emergency_close,
        }

        return {
            "success": True,
            "ticket": position.ticket if position else result.order,
            "partial": partial,
            "symbol": actual_symbol,
            "side": side.lower(),
            "volume": final_volume,
            "entry_price": actual_entry or result.price,
            "stop_loss": expected_sl,
            "take_profit": expected_tp,
            "risk_audit": risk_audit,
            "broker_result": {
                "order": getattr(result, "order", None),
                "deal": getattr(result, "deal", None),
                "retcode": getattr(result, "retcode", None),
                "comment": getattr(result, "comment", None),
                "price": getattr(result, "price", None),
            },
            "protection_audit": protection_audit,
            "protection_verified": protection_verified,
            "warning": None if protection_verified else "The order filled but broker-side protection could not be verified; emergency close was attempted when the position was identifiable.",
            "message": f"Exness MT5 order #{result.order} executed at {result.price}",
        }

    def close_position(self, ticket: int | str, *, expected_identity=None) -> dict[str, Any]:
        """
        Liquidates a position by ticket.
        """
        if not MT5_AVAILABLE:
            return {"success": False, "error": "MetaTrader5 package is not available."}
        if not self._ensure_ipc_ready():
            err = (self._last_error_result or {}).get("error")
            return {"success": False, "error": f"MT5 terminal connection failed: {err}"}

        identity = account_identity(mt5.account_info())
        if not identity or (expected_identity and expected_identity != identity):
            return {"success": False, "error": "MT5 account mismatch before close"}
        ticket_int = int(ticket)
        raw_positions = mt5.positions_get()
        if raw_positions is None and self._reconnect_once():
            raw_positions = mt5.positions_get()
        if raw_positions is None:
            return {"success": False, "error": "MT5 positions_get returned no data while attempting close."}
        position = None
        for p in raw_positions:
            if p.ticket == ticket_int:
                position = p
                break

        if not position:
            return {"success": False, "error": f"Position ticket {ticket_int} not found."}

        tick = mt5.symbol_info_tick(position.symbol)
        if not tick:
            return {"success": False, "error": f"Cannot get price tick for {position.symbol}."}

        is_buy = position.type == 0
        close_type = mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY
        close_price = tick.bid if is_buy else tick.ask

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": position.ticket,
            "symbol": position.symbol,
            "volume": position.volume,
            "type": close_type,
            "price": close_price,
            "deviation": 20,
            "magic": 100200,
            "comment": "TradeFlow AI Close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        if account_identity(mt5.account_info()) != identity:
            return {"success": False, "error": "MT5 account changed before close"}
        try:
            result = mt5.order_send(request)
        except OSError:
            return {"success": False, "uncertain": True, "error": "Close acknowledgement lost"}
        if result and result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL:
            return {"success": False, "partial": True, "filled_qty": result.volume, "closed_price": result.price,
                    "error": "Partial close, reconcile remaining position"}
        if not result or result.retcode != mt5.TRADE_RETCODE_DONE or not result.price:
            return {"success": False, "error": "Close not confirmed"}
        if mt5.positions_get(ticket=ticket_int) != ():
            return {"success": False, "error": "Position closure requires reconciliation"}

        summary = self.get_closed_position_summary(ticket_int)
        if account_identity(mt5.account_info()) != identity:
            return {"success": False, "uncertain": True, "error": "Account changed during close"}
        if not summary:
            return {"success": False, "error": "Close acknowledged, waiting for complete deal history"}
        return {
            "success": True,
            "ticket": ticket_int,
            **summary,
        }

    def get_closed_position_summary(self, ticket: int | str) -> Optional[dict[str, Any]]:
        """Return realized broker history for a position closed outside TradeFlow."""
        if not MT5_AVAILABLE:
            return None
        if not self._connected and not self.connect().get("success"):
            return None
        position_id = int(ticket)
        try:
            orders = mt5.history_orders_get(ticket=int(ticket))
            if orders:
                position_id = int(getattr(orders[-1], "position_id", 0) or position_id)
            deals = mt5.history_deals_get(position=position_id)
        except Exception:
            return None
        if not deals:
            return None

        out_entries = {
            getattr(mt5, "DEAL_ENTRY_OUT", 1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
        }
        closing = [deal for deal in deals if getattr(deal, "entry", None) in out_entries]
        entered = sum(float(getattr(d, "volume", 0)) for d in deals if getattr(d, "entry", None) == getattr(mt5, "DEAL_ENTRY_IN", 0))
        exited = sum(float(getattr(d, "volume", 0)) for d in closing)
        if not closing or not entered or not math.isclose(entered, exited, abs_tol=1e-8):
            return None

        gross = sum(float(getattr(deal, "profit", 0.0) or 0.0) for deal in deals)
        costs = sum(
            float(getattr(deal, "commission", 0.0) or 0.0)
            + float(getattr(deal, "swap", 0.0) or 0.0)
            + float(getattr(deal, "fee", 0.0) or 0.0)
            for deal in deals
        )
        account_info = mt5.account_info()
        if not account_info or not getattr(account_info, "currency", None):
            return None
        divisor = 100.0 if ("usc" in account_info.currency.lower() or "cent" in account_info.currency.lower()) else 1.0
        last_close = max(closing, key=lambda deal: getattr(deal, "time", 0))
        reason_code = getattr(last_close, "reason", None)
        if reason_code == getattr(mt5, "DEAL_REASON_SL", object()):
            exit_reason = "sl"
        elif reason_code == getattr(mt5, "DEAL_REASON_TP", object()):
            exit_reason = "tp"
        else:
            exit_reason = "broker-close"
        entry_times = [
            deal.time for deal in deals
            if getattr(deal, "entry", None) == getattr(mt5, "DEAL_ENTRY_IN", 0)
            and getattr(deal, "time", None)
        ]
        close_time = getattr(last_close, "time", None)
        closed_at = datetime.fromtimestamp(close_time, tz=dt_timezone.utc) if close_time else None
        return {
            "closed_price": sum(float(d.volume) * float(d.price) for d in closing) / exited,
            "profit": round(gross / divisor, 4 if divisor == 100 else 2),
            "fee_paid": round(-costs / divisor, 4 if divisor == 100 else 2),
            "pnl_source": "broker_history_net",
            "exit_reason": exit_reason,
            "closed_at": closed_at,
            "broker_entry_at": datetime.fromtimestamp(min(entry_times), tz=dt_timezone.utc) if entry_times else None,
        }

    def update_protection(self, ticket: int | str, stop_loss: float, take_profit: Optional[float] = None) -> dict[str, Any]:
        """
        Updates the broker-side stop-loss and take-profit for an existing position (e.g., Trailing Stop).
        """
        if not MT5_AVAILABLE or not self._ensure_ipc_ready():
            return {"success": False, "error": "MT5 terminal not connected."}

        ticket_int = int(ticket)
        raw_positions = mt5.positions_get()
        if raw_positions is None and self._reconnect_once():
            raw_positions = mt5.positions_get()
        if raw_positions is None:
            return {"success": False, "error": "MT5 positions_get returned no data while updating protection."}
        position = None
        for p in raw_positions:
            if p.ticket == ticket_int:
                position = p
                break

        if not position:
            return {"success": False, "error": f"Position ticket {ticket_int} not found."}

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": position.ticket,
            "symbol": position.symbol,
            "sl": float(stop_loss),
            "tp": float(take_profit) if take_profit else float(position.tp),
        }

        result = mt5.order_send(request)
        if not result or result.retcode != mt5.TRADE_RETCODE_DONE:
            comment = result.comment if result else "No response"
            return {"success": False, "error": f"Protection update failed: {comment}"}

        return {
            "success": True,
            "ticket": ticket_int,
            "new_stop_loss": stop_loss,
            "new_take_profit": take_profit or position.tp,
        }

    def _simulated_account_overview(self, error: Optional[str] = None) -> dict[str, Any]:
        """
        Fallback simulation state while terminal is being launched or configured.
        """
        # Never return invented balances as if they were a real broker account.
        return {
            "broker": "mt5",
            "brokerName": f"Exness MT5 ({self.server})",
            "mode": "disconnected",
            "accountNumber": None,
            "currency": None,
            "isCentAccount": False,
            "balance": 0.0,
            "balanceRaw": 0.0,
            "equity": 0.0,
            "equityRaw": 0.0,
            "margin": 0.0,
            "marginFree": 0.0,
            "leverage": 1,
            "connected": False,
            "statusNote": error or "MT5 account unavailable. Connect a real terminal account before assessing or routing trades.",
        }


# Singleton instance
_mt5_client_instance: Optional[MT5Client] = None


def get_mt5_client() -> MT5Client:
    global _mt5_client_instance
    if _mt5_client_instance is None:
        _mt5_client_instance = MT5Client()
    return _mt5_client_instance
