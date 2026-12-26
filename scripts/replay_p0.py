"""Read-only XAU/USD H1 regression replay. No broker, HTTP or database writes."""
import argparse
import hashlib
import importlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
DIGEST = "fce82a69240e17ba683363e6faee42b1fb832b1ae7b5193522029ab5a4b99fd2"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=ROOT / "backend")
    parser.add_argument("--data", type=Path, default=ROOT / ".tmp" / f"XAUUSD-1h-{DIGEST[:12]}.json")
    parser.add_argument("--stress", action="store_true")
    args = parser.parse_args()
    candles = json.loads(args.data.read_text(encoding="utf8"))
    raw = json.dumps(candles, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(raw.encode()).hexdigest() != DIGEST:
        raise ValueError("Historical fixture mismatch")
    sys.path.insert(0, str(args.backend.resolve()))
    from django.conf import settings as django_settings
    django_settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "platform_api"],
                              DATABASES={"default": {"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}},
                              USE_TZ=True)
    import django
    django.setup()
    bt = importlib.import_module("platform_api.services.backtests")
    agent = {"strategies": [{"id": "trend-breakout-v1", "enabled": True}]}
    for be in (False, True):
        settings = dict(startingBalance=1000., feeRate=0., slippageRate=.0001,
                        riskPct=.01, positionSizeFraction=.95, breakevenAt1R=be, sessionFilter="all")
        if args.stress:
            settings.update(feeRate=.0001, slippageRate=.0002, spreadPips=2.4)
        bars = bt.validate_candles(candles)
        result = bt._simulate_trend_breakout("XAU/USD", "1h", agent, settings, bars)
        wf = bt._calculate_walk_forward("XAU/USD", "1h", agent, settings, bars, use_trend=True)
        ledger = [{k:t[k] for k in ("time","type","quantity","price","profit") if k in t}
                  for t in result["trades"]]
        same_bar = sum(a["time"] == b["time"] for a, b in zip(ledger[::2], ledger[1::2]))
        retro = sum(a["time"] == b["time"] for a,b in zip(ledger[1::2], ledger[2::2]))
        print(json.dumps(dict(breakeven=be, settings=settings, metrics=result["metrics"],
                              walkForward=wf, sameBarExits=same_bar, sameBarReentries=retro, ledger=ledger)))


if __name__ == "__main__":
    main()
