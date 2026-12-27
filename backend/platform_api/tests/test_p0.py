from django.conf import settings
from django.utils import timezone
"""Offline acceptance probes matching the December quant audit."""
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from django.test import TestCase, SimpleTestCase, override_settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.test import APIClient

from platform_api.models import TradeLog, Agent, AISignal
from platform_api.services import backtests as bt, strategy_screener as screen
from platform_api.services.approval import approved, fingerprint
from platform_api.services.fills import conversion, bracket, base_units
from platform_api.services.lifecycle import reconcile_entry, reconcile_exit
from platform_api.services.order_execution import OrderExecutionService as Desk
from platform_api.services.risk_manager import RiskManager
from platform_api.services.mt5_client import normalise_mt5_volume
from platform_api.management.commands.audit_strategy_edge import _classify_edge
from .test_backtest_engine import make_candles


STATS = dict(totalTrades=45, profitFactor=1.5, losses=17, expectancy=1, maxDrawdownPct=4, returnPct=10)


def replay(side, bars):
    data = [dict(open=100, high=101, low=99, close=100, time=c["time"]) for c in make_candles(61+len(bars))]
    for candle, changes in zip(data[61:], bars):
        candle.update(changes)
    signal = dict(side=side, regime="trending", macro_bias="neutral", direction="long", confidence=1, atr_distance=2)
    with patch("platform_api.services.trend_breakout.single_timeframe_signal", return_value=signal):
        return bt._simulate_trend_breakout("XAUUSD", "1h", {}, dict(startingBalance=10000,
            spreadPips=0, slippageRate=0, feeRate=0), data)["trades"]


