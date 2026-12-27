"""Offline Django context, isolated MT5 demo and fixed Alpaca paper endpoint only."""
import json
import os
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
cfg = dotenv_values(ROOT / ".env")


def terminal():
    import MetaTrader5 as mt
    path = Path(os.environ["LOCALAPPDATA"]) / "TradeFlowAI" / "p0-demo-only" / "terminal64.exe"
    if not path.exists():
        raise RuntimeError("Expected isolated trial installation")
    if not mt.initialize(str(path), portable=True, timeout=10000):
        raise RuntimeError("Sign in to the separate demo terminal first")
    try:
        a = mt.account_info()
        t = mt.terminal_info()
        if (not a or not t or not t.connected or a.trade_mode != mt.ACCOUNT_TRADE_MODE_DEMO or
                Path(t.data_path).resolve() != path.parent.resolve()):
            raise RuntimeError("Demo identity or portable profile not verified")
        print("verified demo", a.currency, "connected", t.connected, "trading", a.trade_allowed,
              "api disabled", t.tradeapi_disabled, flush=True)
        now = datetime.now(timezone.utc)
        deals = mt.history_deals_get(now-timedelta(days=180), now+timedelta(days=1))
        print("historical deal count", len(deals or []), "positions", mt.positions_total(), flush=True)
        from platform_api.services.fills import conversion
        for base in ("USDJPY", "EURGBP", "XAUUSD", "BTCUSD"):
            name = next((base+s for s in ("", "m", "c") if mt.symbol_info(base+s)), None)
            if not name or not mt.symbol_select(name, True):
                print(base, "unavailable")
                continue
            import time
            for _ in range(15):
                info = mt.symbol_info(name)
                tick = mt.symbol_info_tick(name)
                if tick and tick.ask > 0 and info.trade_tick_value: break
                time.sleep(.3)
            if not tick or not tick.ask:
                print(base, "missing quote")
                continue
            lots = info.volume_min
            if a.currency != "USD":
                raise RuntimeError("The demo comparison requires a USD account")
            units = info.trade_contract_size * lots
            entry = tick.ask
            distance = max(10*info.trade_tick_size, round(entry*.01/info.trade_tick_size)*info.trade_tick_size)
            stop = round(entry-distance, info.digits)
            loss = mt.order_calc_profit(mt.ORDER_TYPE_BUY, name, lots, entry, stop)
            margin = mt.order_calc_margin(mt.ORDER_TYPE_BUY, name, lots, entry)
            rates = {}
            if base == "EURGBP":
                pair = "GBPUSD"+name[6:]
                mt.symbol_select(pair, True)
                time.sleep(.5)
                cross = mt.symbol_info_tick(pair)
                if cross: rates["GBPUSD"] = cross.ask
            try:
                calc = (stop-entry)*units*conversion(base,stop,{"conversionRates":rates},a.currency)
            except ValueError:
                calc = None
            check = mt.order_check(dict(action=mt.TRADE_ACTION_DEAL,symbol=name,type=mt.ORDER_TYPE_BUY,
                volume=lots,price=entry,sl=stop,tp=round(entry+2*distance,info.digits),
                type_filling=mt.ORDER_FILLING_IOC,type_time=mt.ORDER_TIME_GTC))
            print(json.dumps(dict(symbol=name,lot=lots,step=info.volume_step,size=info.trade_contract_size,
                tick=info.trade_tick_size,entry=entry,stop=stop,loss=loss,margin=margin,sim=calc,
                rates=rates,check=check.retcode if check else None,quote_epoch=tick.time)),flush=True)
    finally:
        mt.shutdown()


