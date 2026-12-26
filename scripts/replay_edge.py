"""Run after replay_entries.py --prepare. Use --refresh to rebuild event cache."""
from collections import defaultdict
import json
import sys
import replay_entries as r
from platform_api.services.entry_edge import eligible, qualifies


def prepare(pair):
    bars = r.load(pair,'15m')
    path = r.DATA / (pair+'-events.json')
    if '--refresh' in sys.argv or not path.exists():
        path.write_text(json.dumps(dict(r.signals(pair,bars))))
    events = {int(k):v for k,v in json.loads(path.read_text()).items()}
    ends = [b['time']+14400 for b in r.load(pair,'4h')]
    scores = json.loads((r.DATA / (pair+'-4h-scores.json')).read_text())
    labels = {}
    for i in events:
        t = bars[i]['time']
        q = scores[r.bisect_right(ends,t)-1]
        pct = sum(a<=q['atrs'][-1] for a in q['atrs'])/100
        vol = 'low' if pct<=.25 else 'high' if pct>=.75 else 'mid'
        trend = 'wide' if abs(q['ema20']-q['ema50'])>=1.8*q['atr'] else 'narrow'
        hour = t//3600%24
        session = '09-12' if hour<12 else '12-15' if hour<15 else '15-19'
        labels[t] = (pair,session,vol,trend)
    return bars,events,labels


def run():
    data = [prepare(pair) for pair in r.PAIRS]
    dates = [r.stamp(f'2026-{i:02}-01') for i in range(1,13)] + [r.stamp('2027-01-01')]
    report = ['# Monthly entry replay through 23 December 2026','',
              'Each cell shows trade count, net R and stressed net R. Hours follow the MT5 bar clock.','']
    policy = {}
    for name,strict in [('Current',False),('Confirmation',True),('Breakout','breakout')]:
        history = []
        groups = defaultdict(list)
        for month,(start,end) in enumerate(zip(dates,dates[1:]),1):
            for pair,(bars,events,labels) in zip(r.PAIRS,data):
                def play(allow=None):
                    args = pair,bars,events,start,end,strict
                    normal = r.simulate(*args,.2,allow)
                    stress = r.simulate(*args,1.,allow)
                    assert [x[0] for x in normal]==[x[0] for x in stress]
                    return [(x[0],x[-1],y[-1]) for x,y in zip(normal,stress)]
                for t,net,stress in play():
                    p,s,v,d = labels[t]
                    history.append((month,p,s,v,d,stress))
                    for key in ['All',p,s,v,d,p+' '+s,v+' '+d]:
                        groups[key].append((month,net,stress))
                if month>=5:
                    accepted = {key for key in set(labels.values()) if eligible(history,month,*key)}
                    prior = [(m,p,s,x) for m,p,s,v,d,x in history if m<month]
                    markets = {(p,s) for _,p,s,_ in prior if qualifies(
                        [(m,x) for m,a,b,x in prior if a==p and b==s])}
                    if name=='Current' and pair==r.PAIRS[0]:
                        policy[f'2026-{month:02}'] = sorted(p+' '+s for p,s in markets)
                    for title,gate in [('Pair and session only',lambda t: labels[t][:2] in markets),
                                       ('Exclude high volatility',lambda t: labels[t][:2] in markets and labels[t][2]!='high'),
                                       ('Full gate',lambda t: labels[t] in accepted)]:
                        for t,net,stress in play(gate):
                            groups[title].append((month,net,stress))
        def cell(rows):
            return f'{len(rows)} / {sum(x[1] for x in rows):+.2f} / {sum(x[2] for x in rows):+.2f}'
        report.extend(['## '+name,'','| Filter | Jan–Apr | May–Aug | Sep–Dec | May–Dec | Full year to date |',
                       '|---|---:|---:|---:|---:|---:|'])
        for key in ['All','Pair and session only','Exclude high volatility','Full gate']+sorted(set(groups)-{'All','Pair and session only','Exclude high volatility','Full gate'}):
            rows = groups[key]
            cells = [cell([x for x in rows if a<=x[0]<=b]) for a,b in [(1,4),(5,8),(9,12),(5,12),(1,12)]]
            if key in ('Pair and session only','Exclude high volatility','Full gate'):
                cells[0]=cells[-1]='—'
            report.append('| '+key+' | '+' | '.join(cells)+' |')
        report.append('')
    (r.DATA/'entry-policy.json').write_text(json.dumps(policy,indent=2))
    r.Path('docs/edge-monthly.md').write_text('\n'.join(report),encoding='utf8')


if __name__ == '__main__':
    run()
