from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from platform_api.models import MarketDataCache, MarketDataSnapshot
from platform_api.services import market_data as md
from platform_api.services import mt5_client as gateway
from platform_api.services.backtests import run_backtest
from platform_api.services.market_data_quality import series_quality, validate_candles
from platform_api.services.market_data_snapshots import capture_range
from platform_api.services.quote_quality import validate_prices
from platform_api.defaults import DEFAULT_AGENT


def bar(at, **extra):
    return dict(dict(time=at.isoformat(), open=100, high=102, low=98, close=101, volume=9,
                     source="mt5", venue="Headway-Demo", instrument="BTCUSD",
                     feedKey="mt5|Headway-Demo|BTCUSD"), **extra)


class FeedTests(TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.end = self.now.replace(second=0, microsecond=0)
        self.bars = [bar(self.end - timedelta(minutes=i)) for i in (2, 1)]

    def test_cached_provider_and_venue_cannot_leak(self):
        client = MagicMock(_connected=True)
        client._resolve_symbol.return_value = "BTCUSD"
        terminal = MagicMock()
        account = SimpleNamespace(login=7, server="Headway-Demo")
        terminal.account_info.return_value = account
        with patch.object(gateway, "MT5_AVAILABLE", True), patch.object(gateway, "mt5", terminal), patch.object(
                gateway, "get_mt5_client", return_value=client), patch.object(
                md, "_fetch_mt5_bars", return_value=self.bars) as fetch, patch.object(
                md, "_fetch_alpaca_bars", return_value=[]) as other:
            for _ in range(2):
                self.assertEqual(md.get_candles("BTCUSD", "1m", 2, provider="mt5"), self.bars)
            fetch.assert_called_once()
            terminal.account_info.return_value = SimpleNamespace(login=8, server="Other-Demo")
            fetch.return_value = []
            for provider in ("mt5", "alpaca"):
                with self.assertRaises(md.MarketDataUnavailableError):
                    md.get_candles("BTCUSD", "1m", 2, provider=provider)
            other.assert_called_once()
            self.assertEqual(MarketDataCache.objects.count(), 1)

    def test_estimated_quotes_never_route(self):
        with patch.object(md, "get_candles", return_value=self.bars), patch.object(
                md, "executable_quote", side_effect=ValueError()):
            estimated = md.get_forex_quote("BTCUSD")
        self.assertFalse(estimated["executable"])
        with patch.object(md, "get_candles", return_value=self.bars), patch.object(
                md, "executable_quote", return_value=estimated):
            with self.assertRaises(md.MarketDataUnavailableError):
                md.routing_quote("BTCUSD", "mt5")

    def test_quote_age_and_geometry(self):
        for bid, ask, seconds in ((0, 2, 0), (2, 1, 0), (1, float("nan"), 0), (1, 2, 16), (1, 2, -3)):
            with self.assertRaises(ValueError):
                validate_prices(bid, ask, self.now-timedelta(seconds=seconds), self.now)
        validate_prices(1, 2, self.now, self.now)

    def test_route_requires_complete_and_matching_bars(self):
        quote = dict(source="mt5", executable=True, normalized_symbol="BTCUSD", venue="Headway-Demo",
                     instrument="BTCUSD", bid=99, ask=100, timestamp=self.now.isoformat())
        with patch.object(md, "get_candles", return_value=self.bars) as fetch, patch.object(
                md, "executable_quote", return_value=quote):
            self.assertEqual(md.routing_quote("BTCUSD", "mt5"), quote)
            with self.assertRaises(ValueError):
                md.routing_quote("BTCUSD", "mt5", venue="Other")
            for minutes in [(3, 2), (1, 0), (3, 1)]:
                fetch.return_value = [bar(self.end-timedelta(minutes=m)) for m in minutes]
                with self.assertRaises(ValueError):
                    md.routing_quote("BTCUSD", "mt5")

    def test_alpaca_pages_descending_exclude_forming_and_preserve_quote_currency(self):
        def record(i):
            return dict(t=(self.end-timedelta(minutes=i)).isoformat(), o=1, h=2, l=1, c=2, v=1)
        api = MagicMock()
        api._request.side_effect = [
            {"bars":{"BTC/USDT":[record(0), record(1)]}, "next_page_token":"second"},
            {"bars":{"BTC/USDT":[record(1), record(2)]}}]
        with patch.object(md, "get_alpaca_client", return_value=api):
            result = md._fetch_alpaca_bars("BTCUSDT", "1m", 2, end=self.end)
        self.assertEqual([b["time"] for b in result], [record(2)["t"], record(1)["t"]])
        self.assertEqual(api._request.call_args.kwargs["params"]["page_token"], "second")
        self.assertEqual(result[0]["instrument"], "BTC/USDT")
        with self.assertRaises(ValueError):
            md._alpaca_feed("EURUSD")

    def test_repeated_tokens_and_conflicting_bars_fail(self):
        item = dict(t=(self.end-timedelta(minutes=1)).isoformat(), o=1, h=2, l=1, c=2, v=1)
        for second in (item, dict(item, c=1)):
            api = MagicMock()
            api._request.side_effect = [dict(bars={"AAPL":[b]}, next_page_token="same") for b in (item, second)]
            with patch.object(md, "get_alpaca_client", return_value=api), self.assertRaises(ValueError):
                md._fetch_alpaca_bars("AAPL", "1m", 5, end=self.end)

    def test_stablecoin_display_does_not_change_order_instrument(self):
        self.assertEqual(md.format_display_symbol("BTCUSDT"), "BTC/USDT")
        self.assertEqual(md.format_display_symbol("ETHUSDC"), "ETH/USDC")

    def test_native_alpaca_quote_is_provider_timestamped(self):
        api = MagicMock()
        api._request.return_value = {"quotes":{"BTC/USD":dict(t=self.now.isoformat(), bp=100, ap=101)}}
        with patch.object(md, "get_alpaca_client", return_value=api):
            result = md.executable_quote("BTCUSD", "alpaca")
        self.assertEqual(result["timestamp"], self.now.isoformat())
        self.assertEqual(result["venue"], "crypto/us")

    def test_canonical_validation_and_untrusted_backtest(self):
        for changes in (dict(source="alpaca"), dict(venue="Other"), dict(time="2026-01-01T12:00:00"),
                        dict(spreadPrice=-1), dict(timestamp=1)):
            with self.assertRaises(ValueError):
                validate_candles([self.bars[0], dict(self.bars[1], **changes)])
        data = [bar(self.end-timedelta(hours=i)) for i in range(60, 0, -1)]
        payload = dict(symbol="BTCUSD", timeframe="1h", agent=DEFAULT_AGENT, candles=data)
        result = run_backtest(payload, data)
        self.assertFalse(result["validation"]["dataQuality"]["researchEligible"])

    def test_fx_weekend_and_crypto_gap(self):
        friday = datetime(2026, 1, 9, 21, tzinfo=timezone.utc)
        bars = [bar(friday), bar(friday + timedelta(hours=49))]
        self.assertEqual(series_quality(bars, "EURUSD", "1h")["unexpectedGaps"], 0)
        self.assertEqual(series_quality(bars, "BTCUSD", "1h")["unexpectedGaps"], 1)
        self.assertFalse(series_quality(bars, "BTCUSD", "1h")["researchEligible"])

    def test_incomplete_range_never_persisted(self):
        user = get_user_model().objects.create(username="operator")
        args = (user, "BTCUSD", "1m", "mt5", self.end-timedelta(minutes=2), self.end)
        with patch.object(md, "_fetch_mt5_bars", return_value=self.bars[:1]) as fetch:
            with self.assertRaises(ValueError):
                capture_range(*args)
            self.assertFalse(MarketDataSnapshot.objects.exists())
            fetch.return_value = self.bars
            self.assertEqual(capture_range(*args).id, capture_range(*args).id)