def compare_demo():
    """Read-only broker reference. USC values are a model, never routed."""
    import MetaTrader5 as mt
    import time
    from platform_api.services.fills import conversion, effective_contract_size
    from platform_api.services.mt5_client import normalise_mt5_volume, mt5_intent_comment
    if not mt.initialize(r"C:\Program Files\MetaTrader 5\terminal64.exe", timeout=8000):
        raise RuntimeError("Open the desktop MT5 demo first")
    added = []
    def quote(name):
        spec = mt.symbol_info(name)
        if not spec:
            raise RuntimeError(f"Missing {name}")
        if not spec.visible:
            if not mt.symbol_select(name, True):
                raise RuntimeError(f"Cannot subscribe to {name}")
            added.append(name)
        for _ in range(20):
            tick = mt.symbol_info_tick(name)
            if tick and tick.ask > 0:
                return spec, tick
            time.sleep(.25)
        raise RuntimeError(f"No quote for {name}")

    try:
        account = mt.account_info()
        if (not account or account.trade_mode != mt.ACCOUNT_TRADE_MODE_DEMO or account.currency != "USD"
                or account.server != "Exness-MT5Trial10" or not mt.terminal_info().connected):
            raise RuntimeError("Expected connected Exness-MT5Trial10 USD demo")
        for pair, nominal in (("EURUSD",100000), ("USDJPY",100000), ("EURGBP",100000),
                              ("XAUUSD",100), ("BTCUSD",1)):
            name = pair+"m"
            info, tick = quote(name)
            if (info.trade_contract_size, info.volume_min, info.volume_step) != (nominal, .01, .01):
                raise RuntimeError(f"Unexpected contract for {name}")
            lots = normalise_mt5_volume(.019, info)
            if lots != .01:
                raise RuntimeError("Volume step mismatch")
            rates = {"GBPUSD": quote("GBPUSDm")[1].ask} if pair == "EURGBP" else {}
            entry = tick.ask
            stop = round(entry*.99, info.digits)
            target = round(entry*1.022, info.digits)
            native = mt.order_calc_profit(mt.ORDER_TYPE_BUY, name, lots, entry, stop)
            margin = mt.order_calc_margin(mt.ORDER_TYPE_BUY, name, lots, entry)
            simulated = effective_contract_size(dict(contractSize=nominal, payoutScale=.01))
            cents = simulated * lots * (stop-entry) * conversion(pair, stop, {"conversionRates":rates}, "USC")
            # Trial10 values a hypothetical USDJPY loss at the current bid.
            # Preserve the historical stop-rate calculation independently.
            basis = tick.bid if pair == "USDJPY" else stop
            reference = simulated * lots * (stop-entry) * conversion(pair, basis, {"conversionRates":rates}, "USC")
            check = mt.order_check(dict(action=mt.TRADE_ACTION_DEAL, symbol=name, type=mt.ORDER_TYPE_BUY,
                volume=lots, price=entry, sl=stop, tp=target, type_filling=mt.ORDER_FILLING_IOC,
                comment=mt5_intent_comment("a"*40)))
            print(json.dumps(dict(pair=pair, lots=lots, entry=entry, stop=stop, demo_usd=native,
                stop_basis_usc=round(cents,5), trial_basis_usc=round(reference,5), demo_margin=margin, check=check.retcode if check else None)))
            if not check or check.retcode != 0 or not margin or margin <= 0:
                print(name, "incomplete preflight or margin")
            if native is None or abs(reference-native) > .011:
                raise RuntimeError(f"Currency calculation mismatch for {name}")
        print("demo positions",mt.positions_total(),"orders",mt.orders_total())
    finally:
        for name in reversed(added):
            if not mt.symbol_select(name, False):
                print("Could not restore symbol visibility", name)
        mt.shutdown()


def isolated_database():
    import django
    from django.conf import settings
    from django.core.management import call_command
    settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes", "platform_api"],
                       DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}},
                       USE_TZ=True, SECRET_KEY="disposable-test-context")
    django.setup()
    call_command("migrate", verbosity=0)


