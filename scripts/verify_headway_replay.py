"""Compare swing decisions on completed native and rebuilt Headway bars, no orders."""
import sys
from pathlib import Path
from datetime import datetime, timezone
import MetaTrader5 as mt


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def fetch():
    require(mt.initialize(timeout=5000), "Open the Headway terminal first")
    try:
        account = mt.account_info()

        def guard():
            a = mt.account_info()
            require(a and account and a.login == account.login and a.server == "Headway-Demo"
                    and a.currency == "USC" and a.trade_mode == mt.ACCOUNT_TRADE_MODE_DEMO,
                    "Expected Headway USC demo")

        def bars(frame, count):
            guard()
            data = mt.copy_rates_from_pos("BTCUSD", frame, 1, count)
            require(data is not None and len(data) == count, "Insufficient BTCUSD history")
            return [dict(time=datetime.fromtimestamp(int(r["time"]), timezone.utc).isoformat(),
                         open=float(r["open"]), high=float(r["high"]), low=float(r["low"]),
                         close=float(r["close"]), volume=int(r["tick_volume"]),
                         spreadPrice=int(r["spread"]) * point) for r in data]

        guard()
        point = mt.symbol_info("BTCUSD").point
        m15 = bars(mt.TIMEFRAME_M15, 8500)
        h1 = bars(mt.TIMEFRAME_H1, 2200)
        h4 = bars(mt.TIMEFRAME_H4, 550)
        guard()
        return m15, h1, h4
    finally:
        mt.shutdown()


def verify():
    m15, h1, h4 = fetch()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    import django
    from django.conf import settings
    settings.configure(INSTALLED_APPS=["django.contrib.auth","django.contrib.contenttypes","platform_api"],
                       SECRET_KEY="disposable")
    django.setup()
    from platform_api.services.backtests import _completed_groups, _swing_signal
    from platform_api.services.multi_timeframe import MultiTimeframeService

    native = {4: h1, 16: h4}
    rebuilt = {}
    for factor, series in native.items():
        ref = {b["time"]: b for b in series}
        rebuilt[factor] = list(_completed_groups(m15, factor, "15m"))
        for _, bar in rebuilt[factor]:
            require(bar["time"] in ref and all(ref[bar["time"]][k] == bar[k]
                    for k in ("open", "high", "low", "close")), f"OHLC mismatch at {bar['time']}")
        print(factor, "matching OHLC buckets", len(rebuilt[factor]), flush=True)
    native_signals = []
    checked = eligible = 0
    for index in range(len(m15) - 2048, len(m15)):
        exe = m15[index]
        at = datetime.fromisoformat(exe["time"]).timestamp()
        history = m15[index-300:index]
        # Use the previous completed spread as an estimate, never the future bar summary.
        bid = exe["open"]
        half = history[-1]["spreadPrice"] / 2
        higher = {n: [b for i, b in pairs if i < index][-300:] for n, pairs in rebuilt.items()}
        source = {n: [b for b in series if datetime.fromisoformat(b["time"]).timestamp()+900*n <= at][-300:]
                  for n, series in native.items()}
        expected = MultiTimeframeService.analyze_top_down("BTCUSD", completed={
            "4h": source[16], "1h": source[4], "15m": history}, quote={"bid": bid, "ask": bid+2*half})
        actual = _swing_signal("BTCUSD", history, higher[4], higher[16], bid+half, half)
        side = expected["suggested_side"] if expected.get("entry_review", {}).get("eligible") else None
        require((actual["side"], actual["regime"], actual["macro_bias"], actual["stop"], actual["target"]) ==
                (side, expected["regime"], expected["macro_bias_4h"], expected["stop_loss"], expected["take_profit"]),
                f"Decision mismatch at {exe['time']}")
        native_signals.append(dict(
            side=side, regime=expected["regime"], macro_bias=expected["macro_bias_4h"],
            direction=expected["m15"]["direction"], confidence=expected["m15"]["confidence_pct"]/100,
            trigger_type=expected["m15"]["trigger_type"], stop=expected["stop_loss"], target=expected["take_profit"],
            atr_distance=abs(expected["entry_price"] - expected["stop_loss"]) if side else 0))
        checked += 1
        eligible += int(side is not None)
    print("matching decisions", checked, "eligible", eligible, flush=True)

    # Run the same fill engine twice, changing only the source of scanner decisions.
    from unittest.mock import patch
    from platform_api.services import backtests
    bars = [dict(bar, priceBasis="bid", spreadPrice=m15[i-1]["spreadPrice"] if i else 0)
            for i, bar in enumerate(m15)]
    params = dict(startingBalance=10000, _scoreFrom=len(bars)-checked, feeRate=.001,
                  slippageRate=.0005, riskPct=.01, positionSizeFraction=.95)

    def replay():
        result = backtests._simulate_trend_breakout("BTCUSD", "15m", {}, params, bars)
        require(result["regimeStats"]["signalErrors"] == 0, "Invalid decision sequence")
        return [{k: v for k, v in trade.items() if k != "id"} for trade in result["trades"]]

    with patch.object(backtests, "_swing_signal", side_effect=native_signals) as decisions:
        reference = replay()
        require(decisions.call_count == checked, "Signal count mismatch")
    reconstructed = replay()
    require(reference and reference == reconstructed, "Simulated order sequence mismatch or empty sample")
    print("matching simulated entries and exits", len(reference))


if __name__ == "__main__":
    verify()
