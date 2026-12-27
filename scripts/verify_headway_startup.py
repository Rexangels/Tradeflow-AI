"""Replay one closed Headway demo ticket through fresh application startups, read-only."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone, timedelta

import MetaTrader5 as mt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def start(kind):
    require(os.environ.get("SQLITE_DB_PATH") and os.environ.get("HEADWAY_REPLAY") == "1" and kind in ("wsgi", "asgi"), "Expected isolated subprocess")
    from importlib import import_module
    os.environ["DATABASE_URL"] = ""
    from django.conf import settings
    require(Path(settings.DATABASES["default"]["NAME"]) == Path(os.environ["SQLITE_DB_PATH"]), "Isolated DB required")
    module = import_module("tradeflow_api." + kind)
    from platform_api.models import TradeLog
    row = TradeLog.objects.get()
    require(module.startup_ready and row.status == "closed" and row.realized_pnl == -.006,
            "Unexpected reconciliation result")
    require(row.closed_at.timestamp() == int(os.environ["EXPECTED_CLOSE"]), "Unexpected journal time")
    print(kind, row.status, row.realized_pnl, flush=True)


def verify():
    with tempfile.TemporaryDirectory() as work:
        db = str(Path(work) / "journal.sqlite3")
        os.environ.update(HEADWAY_REPLAY="1", SQLITE_DB_PATH=db, DATABASE_URL="", DJANGO_SETTINGS_MODULE="tradeflow_api.settings",
                          DJANGO_SECRET_KEY="disposable", TRADEFLOW_RESUME_FILTERED="0", BROKER_PRIMARY="mt5",
                          MT5_LOGIN="", MT5_PASSWORD="", MT5_FORCE_LOGIN="false")
        import django
        django.setup()
        from django.core.management import call_command
        from django.db import connections
        from platform_api.models import TradeLog

        require(Path(connections["default"].settings_dict["NAME"]) == Path(db), "Temporary DB required")
        call_command("migrate", verbosity=0)
        require(mt.initialize(timeout=5000), "Open Headway demo first")
        try:
            account = mt.account_info()
            require(account and account.server == "Headway-Demo" and account.currency == "USC"
                    and account.trade_mode == mt.ACCOUNT_TRADE_MODE_DEMO, "Wrong account")
            require(mt.positions_get() == () and mt.orders_get() == (), "Expected flat demo")
            start_time = datetime(2026, 12, 26, tzinfo=timezone.utc)
            deals = mt.history_deals_get(start_time, start_time + timedelta(days=3))
            entries = [d for d in deals or () if d.magic == 100200 and d.entry == mt.DEAL_ENTRY_IN
                       and d.symbol == "BTCUSD" and d.comment.startswith("p0") and abs(d.price-49398.74) < .001]
            require(len(entries) == 1, "Recorded demo entry unavailable")
            ticket = entries[0].position_id
            exits = [d for d in deals if d.position_id == ticket and d.entry == mt.DEAL_ENTRY_OUT]
            require(len(exits) == 1, "Expected one recorded close")
            os.environ["EXPECTED_CLOSE"] = str(exits[0].time - 7200)
        finally:
            mt.shutdown()
        for kind in ("wsgi", "asgi"):
            row, _ = TradeLog.objects.update_or_create(alpaca_order_id=f"MT5-{ticket}", defaults=dict(
                mode="mt5_demo", symbol="BTC/USD", side="buy", qty=.0001, entry_price=49398.74,
                status="closing", realized_pnl=None, closed_at=None,
                execution_audit=dict(account=str(account.login), server="Headway-Demo", broker_symbol="BTCUSD")))
            # This historical server snapshot encoded UTC+2 wall time.
            opened = datetime.fromtimestamp(entries[0].time, timezone.utc) - timedelta(hours=2)
            TradeLog.objects.filter(pk=row.pk).update(created_at=opened)
            connections.close_all()
            for _ in range(2):
                subprocess.run([sys.executable, __file__, kind], check=True, timeout=120)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        verify()
    else:
        start(sys.argv[1])
