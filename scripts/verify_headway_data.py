"""Read-only P1-17 probes in a disposable Django database."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import time
from unittest.mock import patch

import MetaTrader5 as mt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify():
    from django.conf import settings
    import django

    settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "platform_api"],
                       DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
                       USE_TZ=True, SECRET_KEY="temporary")
    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from platform_api.services import market_data as market, mt5_client as gateway
    from platform_api.services.market_data_snapshots import capture_range
    from platform_api.models import MarketDataCache

    call_command("migrate", verbosity=0)
    owner = get_user_model().objects.create(username="demo-replay")
    require(mt.initialize(timeout=5000), "Open the Headway demo first")
    original = mt.account_info()

    def guard():
        a = mt.account_info()
        require(a and original and a.login == original.login and a.server == "Headway-Demo"
                and a.currency == "USC" and a.trade_mode == mt.ACCOUNT_TRADE_MODE_DEMO,
                "Expected Headway-Demo USC")

    class Reader(gateway.MT5Client):
        def connect(self, *args, **kwargs):
            raise RuntimeError("No login or reconnect")

        def _ensure_ipc_ready(self):
            guard()
            return True

    visible = None
    try:
        guard()
        visible = mt.symbol_info("BTCUSD").visible
        require(mt.symbol_select("BTCUSD", True), "BTCUSD unavailable")
        reader = Reader(login="", password="", server="")
        reader._connected = True
        with patch.object(gateway, "get_mt5_client", return_value=reader):
            tick = mt.symbol_info_tick("BTCUSD")
            for _ in range(60):
                time.sleep(.25)
                current = mt.symbol_info_tick("BTCUSD")
                if current and tick and current.time_msc > tick.time_msc:
                    break
            q = market.routing_quote("BTCUSD", "mt5", venue="Headway-Demo", instrument="BTCUSD")
            print("Native bid/ask", q["bid"], q["ask"], q["timestamp"], flush=True)
            bars = market.get_candles("BTCUSD", "1m", 2, provider="mt5")
            require(MarketDataCache.objects.get().feed_key == "mt5|Headway-Demo|BTCUSD", "Cache key")
            require(bars[1]["spreadPrice"] == bars[0]["point"] * bars[0]["spreadPoints"], "Spread mismatch")
            end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            args = (owner, "BTCUSD", "15m", "mt5", end-timedelta(hours=24), end)
            one, two = capture_range(*args), capture_range(*args)
            require(one.pk == two.pk and one.candle_count == 96, "Snapshot mismatch")
            print("Repeated 96-bar range", one.content_sha256, one.validation_report, flush=True)
            guard()
            print("Positions", mt.positions_total(), "orders", mt.orders_total())
    finally:
        if visible is False:
            guard()
            mt.symbol_select("BTCUSD", False)
        mt.shutdown()


if __name__ == "__main__":
    verify()
