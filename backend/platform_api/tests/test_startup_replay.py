from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase

from platform_api.models import TradeLog
from platform_api.services import backtests as bt, strategy_screener as screen, startup
from platform_api.services.fills import bar_costs
from platform_api.services.multi_timeframe import MultiTimeframeService
from .test_backtest_engine import make_candles
from .test_p0 import replay


class StartupTests(TestCase):
    def setUp(self):
        self.mt = MagicMock(ACCOUNT_TRADE_MODE_DEMO=0, ACCOUNT_TRADE_MODE_REAL=2)
        self.mt.account_info.return_value = SimpleNamespace(login=7, server="Headway-Demo", trade_mode=0, currency="USC")
        self.mt.orders_get.return_value = ()
        self.mt.positions_get.return_value = ()
        self.enterContext(patch.object(startup.gateway, "mt5", self.mt))
        self.enterContext(patch.object(startup.gateway, "MT5_AVAILABLE", True))
        self.enterContext(patch.object(startup.JournalReader, "get_account_overview", return_value=dict(
            accountNumber="7", mode="demo", server="Headway-Demo", currency="USC")))

    def seed(self, account="7"):
        return TradeLog.objects.create(mode="mt5_demo", symbol="BTC/USD", side="buy", qty=0,
            intent_key="startup", status="submitting", execution_audit=dict(
                account=account, server="Headway-Demo", broker_symbol="BTCUSD", contract_size=.01))

    def tearDown(self):
        self.mt.login.assert_not_called()
        self.mt.order_send.assert_not_called()

    def test_empty_and_wrong_account(self):
        self.assertTrue(startup.reconcile_on_startup())
        self.mt.initialize.assert_not_called()
        self.seed("8")
        self.assertFalse(startup.reconcile_on_startup())
        self.mt.history_deals_get.assert_not_called()

    def test_recovery_idempotent_and_quarantined(self):
        row = self.seed()
        self.mt.positions_get.return_value = [SimpleNamespace(
            ticket=6, symbol="BTCUSD", comment="startup", magic=100200, volume=.01, price_open=49000)]
        for _ in range(2):
            self.assertFalse(startup.reconcile_on_startup())
        row.refresh_from_db()
        self.assertEqual((row.status, row.alpaca_order_id, row.qty), ("unprotected", "MT5-6", .0001))
        self.assertEqual(len(row.execution_audit["events"]), 1)

    def test_open_ticket_requires_broker_protection(self):
        row = self.seed()
        row.status, row.alpaca_order_id, row.qty = "open", "MT5-6", .0001
        row.stop_loss, row.take_profit = 90, 120
        row.save()
        pos = SimpleNamespace(ticket=6, type=0, symbol="BTCUSD", magic=100200, volume=.01, sl=90, tp=120)
        self.mt.positions_get.return_value = (pos,)
        self.assertTrue(startup.reconcile_on_startup())
        pos.sl = 0
        self.assertFalse(startup.reconcile_on_startup())

    def test_status_poll_cannot_bypass_resume_guard(self):
        from platform_api.models import AppSetting
        from platform_api.services.trading_bot import TradingBotManager as Bot
        AppSetting.objects.create(key="trading_loop_heartbeat", value=dict(state="running", source="in_process_bot"))
        with patch("sys.argv", ["server"]), patch.object(startup, "reconcile_on_startup", return_value=False), patch.object(
                Bot, "start") as start, patch.object(Bot, "is_thread_running", return_value=False):
            self.assertTrue(Bot.get_status()["resumeBlocked"])
            start.assert_not_called()

    def test_disconnect_or_switch_rolls_back(self):
        row = self.seed()
        self.mt.positions_get.side_effect = [[SimpleNamespace(
            ticket=6, symbol="BTCUSD", comment="startup", magic=100200, volume=.01, price_open=49000)], None]
        with self.assertLogs(startup.log, level="ERROR"):
            self.assertFalse(startup.reconcile_on_startup())
            self.mt.account_info.return_value.trade_mode = 2
            self.assertFalse(startup.reconcile_on_startup())
        row.refresh_from_db()
        self.assertEqual(row.status, "submitting")
        self.assertIsNone(row.alpaca_order_id)


