"""Read-only USC reconciliation. No login, order placement, modification or cancellation."""
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
import json
import math
import MetaTrader5 as mt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from platform_api.services.fills import conversion, effective_contract_size


def verify():
    from platform_api.services.mt5_client import MT5Client, normalise_mt5_volume
    account = mt.account_info()
    terminal = mt.terminal_info()
    if not (terminal and terminal.connected and not terminal.trade_allowed and account
            and account.currency == "USC" and account.trade_mode == mt.ACCOUNT_TRADE_MODE_REAL):
        raise RuntimeError("Expected connected USC session with automated trading disabled")
    print("USC confirmed, automated trading disabled", flush=True)
    now = datetime.now(timezone.utc)
    deals = mt.history_deals_get(now-timedelta(days=180),now+timedelta(days=1))
    if deals is None:
        raise RuntimeError("History unavailable")
    groups = defaultdict(list)
    for d in deals:
        if d.position_id and d.type in (mt.DEAL_TYPE_BUY,mt.DEAL_TYPE_SELL):
            groups[d.position_id].append(d)
    print("symbols",dict(Counter(d[0].symbol for d in groups.values())))
    client = MT5Client()
    client._connected = True
    counts = Counter()
    for ticket, rows in groups.items():
        entries = [d for d in rows if d.entry == mt.DEAL_ENTRY_IN]
        exits = [d for d in rows if d.entry in (mt.DEAL_ENTRY_OUT,mt.DEAL_ENTRY_OUT_BY)]
        if not entries or not exits or not math.isclose(sum(d.volume for d in entries),sum(d.volume for d in exits)):
            counts["incomplete"]+=1
            continue
        summary = client.get_closed_position_summary(ticket)
        expected = round(sum(d.profit for d in rows)/100,2)
        charges = round(-sum(d.commission+d.swap+d.fee for d in rows)/100,2)
        close = sum(d.volume*d.price for d in exits)/sum(d.volume for d in exits)
        match = summary and summary["profit"]==expected and summary["fee_paid"]==charges and math.isclose(summary["closed_price"],close)
        counts["matched" if match else "mismatch"]+=1
        counts["split_exits"]+=int(len(exits)>1)
        counts["split_entries"]+=int(len(entries)>1)
        opening = entries[0]
        info = mt.symbol_info(opening.symbol)
        if len(entries)==len(exits)==1 and info:
            sign = 1 if opening.type==mt.DEAL_TYPE_BUY else -1
            units = opening.volume * effective_contract_size(dict(contractSize=info.trade_contract_size,payoutScale=.01))
            gross = sign * (close-opening.price) * units
            rates = {}
            if opening.symbol in ("EURJPY", "GBPJPY"):
                end = datetime.fromtimestamp(exits[0].time, tz=timezone.utc)
                ticks = mt.copy_ticks_range("USDJPY",end-timedelta(seconds=15),end+timedelta(seconds=1),mt.COPY_TICKS_INFO)
                if ticks is not None:
                    usable = [q for q in ticks if q["time_msc"] <= exits[0].time_msc and q["bid"]>0 and q["ask"]>0]
                    if usable:
                        rates["JPYUSD"] = 1/usable[-1]["ask" if gross>0 else "bid"]
            try:
                predicted = gross*conversion(opening.symbol,close,{"conversionRates":rates},"USC")
            except ValueError:
                counts["no_contemporaneous_rate"]+=1
            else:
                counts["realized_pass" if abs(predicted-exits[0].profit)<=.011 else "realized_fail"]+=1
                if abs(predicted-exits[0].profit)>.011:
                    print("unmatched",opening.symbol,"delta USC",round(predicted-exits[0].profit,4))
        orders = mt.history_orders_get(ticket=entries[0].order)
        counts["recorded_stop"]+=int(bool(orders and orders[0].sl))
        counts["recorded_target"]+=int(bool(orders and orders[0].tp))
    print("history",dict(counts),flush=True)
    active = mt.positions_get()
    if active is not None:
        print("open positions",len(active),"with both protections",sum(bool(p.sl and p.tp) for p in active))
    checked = 0
    for base in ("USDJPY","EURGBP","XAUUSD","BTCUSD","EURUSD"):
        name = next((base+x for x in ("c",".c","m","","s") if mt.symbol_info(base+x)),None)
        if not name:
            print(base,"no instrument")
            continue
        info = mt.symbol_info(name)
        import time
        if not info.visible:
            if not mt.symbol_select(name,True):
                print(name,"subscription unavailable")
                continue
            added.append(name)
        for _ in range(20):
            q = mt.symbol_info_tick(name)
            if q and q.ask > 0: break
            time.sleep(.25)
        if not q or q.ask<=0:
            print(name,"no quote",info.visible)
            continue
        lots = normalise_mt5_volume(info.volume_min,info)
        # Independently predict the payout with the fixed scale observed on this account.
        size = effective_contract_size(dict(contractSize=info.trade_contract_size, payoutScale=.01))
        units = lots*size
        entry = q.ask
        distance = max(10,round(entry*.01/info.trade_tick_size))*info.trade_tick_size
        stop = round(entry-distance,info.digits)
        loss = mt.order_calc_profit(mt.ORDER_TYPE_BUY,name,lots,entry,stop)
        margin = mt.order_calc_margin(mt.ORDER_TYPE_BUY,name,lots,entry)
        rates={}
        if base=="EURGBP":
            cross = mt.symbol_info_tick("GBPUSD"+name[6:])
            if cross: rates["GBPUSD"]=cross.ask
        try:
            calc = (stop-entry)*units*conversion(base,stop,{"conversionRates":rates},"USC")
        except ValueError:
            calc = None
        if calc is None or loss is None or margin is None or margin <= 0 or abs(loss-calc) > .011:
            raise RuntimeError(f"{name}: loss or margin reconciliation failed: {loss}, {calc}, {margin}")
        stress_margin = mt.order_calc_margin(mt.ORDER_TYPE_BUY,name,2*lots,entry)
        if stress_margin is None or stress_margin < margin:
            raise RuntimeError("Missing or inconsistent second margin result")
        checked+=1
        print(json.dumps(dict(symbol=name,effective_size=size,margin_double=stress_margin,lot=lots,step=info.volume_step,size=info.trade_contract_size,
            tick=info.trade_tick_size,entry=entry,stop=stop,loss=loss,margin=margin,sim=calc,
            tick_loss=info.trade_tick_value_loss, tick_gain=info.trade_tick_value_profit,rates=rates,bid=q.bid,quote_epoch=q.time,quote_ccy=info.currency_profit)),flush=True)
    if checked != 5 or counts["mismatch"] or counts["realized_fail"]:
        raise RuntimeError("Insufficient broker coverage")
    if mt.account_info().login != account.login:
        raise RuntimeError("Account changed, discard results")


if __name__ == "__main__":
    import django
    from django.conf import settings
    settings.configure(INSTALLED_APPS=["django.contrib.auth","django.contrib.contenttypes","platform_api"],
                       DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}},USE_TZ=True)
    django.setup()
    # Refuse to start a saved trading profile implicitly. The operator starts it with automation off.
    import subprocess
    running = subprocess.run(["powershell.exe","-NoProfile","-Command",
        r"if (-not (Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object Path -eq 'C:\Program Files\MetaTrader 5\terminal64.exe')) {exit 1}"])
    if running.returncode:
        raise SystemExit("Start the saved terminal with automation disabled first")
    if not mt.initialize(r"C:\Program Files\MetaTrader 5\terminal64.exe",timeout=10000):
        raise SystemExit("No terminal connection")
    added=[]
    try:
        verify()
    finally:
        for name in added:
            print("restored",name,mt.symbol_select(name,False))
        mt.shutdown()
