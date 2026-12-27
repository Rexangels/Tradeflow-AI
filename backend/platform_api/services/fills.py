"""Linear contracts. Quantities are base units and all balances are account units."""
from math import isfinite, floor


def conversion(symbol, price, bar, account="USD"):
    pair = symbol.replace("/", "").replace("_", "").upper()
    base, quote = (pair[:-3], pair[-3:]) if len(pair) >= 6 else (pair, "USD")
    if pair.endswith(("USDT", "USDC")):
        base, quote = pair[:-4], pair[-4:]
    currency = "USD" if account == "USC" else account
    if quote == currency:
        rate = 1.
    elif base == currency:
        rate = 1 / price
    else:
        key = quote + currency
        rate = float(bar.get("conversionRates", {}).get(key, 0))
        if not isfinite(rate) or rate <= 0:
            raise ValueError(f"Missing positive historical {key} conversion at {bar.get('time')}")
    return rate * (100 if account == "USC" else 1)


def effective_contract_size(contract):
    """Economic base units per lot, separate from the denomination of account cash."""
    scale = float(contract.get("payoutScale", 1))
    size = float(contract["contractSize"])
    if scale not in (1.0, .01) or not isfinite(size) or size <= 0:
        raise ValueError("Unsupported linear contract payout")
    return size * scale


def base_units(budget, cap, price, distance, rate, contract=None):
    """Apply linear tick economics and a broker lot grid when supplied."""
    if not contract:
        return min(budget / distance, cap / price) / rate
    size = effective_contract_size(contract)
    step, minimum, maximum, margin, tick = (
        float(contract[k]) for k in ("lotStep", "minLots", "maxLots", "marginRate", "tickSize"))
    if not all(isfinite(x) and x > 0 for x in (size, step, minimum, maximum, margin, tick)):
        raise ValueError("Invalid instrument contract")
    ticks = distance / tick
    tick_value = tick * size * rate
    lots = min(budget / (ticks * tick_value), cap / (price * size * rate * margin), maximum)
    lots = floor(lots / step) * step
    return lots * size if lots >= minimum else 0.


def bracket(position, opening, high, low, spread, slip, opposite=False):
    """OHLC midpoints. Opening events precede unknown intrabar paths."""
    sign = 1 if position["side"] in ("long", "buy") else -1
    stop, target = position["sl"], position["tp"]
    adverse, favorable = (low, high) if sign == 1 else (high, low)
    def market(px):
        return px - sign * (spread + px * slip)
    if sign * (opening - stop) <= 0:
        return market(opening), "stop-loss"
    if sign * (opening - target) >= 0:
        return market(target), "take-profit"
    if opposite:
        return market(opening), "opposite signal"
    if sign * (adverse - stop) <= 0:
        return market(stop), "stop-loss"
    if sign * (favorable - target) >= 0:
        return market(target), "take-profit"
    return None, ""
