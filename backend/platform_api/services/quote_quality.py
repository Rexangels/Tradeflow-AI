"""Executable quotes must carry broker time, both prices and exact instrument identity."""
from datetime import datetime, timezone
from math import isfinite
import os


def clock_offset(server):
    # Fixed demo clock observed in the December Headway replay. Never infer from tick age.
    default = 7200 if server == "Headway-Demo" else 0
    key = "MT5_UTC_OFFSET_SECONDS_" + "".join(c if c.isalnum() else "_" for c in server).upper()
    return int(os.environ.get(key, default))


def tick_time(tick, server):
    raw = (getattr(tick, "time_msc", 0) or 0) / 1000 or getattr(tick, "time", 0)
    return datetime.fromtimestamp(raw - clock_offset(server), timezone.utc)


def validate_prices(bid, ask, observed, now=None):
    if not all(isfinite(v) and v > 0 for v in (bid, ask)) or ask < bid:
        raise ValueError("Invalid bid or ask")
    age = ((now or datetime.now(timezone.utc)) - observed).total_seconds()
    if not -2 <= age <= 15:
        raise ValueError("Stale or future quote")
