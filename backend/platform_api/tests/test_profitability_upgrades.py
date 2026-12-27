from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from platform_api.defaults import DEFAULT_AGENT
from platform_api.models import Agent, AppSetting, TradeLog
from platform_api.services.alpaca_client import AlpacaAPIError
from platform_api.services.backtests import run_backtest
from platform_api.services.mt5_client import MT5Client
from platform_api.services.order_execution import OrderExecutionService
from platform_api.services.risk_manager import RiskManager
from platform_api.services.session_filter import SessionFilterService
from platform_api.services.trade_monitor import TradeMonitorService


def _make_trend_candles(count=420, drift=0.0005, start_price=1.0850, minutes=15):
    start = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)
    candles = []
    px = start_price
    for i in range(count):
        px += drift if i % 7 else -drift * 0.4
        candles.append({
            "time": (start + timedelta(minutes=minutes * i)).isoformat(),
            "open": px - 0.0002,
            "high": px + 0.0005,
            "low": px - 0.0005,
            "close": px,
            "volume": 1000.0,
            "source": "mt5",
        })
    return candles


class CapitalSafetyExecutionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="safety_tester")
        self.agent = Agent.objects.create(
            owner=self.user, name="SafetyBot", type="custom",
            reward_style="balanced", risk_tolerance=0.01,
            holding_behavior="swing", strategies=[],
        )

    @patch("platform_api.services.market_data.routing_quote")
    def test_alpaca_refuses_naked_fallback_when_bracket_rejected(self, _quote):
        _quote.return_value = dict(bid=99, ask=100, timestamp=timezone.now().isoformat())
        mock_client = MagicMock()
        mock_client.mode = "paper"
        mock_client.place_order.side_effect = AlpacaAPIError("bracket not supported")
        real_bars = [{"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 10, "source": "alpaca"}] * 2

        with patch.object(OrderExecutionService, "get_active_broker", return_value="alpaca"):
            with patch("platform_api.services.order_execution.get_candles", return_value=real_bars):
                with patch.object(OrderExecutionService, "_journal_snapshot", return_value={}):
                    with patch.object(RiskManager, "assess_order", return_value={"approved": True, "suggested_qty": 1.0, "reason": "ok"}):
                        with patch("platform_api.services.order_execution.get_alpaca_client", return_value=mock_client):
                            res = OrderExecutionService.execute_order(
                                symbol="BTC/USD", side="buy", qty=1.0,
                                stop_loss=98.0, take_profit=104.0, agent=self.agent,
                            )

        self.assertFalse(res["success"])
        self.assertIn("refusing unprotected fallback", res["error"])
        # Must NOT retry a second naked order
        self.assertEqual(mock_client.place_order.call_count, 1)

    def test_mt5_close_does_not_liquidate_unrelated_position(self):
        mock_mt5 = MagicMock()
        mock_mt5.get_open_positions.return_value = [{"ticket": 999, "symbol": "GBP/USD", "side": "buy"}]

        with patch.object(OrderExecutionService, "get_active_broker", return_value="mt5"):
            with patch("platform_api.services.mt5_client.get_mt5_client", return_value=mock_mt5):
                res = OrderExecutionService.close_position("EUR/USD")

        self.assertFalse(res["success"])
        self.assertIn("No open MT5 position found", res["error"])
        mock_mt5.close_position.assert_not_called()

    def test_mt5_cent_account_divides_open_position_profit_by_100(self):
        client = MT5Client(login=1, server="Exness-MT5Trial9")
        client._connected = True
        fake_pos = SimpleNamespace(
            ticket=42, symbol="EURUSDc", type=0, price_open=1.1000,
            price_current=1.1020, volume=0.01, profit=250.0,
            sl=1.0950, tp=1.1100, comment="TF", magic=100200, time=1700000000,
        )
        fake_acc = SimpleNamespace(currency="USC")
        fake_mt5 = SimpleNamespace(
            positions_get=lambda: [fake_pos],
            account_info=lambda: fake_acc,
        )
        with patch("platform_api.services.mt5_client.MT5_AVAILABLE", True):
            with patch("platform_api.services.mt5_client.mt5", fake_mt5):
                positions = client.get_open_positions()

        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]["unrealized_pnl"], 2.50)
        self.assertTrue(positions[0]["is_cent_account"])

    def test_mt5_connect_attaches_to_existing_session_without_logging_user_out(self):
        client = MT5Client(login=477536967, password="stale", server="Exness-MT5Trial9")
        fake_acc = SimpleNamespace(
            login=999888777, server="Exness-MT5Real", balance=500.0,
            equity=500.0, currency="USD", leverage=500, name="User",
        )
        fake_term = SimpleNamespace(connected=True)
        login_spy = MagicMock(return_value=False)
        fake_mt5 = SimpleNamespace(
            initialize=lambda **kw: True,
            account_info=lambda: fake_acc,
            terminal_info=lambda: fake_term,
            login=login_spy,
        )
        with patch("platform_api.services.mt5_client.MT5_AVAILABLE", True):
            with patch("platform_api.services.mt5_client.mt5", fake_mt5):
                res = client.connect()

        self.assertTrue(res["success"])
        self.assertEqual(res["login"], 999888777)
        login_spy.assert_not_called()

    def test_initial_stop_loss_preserved_after_breakeven_for_excursion_math(self):
        trade = TradeLog.objects.create(
            agent=self.agent, symbol="EUR/USD", side="buy", qty=1000.0,
            entry_price=1.0850, initial_stop_loss=1.0820, stop_loss=1.0820,
            take_profit=1.0910, status="open",
        )
        mock_positions = [{
            "symbol": "EUR/USD", "side": "buy", "qty": 0.01,
            "avg_entry_price": 1.0850, "current_price": 1.0890,
            "stop_loss": 1.0820, "take_profit": 1.0910,
        }]
        mock_protect = {"success": True, "placed_orders": [{"type": "breakeven", "stop_price": 1.0855, "id": "1"}]}
        with patch.object(OrderExecutionService, "get_open_positions", return_value=mock_positions):
            with patch.object(TradeMonitorService, "apply_protection", return_value=mock_protect):
                TradeMonitorService.auto_manage_open_positions(breakeven_trigger_r=1.0)

        trade.refresh_from_db()
        self.assertAlmostEqual(trade.stop_loss, 1.0855, places=4)
        self.assertAlmostEqual(trade.initial_stop_loss, 1.0820, places=4)

        # Excursion must divide by initial 30-pip risk (0.0030), not 5-pip breakeven buffer
        trade.created_at = timezone.now() - timedelta(hours=2)
        candles = [{"time": (trade.created_at + timedelta(minutes=1)).isoformat(), "open": 1.0850, "high": 1.0910, "low": 1.0840, "close": 1.0900}]
        with patch("platform_api.services.market_data.get_candles", return_value=candles):
            exc = OrderExecutionService._excursion_for_trade(trade)
        self.assertAlmostEqual(exc["mfe_r"], 2.0, places=1)


    def test_mt5_clock_corrected_from_same_ticket_only(self):
        opened = timezone.now() - timedelta(hours=4)
        trade = SimpleNamespace(created_at=opened, id=1)
        for offset in (0, 2, -3):
            broker = opened + timedelta(hours=offset)
            result = {"broker_entry_at": broker - timedelta(seconds=3),
                      "closed_at": broker + timedelta(minutes=15)}
            self.assertEqual(OrderExecutionService._journal_close_time(trade, result),
                             opened + timedelta(minutes=15))

    def test_partial_and_outside_candles_do_not_invent_gains(self):
        now = timezone.now()
        trade = SimpleNamespace(mode="paper", symbol="EUR/USD", created_at=now - timedelta(minutes=20),
                                closed_at=now, side="sell", entry_price=100, exit_price=101,
                                initial_stop_loss=101)
        candles = [{"time": (now + timedelta(minutes=m)).isoformat(), "low": 50, "high": 150}
                   for m in (-120, -10, 10)]
        with patch("platform_api.services.market_data.get_candles", return_value=candles):
            self.assertEqual(OrderExecutionService._excursion_for_trade(trade), {"mfe_r": 0, "mae_r": -1})

    def test_short_fast_move_then_reversal_uses_exact_ticket(self):
        trade = TradeLog.objects.create(
            agent=self.agent, mode="mt5_live", alpaca_order_id="MT5-22", symbol="GBP/JPY",
            side="sell", qty=0.01, entry_price=200, initial_stop_loss=201, stop_loss=201, status="open")
        position = {"ticket": 22, "symbol": "GBP/JPY", "side": "sell", "avg_entry_price": 200,
                    "current_price": 198.1, "stop_loss": 201, "take_profit": 198}
        with patch.object(OrderExecutionService, "get_open_positions", return_value=[position]), \
             patch("platform_api.services.mt5_client.get_mt5_client") as client:
            broker = client.return_value
            broker.get_open_positions.return_value = [dict(position, ticket=11), position]
            broker.update_protection.return_value = {"success": True}
            TradeMonitorService.auto_manage_open_positions(breakeven_trigger_r=1.25)
            broker.update_protection.assert_called_once_with(ticket=22, stop_loss=198.85, take_profit=198)
            position.update(current_price=198.7, stop_loss=198.85)
            TradeMonitorService.auto_manage_open_positions(breakeven_trigger_r=1.25)
            self.assertEqual(broker.update_protection.call_count, 1)
        trade.refresh_from_db()
        self.assertEqual(trade.mfe_r, 1.9)
        trade.exit_price = 198.86
        self.assertEqual(OrderExecutionService._excursion_for_trade(trade), {"mfe_r": 1.9, "mae_r": 0})

    def test_rejected_fast_trail_falls_back_to_breakeven(self):
        trade = TradeLog.objects.create(
            agent=self.agent, mode="mt5_live", alpaca_order_id="MT5-23", symbol="GBP/JPY",
            side="buy", qty=0.01, entry_price=200, initial_stop_loss=199, stop_loss=199, status="open")
        position = {"ticket": 23, "symbol": "GBP/JPY", "side": "buy", "avg_entry_price": 200,
                    "current_price": 201.9, "stop_loss": 199, "take_profit": 202}
        with patch.object(OrderExecutionService, "get_open_positions", return_value=[position]), \
             patch.object(TradeMonitorService, "apply_protection", side_effect=[
                 {"success": False, "error": "invalid stops"},
                 {"success": True, "placed_orders": [{"stop_price": 200.02}]},
             ]) as protect:
            TradeMonitorService.auto_manage_open_positions(breakeven_trigger_r=1.25)
            self.assertEqual(protect.call_count, 2)
            protect.assert_called_with("GBP/JPY", protect_type="breakeven", mt5_ticket=23)
        trade.refresh_from_db()
        self.assertEqual(trade.stop_loss, 200.02)
        self.assertEqual(trade.initial_stop_loss, 199)

    def test_missing_ticket_never_falls_through_to_other_broker(self):
        with patch("platform_api.services.mt5_client.get_mt5_client") as client, \
             patch("platform_api.services.trade_monitor.get_alpaca_client") as alpaca:
            client.return_value.get_open_positions.side_effect = [[], RuntimeError("offline")]
            for _ in range(2):
                result = TradeMonitorService.apply_protection("EUR/USD", "breakeven", mt5_ticket=7)
                self.assertFalse(result["success"])
            alpaca.assert_not_called()


class RiskAndMicrostructureTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="risk_tester")
        self.agent = Agent.objects.create(
            owner=self.user, name="RiskBot", type="custom",
            reward_style="balanced", risk_tolerance=0.01,
            holding_behavior="swing", strategies=[],
        )

    def test_daily_loss_circuit_breaker_includes_prior_day_trades_closed_today_and_unrealized(self):
        # Trade opened 2 days ago, closed TODAY for -$35 on $1000 equity (-3.5%)
        old_trade = TradeLog.objects.create(
            agent=self.agent, symbol="EUR/USD", side="buy", qty=1000.0,
            entry_price=1.0850, stop_loss=1.0820, status="closed",
            realized_pnl=-35.0, closed_at=timezone.now(),
        )
        TradeLog.objects.filter(id=old_trade.id).update(created_at=timezone.now() - timedelta(days=2))

        # Plus -$20 unrealized on an open position -> total -$55 (-5.5% > 5% limit)
        open_pos = [{"symbol": "GBP/USD", "side": "buy", "unrealized_pnl": -20.0}]
        with patch("platform_api.services.economic_calendar.EconomicCalendarService.is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False, "favorable_for_trading": True}):
                with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 1.0850, "ask": 1.0851}):
                    with patch.object(OrderExecutionService, "get_open_positions", return_value=open_pos):
                        res = RiskManager.assess_order(
                            symbol="USD/JPY", side="buy", qty=0.01,
                            current_price=150.0, stop_loss=149.50, take_profit=151.0,
                            account_data={"broker": "mt5", "equity": 1000.0, "leverage": 500, "isCentAccount": False},
                        )

        self.assertFalse(res["approved"])
        self.assertIn("Daily loss circuit breaker", res["reason"])

    def test_spread_to_sl_filter_blocks_expensive_entries(self):
        # 10-pip SL (0.0010), 3-pip spread (0.0003) -> 30% of SL > 15% max
        with patch("platform_api.services.economic_calendar.EconomicCalendarService.is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False, "favorable_for_trading": True}):
                with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 1.0850, "ask": 1.0853}):
                    res = RiskManager.assess_order(
                        symbol="EUR/USD", side="buy", qty=0.01,
                        current_price=1.0850, stop_loss=1.0840, take_profit=1.0870,
                        account_data={"broker": "mt5", "equity": 1000.0, "leverage": 500, "isCentAccount": False},
                    )

        self.assertFalse(res["approved"])
        self.assertIn("Live spread", res["reason"])

    def test_dynamic_position_sizing_scales_with_equity_and_stop_distance(self):
        # $10,000 equity, 1% target risk = $100 budget. 20-pip SL on EUR/USD (0.0020/unit) -> 50,000 units = 0.50 standard lots
        units = RiskManager.calculate_position_size(
            symbol="EUR/USD", side="buy", current_price=1.1000, stop_loss=1.0980,
            risk_pct=1.0,
            account_data={"broker": "mt5", "equity": 10000.0, "isCentAccount": False},
        )
        self.assertAlmostEqual(units, 50000, places=2)

    def test_weekend_session_blocks_forex_but_allows_crypto(self):
        weekend_info = {"is_weekend": True, "is_rollover": False, "favorable_for_trading": True, "current_utc_time": "12:00:00 UTC"}
        fx_ok, fx_reason = SessionFilterService.is_symbol_tradeable_in_session("EUR/USD", weekend_info)
        btc_ok, btc_reason = SessionFilterService.is_symbol_tradeable_in_session("BTC/USD", weekend_info)
        self.assertFalse(fx_ok)
        self.assertIn("weekend", fx_reason.lower())
        self.assertTrue(btc_ok)
        self.assertIsNone(btc_reason)

    def test_daily_profit_target_pause_entries_blocks_new_orders_once_realized_hit(self):
        RiskManager.update_rule("daily_profit_target_usd", 10.0)
        RiskManager.update_rule("daily_profit_target_mode", "pause_entries")
        TradeLog.objects.create(
            agent=self.agent, symbol="EUR/USD", side="buy", qty=1000.0,
            entry_price=1.0850, stop_loss=1.0820, status="closed",
            realized_pnl=10.50, closed_at=timezone.now(),
        )
        with patch("platform_api.services.economic_calendar.EconomicCalendarService.is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False, "favorable_for_trading": True}):
                with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 150.00, "ask": 150.01}):
                    with patch.object(OrderExecutionService, "get_open_positions", return_value=[]):
                        res = RiskManager.assess_order(
                            symbol="USD/JPY", side="buy", qty=0.01,
                            current_price=150.0, stop_loss=149.50, take_profit=151.0,
                            account_data={"broker": "mt5", "equity": 1000.0, "leverage": 500, "isCentAccount": False},
                        )
        self.assertFalse(res["approved"])
        self.assertTrue(res.get("daily_profit_locked"))
        self.assertIn("Daily profit target ($10.00) reached", res["reason"])

    def test_daily_profit_target_close_all_and_lock_closes_basket_when_combined_hits_target(self):
        RiskManager.update_rule("daily_profit_target_usd", 10.0)
        RiskManager.update_rule("daily_profit_target_mode", "close_all_and_lock")
        TradeLog.objects.create(
            agent=self.agent, symbol="EUR/USD", side="buy", qty=1000.0,
            entry_price=1.0850, stop_loss=1.0820, status="closed",
            realized_pnl=4.00, closed_at=timezone.now(),
        )
        open_positions = [
            {"symbol": "GBP/USD", "side": "buy", "unrealized_pnl": 3.50, "avg_entry_price": 1.25, "current_price": 1.26},
            {"symbol": "USD/JPY", "side": "sell", "unrealized_pnl": 3.00, "avg_entry_price": 150.0, "current_price": 149.7},
        ]
        with patch.object(OrderExecutionService, "get_open_positions", return_value=open_positions):
            with patch.object(OrderExecutionService, "close_position", return_value={"success": True}) as mock_close:
                res = TradeMonitorService.auto_manage_open_positions()
        self.assertTrue(res.get("daily_profit_target_hit"))
        self.assertEqual(mock_close.call_count, 2)
        self.assertEqual(len(res["closed_for_daily_target"]), 2)
        self.assertAlmostEqual(res["net_daily_pnl"], 10.50, places=2)


