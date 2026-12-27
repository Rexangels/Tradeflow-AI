from datetime import datetime, timedelta, timezone as dt_timezone
import hashlib
import json
from math import cos, sin
import logging
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.utils import timezone

from platform_api.models import MarketDataCache
from .alpaca_client import get_alpaca_client, AlpacaAPIError
from .market_data_quality import _parse_time, series_quality, INTERVAL_MINUTES
from .quote_quality import clock_offset, tick_time, validate_prices
from .market_data_quality import MarketDataQualityError, validate_candles

logger = logging.getLogger(__name__)

SUPPORTED_TIMEFRAMES = {"1m", "5m", "15m", "1h", "4h", "1d"}
TIMEFRAME_TO_MINUTES = INTERVAL_MINUTES

# Standard realistic baseline prices for Forex major & minor pairs
FOREX_BASE_PRICES = {
    "EURUSD": 1.0850,
    "GBPUSD": 1.2950,
    "USDJPY": 152.40,
    "USDCHF": 0.8850,
    "AUDUSD": 0.6550,
    "USDCAD": 1.3850,
    "NZDUSD": 0.5920,
    "EURGBP": 0.8380,
    "EURJPY": 165.35,
    "GBPJPY": 197.35,
    "AUDJPY": 99.85,
    "CADJPY": 110.05,
    "EURAUD": 1.6560,
    "EURCAD": 1.5030,
    "GBPAUD": 1.9770,
    "GBPCAD": 1.7940,
    # Equities & Crypto
    "AAPL": 336.64,
    "TSLA": 242.50,
    "NVDA": 138.25,
    "MSFT": 428.50,
    "AMZN": 186.40,
    "GOOGL": 165.80,
    "META": 585.00,
    "SPY": 584.20,
    "QQQ": 492.50,
    "BTCUSD": 63450.0,
    "ETHUSD": 2650.0,
}

# Typical spread in pips per pair
FOREX_SPREADS_PIPS = {
    "EURUSD": 0.8,
    "GBPUSD": 1.2,
    "USDJPY": 0.9,
    "USDCHF": 1.5,
    "AUDUSD": 1.1,
    "USDCAD": 1.4,
    "NZDUSD": 1.8,
    "EURGBP": 1.2,
    "EURJPY": 1.5,
    "GBPJPY": 2.2,
}


class MarketDataUnavailableError(ValueError):
    pass


SYNTHETIC_SOURCE = "synthetic_demo"


def candle_data_source(candles: list[dict]) -> str:
    """Return the common source for a candle batch, or ``unknown``.

    Source is deliberately stored on every candle, rather than only in an API
    response wrapper, so it survives the existing JSON cache and a user can
    never mistake generated bars for broker/provider history.
    """
    sources = {str(candle.get("source", "unknown")) for candle in candles}
    return sources.pop() if len(sources) == 1 else "mixed"


def _with_source(candles: list[dict], source: str) -> list[dict]:
    return [{**candle, "source": source} for candle in candles]


def normalize_symbol(symbol: str) -> str:
    """Normalize any symbol representation into clean uppercase format (e.g. EURUSD)."""
    return symbol.replace("/", "").replace("_", "").replace("-", "").upper()


def format_display_symbol(symbol: str) -> str:
    """Formats 'EURUSD' into 'EUR/USD', 'BTCUSD' into 'BTC/USD', etc."""
    norm = normalize_symbol(symbol)
    crypto_bases = {"BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB", "XAU", "XAG"}
    for base in crypto_bases:
        if norm in {base + suffix for suffix in ("USD", "USDT", "USDC")}:
            return f"{base}/{norm[len(base):]}"
        if norm == base:
            return f"{base}/USD"
    if len(norm) == 6:
        return f"{norm[:3]}/{norm[3:]}"
    return norm


def _alpaca_feed(norm):
    if len(norm) <= 5 and norm.isalpha() and norm not in {"BTC", "ETH", "LTC", "DOGE", "SOL", "XRP", "ADA", "BNB", "AVAX", "BCH", "LINK"}:
        return "stocks/iex", norm
    for quote in ("USDT", "USDC", "USD"):
        if norm.endswith(quote) and norm[:-len(quote)] in {"BTC", "ETH", "LTC", "DOGE", "SOL", "XRP", "ADA", "BNB", "AVAX", "BCH", "LINK"}:
            return "crypto/us", norm[:-len(quote)] + "/" + quote
    raise MarketDataUnavailableError("No matching Alpaca stock or crypto instrument")