class ReplayTests(SimpleTestCase):
    def test_legacy_signals_wait_for_next_open_and_charge_costs(self):
        bars = make_candles(55)
        bars[31].update(open=100, spreadPrice=2)
        bars[32].update(open=110, spreadPrice=2, longFinancingPerUnit=1)
        for strategy in ("trend-following", "mean-reversion"):
            with patch.object(bt, "_should_buy", side_effect=lambda i, *_: i == 30), patch.object(
                    bt, "_should_sell", side_effect=lambda i, *_: i == 31):
                trades = bt._simulate_backtest("EURUSD", "1h", dict(strategies=[dict(id=strategy, enabled=True)]),
                    dict(startingBalance=1010, positionSizeFraction=.5, slippageRate=0, feeRate=0), bars)["trades"]
                self.assertEqual([t["time"] for t in trades], [bars[31]["time"], bars[32]["time"]])
                self.assertEqual([t["price"] for t in trades], [101, 109])
                self.assertEqual(trades[-1]["profit"], 35)

    def test_exit_extremes_never_include_post_stop_prices(self):
        for side in ("buy", "sell"):
            trade = replay(side, [dict(high=150, low=50)])[-1]
            self.assertEqual((trade["mfe"], trade["mae"]), (0, -2))
            self.assertEqual(trade["maeTime"], trade["time"])

    def test_eligible_swing_uses_scanner_levels_without_future_prices(self):
        bars = [dict(b, open=100, close=100, low=99, high=101, spreadPrice=2, priceBasis="bid")
                for b in make_candles(400)]
        for i, b in enumerate(bars):
            b["time"] = (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=15*i)).isoformat()
        decision = dict(entry_review={"eligible": True}, suggested_side="buy", entry_price=102,
                        regime="trending", macro_bias_4h="BULLISH", stop_loss=95, take_profit=116,
                        m15=dict(direction="long", confidence_pct=80, trigger_type="donchian_breakout"))
        with patch.object(MultiTimeframeService, "analyze_top_down", return_value=decision) as scanner:
            result = bt._simulate_trend_breakout("BTCUSD", "15m", {},
                dict(startingBalance=10000, slippageRate=0, feeRate=0), bars)
        first = result["trades"][0]
        self.assertEqual((first["price"], first["stopLoss"], first["takeProfit"]), (102, 95, 116))
        self.assertEqual(first["time"], bars[320]["time"])
        self.assertEqual(scanner.call_args_list[0].kwargs["quote"], {"bid": 100, "ask": 102})
        self.assertEqual(first["signalTime"], bars[319]["time"])

    def test_alignment_and_gaps(self):
        start = datetime(2026, 1, 1, 0, 15, tzinfo=timezone.utc)
        bars = [dict(bar, time=(start + timedelta(minutes=15*i)).isoformat())
                for i, bar in enumerate(make_candles(11))]
        resample = bt._resample_higher_timeframe
        self.assertEqual([b["time"] for b in resample(bars)], [bars[3]["time"], bars[7]["time"]])
        self.assertEqual(resample(bars[:3]), [])
        self.assertEqual(resample(bars[:6]), [])
        self.assertEqual(len(resample(bars[:4], offset_minutes=15)), 1)
        self.assertEqual([b["time"] for b in resample(bars[:4]+bars[5:])], [bars[7]["time"]])

    def test_mtf_replay_never_fetches_live_data(self):
        bars = make_candles(420)
        for i, bar in enumerate(bars):
            bar["time"] = (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i*15)).isoformat()
        with patch("platform_api.services.indicators.latest_price") as price, patch(
                "platform_api.services.indicators.get_candles") as fetch, patch(
                "platform_api.services.market_data.get_forex_quote") as quote:
            result = bt._simulate_trend_breakout("EURUSD", "15m", {}, dict(startingBalance=10000), bars)
            self.assertEqual(result["regimeStats"]["signalErrors"], 0)
            for fn in (price, fetch, quote):
                fn.assert_not_called()

    def test_signal_error_does_not_skip_stop_or_financing(self):
        bars = [dict(c, open=100, high=101, low=99, close=100) for c in make_candles(63)]
        bars[62].update(low=95, longFinancingPerUnit=.1)
        signal = dict(side="buy", regime="trending", macro_bias="neutral", direction="long", confidence=1, atr_distance=2)
        with patch("platform_api.services.trend_breakout.single_timeframe_signal", side_effect=[signal, ValueError()]):
            result = bt._simulate_trend_breakout("XAUUSD", "1h", {}, dict(
                startingBalance=10000, spreadPips=0, slippageRate=0, feeRate=0), bars)
        self.assertEqual(result["regimeStats"]["signalErrors"], 1)
        self.assertEqual(result["trades"][-1]["price"], 98)
        self.assertEqual(result["trades"][-1]["financing"], 5)
        self.assertEqual(result["metrics"]["totalProfit"], -105)

    def test_screener_terminal_liquidation_and_cost_validation(self):
        bars = [dict(c, open=100, high=101, low=99, close=100, spreadPrice=0, slippageRate=0)
                for c in make_candles(58)]
        bars[-1]["longFinancingPerUnit"] = 1
        feat = screen.precompute_features(bars, "EURUSD")
        with patch.object(screen, "_playbook_signal_at", return_value="buy"):
            result = screen.simulate_playbook_fast(feat, "EURUSD", "trend_pullback",
                start_idx=55, end_idx=57, starting_balance=1000, risk_pct=.1)
        self.assertEqual(result["terminalExits"], 1)
        self.assertEqual(result["netProfit"], -9.5)
        for invalid in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                bar_costs({"spreadPrice": invalid}, 0, 0, 0)
