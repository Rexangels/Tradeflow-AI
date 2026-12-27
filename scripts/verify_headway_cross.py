"""Calculation only. Compare Headway demo cross rates with native USC stop loss."""
from contextlib import ExitStack
from math import isclose, isfinite
from pathlib import Path
import sys
import time

import MetaTrader5 as mt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def verify():
    from django.conf import settings
    import django

    settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "platform_api"],
                       SECRET_KEY="local-read-only-verification")
    django.setup()
    from platform_api.services.mt5_client import normalise_mt5_volume

    first = mt.account_info()

    def guard():
        account = mt.account_info()
        require(first and account and first.login == account.login and account.server == "Headway-Demo"
                and account.trade_mode == mt.ACCOUNT_TRADE_MODE_DEMO and account.currency == "USC"
                and mt.terminal_info().connected, "Connected Headway USC demo required")

    def restore(symbol):
        guard()
        mt.symbol_select(symbol, False)

    with ExitStack() as stack:
        for name in ("GBPUSD", "USDJPY", "EURGBP", "EURJPY"):
            guard()
            info = mt.symbol_info(name)
            require(info, name)
            if not info.visible:
                require(mt.symbol_select(name, True), name)
                stack.callback(restore, name)
        time.sleep(2)
        for symbol, conversion in (("EURGBP", "GBPUSD"), ("EURJPY", "USDJPY")):
            guard()
            info = mt.symbol_info(symbol)
            quote = mt.symbol_info_tick(symbol)
            fx = mt.symbol_info_tick(conversion)
            require(quote and fx and 0 < quote.bid <= quote.ask and 0 < fx.bid <= fx.ask, "Missing quote")
            require(info.trade_contract_size == 100000 and info.volume_min == info.volume_step == .01,
                    "Unexpected instrument specification")
            # A loss in GBP is bought at the ask. JPY is bought by selling USD at the bid.
            rate = fx.ask if conversion == "GBPUSD" else 1 / fx.bid
            unit_value = info.trade_contract_size * rate
            require(isclose(info.trade_tick_value_loss, info.trade_tick_size * unit_value, rel_tol=.0001),
                    "Tick loss does not match conversion")
            print(symbol, "calculation only, timestamps", quote.time, fx.time)
            for side, price, factor in ((mt.ORDER_TYPE_BUY, quote.ask, .99), (mt.ORDER_TYPE_SELL, quote.bid, 1.01)):
                stop = round(price * factor, info.digits)
                loss_per_lot = abs(price - stop) * unit_value
                for budget in (10, 15, 25):
                    guard()
                    try:
                        lots = normalise_mt5_volume(budget / loss_per_lot, info)
                    except ValueError:
                        require(loss_per_lot * info.volume_min > budget, "Unexpected sizing rejection")
                        print(side, budget, "below minimum")
                        continue
                    gross = mt.order_calc_profit(side, symbol, lots, price, stop)
                    margin = mt.order_calc_margin(side, symbol, lots, price)
                    guard()
                    require(gross is not None and -budget <= gross < 0 and margin and isfinite(margin)
                            and 0 < margin < first.margin_free, "Invalid loss or margin")
                    require(isclose(-gross, lots * loss_per_lot, abs_tol=.011), "Conversion mismatch")
                    print(side, budget, lots, round(-gross, 4), round(margin, 4))


if __name__ == "__main__":
    require(mt.initialize(r"C:\\Program Files\\MetaTrader 5\\terminal64.exe", timeout=5000), "Open MT5 first")
    try:
        verify()
    finally:
        mt.shutdown()