def _mt5_context(symbol):
    from .mt5_client import get_mt5_client
    import MetaTrader5 as mt5
    client = get_mt5_client()
    if not client.is_connected():
        raise MarketDataUnavailableError("MT5 disconnected")
    actual = client._resolve_symbol(symbol)
    account = mt5.account_info()
    if not actual or not account:
        raise MarketDataUnavailableError("Unverified MT5 instrument or venue")
    return mt5, account, actual


def _check_session(mt5, before):
    current = mt5.account_info()
    if not current or (current.login, current.server) != (before.login, before.server):
        raise MarketDataUnavailableError("MT5 session changed during market data read")


def executable_quote(symbol, broker):
    norm = normalize_symbol(symbol)
    if broker == "mt5":
        mt5, account, instrument = _mt5_context(symbol)
        tick = mt5.symbol_info_tick(instrument)
        _check_session(mt5, account)
        if not tick:
            raise MarketDataUnavailableError("Missing MT5 tick")
        venue = account.server
        observed = tick_time(tick, venue)
        raw_time = tick.time
        bid, ask = float(tick.bid), float(tick.ask)
    elif broker == "alpaca":
        venue, instrument = _alpaca_feed(norm)
        params = {"symbols": instrument}
        if venue == "stocks/iex":
            endpoint = "/v2/stocks/quotes/latest"
            params["feed"] = "iex"
        else:
            endpoint = "/v1beta3/crypto/us/latest/quotes"
        response = get_alpaca_client()._request("GET", endpoint, params=params, is_data_api=True)
        q = response["quotes"][instrument]
        raw_time = q["t"]
        observed = _parse_time({"time": raw_time}, 0)
        bid, ask = float(q["bp"]), float(q["ap"])
    else:
        raise MarketDataUnavailableError("Unsupported quote provider")
    validate_prices(bid, ask, observed)
    pip = .01 if norm.endswith("JPY") else (.0001 if norm[:3] in {"AUD","EUR","GBP","USD","NZD","CAD","CHF"} else 1)
    return dict(symbol=format_display_symbol(norm), normalized_symbol=norm, source=broker,
                venue=venue, instrument=instrument, executable=True, timestamp=observed.isoformat(),
                providerTimestamp=raw_time, bid=bid, ask=ask, mid=(bid+ask)/2, spread_pips=round((ask-bid)/pip, 4))


def routing_quote(symbol, broker, *, venue=None, instrument=None):
    bars = get_candles(symbol, "1m", limit=2, provider=broker, force_refresh=True)
    quality = series_quality(bars, symbol, "1m")
    if len(bars) != 2 or not quality["researchEligible"] or not quality["current"]:
        raise MarketDataUnavailableError("Unverified, stale, forming or incomplete broker candles")
    quote = executable_quote(symbol, broker)
    if (quote.get("executable") is not True or quote.get("source") != broker
            or quote.get("normalized_symbol") != normalize_symbol(symbol)
            or (venue and quote.get("venue") != venue) or (instrument and quote.get("instrument") != instrument)
            or any(quote.get(k) != bars[-1].get(k) for k in ("venue", "instrument", "source"))):
        raise MarketDataUnavailableError("Order and quote feed mismatch")
    validate_prices(quote["bid"], quote["ask"], _parse_time({"time": quote["timestamp"]}, 0))
    return quote


def get_forex_quote(symbol: str) -> dict:
    from .order_execution import OrderExecutionService
    try:
        return executable_quote(symbol, OrderExecutionService.get_active_broker())
    except Exception:
        logger.warning("Native quote unavailable for %s. Display estimate only.", symbol)
    norm = normalize_symbol(symbol)
    bars = get_candles(norm, timeframe="1m", limit=2)
    mid = float(bars[-1]["close"])
    spread = FOREX_SPREADS_PIPS.get(norm, 1.2)
    half = spread * (.01 if norm.endswith("JPY") else .0001) / 2
    return dict(symbol=format_display_symbol(norm), normalized_symbol=norm, bid=mid-half, ask=mid+half,
                mid=mid, spread_pips=spread, source="candle_estimate", executable=False,
                timestamp=bars[-1]["time"])


