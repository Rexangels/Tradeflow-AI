"""Offline MT5 entry replay. Run from repository root with local MT5 rates in .tmp."""
import json
import sys
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path('backend').resolve()))
from platform_api.services import trend_breakout as rules
from platform_api.services.regime import classify_regime

PAIRS = 'EURUSD GBPUSD GBPJPY EURJPY USDCHF USDJPY USDCAD'.split()
DATA = Path('.tmp')


def load(pair, tf):
    rows = json.loads((DATA / f'{pair}-{tf}.json').read_text())
    bars = [dict(zip(('time','open','high','low','close','volume','spread'), r)) for r in rows]
    assert all(b['time'] > a['time'] for a,b in zip(bars,bars[1:]))
    assert all(0 < b['low'] <= min(b['open'],b['close']) <= max(b['open'],b['close']) <= b['high'] for b in bars)
    return bars


def prepare(pair):
    for tf in ('4h','1h','15m'):
        bars = load(pair,tf)
        scores = [None]*299
        for i in range(299,len(bars)):
            window = bars[i-299:i+1]
            sig = rules.score_single_timeframe(window,pair)
            ind = sig['indicators']
            row = dict(direction=sig['direction'], trigger=sig['trigger_type'], **ind)
            if tf == '4h':
                row['slope'] = rules._calculate_ema([b['close'] for b in window],50)[-10:]
                row['atrs'] = rules._calculate_atr(window)[-100:]
            scores.append(row)
        (DATA / f'{pair}-{tf}-scores.json').write_text(json.dumps(scores))
    print(pair, 'ready', flush=True)


def prepare_all():
    with ProcessPoolExecutor(max_workers=4) as pool:
        list(pool.map(prepare, PAIRS))


if __name__ == '__main__' and '--prepare' in sys.argv:
    prepare_all()

def signals(pair, bars):
    def scores(tf):
        return json.loads((DATA / f'{pair}-{tf}-scores.json').read_text())
    h1, h4, m = scores('1h'), scores('4h'), scores('15m')
    ends1 = [b['time']+3600 for b in load(pair,'1h')]
    ends4 = [b['time']+14400 for b in load(pair,'4h')]
    pip = .01 if pair.endswith('JPY') else .0001
    for i in range(300,len(bars)):
        t = bars[i]['time']
        a, b = bisect_right(ends1,t)-1, bisect_right(ends4,t)-1
        if min(a,b)<299 or bars[i-1]['time']+900 != t:
            continue
        h, q, f = h1[a], h4[b], m[i-1]
        price = bars[i]['open']
        bias = rules.h4_bias(price,q['ema50'],q['ema200'])
        align = rules.evaluate_swing_alignment(bias,h['direction'],f['direction'])
        side = align['side']
        if not side:
            continue
        reg = classify_regime(q['ema20'],q['ema50'],q['ema200'],price,q['atr'],q['atrs'],q['slope'],pip)
        if reg['regime'] != 'trending':
            continue
        structured = f['trigger'] in ('pullback_rejection','donchian_breakout')
        if not structured and (f['rsi']>68 if side=='buy' else f['rsi']<32):
            continue
        recent = bars[i-21:i]
        reason = rules.confirm_swing_entry(side,h['direction'],reg['features']['slope_pips'],recent,f)
        f = dict(f, confirmed=rules.confirmed_breakout(side,h['direction'],reg['features']['slope_pips'],recent))
        yield i, (side,align['score']+6 if structured else 62,reason,f,h)


