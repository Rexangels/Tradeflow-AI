from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from platform_api.models import Agent, AppSetting, TradeLog
from platform_api.services.economic_calendar import EconomicCalendarService
from platform_api.services.multi_timeframe import MultiTimeframeService
from platform_api.services.mt5_client import MT5Client
from platform_api.services.order_execution import OrderExecutionService
from platform_api.services.risk_manager import RiskManager
from platform_api.services.trade_monitor import TradeMonitorService


class TradeFailureRemediationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="admin@tradeflow.local",
            email="admin@tradeflow.local",
            password="password123",
            is_staff=True,
        )
        self.agent = Agent.objects.create(
            owner=self.user,
            name="RemediationBot",
            type="custom",
            reward_style="balanced",
            risk_tolerance=0.01,
            holding_behavior="swing",
            strategies=[],
        )
        self.api = APIClient()
        self.api.force_authenticate(user=self.user)

    def test_mt5_auto_reconnects_when_positions_get_returns_none(self):
        client = MT5Client(login=None, password="", server="")
        client._connected = True
        fake_pos = SimpleNamespace(
            ticket=77, symbol="EURUSD", type=0, price_open=1.0800,
            price_current=1.0810, volume=0.02, profit=2.0,
            sl=1.0780, tp=1.0840, comment="TF", magic=100200, time=1700000000,
        )
        fake_acc = SimpleNamespace(
            login=12345, server="Exness-MT5Real", balance=300.0,
            equity=300.0, currency="USC", leverage=500, name="Trader",
        )
        fake_term = SimpleNamespace(connected=True)
        positions_calls = [None, [fake_pos]]
        fake_mt5 = SimpleNamespace(
            initialize=MagicMock(return_value=True),
            shutdown=MagicMock(),
            terminal_info=lambda: fake_term,
            account_info=lambda: fake_acc,
            positions_get=lambda: positions_calls.pop(0),
        )
        with patch("platform_api.services.mt5_client.MT5_AVAILABLE", True):
            with patch("platform_api.services.mt5_client.mt5", fake_mt5):
                positions = client.get_open_positions()

        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]["ticket"], 77)
        fake_mt5.initialize.assert_called_once()

    def test_positions_and_account_endpoints_return_structured_response_instead_of_500(self):
        with patch.object(OrderExecutionService, "get_open_positions", side_effect=RuntimeError("MT5 IPC offline")):
            with patch.object(OrderExecutionService, "get_account_overview", return_value={"broker": "mt5", "connected": False, "equity": 0.0}):
                pos_resp = self.api.get("/api/v1/trading/positions")
                acc_resp = self.api.get("/api/v1/trading/account")

        self.assertEqual(pos_resp.status_code, 503)
        self.assertFalse(pos_resp.json()["verified"])
        self.assertEqual(acc_resp.status_code, 200)
        self.assertFalse(acc_resp.json()["positionsVerified"])

    def test_economic_calendar_preserves_stale_cache_and_fails_closed_for_auto_trade(self):
        now = timezone.now()
        live_event = [{
            "title": "NFP", "country": "USD",
            "date": (now + timedelta(minutes=12)).isoformat(),
            "impact": "High", "forecast": "180K", "previous": "175K",
        }]
        EconomicCalendarService._CACHE = {
            "events_raw": live_event,
            "fetched_at": now - timedelta(hours=2),
            "source": "live_ff_mirror",
        }
        with patch.object(EconomicCalendarService, "_fetch_live_raw", side_effect=OSError("DNS failure")):
            blocked, reason, _ = EconomicCalendarService.is_news_blocked("EUR/USD", fail_closed_on_unverified=True)

        self.assertTrue(blocked)
        self.assertIn("NFP", reason)
        self.assertEqual(EconomicCalendarService.get_calendar_status()["source"], "live_ff_mirror_stale")

        # When completely uncached and offline, autonomous trading fails closed instead of trading blind
        EconomicCalendarService._CACHE = {"events_raw": [], "fetched_at": None, "source": "uninitialized"}
        with patch.object(EconomicCalendarService, "_fetch_live_raw", side_effect=OSError("DNS failure")):
            auto_blocked, auto_reason, _ = EconomicCalendarService.is_news_blocked("EUR/USD", fail_closed_on_unverified=True)
        self.assertTrue(auto_blocked)
        self.assertIn("UNVERIFIED", auto_reason)

    def test_sync_archives_stale_cross_mode_orphaned_demo_trades(self):
        orphan = TradeLog.objects.create(
            alpaca_order_id="MT5-808052791",
            agent=self.agent,
            symbol="ETH/USD",
            side="sell",
            qty=0.01,
            entry_price=2507.78,
            stop_loss=2538.42,
            take_profit=2448.12,
            status="open",
            mode="mt5_demo",
        )
        TradeLog.objects.filter(id=orphan.id).update(created_at=timezone.now() - timedelta(days=10))

        fake_client = MagicMock()
        fake_client.is_connected.return_value = True
        fake_client.get_account_overview.return_value = {"mode": "live", "connected": True}
        fake_client.get_closed_position_summary.return_value = None
        fake_mt5 = SimpleNamespace(positions_get=lambda: [])

        with patch("platform_api.services.mt5_client.MT5_AVAILABLE", True):
            with patch("platform_api.services.mt5_client.get_mt5_client", return_value=fake_client):
                with patch("platform_api.services.mt5_client.mt5", fake_mt5):
                    report = OrderExecutionService.sync_closed_mt5_trade_logs()

        orphan.refresh_from_db()
        self.assertEqual(report["archived_orphans"], 1)
        self.assertEqual(orphan.status, "uncertain")
        self.assertEqual(orphan.pnl_source, "unverified_orphan")
        self.assertIsNone(orphan.realized_pnl)

    def test_cross_currency_jpy_correlation_blocks_stacking_eurjpy_and_gbpjpy_shorts(self):
        RiskManager.update_rule("max_positions", 5)
        open_positions = [{"symbol": "EUR/JPY", "side": "sell", "unrealized_pnl": 0.0}]
        with patch.object(EconomicCalendarService, "is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False}):
                with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 207.60, "ask": 207.62}):
                    with patch.object(OrderExecutionService, "get_open_positions", return_value=open_positions):
                        res = RiskManager.assess_order(
                            symbol="GBP/JPY",
                            side="sell",
                            qty=0.02,
                            current_price=207.60,
                            stop_loss=208.00,
                            take_profit=206.80,
                            account_data={"broker": "mt5", "equity": 500.0, "leverage": 500, "isCentAccount": False},
                        )
        self.assertFalse(res["approved"])
        self.assertIn("Correlated JPY exposure limit", res["reason"])

    def test_post_sl_and_same_day_cooldown_blocks_whipsaw_reentries(self):
        TradeLog.objects.create(
            agent=self.agent,
            symbol="GBP/JPY",
            side="sell",
            qty=2000.0,
            entry_price=207.61,
            exit_price=207.83,
            stop_loss=207.83,
            take_profit=207.18,
            realized_pnl=-3.0,
            status="closed",
            exit_reason="sl",
            closed_at=timezone.now() - timedelta(minutes=35),
        )
        with patch.object(EconomicCalendarService, "is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False}):
                with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 207.70, "ask": 207.72}):
                    with patch.object(OrderExecutionService, "get_open_positions", return_value=[]):
                        res = RiskManager.assess_order(
                            symbol="GBP/JPY",
                            side="sell",
                            qty=0.02,
                            current_price=207.70,
                            stop_loss=208.10,
                            take_profit=206.90,
                            account_data={"broker": "mt5", "equity": 500.0, "leverage": 500, "isCentAccount": False},
                        )
        self.assertFalse(res["approved"])
        self.assertTrue(res.get("cooldown_active"))
        self.assertIn("cooldown", res["reason"].lower())

    def test_max_sl_distance_sanity_cap_rejects_cross_symbol_stop_loss_typo(self):
        # Reproduces Trade [8]: BTC/USD @ 60,246 with leaked USD/CHF stop_loss = 0.83274
        with patch.object(EconomicCalendarService, "is_news_blocked", return_value=(False, None, None)):
            with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value={"is_rollover": False, "is_weekend": False}):
                res = RiskManager.assess_order(
                    symbol="BTC/USD",
                    side="buy",
                    qty=0.05,
                    current_price=60246.32,
                    stop_loss=0.83274,
                    take_profit=180737.29,
                    account_data={"broker": "mt5", "equity": 1000.0, "leverage": 500, "isCentAccount": False},
                )
        self.assertFalse(res["approved"])
        self.assertIn("maximum sanity cap", res["reason"])

    def test_swing_stops_respect_h1_atr_and_structure_while_unstructured_momentum_stays_below_autotrade_gate(self):
        def fake_confluence(sym, timeframe="1h"):
            if timeframe == "4h":
                return {
                    "direction": "short", "confidence_pct": 88.0, "current_price": 1.0730,
                    "atr_pips": 45.0, "trigger_type": "trend_momentum",
                    "indicators": {"ema20": 1.0760, "ema50": 1.0800, "ema200": 1.0900, "rsi": 42.0, "atr": 0.0045},
                    "candles_series": [
                        {"open": 1.0900 - i * 0.0005, "high": 1.0905 - i * 0.0005, "low": 1.0895 - i * 0.0005, "close": 1.0898 - i * 0.0005}
                        for i in range(60)
                    ],
                }
            if timeframe == "1h":
                return {
                    "direction": "short", "confidence_pct": 88.0, "current_price": 1.0730,
                    "atr_pips": 24.0, "trigger_type": "trend_momentum",
                    "indicators": {"ema20": 1.0745, "ema50": 1.0765, "ema200": 1.0820, "rsi": 44.0, "macd_hist": -0.0005, "atr": 0.0024},
                    "candles_series": [],
                }
            # 15m bare trend_momentum (no pullback_rejection or donchian_breakout)
            return {
                "direction": "short", "confidence_pct": 78.0, "current_price": 1.0730,
                "atr_pips": 6.0, "trigger_type": "trend_momentum",
                "indicators": {"ema20": 1.0735, "ema50": 1.0742, "ema200": 1.0770, "rsi": 45.0, "atr": 0.0006},
                "candles_series": [
                    {"open": 1.0738, "high": 1.0745, "low": 1.0729, "close": 1.0730}
                    for _ in range(8)
                ],
            }

        with patch("platform_api.services.multi_timeframe.analyze_forex_confluence", side_effect=fake_confluence):
            with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 1.07300, "ask": 1.07308, "spread_pips": 0.8}):
                mtf = MultiTimeframeService.analyze_top_down("EUR/USD", mode="swing")

        self.assertTrue(mtf["is_aligned"])
        self.assertEqual(mtf["confluence_quality"], "CAUTION")
        self.assertLess(mtf["composite_score"], 65.0)
        # Stop distance must anchor to 1.0x H1 ATR (24 pips = 0.0024), never collapsing to 10 pips (0.0010)
        self.assertGreaterEqual(round(mtf["stop_loss"] - mtf["entry_price"], 5), 0.0024)

    def test_spread_aware_breakeven_uses_spread_plus_one_pip_not_five_bps(self):
        with patch("platform_api.services.market_data.get_forex_quote", return_value={"bid": 1.28350, "ask": 1.28358, "spread_pips": 0.8}):
            be_stop = TradeMonitorService.compute_breakeven_stop(
                "GBP/USD", "sell", avg_entry=1.28354, decimals=5, is_crypto=False, is_jpy=False
            )
        # 0.8 pip spread + 1.0 pip cushion = 1.8 pips below entry (1.28336), NOT 6.4 pips (1.28290)
        self.assertAlmostEqual(be_stop, 1.28336, places=5)

    def test_live_ungraduated_account_enforces_probation_risk_and_position_caps(self):
        # Fewer than 50 verified closed trades -> live account is capped at 0.5% target risk & max 2 open positions
        units = RiskManager.calculate_position_size(
            symbol="EUR/USD",
            side="sell",
            current_price=1.1000,
            stop_loss=1.1025,
            account_data={"broker": "mt5", "mode": "live", "equity": 10000.0, "isCentAccount": False},
        )
        # 0.5% of $10,000 = $50 risk / 25 pips ($250/lot) = 0.20 lots (half of un-gated 1% = 0.40 lots)
        self.assertAlmostEqual(units, 20000, places=2)

    def test_scan_markets_respects_active_profile_london_ny_session_filter(self):
        AppSetting.objects.create(
            key="active_strategy_profile",
            value={"playbook": "london_session_breakout", "sessionFilter": "london_ny"},
        )
        mtf = {
            "symbol": "EUR/USD", "macro_bias_4h": "BEARISH", "confluence_quality": "EXCELLENT",
            "composite_score": 94.0, "is_aligned": True, "suggested_side": "sell",
            "entry_price": 1.0730, "stop_loss": 1.0755, "take_profit": 1.0680, "rr_ratio": 2.0,
        }
        asian_session = {
            "primary_session": "Asian / Tokyo Session",
            "favorable_for_trading": False,
            "is_weekend": False,
            "is_rollover": False,
        }
        with patch.object(MultiTimeframeService, "analyze_top_down", return_value=mtf):
            with patch.object(EconomicCalendarService, "is_news_blocked", return_value=(False, None, None)):
                with patch("platform_api.services.session_filter.SessionFilterService.get_current_session_info", return_value=asian_session):
                    with patch.object(OrderExecutionService, "sync_closed_mt5_trade_logs", return_value={"connected": True, "synced": 0}):
                        with patch.object(TradeMonitorService, "auto_manage_open_positions", return_value={"checked": 0, "promoted_to_breakeven": []}):
                            with patch.object(OrderExecutionService, "execute_order") as mock_exec:
                                call_command("scan_markets", symbols="EUR/USD", auto_trade=True, mode="swing")

        mock_exec.assert_not_called()
        telemetry = AppSetting.objects.get(key="bot_scan_telemetry").value
        self.assertEqual(telemetry["pairs"][0]["status"], "BLOCKED_SESSION")
