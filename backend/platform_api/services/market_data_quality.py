"""Provider-agnostic validation for canonical historical OHLCV candles."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import math


class MarketDataQualityError(ValueError):
    """Raised when a candle batch is not safe for research use."""


def _parse_time(candle, index):
    value = candle.get("time")
    if value is None and candle.get("timestamp") is not None:
        value = candle["timestamp"]
    if isinstance(value, bool):
        raise MarketDataQualityError("Boolean timestamp")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise MarketDataQualityError(f"Candle {index} has an invalid timestamp.")
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (ValueError, OverflowError, OSError) as exc:
            raise MarketDataQualityError("Timestamp is outside the supported range") from exc
    if not isinstance(value, str) or not value.strip():
        raise MarketDataQualityError(f"Candle {index} is missing its timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MarketDataQualityError(f"Candle {index} has an invalid timestamp.") from exc
    if parsed.tzinfo is None:
        raise MarketDataQualityError(f"Candle {index} timestamp must include a timezone.")
    return parsed


def validate_candles(candles):
    """Validate non-empty OHLCV data without silently repairing or dropping bars."""
    if not isinstance(candles, list) or not candles:
        raise MarketDataQualityError("A non-empty candle list is required.")

    previous_time = None
    sources = set()
    feeds = set()
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise MarketDataQualityError(f"Candle {index} must be an object.")

        values = {}
        for field in ("open", "high", "low", "close", "volume"):
            try:
                if isinstance(candle[field], bool):
                    raise ValueError
                value = float(candle[field])
            except (KeyError, TypeError, ValueError) as exc:
                raise MarketDataQualityError(
                    f"Candle {index} has an invalid {field} value."
                ) from exc
            if not math.isfinite(value):
                raise MarketDataQualityError(
                    f"Candle {index} has a non-finite {field} value."
                )
            values[field] = value

        prices = [values[name] for name in ("open", "high", "low", "close")]
        if min(prices) <= 0:
            raise MarketDataQualityError(f"Candle {index} prices must be positive.")
        if values["volume"] < 0:
            raise MarketDataQualityError(f"Candle {index} volume cannot be negative.")
        if values["high"] < max(values["open"], values["close"], values["low"]):
            raise MarketDataQualityError(f"Candle {index} has inconsistent OHLC high.")
        if values["low"] > min(values["open"], values["close"], values["high"]):
            raise MarketDataQualityError(f"Candle {index} has inconsistent OHLC low.")

        candle_time = _parse_time(candle, index)
        if previous_time is not None and candle_time <= previous_time:
            raise MarketDataQualityError(
                "Candle timestamps must be strictly increasing without duplicates."
            )
        previous_time = candle_time
        sources.add(str(candle.get("source", "unknown")))
        feeds.add(tuple(str(candle.get(k, "")) for k in ("venue", "instrument", "feedKey")))
        if "timestamp" in candle and "time" in candle:
            if _parse_time({"timestamp": candle["timestamp"]}, index) != candle_time:
                raise MarketDataQualityError("Conflicting bar timestamps")
        for key in ("spreadPrice", "feeRate", "slippageRate", "longFinancingPerUnit", "shortFinancingPerUnit"):
            if key in candle:
                v = candle[key]
                if (not isinstance(v, (int, float)) or not math.isfinite(v)
                        or (key == "spreadPrice" and v < 0)
                        or (key.endswith("Rate") and not 0 <= v < 1)):
                    raise MarketDataQualityError(f"Invalid {key} at candle {index}")
    if len(sources) != 1 or len(feeds) != 1:
        raise MarketDataQualityError("Mixed providers, venues or instruments")

    return {
        "valid": True,
        "count": len(candles),
        "first_time": candles[0].get("time", candles[0].get("timestamp")),
        "last_time": candles[-1].get("time", candles[-1].get("timestamp")),
        "source": next(iter(sources)) if len(sources) == 1 else "mixed",
    }


INTERVAL_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}


def _scheduled_closed(symbol, at, interval):
    # Conservative weekly boundaries. Unknown holidays and venue breaks need verification.
    local = at.astimezone(ZoneInfo("America/New_York"))
    day = local.weekday()
    currencies = {"EUR", "USD", "JPY", "GBP", "CHF", "AUD", "NZD", "CAD"}
    if len(symbol) == 6 and symbol[:3] in currencies and symbol[3:] in currencies:
        return day == 5 or (day == 4 and local.hour >= 17) or (day == 6 and local.hour < 17)
    if len(symbol) <= 5 and symbol.isalpha():
        end = (at + interval).astimezone(local.tzinfo)
        return day >= 5 or (interval < timedelta(days=1) and
                            (local.hour >= 16 or (end.date() == local.date() and end.hour*60+end.minute <= 570)))
    return False


def series_quality(candles, symbol, timeframe, *, now=None):
    """A valid chart is not necessarily safe for promotion or current execution."""
    summary = validate_candles(candles)
    step = timedelta(minutes=INTERVAL_MINUTES[timeframe])
    now = now or datetime.now(timezone.utc)
    symbol = symbol.upper().replace("/", "").replace("_", "").replace("-", "")
    first = candles[0]
    source = summary["source"]
    venue, instrument = first.get("venue"), first.get("instrument")
    identity = str(instrument).replace("/", "").upper()
    allowed = {symbol} if source != "mt5" else {symbol + suffix for suffix in ("", "M", "C", ".M", ".C")}
    verified = (source in ("mt5", "alpaca") and venue not in (None, "", "unverified")
                and identity in allowed and first.get("feedKey") == f"{source}|{venue}|{instrument}")
    times = [_parse_time(c, i).astimezone(timezone.utc) for i, c in enumerate(candles)]
    gaps = 0
    for a, b in zip(times, times[1:]):
        delta = b - a
        if delta == step:
            continue
        if delta % step or delta > timedelta(days=7) or any(
                not _scheduled_closed(symbol, a + n * step, step) for n in range(1, delta // step)):
            gaps += 1
    age = (now - times[-1] - step).total_seconds()
    return dict(verifiedFeed=bool(verified), unexpectedGaps=gaps, completed=age >= 0,
                current=0 <= age < step.total_seconds(),
                researchEligible=bool(verified and not gaps and age >= 0))