def _fetch_mt5_bars(symbol: str, timeframe: str, limit: int, include_forming: bool = False, *, start=None, end=None) -> list[dict]:
    """
    Fetch real historical candles directly from connected Exness MT5 terminal.
    By default (include_forming=False), starts at pos=1 (last completed bar)
    so unclosed forming bars never cause mid-bar indicator repainting.
    """
    try:
        mt5, account, actual = _mt5_context(symbol)
        offset = clock_offset(account.server)
        tf_map = {
            "1m": mt5.TIMEFRAME_M1,
            "5m": mt5.TIMEFRAME_M5,
            "15m": mt5.TIMEFRAME_M15,
            "1h": mt5.TIMEFRAME_H1,
            "4h": mt5.TIMEFRAME_H4,
            "1d": mt5.TIMEFRAME_D1,
        }
        mt5_tf = tf_map.get(timeframe, mt5.TIMEFRAME_H1)
        start_pos = 0 if include_forming else 1
        if start is None:
            rates = mt5.copy_rates_from_pos(actual, mt5_tf, start_pos, limit)
        else:
            shift = timedelta(seconds=offset)
            rates = mt5.copy_rates_range(actual, mt5_tf, start + shift, end + shift - timedelta(seconds=1))
        # Never fall back from the last completed bar (pos=1) to pos=0:
        # pos=0 is the currently forming candle and can repaint during research.
        if rates is None or len(rates) == 0:
            return []
        candles = []
        info = mt5.symbol_info(actual) if hasattr(mt5, "symbol_info") else None
        point = float(getattr(info, "point", 0) or 0)
        bid_chart = getattr(info, "chart_mode", None) == getattr(mt5, "SYMBOL_CHART_MODE_BID", 0)
        previous_spread = None
        _check_session(mt5, account)
        for r in rates:
            stamp = int(r[0]) - offset
            if not include_forming and stamp + TIMEFRAME_TO_MINUTES[timeframe] * 60 > timezone.now().timestamp():
                raise MarketDataQualityError("MT5 returned a future or incomplete bar")
            dt = datetime.fromtimestamp(stamp, tz=dt_timezone.utc).isoformat()
            candles.append({
                "time": dt,
                "timestamp": stamp, "providerTimestamp": int(r[0]), "utcOffsetSeconds": offset,
                "instrument": actual, "venue": account.server,
                "spreadPoints": int(r[6]) if len(r) > 6 else None,
                "point": point,
                **({"priceBasis": "bid"} if bid_chart else {}),
                **({"spreadPrice": previous_spread} if previous_spread is not None else {}),
                "open": float(r[1]),
                "high": float(r[2]),
                "low": float(r[3]),
                "close": float(r[4]),
                "volume": int(r[5]),
            })
            # A completed bar's reported spread is only available to the next open.
            previous_spread = int(r[6]) * point if len(r) > 6 and point > 0 and int(r[6]) > 0 else None
        return _with_source(candles, "mt5")
    except Exception as exc:
        logger.warning("MT5 bars unavailable for %s (%s)", symbol, type(exc).__name__)
        return []


