"""Scheduled M15-close market scan. Alerts only on False -> True flips.

Usage (every 15 min at :01, :16, :31, :46):
    python backend/manage.py scan_markets
    python backend/manage.py scan_markets --symbols EUR/USD,GBP/USD --auto-trade

State lives in AppSetting(scan_state) so restarts don't re-spam.
Respects news shield + session gates before writing AISignal.
"""

from __future__ import annotations

import json
import os

from django.core.management.base import BaseCommand
from django.utils import timezone

from platform_api.models import Agent, AISignal, AppSetting


class Command(BaseCommand):
    help = "Scan watched markets and record AISignal flips for the frontend feed."

    def add_arguments(self, parser):
        parser.add_argument("--symbols", default="", help="Comma-separated symbols (default: watched + universe).")
        parser.add_argument("--auto-trade", action="store_true", help="Execute TRADEABLE flips (default: alert only).")
        parser.add_argument("--mode", choices=("swing", "intraday"), default="swing", help="Alignment mode: swing (4H+1H+15M) or intraday (1H+15M).")

    def handle(self, *args, **options):
        from platform_api.services.entry_edge import allows_entry
        edge_path = os.getenv("TRADEFLOW_EDGE_POLICY")
        from platform_api.services.alignment_scanner import DEFAULT_SCAN_UNIVERSE
        from platform_api.services.economic_calendar import EconomicCalendarService
        from platform_api.services.multi_timeframe import MultiTimeframeService
        from platform_api.services.order_execution import OrderExecutionService
        from platform_api.services.risk_manager import RiskManager
        from platform_api.services.session_filter import SessionFilterService
        from platform_api.services.trade_monitor import TradeMonitorService

        # A failed broker snapshot must not authorize an automatic entry.
        if OrderExecutionService.get_active_broker() == "mt5":
            try:
                report = OrderExecutionService.sync_closed_mt5_trade_logs()
            except Exception:
                report = {}
            if options.get("auto_trade") and not report.get("complete"):
                options["auto_trade"] = False
                self.stderr.write("MT5 reconciliation unavailable. Entries paused.")

        # 0b. Protect any open trades that have reached unified breakeven trigger R with spread-covered Breakeven stop
        be_report = TradeMonitorService.auto_manage_open_positions()
        if be_report.get("promoted_to_breakeven"):
            self.stdout.write(
                self.style.SUCCESS(
                    f"Auto-promoted {len(be_report['promoted_to_breakeven'])} position(s) to Breakeven."
                )
            )

        raw = (options.get("symbols") or "").strip()
        if raw:
            universe = [s.strip() for s in raw.split(",") if s.strip()]
        else:
            from platform_api.models import ForexPairConfig

            watched = list(
                ForexPairConfig.objects.filter(is_watched=True).values_list("symbol", flat=True)
            )
            universe = watched or DEFAULT_SCAN_UNIVERSE
            # Chat-created tracking watches always join the scan, even if unwatched.
            try:
                watch_raw = AppSetting.objects.filter(key="tracking_watches").first()
                if watch_raw and isinstance(watch_raw.value, dict):
                    for sym in watch_raw.value.keys():
                        if sym not in universe:
                            universe.append(sym)
            except Exception:
                pass

        try:
            state_raw = AppSetting.objects.filter(key="scan_state").first()
            state = json.loads(json.dumps(state_raw.value)) if state_raw else {}
        except Exception:
            state = {}

        session = SessionFilterService.get_current_session_info()
        profile_row = AppSetting.objects.filter(key="active_strategy_profile").first()
        active_profile = profile_row.value if (profile_row and isinstance(profile_row.value, dict)) else {}
        profile_session_filter = str(active_profile.get("sessionFilter") or "").lower().strip()
        agent = Agent.objects.order_by("-updated_at").first()
        if agent is None:
            from django.contrib.auth.models import User

            user = User.objects.order_by("id").first()
            if user is None:
                user = User.objects.create_user(username="scan_bot", email="scan@tradeflow.local")
            agent = Agent.objects.create(
                owner=user, name="Scan Bot", type="custom", reward_style="balanced",
                risk_tolerance=0.4, holding_behavior="swing", strategies=[],
            )
        scan_mode = str(options.get("mode") or "swing").lower()
        from platform_api.services.market_data import normalize_symbol
        if edge_path:
            universe = [s for s in ("EUR/USD", "USD/CAD")
                        if not raw or normalize_symbol(s) in {normalize_symbol(x) for x in universe}]
        open_norm_symbols: set[str] = set()
        if options.get("auto_trade"):
            try:
                open_norm_symbols = {
                    normalize_symbol(p.get("symbol", ""))
                    for p in OrderExecutionService.get_open_positions()
                    if p.get("symbol")
                }
            except Exception:
                open_norm_symbols = set()

        flips: list[str] = []
        pair_telemetry: list[dict] = []
        new_events: list[dict] = []
        scan_started_iso = timezone.now().isoformat()

        STATUS_PRIORITY = {
            "EXECUTED": 0,
            "REJECTED": 1,
            "SIGNAL_ONLY": 2,
            "HOLDING_ALIGNED": 3,
            "ALMOST_READY": 4,
            "BLOCKED_NEWS": 5,
            "BLOCKED_SESSION": 6,
            "WAITING": 7,
            "RANGING": 8,
            "CONFLICTED": 9,
            "ERROR": 10,
        }

        for sym in universe:
            checked_at = timezone.now().isoformat()
            try:
                mtf = MultiTimeframeService.analyze_top_down(sym, mode=scan_mode)
            except Exception as exc:
                self.stdout.write(f"{sym}: scan failed ({exc})")
                pair_telemetry.append({
                    "symbol": sym,
                    "mode": scan_mode,
                    "status": "ERROR",
                    "decision_reason": f"Market scan failed: {exc}",
                    "score": 0.0,
                    "quality": "ERROR",
                    "side": None,
                    "h4_bias": "UNKNOWN",
                    "h1_dir": "unknown",
                    "m15_dir": "unknown",
                    "m15_trigger": None,
                    "regime": None,
                    "news_blocked": False,
                    "news_reason": None,
                    "session_ok": True,
                    "session_reason": None,
                    "entry_price": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "calculated_qty": None,
                    "execution_status": None,
                    "execution_error": str(exc),
                    "ticket": None,
                    "checked_at": checked_at,
                })
                continue

            is_auto = bool(options.get("auto_trade"))
            blocked, reason, _ = EconomicCalendarService.is_news_blocked(
                sym, fail_closed_on_unverified=is_auto
            )
            session_ok, session_reason = SessionFilterService.is_symbol_tradeable_in_session(sym, session)
            is_crypto_sym = any(
                c in normalize_symbol(sym)
                for c in ("BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB")
            )
            if (
                session_ok
                and is_auto
                and not is_crypto_sym
                and profile_session_filter == "london_ny"
                and not bool(session.get("favorable_for_trading", True))
            ):
                session_ok = False
                session_reason = (
                    f"Active strategy profile requires London/NY liquidity session "
                    f"(currently {session.get('primary_session', 'Asian/Off-hours')})."
                )
            if edge_path and not allows_entry(edge_path, scan_mode, normalize_symbol(sym),
                                               mtf.get("entry_review"), timezone.now()):
                session_ok = False
                session_reason = "Adaptive filter closed or missing current MT5 evidence."
            aligned = bool(mtf["is_aligned"]) and not blocked and session_ok
            state_key = sym if scan_mode == "swing" else f"{scan_mode}:{sym}"
            prev = bool(state.get(state_key, {}).get("aligned", False))
            state[state_key] = {
                "aligned": aligned,
                "mode": scan_mode,
                "quality": mtf["confluence_quality"],
                "side": mtf["suggested_side"],
                "checked_at": checked_at,
            }

            h4_bias = str(mtf.get("macro_bias_4h") or "NEUTRAL")
            h1_dir = str((mtf.get("h1") or {}).get("direction") or "neutral")
            m15_info = mtf.get("m15") or {}
            m15_dir = str(m15_info.get("direction") or "neutral")
            m15_trigger = m15_info.get("trigger_type")
            score = float(mtf.get("composite_score") or 0.0)
            quality = str(mtf.get("confluence_quality") or "WAITING")
            side = mtf.get("suggested_side")
            rejection_reason = mtf.get("rejection_reason") or ""

            # Default classification before flip/execution outcomes
            entry_status = "WAITING"
            decision_reason = rejection_reason or f"{quality}: waiting for full timeframe alignment."
            calc_qty = None
            exec_status = None
            exec_error = None
            ticket = None

            if blocked and mtf["is_aligned"]:
                entry_status = "BLOCKED_NEWS"
                decision_reason = f"Setup aligned ({score:.0f}/100), blocked by News Shield: {reason or 'High-impact news window'}"
                self.stdout.write(f"{sym}: aligned but news-blocked ({reason})")
                new_events.append({
                    "timestamp": checked_at,
                    "level": "warning",
                    "symbol": sym,
                    "event": "BLOCKED_NEWS",
                    "message": decision_reason,
                })
            elif not session_ok and mtf["is_aligned"]:
                entry_status = "BLOCKED_SESSION"
                decision_reason = f"Setup aligned ({score:.0f}/100), paused by Session Gate: {session_reason or session.get('primary_session', 'Off-hours')}"
            elif aligned and not prev:
                direction = "long" if mtf["suggested_side"] == "buy" else "short"
                sig = AISignal.objects.create(
                    agent=agent,
                    symbol=sym,
                    timeframe="4h+1h+15m" if scan_mode == "swing" else "1h+15m",
                    direction=direction,
                    confidence=score / 100.0,
                    reasoning=(
                        f"SCAN FLIP ({scan_mode.upper()}) {sym}: {h4_bias} {quality} "
                        f"{score}/100 side={side} "
                        f"entry={mtf['entry_price']} SL={mtf['stop_loss']} TP={mtf['take_profit']} "
                        f"session={session['primary_session']} news=CLEAR"
                    ),
                    indicators={
                        "mode": scan_mode,
                        "macro_bias_4h": h4_bias,
                        "confluence_quality": quality,
                        "composite_score": score,
                        "entry_price": mtf["entry_price"],
                        "stop_loss": mtf["stop_loss"],
                        "take_profit": mtf["take_profit"],
                        "source": "scan_markets",
                        "h1": h1_dir,
                        "m15": m15_dir,
                        "trigger": m15_trigger,
                        "rsi": m15_info.get("rsi"),
                        "entry_review": mtf.get("entry_review"),
                    },
                    acted_on=False,
                )
                flips.append(f"{sym} {direction} ({score}) id={sig.id}")
                if not options.get("auto_trade"):
                    entry_status = "SIGNAL_ONLY"
                    decision_reason = f"Fresh {direction.upper()} flip ({score:.0f}/100) — Auto-Trade is PAUSED, alert logged only."
                    new_events.append({
                        "timestamp": checked_at,
                        "level": "info",
                        "symbol": sym,
                        "event": "SIGNAL_ONLY",
                        "message": decision_reason,
                    })
                elif edge_path and not allows_entry(edge_path, scan_mode, normalize_symbol(sym),
                                                     mtf.get("entry_review"), timezone.now()):
                    entry_status = "SIGNAL_ONLY"
                    decision_reason = "No current pair/session evidence for this setup. Auto-entry blocked."
                    new_events.append({"timestamp": checked_at, "level": "info", "symbol": sym,
                                       "event": "EDGE_BLOCKED", "message": decision_reason})
                elif score < 65:
                    entry_status = "SIGNAL_ONLY"
                    decision_reason = f"Fresh {direction.upper()} flip ({score:.0f}/100) — below 65/100 auto-trade threshold."
                    new_events.append({
                        "timestamp": checked_at,
                        "level": "info",
                        "symbol": sym,
                        "event": "LOW_SCORE",
                        "message": decision_reason,
                    })
                else:
                    norm_sym = normalize_symbol(sym)
                    if norm_sym in open_norm_symbols:
                        entry_status = "HOLDING_ALIGNED"
                        decision_reason = f"Fresh {direction.upper()} flip skipped — position already open on {sym} (duplicate guard)."
                        self.stdout.write(f"{sym}: skipped auto-trade (position already open — duplicate guard).")
                        new_events.append({
                            "timestamp": checked_at,
                            "level": "info",
                            "symbol": sym,
                            "event": "DUPLICATE_GUARD",
                            "message": decision_reason,
                        })
                    else:
                        calc_qty = RiskManager.calculate_position_size(
                            symbol=sym,
                            side=side,
                            current_price=float(mtf["entry_price"] or 0.0),
                            stop_loss=mtf["stop_loss"],
                        )
                        exec_res = OrderExecutionService.execute_order(
                            symbol=sym,
                            side=side,
                            qty=calc_qty,
                            stop_loss=mtf["stop_loss"],
                            take_profit=mtf["take_profit"],
                            agent=agent,
                            ai_reasoning=f"scan_markets ({scan_mode}) auto-trade flip {quality}",
                            origin="scanner", signal_id=str(sig.id),
                            **({"edge_review": mtf["entry_review"]} if edge_path else {}),
                        )
                        if exec_res.get("success"):
                            open_norm_symbols.add(norm_sym)
                            entry_status = "EXECUTED"
                            exec_status = exec_res.get("status") or "filled"
                            ticket = str(exec_res.get("order_id") or exec_res.get("ticket") or "")
                            decision_reason = (
                                f"Auto-traded {side.upper()} {exec_res.get('volume', calc_qty)} lot @ "
                                f"{exec_res.get('entry_price')} (SL {mtf['stop_loss']}, TP {mtf['take_profit']}) #{ticket}"
                            )
                            new_events.append({
                                "timestamp": checked_at,
                                "level": "success",
                                "symbol": sym,
                                "event": "EXECUTED",
                                "message": decision_reason,
                            })
                        else:
                            entry_status = "REJECTED"
                            exec_status = "rejected"
                            exec_error = str(exec_res.get("error") or "Execution rejected by risk/broker check.")
                            decision_reason = f"Flip triggered ({side.upper()} {score:.0f}/100) but order rejected: {exec_error}"
                            self.stdout.write(f"{sym}: auto-trade rejected ({exec_error})")
                            new_events.append({
                                "timestamp": checked_at,
                                "level": "error",
                                "symbol": sym,
                                "event": "REJECTED",
                                "message": decision_reason,
                            })
            elif aligned and prev:
                entry_status = "HOLDING_ALIGNED"
                direction_label = "LONG" if side == "buy" else "SHORT"
                decision_reason = (
                    f"Already aligned {direction_label} ({score:.0f}/100) from an earlier scan — "
                    f"bot only fires on fresh False→True flips to avoid chasing."
                )
            else:
                q_upper = quality.upper()
                if q_upper == "CONFLICTED":
                    entry_status = "CONFLICTED"
                    decision_reason = rejection_reason or f"Conflicted: 4H {h4_bias} vs 1H {h1_dir.upper()} / 15M {m15_dir.upper()}."
                elif q_upper == "RANGING":
                    entry_status = "RANGING"
                    decision_reason = rejection_reason or "4H market is consolidating/ranging — trend entries paused."
                else:
                    # Check if higher timeframes agree and we're just waiting on M15 trigger
                    h4_bull = h4_bias.upper() == "BULLISH"
                    h4_bear = h4_bias.upper() == "BEARISH"
                    htf_ready = (h4_bull and h1_dir == "long") or (h4_bear and h1_dir == "short")
                    if htf_ready:
                        entry_status = "ALMOST_READY"
                        wanted = "LONG" if h4_bull else "SHORT"
                        decision_reason = f"4H {h4_bias} + 1H {h1_dir.upper()} aligned — waiting for 15M {wanted} trigger."
                    else:
                        entry_status = "WAITING"
                        decision_reason = rejection_reason or f"Waiting: 4H {h4_bias}, 1H {h1_dir.upper()}, 15M {m15_dir.upper()}."

            pair_telemetry.append({
                "symbol": sym,
                "mode": scan_mode,
                "status": entry_status,
                "decision_reason": decision_reason,
                "score": round(score, 1),
                "quality": quality,
                "side": side,
                "h4_bias": h4_bias,
                "h1_dir": h1_dir,
                "m15_dir": m15_dir,
                "m15_trigger": m15_trigger,
                "regime": mtf.get("regime"),
                "news_blocked": bool(blocked),
                "news_reason": reason if blocked else None,
                "session_ok": bool(session_ok),
                "session_reason": session_reason if not session_ok else None,
                "entry_price": mtf.get("entry_price"),
                "stop_loss": mtf.get("stop_loss"),
                "take_profit": mtf.get("take_profit"),
                "calculated_qty": calc_qty,
                "execution_status": exec_status,
                "execution_error": exec_error,
                "ticket": ticket,
                "checked_at": checked_at,
            })

        pair_telemetry.sort(key=lambda item: (STATUS_PRIORITY.get(item["status"], 99), -float(item.get("score") or 0.0)))

        summary_counts = {
            "total": len(pair_telemetry),
            "executed": sum(1 for p in pair_telemetry if p["status"] == "EXECUTED"),
            "rejected": sum(1 for p in pair_telemetry if p["status"] == "REJECTED"),
            "readyOrAligned": sum(1 for p in pair_telemetry if p["status"] in ("SIGNAL_ONLY", "HOLDING_ALIGNED")),
            "almostReady": sum(1 for p in pair_telemetry if p["status"] == "ALMOST_READY"),
            "waiting": sum(1 for p in pair_telemetry if p["status"] == "WAITING"),
            "blocked": sum(1 for p in pair_telemetry if p["status"] in ("BLOCKED_NEWS", "BLOCKED_SESSION", "CONFLICTED", "RANGING", "ERROR")),
        }

        AppSetting.objects.update_or_create(key="scan_state", defaults={"value": state})
        AppSetting.objects.update_or_create(
            key="bot_scan_telemetry",
            defaults={
                "value": {
                    "edgeRestricted": bool(edge_path),
                    "scannedAt": scan_started_iso,
                    "completedAt": timezone.now().isoformat(),
                    "mode": scan_mode,
                    "autoTrade": bool(options.get("auto_trade")),
                    "session": session.get("primary_session", ""),
                    "summary": summary_counts,
                    "pairs": pair_telemetry,
                }
            },
        )

        # Append scan summary + notable events to rolling activity log (latest 40)
        try:
            log_row = AppSetting.objects.filter(key="bot_activity_log").first()
            existing_log = list(log_row.value) if (log_row and isinstance(log_row.value, list)) else []
        except Exception:
            existing_log = []

        scan_summary_msg = (
            f"Scanned {summary_counts['total']} pairs ({scan_mode.upper()}): "
            f"{summary_counts['executed']} executed, {summary_counts['rejected']} rejected, "
            f"{summary_counts['almostReady']} almost ready, {summary_counts['readyOrAligned']} aligned, "
            f"{summary_counts['waiting']} waiting, {summary_counts['blocked']} blocked/conflicted."
        )
        existing_log.append({
            "timestamp": timezone.now().isoformat(),
            "level": "info",
            "symbol": None,
            "event": "SCAN_COMPLETE",
            "message": scan_summary_msg,
        })
        existing_log.extend(new_events)
        AppSetting.objects.update_or_create(
            key="bot_activity_log",
            defaults={"value": existing_log[-40:]},
        )

        if flips:
            self.stdout.write(self.style.SUCCESS(f"Flips: {'; '.join(flips)}"))
        else:
            self.stdout.write("No flips (all WAITING/RANGING/CONFLICTED or already alerted).")