class MtfBacktestAndDaemonTests(TestCase):
    def test_15m_backtest_uses_true_mtf_parity_and_emits_trigger_breakdown(self):
        agent = {
            **DEFAULT_AGENT,
            "strategies": [{"id": "trend-breakout-v1", "name": "Trend Breakout v1", "description": "x", "enabled": True}],
        }
        result = run_backtest(
            {"symbol": "EURUSD", "timeframe": "15m", "agent": agent, "settings": {"startingBalance": 10000, "riskPct": 0.01}},
            _make_trend_candles(count=420, drift=0.0004, minutes=15),
        )
        self.assertEqual(result["regimeStats"]["parityMode"], "mtf_h4_h1_m15")
        self.assertIn("triggerBreakdown", result["validation"]["diagnostics"])

    def test_trading_loop_once_writes_heartbeat(self):
        with patch.object(OrderExecutionService, "sync_closed_mt5_trade_logs", return_value={"connected": True, "synced": 1}):
            with patch.object(TradeMonitorService, "auto_manage_open_positions", return_value={"checked": 2, "promoted_to_breakeven": []}):
                with patch("platform_api.management.commands.run_trading_loop.call_command") as mock_scan:
                    call_command("run_trading_loop", once=True, symbols="EUR/USD")
        mock_scan.assert_called_once()
        hb = AppSetting.objects.filter(key="trading_loop_heartbeat").first()
        self.assertIsNotNone(hb)
        self.assertEqual(hb.value["guardian"]["synced_closes"], 1)
        self.assertEqual(hb.value["guardian"]["positions_checked"], 2)


class SmartWatchlistChatTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="chat_scanner_tester")
        self.agent = Agent.objects.create(
            owner=self.user, name="ScanChatBot", type="custom",
            reward_style="balanced", risk_tolerance=0.01,
            holding_behavior="swing", strategies=[],
        )

    def test_open_ended_execute_scans_watchlist_and_routes_top_tradeable_pair(self):
        from platform_api.services.ai_orchestrator import _handle_trade_intents

        fake_scan = [
            {
                "symbol": "USD/JPY",
                "tradeable": True,
                "status": "TRADEABLE",
                "score": 94.0,
                "macro_bias_4h": "BULLISH",
                "regime": "trending",
                "h1_direction": "long",
                "m15_direction": "long",
                "m15_trigger": "pullback_rejection",
                "suggested_side": "buy",
                "entry_price": 150.00,
                "stop_loss": 149.70,
                "take_profit": 150.60,
                "rr_ratio": 2.0,
                "mtf": {
                    "is_aligned": True,
                    "suggested_side": "buy",
                    "entry_price": 150.00,
                    "stop_loss": 149.70,
                    "take_profit": 150.60,
                    "confluence_quality": "EXCELLENT",
                },
            },
            {
                "symbol": "EUR/USD",
                "tradeable": False,
                "status": "CONFLICTED",
                "score": 35.0,
                "macro_bias_4h": "BEARISH",
                "regime": "trending",
                "h1_direction": "long",
                "m15_direction": "long",
                "m15_trigger": "trend_momentum",
                "suggested_side": None,
                "entry_price": None,
                "stop_loss": None,
                "take_profit": None,
                "rr_ratio": 0.0,
                "mtf": {"is_aligned": False, "suggested_side": None, "confluence_quality": "CONFLICTED"},
            },
        ]

        with patch("platform_api.services.ai_orchestrator._scan_watchlist_opportunities", return_value=fake_scan):
            with patch.object(RiskManager, "calculate_position_size", return_value=0.15) as mock_size:
                with patch.object(OrderExecutionService, "get_active_broker", return_value="mt5"):
                    with patch.object(
                        OrderExecutionService,
                        "execute_order",
                        return_value={"success": True, "broker": "MetaTrader 5", "ticket": 777, "volume": 0.15, "entry_price": 150.00},
                    ) as mock_exec:
                        res = _handle_trade_intents(self.user, self.agent, "analyse and execute a possible trade on a 15 min time frame")

        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "execute_order")
        mock_size.assert_called_once()
        mock_exec.assert_called_once()
        self.assertEqual(mock_exec.call_args.kwargs["symbol"], "USD/JPY")
        self.assertEqual(mock_exec.call_args.kwargs["side"], "buy")
        self.assertEqual(mock_exec.call_args.kwargs["qty"], 0.15)

    def test_open_ended_execute_stands_down_with_full_watchlist_summary_when_none_aligned(self):
        from platform_api.services.ai_orchestrator import _handle_trade_intents

        fake_scan = [
            {
                "symbol": "EUR/USD", "tradeable": False, "status": "CONFLICTED", "score": 35.0,
                "macro_bias_4h": "BEARISH", "h1_direction": "long", "m15_direction": "long",
            },
            {
                "symbol": "GBP/USD", "tradeable": False, "status": "RANGING", "score": 42.0,
                "macro_bias_4h": "CONSOLIDATION", "h1_direction": "neutral", "m15_direction": "neutral",
            },
        ]
        with patch("platform_api.services.ai_orchestrator._scan_watchlist_opportunities", return_value=fake_scan):
            res = _handle_trade_intents(self.user, self.agent, "analyse and execute a possible trade on a 15 min time frame")

        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "execute_order_no_aligned_setup")
        self.assertIn("EUR/USD: CONFLICTED", res["summary"])
        self.assertIn("GBP/USD: RANGING", res["summary"])

    def test_trades_before_execute_word_order_triggers_scan_and_executes(self):
        from platform_api.services.ai_orchestrator import _handle_trade_intents

        fake_scan = [{
            "symbol": "NZD/USD", "mode": "intraday", "tradeable": True, "status": "TRADEABLE",
            "score": 92.0, "macro_bias_4h": "BEARISH", "h1_direction": "short", "m15_direction": "short",
            "suggested_side": "sell", "entry_price": 0.54786, "stop_loss": 0.54886, "take_profit": 0.54586,
            "mtf": {
                "is_aligned": True, "suggested_side": "sell", "entry_price": 0.54786,
                "stop_loss": 0.54886, "take_profit": 0.54586, "confluence_quality": "EXCELLENT",
            },
        }]
        with patch("platform_api.services.ai_orchestrator._scan_watchlist_opportunities", return_value=fake_scan):
            with patch.object(RiskManager, "calculate_position_size", return_value=0.05):
                with patch.object(OrderExecutionService, "get_active_broker", return_value="mt5"):
                    with patch.object(
                        OrderExecutionService,
                        "execute_order",
                        return_value={"success": True, "broker": "MetaTrader 5", "ticket": 888, "volume": 0.05, "entry_price": 0.54786},
                    ) as mock_exec:
                        res = _handle_trade_intents(
                            self.user, self.agent,
                            "look for profitable trades withing the 15min and 1hr time frame and execute",
                        )

        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "execute_order")
        mock_exec.assert_called_once()
        self.assertEqual(mock_exec.call_args.kwargs["symbol"], "NZD/USD")
        self.assertEqual(mock_exec.call_args.kwargs["side"], "sell")

    def test_extract_last_proposed_plan_parses_space_separated_stop_loss_and_take_profit(self):
        from platform_api.models import ChatMessage, ChatThread
        from platform_api.services.ai_orchestrator import _extract_last_proposed_plan

        thread = ChatThread.objects.create(owner=self.user, agent=self.agent, title="proposal")
        ChatMessage.objects.create(
            thread=thread,
            role="assistant",
            content=(
                "NZD/USD Intraday SELL Opportunity\n"
                "Side: SELL\n"
                "Entry: 0.54786\n"
                "Stop Loss: 0.54886 (10 pips)\n"
                "Take Profit: 0.54586 (20 pips)\n"
                "Quantity: 0.05 lot"
            ),
        )
        plan = _extract_last_proposed_plan(thread)
        self.assertEqual(plan["symbol"], "NZD/USD")
        self.assertEqual(plan["side"], "sell")
        self.assertAlmostEqual(plan["stop_loss"], 0.54886, places=5)
        self.assertAlmostEqual(plan["take_profit"], 0.54586, places=5)
        self.assertAlmostEqual(plan["qty"], 0.05, places=2)

    def test_existing_open_position_mention_does_not_hijack_proposed_symbol(self):
        from platform_api.models import ChatMessage, ChatThread
        from platform_api.services.ai_orchestrator import _extract_last_proposed_plan

        thread = ChatThread.objects.create(owner=self.user, agent=self.agent, title="btc-open")
        ChatMessage.objects.create(
            thread=thread,
            role="assistant",
            content=(
                "Based on the latest market scan, NZD/USD presents the strongest new trading opportunity. "
                "Your existing BTC/USD position continues to be managed.\n\n"
                "NZD/USD Institutional Analysis: SELL\n"
                "Actionable Trading Plan: YES. Execute a SELL order for 0.05 lot NZD/USD.\n"
                "Entry: 0.54751\nStop Loss (SL): 0.54851\nTake Profit (TP): 0.54551"
            ),
        )
        with patch.object(OrderExecutionService, "get_open_positions", return_value=[{"symbol": "BTC/USD", "side": "buy"}]):
            plan = _extract_last_proposed_plan(thread)

        self.assertEqual(plan["symbol"], "NZD/USD")
        self.assertEqual(plan["side"], "sell")
        self.assertAlmostEqual(plan["stop_loss"], 0.54851, places=5)
        self.assertAlmostEqual(plan["take_profit"], 0.54551, places=5)
        self.assertAlmostEqual(plan["qty"], 0.05, places=2)

    def test_scan_markets_duplicate_position_guard_skips_already_open_pair(self):
        mtf = {
            "symbol": "NZD/USD", "macro_bias_4h": "BEARISH", "confluence_quality": "EXCELLENT",
            "composite_score": 92.0, "is_aligned": True, "suggested_side": "sell",
            "entry_price": 0.5475, "stop_loss": 0.5485, "take_profit": 0.5455, "rr_ratio": 2.0,
        }
        with patch("platform_api.services.multi_timeframe.MultiTimeframeService.analyze_top_down", return_value=mtf):
            with patch("platform_api.services.economic_calendar.EconomicCalendarService.is_news_blocked", return_value=(False, None, None)):
                with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"primary_session": "London", "favorable_for_trading": True, "is_weekend": False, "is_rollover": False}):
                    with patch.object(OrderExecutionService, "sync_closed_mt5_trade_logs", return_value={"connected": True, "synced": 0}):
                        with patch.object(TradeMonitorService, "auto_manage_open_positions", return_value={"checked": 1, "promoted_to_breakeven": []}):
                            with patch.object(OrderExecutionService, "get_open_positions", return_value=[{"symbol": "NZD/USD", "side": "sell"}]):
                                with patch.object(OrderExecutionService, "execute_order") as mock_exec:
                                    call_command("scan_markets", symbols="NZD/USD", auto_trade=True, mode="intraday")

        mock_exec.assert_not_called()

    def test_in_process_trading_bot_start_and_stop(self):
        from platform_api.services.trading_bot import TradingBotManager

        with patch.object(OrderExecutionService, "sync_closed_mt5_trade_logs", return_value={"connected": True, "synced": 0}):
            with patch.object(TradeMonitorService, "auto_manage_open_positions", return_value={"checked": 0, "promoted_to_breakeven": []}):
                with patch("platform_api.services.trading_bot.call_command"):
                    started = TradingBotManager.start(auto_trade=True, mode="intraday", interval_seconds=5)
                    self.assertTrue(started["isAlive"])
                    self.assertTrue(started["autoTradeEnabled"])
                    self.assertEqual(started["mode"], "intraday")
                    stopped = TradingBotManager.stop()
                    self.assertFalse(stopped["isAlive"])

    def test_strategy_screener_runs_all_4_playbooks_with_oos_ranking_and_rejects_synthetic(self):
        from platform_api.services.strategy_screener import PLAYBOOKS, screen_strategy_edge

        real_candles = _make_trend_candles(count=420, drift=0.0004, start_price=1.0850, minutes=15)
        synth_candles = [{**c, "source": "synthetic_demo"} for c in real_candles]

        report = screen_strategy_edge(
            symbols=["EUR/USD", "GBP/USD"],
            timeframe="15m",
            limit=420,
            starting_balance=500.0,
            session_filter="all",
            candles_by_symbol={"EUR/USD": real_candles, "GBP/USD": synth_candles},
        )
        self.assertEqual(report["symbolsScanned"], 1)
        self.assertEqual(len(report["skipped"]), 1)
        self.assertEqual(report["skipped"][0]["symbol"], "GBP/USD")
        self.assertEqual(len(report["leaderboard"]), len(PLAYBOOKS))
        for row in report["leaderboard"]:
            self.assertIn(row["verdict"], ("PASS", "MARGINAL", "FAIL"))
            self.assertIn("outOfSample", row)
            self.assertIn("full", row)





