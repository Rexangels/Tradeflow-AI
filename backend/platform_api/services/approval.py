"""Deployment-controlled, default-deny research approvals. No API can mint them."""
import hashlib
import json
from django.conf import settings
from .strategy_screener import qualified


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def approved(strategy, symbol, timeframe, params):
    key = fingerprint([strategy, symbol, timeframe, params])
    record = getattr(settings, "TRADEFLOW_APPROVALS", {}).get(key)
    if not isinstance(record, dict):
        return False
    try:
        return (record["frozenHash"] == key and bool(record["report"])
                and record["independent"] is True and record["costsVerified"] is True
                and record["walkForward"] == "pass" and qualified(record["holdout"]))
    except (KeyError, TypeError, ValueError):
        return False