def get_candles(symbol: str, timeframe: str = "1h", limit: int = 500, force_refresh: bool = False,
                *, provider=None) -> list[dict]:
    """A pinned provider never falls through to another feed or synthetic data."""
    norm = normalize_symbol(symbol)
    if timeframe not in SUPPORTED_TIMEFRAMES or limit < 1 or provider not in (None, "mt5", "alpaca"):
        raise ValueError("Unsupported timeframe, limit or provider")
    base = dict(symbol=norm, timeframe=timeframe, limit=limit)
    ttl = timedelta(seconds=getattr(settings, "MARKET_DATA_CACHE_TTL_SECONDS", 60))
    demo = not provider and getattr(settings, "MARKET_DATA_FALLBACK_MODE", "strict").lower() == "synthetic"
    from .order_execution import OrderExecutionService
    preferred = provider or OrderExecutionService.get_active_broker()
    feeds = [provider] if provider else (["alpaca", "mt5"] if preferred == "alpaca" else ["mt5", "alpaca"])

    def save(bars, source, venue, instrument):
        key = "|".join((source, venue, instrument))
        if any(b.get("feedKey", key) != key or b.get("source", source) != source or b.get("venue", venue) != venue
               or b.get("instrument", instrument) != instrument for b in bars):
            raise MarketDataQualityError("Conflicting feed identity")
        tagged = [dict(b, source=source, venue=venue, instrument=instrument, feedKey=key) for b in bars]
        validate_candles(tagged)
        MarketDataCache.objects.update_or_create(**base, feed_key=key, defaults={"payload": tagged})
        return tagged

    def cached(source, venue, instrument):
        key = "|".join((source, venue, instrument))
        query = MarketDataCache.objects.filter(**base, feed_key=key)
        if source != SYNTHETIC_SOURCE:
            query = query.filter(updated_at__gte=timezone.now()-ttl)
        entry = query.first()
        if entry:
            try:
                validate_candles(entry.payload)
                if all((b.get("source"), b.get("venue"), b.get("instrument"), b.get("feedKey"))
                       == (source, venue, instrument, key) for b in entry.payload):
                    return entry.payload
            except MarketDataQualityError:
                logger.warning("Rejected invalid cache for %s", norm)
        return None

    for source in feeds:
        expected = None
        try:
            if source == "alpaca":
                expected = _alpaca_feed(norm)
            elif not force_refresh:
                from . import mt5_client as gateway
                client = gateway.get_mt5_client()
                current = gateway.mt5.account_info() if gateway.MT5_AVAILABLE and client._connected else None
                if current:
                    actual = client._resolve_symbol(norm)
                    if actual:
                        expected = current.server, actual
            if expected and not force_refresh:
                hit = cached(source, *expected)
                if hit:
                    if source == "mt5":
                        _check_session(gateway.mt5, current)
                    return hit
            fetch = _fetch_mt5_bars if source == "mt5" else _fetch_alpaca_bars
            bars = fetch(norm, timeframe, limit)
            if bars:
                if source == "mt5":
                    actual = bars[0]["venue"], bars[0]["instrument"]
                    if expected and actual != expected:
                        raise MarketDataQualityError("Session changed during fetch")
                    expected = actual
                return save(bars, source, *expected)
        except (ValueError, TypeError, KeyError, AttributeError, ImportError, OSError, AlpacaAPIError) as exc:
            logger.warning("Rejected %s data for %s: %s", source, norm, exc)
    if demo:
        return cached(SYNTHETIC_SOURCE, "local", norm) or save(
            _generate_forex_candles(norm, timeframe, limit), SYNTHETIC_SOURCE, "local", norm)
    raise MarketDataUnavailableError("Real market data is unavailable. Synthetic candles are disabled in strict mode.")


