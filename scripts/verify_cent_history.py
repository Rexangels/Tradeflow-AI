"""Read-only replay of the documented Headway USC demo deal. No login or order routing."""
from datetime import datetime, timedelta, timezone
from math import isclose
from pathlib import Path
import sys

import MetaTrader5 as mt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def verify():
    import django
    from django.conf import settings

    settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "platform_api"],
                       SECRET_KEY="disposable-read-only-check")
    django.setup()
    from platform_api.services.mt5_client import (
        MT5Client, account_identity, economic_contract_size, normalise_mt5_volume,
    )

    account = mt.account_info()
    identity = account_identity(account)
    require(identity and identity[1:] == ("Headway-Demo", "demo") and account.currency == "USC",
            "Expected Headway USC demo")

    def guard():
        current = mt.account_info()
        require(account_identity(current) == identity and current.currency == "USC", "Account changed")

    class ReadOnly(MT5Client):
        def connect(self, *args, **kwargs):
            raise RuntimeError("No automatic login")

        def _ensure_ipc_ready(self):
            guard()
            return True

    client = ReadOnly()
    client._connected = True
    start = datetime(2026, 12, 26, tzinfo=timezone.utc)
    guard()
    deals = mt.history_deals_get(start, start + timedelta(days=3))
    entries = [d for d in (deals or ()) if d.magic == 100200 and d.entry == mt.DEAL_ENTRY_IN
               and d.symbol == "BTCUSD" and d.comment.startswith("p0") and isclose(d.price, 49398.74)]
    require(len(entries) == 1, "Expected one matching historical demo entry")
    entry = entries[0]
    guard()
    info = mt.symbol_info(entry.symbol)
    require(info and info.trade_tick_value_loss > 0, "Load BTCUSD quotes in demo Market Watch")
    size = economic_contract_size(info, client.get_account_overview())
    require(isclose(size, .01) and entry.volume == info.volume_min == .01, "Contract drift")
    stop = 49098.74
    distance = entry.price - stop
    for budget, expected in [(3, .01), (5.99, .01), (6, .02)]:
        guard()
        lots = normalise_mt5_volume((budget / 100) / distance / size, info)
        require(isclose(lots, expected), "Unexpected lot rounding")
        loss = mt.order_calc_profit(mt.ORDER_TYPE_BUY, entry.symbol, lots, entry.price, stop)
        require(loss is not None and 0 < -loss <= budget and isclose(-loss, lots * distance * size * 100),
                "Native stop loss differs from approved risk")
        print("USC budget", budget, "lots", lots, "native loss", -loss)
    try:
        normalise_mt5_volume((2.99 / 100) / distance / size, info)
    except ValueError:
        print("Below-minimum budget rejected")
    else:
        raise RuntimeError("Below-minimum budget accepted")
    guard()
    summary = client.get_closed_position_summary(entry.position_id)
    guard()
    require(summary and isclose(summary["profit"], -.006) and summary["fee_paid"] == 0
            and isclose(summary["closed_price"], 49338.74), "Deal mismatch")
    print("Verified USD gross", summary["profit"], "fees", summary["fee_paid"])


if __name__ == "__main__":
    require(mt.initialize(r"C:\\Program Files\\MetaTrader 5\\terminal64.exe", timeout=5000), "Open MT5 first")
    try:
        verify()
    finally:
        mt.shutdown()