def paper(stage=False):
    import requests
    import time
    import uuid
    from collections import Counter
    from platform_api.services.alpaca_client import AlpacaClient
    from platform_api.services.lifecycle import reconcile_entry, transition
    from platform_api.models import TradeLog
    from django.db import connections
    from django.db.utils import IntegrityError
    from django.db import transaction

    class Paper(AlpacaClient):
        def _request(self, method, path, params=None, data=None, **kwargs):
            if method != "GET" and not stage:
                raise RuntimeError("Read-only")
            r = requests.request(method, "https://paper-api.alpaca.markets"+path, params=params, json=data,
                                 headers=self._headers(), timeout=15, allow_redirects=False)
            if r.status_code not in (200,201,202,204):
                raise RuntimeError(f"Paper HTTP {r.status_code}")
            return r.json() if r.content else {}

    if cfg.get("ALPACA_MODE") != "paper" or not connections["default"].settings_dict["NAME"] == ":memory:":
        raise RuntimeError("Paper credentials and isolated DB required")
    client = Paper(cfg["ALPACA_API_KEY"],cfg["ALPACA_API_SECRET"],mode="paper")
    if client.get_account()["status"] != "ACTIVE":
        raise RuntimeError("Inactive paper account")
    history = client.get_orders(status="all",limit=300)
    results = Counter()
    for snap in history:
        if snap.get("status") != "filled" or not snap.get("qty") or not snap.get("client_order_id"):
            continue
        row = TradeLog.objects.create(symbol=snap["symbol"],side=snap["side"],qty=0,
            status="submitting",intent_key=snap["client_order_id"],execution_audit={"approved_units":float(snap["qty"])})
        row = reconcile_entry(row.pk,snap)
        if row.qty != float(snap["filled_qty"]) or row.entry_price != float(snap["filled_avg_price"]):
            raise RuntimeError("Historical fill mismatch")
        results[row.status]+=1
    print("paper historical replay",dict(results),flush=True)
    if not stage:
        return
    if client._request("GET","/v2/clock")["is_open"] or client.get_positions() or client.get_orders():
        raise RuntimeError("Requires a closed equity market and no existing paper orders or positions")
    key = "p0-demo-"+uuid.uuid4().hex
    row = TradeLog.objects.create(symbol="AAPL",side="buy",qty=0,stop_loss=.95,take_profit=1.10,
        status="intent",intent_key=key,execution_audit={"approved_units":1})
    transition(row,"submitting")
    try:
        with transaction.atomic():
            TradeLog.objects.create(symbol="AAPL",side="buy",qty=0,intent_key=key)
    except IntegrityError:
        print("duplicate intent rejected",flush=True)
    else:
        raise RuntimeError("Unique constraint missing")
    try:
        response = client.place_order("AAPL",1,"buy",order_type="limit",limit_price=1,
            time_in_force="day",stop_loss_price=.95,take_profit_price=1.10,client_order_id=key)
        print("submitted",response["status"],flush=True)
        recovered = client.lookup_intent(key)
        snap = client.bracket_snapshot(recovered["id"])
        row = reconcile_entry(row.pk,snap)
        print("broker",snap["status"],"journal",row.status,"legs",
              [(leg["status"],leg["type"]) for leg in snap.get("legs") or []],flush=True)
        if row.qty or row.entry_price is not None or row.status not in ("accepted","submitted"):
            raise RuntimeError("Pending state mismatch")
    finally:
        snap = client.lookup_intent(key)
        if snap["client_order_id"] != key or snap["symbol"] != "AAPL":
            raise RuntimeError("Unknown order identity")
        if snap["status"] not in ("canceled","rejected","expired","filled","pending_cancel"):
            client.cancel_order(snap["id"])
        for _ in range(10):
            snap = client.get_order(snap["id"])
            if snap["status"] in ("canceled","rejected","expired","filled"):
                break
            time.sleep(1)
        row = reconcile_entry(row.pk,snap)
        print("final",snap["status"],row.status,"filled",row.qty,"open orders",len(client.get_orders()),
              "positions",len(client.get_positions()),flush=True)
        if row.status != "cancelled" or row.qty or client.get_orders() or client.get_positions():
            raise RuntimeError("Inspect paper account")


if __name__ == "__main__":
    isolated_database()
    if sys.argv[1:] == ["--compare-usd-demo"]:
        compare_demo()
    elif sys.argv[1:] == ["--mt5"]:
        terminal()
    elif sys.argv[1:] in (["--paper"], ["--paper-cancel-test"]):
        paper(sys.argv[1]=="--paper-cancel-test")
    else:
        raise SystemExit("Choose --paper, --paper-cancel-test, --mt5 or --compare-usd-demo")