def simulate(pair,bars,events,start,end,strict=False,cost=.2,allow=None):
    pip = .01 if pair.endswith('JPY') else .0001
    trades = []
    position = prev = None
    blocked = {}
    for i,bar in enumerate(bars):
        t = bar['time']
        if not start <= t < end:
            continue
        event = events.get(i)
        # Fixed broker-clock session, identical in both arms.
        if not 9 <= t//3600%24 < 19:
            event = None
        if event and strict == 'breakout' and (event[1]<65 or not event[3]['confirmed']):
            event = None
        if event and strict is True and (event[1]<65 or event[2]):
            event = None
        fresh = bool(event) and not prev
        prev = bool(event)
        if fresh and not position and event[1]>=65 and t>=blocked.get(event[0],0):
            if allow is not None and not allow(t):
                continue
            side,score,reason,f,h = event
            sign = 1 if side=='buy' else -1
            # Only the preceding completed spread is known at decision time.
            spread = max(1,bars[i-1]['spread'])*pip/10
            quote = dict(bid=bar['open'],ask=bar['open']+spread)
            entry,sl,tp,_ = rules.execution_levels(pair,side,f,{'candles_series':bars[i-8:i]},h,'swing',quote)
            risk = abs(entry-sl)
            if spread/risk <= .10:
                position = (side,score,reason,sign,entry,sl,tp,risk,t)
        if not position:
            continue
        side,score,reason,sign,entry,sl,tp,risk,opened = position
        spread = max(1,bar['spread'])*pip/10
        offset = spread if sign<0 else 0
        adverse = (bar['low'] if sign>0 else bar['high'])+offset
        favorable = (bar['high'] if sign>0 else bar['low'])+offset
        close = bar['close']+offset
        # Stop first if the order of touches is unknown. New stops effective next bar.
        if sign*(adverse-sl)<=0:
            fill = sl + sign*min(0,sign*(bar['open']+offset-sl))
            blocked[side] = t+900+4*3600
        elif sign*(favorable-tp)>=0:
            fill = tp
        elif i==len(bars)-1 or bars[i+1]['time']>=end:
            fill = close
        else:
            r = sign*(close-entry)/risk
            if r>=1.25:
                buffer = pip+min(4*pip,max(.5*pip,spread))
                locked = (r-.75)*risk if r>=1.75 else buffer
                sl = entry+sign*max(sign*(sl-entry),locked)
                position = (side,score,reason,sign,entry,sl,tp,risk,opened)
            continue
        trades.append((opened, pair, score, reason, (sign*(fill-entry)-cost*pip)/risk))
        position = None
    return trades


def stamp(date):
    return int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp())


def summary(rows):
    pnl = [r[-1] for r in sorted(rows,key=lambda r:r[0])]
    gains = sum(x for x in pnl if x>0)
    losses = -sum(x for x in pnl if x<0)
    pf = gains/losses if losses else None
    return dict(n=len(pnl),wins=sum(x>0 for x in pnl),net=round(sum(pnl),2),
                pf=round(pf,3) if pf else pf,avg=round(sum(pnl)/len(pnl),3) if pnl else None)


def run():
    windows = [('dev','2026-01-01','2026-09-01')]
    if '--validate' in sys.argv:
        windows += [('validation','2026-09-01','2026-12-01'), ('recent','2026-12-01','2027-01-01')]
    results = {}
    for pair in PAIRS:
        bars = load(pair,'15m')
        events = dict(signals(pair,bars))
        for label,start,end in windows:
            for arm,strict,cost in [('base',False,.2),('candidate',True,.2),('breakout','breakout',.2),('breakout_stress','breakout',1.),('base_stress',False,1.),('candidate_stress',True,1.)]:
                rows = simulate(pair,bars,events,stamp(start),stamp(end),strict,cost)
                results.setdefault(label+'_'+arm,[]).extend(rows)
    for key,rows in results.items():
        print(key,summary(rows))
        if key.endswith('_base'):
            top = [r for r in rows if r[2]==94]
            for reason in sorted(set(str(r[3]) for r in top)):
                print('  94',reason,summary([r for r in top if str(r[3])==reason]))
    (DATA/'entry-results.json').write_text(json.dumps(results))


if __name__=='__main__' and '--prepare' not in sys.argv:
    run()