def market_data_quality_report(candles: list[dict], timeframe: str, now=None, *, symbol=None) -> dict:
    """Report raw gaps separately from session-aware research and routing checks."""
    summary = validate_candles(candles)
    if timeframe not in TIMEFRAME_TO_MINUTES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    timestamps = []
    for candle in candles:
        value = candle.get("time", candle.get("timestamp"))
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(value, tz=dt_timezone.utc)
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        timestamps.append(parsed.astimezone(dt_timezone.utc))

    interval = timedelta(minutes=TIMEFRAME_TO_MINUTES[timeframe])
    missing_intervals = 0
    gap_count = 0
    for previous, current in zip(timestamps, timestamps[1:]):
        delta = current - previous
        if delta > interval * 1.5:
            gap_count += 1
            missing_intervals += max(0, int(delta.total_seconds() // interval.total_seconds()) - 1)

    checked_at = now or timezone.now()
    checked_at = checked_at.astimezone(dt_timezone.utc)
    age_seconds = max(0.0, (checked_at - timestamps[-1]).total_seconds())
    stale_after_seconds = max(interval.total_seconds() * 3, 300)
    return {
        **summary,
        "timeframe": timeframe,
        "checked_at": checked_at.isoformat(),
        "latest_bar_age_seconds": round(age_seconds, 2),
        "freshness_threshold_seconds": stale_after_seconds,
        "freshness": "stale" if age_seconds > stale_after_seconds else "recent",
        "gap_count": gap_count,
        "missing_intervals_estimate": missing_intervals,
        "gap_policy": "weekly_session_filter" if symbol else "diagnostic_only_market_calendar_not_applied",
        **(series_quality(candles, symbol, timeframe, now=checked_at) if symbol else {}),
    }


def latest_price(symbol: str, timeframe: str = "1m") -> float:
    candles = get_candles(symbol, timeframe, limit=2)
    if not candles:
        raise MarketDataUnavailableError("No price available")
    return float(candles[-1]["close"])


def _fetch_alpaca_bars(symbol, timeframe, limit, *, start=None, end=None):
    """Page backwards through a fixed UTC window. Only complete bars can enter the result."""
    venue, instrument = _alpaca_feed(normalize_symbol(symbol))
    interval = timedelta(minutes=TIMEFRAME_TO_MINUTES[timeframe])
    now = timezone.now()
    cutoff = min(now, end) if end else now
    stock = venue == "stocks/iex"
    endpoint = "/v2/stocks/bars" if stock else "/v1beta3/crypto/us/bars"
    lower = start or cutoff - max(timedelta(days=10 if stock else 1), interval * (limit + 2) * (8 if stock else 2))
    if lower >= cutoff:
        raise MarketDataQualityError("Empty historical range")
    tf = {"1m":"1Min", "5m":"5Min", "15m":"15Min", "1h":"1Hour", "4h":"4Hour", "1d":"1Day"}
    params = dict(symbols=instrument, timeframe=tf[timeframe], limit=min(limit+1, 10000),
                  start=lower.isoformat(), end=cutoff.isoformat(), sort="desc")
    if stock:
        params.update(feed="iex", adjustment="raw")
    client = get_alpaca_client()
    seen = set()
    bars = {}
    for _ in range(100):
        data = client._request("GET", endpoint, params=dict(params), is_data_api=True)
        for b in data["bars"].get(instrument, []):
            at = _parse_time({"time": b["t"]}, 0)
            if at < lower or at + interval > cutoff:
                continue
            row = dict(time=at.isoformat(), open=float(b["o"]), high=float(b["h"]),
                       low=float(b["l"]), close=float(b["c"]), volume=float(b["v"]),
                       venue=venue, instrument=instrument, source="alpaca")
            if at in bars and bars[at] != row:
                raise MarketDataQualityError("Conflicting duplicate provider bar")
            bars[at] = row
        token = data.get("next_page_token")
        if not token or (start is None and len(bars) >= limit):
            break
        if token in seen:
            raise MarketDataQualityError("Repeated pagination token")
        seen.add(token)
        params["page_token"] = token
    else:
        raise MarketDataQualityError("Incomplete pagination")
    if start is not None and len(bars) > limit:
        raise MarketDataQualityError("Requested date range exceeds bar limit")
    return [bars[at] for at in sorted(bars)[-limit:]]


def _generate_forex_candles(symbol: str, timeframe: str, limit: int) -> list[dict]:
    """
    Generates realistic forex market candles with pip precision, volatility clustering,
    realistic high/low wicks, and macro trend cycles.
    """
    step_minutes = TIMEFRAME_TO_MINUTES.get(timeframe, 60)
    anchor = timezone.now().astimezone(dt_timezone.utc).replace(second=0, microsecond=0)

    # Base price from known lookup or deterministic hash
    is_jpy = "JPY" in symbol
    if symbol in FOREX_BASE_PRICES:
        base_price = FOREX_BASE_PRICES[symbol]
    else:
        seed = int(hashlib.md5(symbol.encode("utf-8")).hexdigest()[:8], 16)
        base_price = 1.05 + ((seed % 1000) / 1000.0)

    if base_price > 50:
        pip_size = 0.05
        decimals = 2
    elif is_jpy:
        pip_size = 0.01
        decimals = 3
    else:
        pip_size = 0.0001
        decimals = 5

    candles: list[dict] = []
    current_close = base_price

    # Volatility in pips per candle depending on timeframe
    vol_pips = {
        "1m": 3,
        "5m": 7,
        "15m": 14,
        "1h": 28,
        "4h": 55,
        "1d": 110,
    }.get(timeframe, 20)

    vol_unit = vol_pips * pip_size

    for index in range(limit):
        point_time = anchor - timedelta(minutes=step_minutes * (limit - index - 1))
        # Sinusoidal micro cycles + deterministic drift
        cycle1 = sin(index / 14.0) * vol_unit * 1.5
        cycle2 = cos(index / 35.0) * vol_unit * 2.2
        noise = (sin(index * 3.7) + cos(index * 1.9)) * 0.4 * vol_unit

        price_step = (cycle1 * 0.15) + (cycle2 * 0.1) + noise
        open_price = current_close
        close_price = round(open_price + price_step, decimals)

        # Realistic wicks
        body_max = max(open_price, close_price)
        body_min = min(open_price, close_price)
        upper_wick = abs(sin(index * 2.1)) * vol_unit * 0.7
        lower_wick = abs(cos(index * 2.7)) * vol_unit * 0.7

        high_price = round(body_max + upper_wick + (pip_size * 2), decimals)
        low_price = round(body_min - lower_wick - (pip_size * 2), decimals)

        volume = round(500 + abs(sin(index / 5.0)) * 1200 + (index % 11) * 45, 1)

        candles.append(
            {
                "time": point_time.isoformat(),
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close_price,
                "volume": volume,
            }
        )
        current_close = close_price

    return candles