class ResearchTests(SimpleTestCase):
    def test_p01_entry_bar_both_sides_and_stop_first(self):
        for side, bar, expected in [("buy", {"low": 95}, 98), ("sell", {"high": 105}, 102),
                                    ("buy", {"high": 105}, 104), ("sell", {"low": 95}, 96),
                                    ("buy", {"high": 105, "low": 95}, 98)]:
            with self.subTest(side=side, bar=bar):
                entry, exit = replay(side, [bar])
                self.assertEqual(entry["time"], exit["time"])
                self.assertEqual(exit["price"], expected)

    def test_p02_no_reentry_after_intrabar_stop(self):
        self.assertEqual(len(replay("buy", [{}, {"low": 95}])), 2)
        for playbook in screen.PLAYBOOKS:
            for side in ("buy", "sell"):
                bars = [dict(c, open=100, high=101, low=99, close=100) for c in make_candles(58)]
                bars[-1].update(low=75, high=125)
                features = screen.precompute_features(bars, "EURUSD")
                with patch.object(screen, "_playbook_signal_at", return_value=side) as signal:
                    stats = screen.simulate_playbook_fast(features, "EURUSD", playbook["id"], start_idx=55, end_idx=57)
                    self.assertEqual(signal.call_count, 1)
                    self.assertEqual(stats["losses"], 1)
                    signal.reset_mock()
                    features["lows"][56], features["highs"][56] = 75, 125
                    stats = screen.simulate_playbook_fast(features, "EURUSD", playbook["id"], start_idx=55, end_idx=56)
                    self.assertEqual(stats["losses"], 1)

    def test_p03_gap_and_execution_costs(self):
        self.assertEqual(replay("buy", [{}, dict(open=90, high=91, low=89, close=90)])[-1]["price"], 90)
        self.assertEqual(replay("sell", [{}, dict(open=110, high=111, low=109, close=110)])[-1]["price"], 110)
        for side, stop, target, opening, expected in [
            ("buy", 98, 104, 90, 89.81), ("sell", 102, 96, 110, 110.21),
            ("buy", 98, 104, 110, 103.796), ("sell", 102, 96, 90, 96.196)]:
            price, _ = bracket(dict(side=side, sl=stop, tp=target), opening, 120, 80, .1, .001)
            self.assertAlmostEqual(price, expected)

    def test_p04_account_currency_and_margin(self):
        self.assertAlmostEqual(15000 * conversion("USDJPY", 150, {}), 100)
        self.assertAlmostEqual(80 * conversion("EURGBP", .8, {"conversionRates": {"GBPUSD": 1.25}}), 100)
        with self.assertRaises(ValueError):
            conversion("EURGBP", .8, {})
        self.assertEqual(conversion("BTCUSD", 50000, {}), 1)
        self.assertEqual(conversion("XAUUSD", 2000, {}, "USC"), 100)
        contract = dict(contractSize=100, tickSize=.01, lotStep=.01, minLots=.01, maxLots=50, marginRate=.05)
        self.assertAlmostEqual(base_units(100, 200, 2000, 2, 1, contract), 2)
        self.assertEqual(base_units(1, 200, 2000, 2, 1, contract), 0)

    def test_p06_causal_warmup_and_net_performance(self):
        self.assertNotEqual(bt._walk_forward_verdict(3, 100, 70, -1, 50, 1, 3), "pass")
        self.assertNotEqual(bt._walk_forward_verdict(3, 100, 70, 1, 5, 1, 3), "pass")
        self.assertEqual(bt._walk_forward_verdict(3, 100, 70, 1, 50, 1, 3), "pass")
        candles = make_candles(517)
        with patch.object(bt, "_simulate_for_engine", wraps=bt._simulate_for_engine) as simulate:
            report = bt._calculate_walk_forward("EURUSD", "1h", {}, {"startingBalance": 10000}, candles, True)
        windows = report["windows"]
        self.assertGreaterEqual(len(windows), 3)
        for a, b in zip(windows, windows[1:]):
            self.assertLess(a["testEnd"], b["testStart"])
        for call, window in zip(simulate.call_args_list[1::2], windows):
            params, bars = call.args[3:5]
            self.assertEqual(bars[params["_scoreFrom"]]["time"], window["testStart"])
            self.assertEqual(bars[-1]["time"], window["testEnd"])

    def test_p07_one_frozen_winner_and_no_ranking_on_holdout(self):
        bars = [dict(c, source="mt5", venue="Headway-Demo", instrument="EURUSD",
                     feedKey="mt5|Headway-Demo|EURUSD") for c in make_candles(420)]
        with patch.object(screen, "simulate_playbook_fast", side_effect=[
                dict(STATS, returnPct=i) for i in range(len(screen.PLAYBOOKS))] + [dict(STATS, expectancy=-2)]) as sim:
            rows = screen.screen_strategy_edge(["EUR/USD"], timeframe="1h", candles_by_symbol={"EUR/USD": bars})["leaderboard"]
        self.assertEqual(sim.call_count, len(screen.PLAYBOOKS)+1)
        self.assertEqual(rows[0]["playbookId"], screen.PLAYBOOKS[-1]["id"])
        self.assertEqual(rows[0]["verdict"], "FAIL")
        self.assertTrue(rows[0]["configHash"])
        self.assertTrue(all(row["outOfSample"] is None for row in rows[1:]))
        self.assertFalse(screen.qualified(dict(STATS, totalTrades=5)))
        self.assertEqual(_classify_edge(55, 2, 12, 4, {"available": True, "verdict": "mixed"}), "KILL")

    def test_p10_lot_grid_never_upsizes(self):
        info = SimpleNamespace(volume_min=.01, volume_max=100, volume_step=.01)
        self.assertAlmostEqual(normalise_mt5_volume(1 / 100, info), .01)
        self.assertAlmostEqual(normalise_mt5_volume(100 / 100, info), 1.)
        with self.assertRaises(ValueError):
            normalise_mt5_volume(.009, info)

    def test_p10_native_margin_risk_and_p13_partial_fill(self):
        from platform_api.services import mt5_client as gateway
        terminal = MagicMock(ACCOUNT_TRADE_MODE_DEMO=0, ACCOUNT_TRADE_MODE_REAL=2, TRADE_RETCODE_DONE=10009, TRADE_RETCODE_DONE_PARTIAL=10010, ORDER_TYPE_BUY=0)
        terminal.symbol_info.return_value = SimpleNamespace(trade_contract_size=100, digits=2, point=.01,
            trade_tick_size=.01, trade_stops_level=0, volume_min=.01, volume_step=.01, volume_max=100)
        terminal.account_info.return_value = SimpleNamespace(login=7, server="Trial", trade_mode=0, equity=10000, margin_free=300, currency="USC")
        terminal.symbol_info_tick.return_value = SimpleNamespace(ask=2000, bid=1999, time=timezone.now().timestamp())
        terminal.positions_get.return_value = ()
        terminal.order_calc_profit.return_value = -100
        terminal.order_calc_margin.return_value = 301
        args = dict(symbol="XAUUSD", side="buy", volume=.029, contract_size=100, account_number="7",
                    stop_loss=1999, take_profit=2002)
        client = gateway.MT5Client.__new__(gateway.MT5Client)
        with patch.object(gateway, "mt5", terminal), patch.object(gateway, "MT5_AVAILABLE", True), \
                patch.object(client, "_ensure_ipc_ready", return_value=True), \
                patch.object(client, "_resolve_symbol", return_value="XAUUSD"):
            self.assertIn("margin", client.execute_order(**args)["error"])
            terminal.order_send.assert_not_called()
            terminal.order_calc_margin.return_value = 100
            terminal.order_calc_profit.return_value = -300
            self.assertFalse(client.execute_order(**args)["success"])
            terminal.order_send.assert_not_called()
            terminal.order_calc_profit.return_value = -100
            account = terminal.account_info.return_value
            for account.trade_mode in (1, 2):
                self.assertFalse(client.execute_order(**args)["success"])
            account.trade_mode = 0
            self.assertFalse(client.execute_order(**args, expected_mode="live")["success"])
            self.assertFalse(client.execute_order(**args, expected_server="Other")["success"])
            terminal.order_send.assert_not_called()
            terminal.order_send.side_effect = ConnectionResetError()
            self.assertTrue(client.execute_order(**args)["uncertain"])
            terminal.order_send.assert_called_once()
            terminal.order_send.side_effect = None
            for code in (10031, 10012):
                terminal.TRADE_RETCODE_CONNECTION = 10031
                terminal.TRADE_RETCODE_TIMEOUT = 10012
                terminal.order_send.reset_mock()
                terminal.order_send.return_value = SimpleNamespace(retcode=code, comment="offline")
                self.assertTrue(client.execute_order(**args)["uncertain"])
                terminal.order_send.assert_called_once()
            terminal.order_send.return_value = SimpleNamespace(retcode=10010, volume=.01, order=6, price=2000)
            pos = SimpleNamespace(ticket=6, type=0, symbol="XAUUSD", volume=.01, sl=1999, tp=2002, price_open=2000)
            terminal.positions_get.side_effect = [(), (pos,)]
            result = client.execute_order(**args)
            self.assertEqual(terminal.order_send.call_args.args[0]["volume"], .02)
            self.assertEqual(result["volume"], .01)
            self.assertTrue(result["partial"] and result["protection_verified"])

            pos.sl = 0
            terminal.positions_get.side_effect = [(), (pos,)]
            with patch.object(client, "close_position", return_value={"success": True}) as close:
                result = client.execute_order(**args)
                close.assert_called_once_with(6, expected_identity=("7", "Trial", "demo"))
                self.assertFalse(result["protection_verified"])
                self.assertTrue(result["protection_audit"]["emergency_close"]["success"])

    def test_p13_partial_close_and_outage_do_not_resend(self):
        from platform_api.services import mt5_client as gateway
        terminal = MagicMock(ACCOUNT_TRADE_MODE_DEMO=0, TRADE_RETCODE_DONE_PARTIAL=10010)
        terminal.account_info.return_value = SimpleNamespace(login=7, server="Headway-Demo", trade_mode=0)
        terminal.positions_get.return_value = [SimpleNamespace(ticket=8, type=0, symbol="BTCUSD", volume=.02)]
        terminal.symbol_info_tick.return_value = SimpleNamespace(bid=49000)
        client = gateway.MT5Client.__new__(gateway.MT5Client)
        with patch.object(gateway, "mt5", terminal), patch.object(gateway, "MT5_AVAILABLE", True), patch.object(
                client, "_ensure_ipc_ready", return_value=True):
            terminal.order_send.return_value = SimpleNamespace(retcode=10010, volume=.01, price=49000)
            result = client.close_position(8)
            self.assertTrue(result["partial"])
            self.assertFalse(result["success"])
            self.assertEqual(result["filled_qty"], .01)
            terminal.order_send.assert_called_once()
            terminal.order_send.reset_mock()
            terminal.order_send.side_effect = TimeoutError()
            self.assertTrue(client.close_position(8)["uncertain"])
            terminal.order_send.assert_called_once()
            terminal.history_deals_get.assert_not_called()

    def test_p11_exact_approval(self):
        args = ["v1", "EURUSD", "1h", {"rr": 2}]
        key = fingerprint(args)
        record = dict(frozenHash=key, independent=True, costsVerified=True, walkForward="pass",
                      report="offline-test", holdout=STATS)
        with override_settings(TRADEFLOW_APPROVALS={key: record}):
            self.assertTrue(approved(*args))
            for i, value in enumerate(["v2", "GBPUSD", "15m", {"rr": 3}]):
                other = args.copy()
                other[i] = value
                self.assertFalse(approved(*other))


class ExecutionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="auditor", email=settings.DJANGO_ADMIN_EMAIL, is_superuser=True, is_staff=True)
        self.agent = Agent.objects.create(owner=self.user, name="Audit", type="custom", strategies=[],
            reward_style="balanced", risk_tolerance=.01, holding_behavior="swing")
        self.order = dict(symbol="EUR/USD", side="buy", qty=2, stop_loss=98, take_profit=104, intent_key="case1")
        self.client_api = APIClient(enforce_csrf_checks=True)
        self.client_api.force_login(self.user)

    def test_p11_unapproved_orders_stop_before_submission(self):
        sig = AISignal.objects.create(agent=self.agent, symbol="EUR/USD", timeframe="1h", direction="long")
        for origin in ("agent", "scanner"):
            result = Desk.execute_order(**self.order, origin=origin, signal_id=str(sig.pk), agent=self.agent)
            self.assertIn("approval", result["error"])
        self.assertFalse(TradeLog.objects.exists())

    @override_settings(CSRF_TRUSTED_ORIGINS=["https://app.example.test"],
                       CSRF_COOKIE_SECURE=True, CSRF_COOKIE_SAMESITE="None")
    def test_p12_https_origin_checks(self):
        api = self.client_api
        token = api.get("/api/v1/admin/csrf", secure=True).json()["csrfToken"]
        self.assertTrue(api.cookies["csrftoken"]["secure"])
        self.assertEqual(api.cookies["csrftoken"]["samesite"], "None")
        with patch.object(Desk, "execute_order", return_value={"success": False, "error": "fixture"}) as send:
            for origin, count in [("https://other.example.test", 0), ("https://app.example.test", 1)]:
                response = api.post("/api/v1/trading/orders", self.order, format="json", secure=True,
                                    HTTP_ORIGIN=origin, HTTP_X_CSRFTOKEN=token, HTTP_IDEMPOTENCY_KEY="origin")
                self.assertEqual(response.status_code == 403, count == 0)
                self.assertEqual(send.call_count, count)

    def test_p12_csrf_and_bypass(self):
        api = self.client_api
        url = "/api/v1/trading/orders"
        self.assertEqual(api.post(url, self.order, format="json").status_code, 403)
        self.assertEqual(APIClient(enforce_csrf_checks=True).post("/api/v1/admin/session", {}).status_code, 403)
        token = api.get("/api/v1/admin/csrf").json()["csrfToken"]
        with patch.object(Desk, "execute_order") as send:
            response = api.post(url, dict(self.order, bypass_risk=True), format="json",
                                HTTP_X_CSRFTOKEN=token, HTTP_IDEMPOTENCY_KEY="test")
            self.assertEqual(response.status_code, 400)
            send.assert_not_called()

    def broker(self):
        client = MagicMock(mode="paper")
        for obj, name, value in [(Desk,"get_active_broker","alpaca"), (Desk,"_journal_snapshot",{}),
                                 (RiskManager,"assess_order",dict(approved=True, suggested_qty=2))]:
            self.enterContext(patch.object(obj, name, return_value=value))
        for name, value in [("order_execution.get_alpaca_client", client), ("market_data.routing_quote", {"ask":100, "bid":99, "timestamp":timezone.now().isoformat()}),
                            ("order_execution.get_candles", [dict(close=100, source="alpaca")])]:
            self.enterContext(patch("platform_api.services."+name, return_value=value))
        return client

    def test_p12_manual_and_chat_risk_denial(self):
        broker = self.broker()
        RiskManager.assess_order.return_value = dict(approved=False, reason="risk denied")
        for origin in ("manual", "chat"):
            self.assertEqual(Desk.execute_order(**self.order, origin=origin)["error"], "risk denied")
        broker.place_order.assert_not_called()

    def test_p13_restart_partial_protection_idempotency_and_close(self):
        broker = self.broker()
        def submit(**kw):
            self.assertEqual(TradeLog.objects.get().status, "submitting")
            return dict(id="entry", symbol="EURUSD", side="buy", client_order_id=kw["client_order_id"], status="accepted")
        broker.place_order.side_effect = submit
        self.assertTrue(Desk.execute_order(**self.order)["success"])
        row = TradeLog.objects.get()
        self.assertIsNone(row.entry_price)
        self.assertEqual(row.qty, 0)
        snap = dict(id="entry", symbol="EURUSD", side="buy", client_order_id=row.intent_key, status="partially_filled",
                    filled_avg_price=100, filled_qty=1)
        self.assertEqual(reconcile_entry(row.pk, snap).status, "partial")
        snap.update(status="filled", filled_qty=2)
        self.assertEqual(reconcile_entry(row.pk, snap).status, "unprotected")
        snap["legs"] = [dict(side="sell", qty=2, status="new", stop_price=98),
                        dict(side="sell", qty=2, status="new", type="limit", limit_price=104)]
        broker.bracket_snapshot.return_value = snap
        with patch("platform_api.management.commands.reconcile_orders.get_alpaca_client", return_value=broker):
            call_command("reconcile_orders")
        row.refresh_from_db()
        self.assertEqual(row.status, "open")
        self.assertFalse(Desk.execute_order(**self.order)["success"])
        self.assertEqual(broker.place_order.call_count, 1)
        broker.get_position.return_value = dict(qty=2, side="long")
        broker.close_position.return_value = dict(id="close", symbol="EURUSD", side="sell", status="accepted")
        Desk.close_position("EUR/USD")
        row.refresh_from_db()
        self.assertIsNone(row.exit_price)
        partial = dict(id="close", symbol="EURUSD", side="sell", filled_qty=1, filled_avg_price=101)
        for _ in range(2):
            self.assertEqual(reconcile_exit(row.pk, partial).qty, 1)
        done = reconcile_exit(row.pk, dict(partial, filled_qty=2, filled_avg_price=102))
        self.assertEqual((done.status, done.realized_pnl), ("closed", 4))

    def test_p07_report_is_reproducible_and_separates_holdout(self):
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from platform_api.models import BacktestRun
        bars = [dict(c, source="mt5") for c in make_candles(260)]
        with TemporaryDirectory() as folder, patch(
                "platform_api.management.commands.audit_strategy_edge.get_candles", return_value=bars):
            output = Path(folder) / "audit.md"
            call_command("audit_strategy_edge", symbols="EUR/USD", timeframes="1h", bars=260,
                         frozen_breakeven="off", output=str(output), stdout=StringIO())
            report = output.read_text(encoding="utf8")
            self.assertNotIn("Skipped / Errors", report)
            run = BacktestRun.objects.get()
            self.assertEqual(len(run.snapshot.candles), 208)
            self.assertIn(run.settings["configHash"], report)
            self.assertIn("totalTrades", run.settings["holdout"])
            self.assertEqual(run.validation["auditVerdict"], "KILL")

    def test_p13_partial_close_does_not_resubmit_or_touch_other_accounts(self):
        from platform_api.services import mt5_client
        client = MagicMock()
        client.get_account_overview.return_value = dict(mode="demo", accountNumber="7", server="Trial")
        client.close_position.return_value = dict(success=False, partial=True, filled_qty=.01)
        row = TradeLog.objects.create(symbol="BTC/USD", side="buy", qty=.02, mode="mt5_demo",
                    status="open", alpaca_order_id="MT5-8", execution_audit=dict(account="7", server="Trial"))
        with patch.object(Desk, "get_active_broker", return_value="mt5"), patch.object(
                mt5_client, "get_mt5_client", return_value=client):
            client.get_account_overview.return_value["server"] = "Other"
            self.assertIn("mismatch", Desk.close_position("MT5-8")["error"])
            client.close_position.assert_not_called()
            client.get_account_overview.return_value["server"] = "Trial"
            self.assertTrue(Desk.close_position("MT5-8")["partial"])
            self.assertIn("already", Desk.close_position("MT5-8")["error"])
            client.close_position.assert_called_once_with(8, expected_identity=("7", "Trial", "demo"))
        row.refresh_from_db()
        self.assertEqual(row.status, "closing")

    def test_p13_restart_recovers_mt5_by_account_and_comment_only(self):
        from platform_api.services import mt5_client
        row = TradeLog.objects.create(intent_key="recovery", symbol="EUR/USD", side="buy", qty=0,
            mode="mt5_demo", status="submitting",
            execution_audit=dict(account="7", broker_symbol="EURUSD", contract_size=100000))
        terminal = MagicMock()
        terminal.positions_get.return_value = [SimpleNamespace(ticket=8, comment="recovery",
            symbol="EURUSD", magic=100200, volume=.01, price_open=1.05)]
        client = MagicMock()
        with patch.object(mt5_client, "MT5_AVAILABLE", True), patch.object(mt5_client, "mt5", terminal), \
                patch.object(mt5_client, "get_mt5_client", return_value=client):
            client.get_account_overview.side_effect = [
                dict(mode="demo", accountNumber="8"), dict(mode="demo", accountNumber="7")]
            self.assertFalse(Desk.sync_closed_mt5_trade_logs()["complete"])
            client.get_account_overview.side_effect = None
            for account, state in [("8", "submitting"), ("7", "unprotected")]:
                client.get_account_overview.return_value = dict(mode="demo", accountNumber=account)
                Desk.sync_closed_mt5_trade_logs()
                row.refresh_from_db()
                self.assertEqual(row.status, state)
            for volume, expected in [(.005, 500), (.005, 500), (.01, 500)]:
                terminal.positions_get.return_value[0].volume = volume
                Desk.sync_closed_mt5_trade_logs()
                row.refresh_from_db()
                self.assertEqual(row.qty, expected)
                self.assertEqual(row.execution_audit["broker_volume"], .01)
                self.assertEqual(row.execution_audit["remaining_volume"], .005)
                self.assertEqual(row.status, "unprotected")
        for i, length in enumerate((24, 31)):
            key = str(i) * 40
            audit = dict(account="7", broker_symbol="EURUSD", contract_size=100000)
            if length == 24:
                audit["broker_comment"] = mt5_client.mt5_intent_comment(key)
            item = TradeLog.objects.create(intent_key=key, symbol="EUR/USD", side="buy", qty=0,
                mode="mt5_demo", status="submitting", execution_audit=audit)
            terminal.positions_get.return_value += [SimpleNamespace(ticket=10+i, comment=key[:length],
                symbol="EURUSD", magic=100200, volume=.01, price_open=1.05)]
            with patch.object(mt5_client, "MT5_AVAILABLE", True), patch.object(mt5_client, "mt5", terminal), \
                    patch.object(mt5_client, "get_mt5_client", return_value=client):
                Desk.sync_closed_mt5_trade_logs()
                item.refresh_from_db()
                self.assertEqual(item.alpaca_order_id, f"MT5-{10+i}")
                self.assertEqual(item.status, "unprotected")
        terminal.order_send.assert_not_called()

    def test_p13_refuses_ambiguous_symbol_close(self):
        client = self.broker()
        for oid in ("entry-1", "entry-2"):
            TradeLog.objects.create(alpaca_order_id=oid, symbol="EUR/USD", qty=1, side="buy", entry_price=100)
        self.assertFalse(Desk.close_position("EUR/USD")["success"])
        client.close_position.assert_not_called()
        self.assertEqual(TradeLog.objects.filter(status="open").count(), 2)

    def test_p13_replaying_original_entry_cannot_reverse_partial_close(self):
        row = TradeLog.objects.create(symbol="EUR/USD", side="buy", qty=2, entry_price=100, status="closing",
            execution_audit={"close_units": 2, "target_units": 1, "close_id": "close"})
        snap = dict(id="close", side="sell", symbol="EURUSD", filled_qty=1, filled_avg_price=104)
        reconcile_exit(row.pk, snap)
        refreshed = reconcile_entry(row.pk, dict(filled_qty=2, filled_avg_price=100))
        self.assertEqual((refreshed.qty, refreshed.realized_pnl, refreshed.status), (1, 4, "unprotected"))

    def test_p10_gold_quantity_is_explicit_at_risk_and_broker(self):
        self.broker()
        mt5 = MagicMock()
        mt5.instrument.return_value = SimpleNamespace(name="XAUUSD", trade_contract_size=100, volume_min=.01,
                                                      volume_step=.01, volume_max=50)
        mt5.get_account_overview.return_value = dict(accountNumber="7", currency="USD", mode="demo")
        mt5.execute_order.return_value = dict(success=False, error="fixture")
        with patch.object(Desk, "get_active_broker", return_value="mt5"), \
                patch("platform_api.services.mt5_client.get_mt5_client", return_value=mt5):
            for unit, expected in (("units", 1), ("lots", 100)):
                RiskManager.assess_order.return_value = dict(approved=True, suggested_qty=expected, max_risk_pct=1)
                Desk.execute_order(symbol="XAU/USD", side="buy", qty=1, stop_loss=98, take_profit=104,
                                   quantity_unit=unit, intent_key=unit)
                self.assertEqual(RiskManager.assess_order.call_args.kwargs["qty"], expected)
                self.assertEqual(mt5.execute_order.call_args.kwargs["volume"], expected / 100)
                comment = mt5.execute_order.call_args.kwargs["comment"]
                self.assertEqual(len(comment), 24)
                self.assertEqual(TradeLog.objects.get(intent_key__startswith=comment).execution_audit["broker_comment"], comment)

    def test_p10_headway_demo_cent_economics_and_fractional_cents(self):
        from platform_api.services import mt5_client as gateway
        info = SimpleNamespace(name="BTCUSD", trade_contract_size=1, volume_min=.01,
                               volume_step=.01, volume_max=50, currency_profit="USD",
                               trade_tick_value_loss=.01, trade_tick_size=.01)
        overview = dict(accountNumber="7", currency="USC", server="Headway-Demo", mode="demo")
        self.broker()
        client = MagicMock()
        client.instrument.return_value = info
        client.get_account_overview.return_value = overview
        client.execute_order.return_value = dict(success=False, error="fixture")
        RiskManager.assess_order.return_value = dict(approved=True, suggested_qty=.0001, max_risk_pct=1)
        with patch.object(Desk, "get_active_broker", return_value="mt5"), patch.object(
                gateway, "get_mt5_client", return_value=client):
            Desk.execute_order(symbol="BTC/USD", side="buy", qty=.01, stop_loss=98,
                               take_profit=104, quantity_unit="lots", intent_key="cent")
            self.assertAlmostEqual(RiskManager.assess_order.call_args.kwargs["qty"], .0001)
            self.assertEqual(client.execute_order.call_args.kwargs["volume"], .01)
            self.assertEqual(client.execute_order.call_args.kwargs["contract_size"], 1)
        info.trade_tick_value_loss = 0
        with self.assertRaises(ValueError):
            gateway.economic_contract_size(info, overview)
        terminal = MagicMock(DEAL_ENTRY_IN=0, DEAL_ENTRY_OUT=1)
        terminal.account_info.return_value = SimpleNamespace(currency="USC")
        terminal.history_orders_get.return_value = ()
        terminal.history_deals_get.return_value = [
            SimpleNamespace(entry=0, volume=.01, price=49398.74),
            SimpleNamespace(entry=1, volume=.01, price=49338.74, profit=-.60, commission=-.01)]
        adapter = gateway.MT5Client.__new__(gateway.MT5Client)
        adapter._connected = True
        with patch.object(gateway, "mt5", terminal), patch.object(gateway, "MT5_AVAILABLE", True):
            summary = adapter.get_closed_position_summary(8)
            self.assertEqual(summary["profit"], -.006)
            self.assertAlmostEqual(summary["profit"] - summary["fee_paid"], -.0061)
            self.assertEqual(summary["fee_paid"], .0001)

    def test_p04_usc_nominal_contract_vs_broker_losses(self):
        from platform_api.services.fills import effective_contract_size
        cases = [
            ("USDJPY", 100000, 162.053, 160.432, -10.10),
            ("EURGBP", 100000, .83808, .82970, -10.72),
            ("XAUUSD", 100, 3638.27, 3601.89, -36.38),
            ("BTCUSD", 1, 49330.81, 48837.50, -4.93),
            ("EURUSD", 100000, 1.07087, 1.06016, -10.71),
        ]
        bar = {"conversionRates":{"GBPUSD":1.27914}}
        for symbol, nominal, entry, stop, expected in cases:
            spec = dict(contractSize=nominal, payoutScale=.01, lotStep=.01, minLots=.01,
                        maxLots=10, tickSize=.00001, marginRate=.01)
            units = .01 * effective_contract_size(spec)
            rate = conversion(symbol, stop, bar, "USC")
            self.assertAlmostEqual((stop-entry)*units*rate, expected, delta=.0051)
            self.assertAlmostEqual(base_units(abs(expected)*1.01, 1e6, entry, entry-stop, rate, spec), units)
        with self.assertRaisesRegex(ValueError, "payoutScale"):
            bt._simulate_trend_breakout("EURUSD", "1h", {}, {"accountCurrency":"USC"}, make_candles())
