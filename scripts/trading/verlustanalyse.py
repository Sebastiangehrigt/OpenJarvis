import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

from openjarvis.trading import backtest as bt
from openjarvis.trading import rules

data = bt.load(Path(sys.argv[1]))
T = [r[0] for r in data["BTCUSDT"]]
idx = {t: i for i, t in enumerate(T)}


# Budget künstlich konstant: jeder Trade 1 Einheit
class R(bt.Result):
    pass


def go(confirm):
    out = []
    w = rules.BUDGET_EUR
    orig = rules.notional_eur
    rules.notional_eur = lambda _: 20.0
    inst = {
        s: bt.Instrument(
            s, bt.D("0.0001"), bt.D("0.0000001"), bt.D("0.0000001"), bt.D(0)
        )
        for s in rules.PAIRS
    }
    halt = rules.HALT_EUR
    rules.HALT_EUR = -1e9
    try:
        r = bt.run(data, 0, len(T), confirm=confirm, instruments=inst, fx=1.07)
    finally:
        rules.notional_eur = orig
        rules.HALT_EUR = halt
    return r.trades


def bps(t):
    return 1e4 * t["d"] * (t["exit"] / t["entry"] - 1)


def show(n, x):
    if len(x) > 1:
        print(
            f"  {n:22} n={len(x):5} brutto {st.mean(x):+6.1f} bp  t={st.mean(x) / st.stdev(x) * len(x) ** 0.5:+5.1f}  netto {st.mean(x) - 20:+6.1f}"
        )


for c in (False, True):
    tr = go(c)
    print("mit Agenten" if c else "Original")
    show("alle", [bps(t) for t in tr])
    g = defaultdict(list)
    for t in tr:
        b = bps(t)
        k = "Ziel" if b > 150 else "Stop" if b < -95 else "Zeit"
        g["Ausstieg " + k].append(b)
        g["Richtung " + ("long" if t["d"] > 0 else "short")].append(b)
        g["Markt " + t["symbol"][:3]].append(b)
        g[f"UTC {(t['bar'] // 3600000 % 24) // 6 * 6:02}h"].append(b)
        i = idx[t["bar"]]
        rows = data[t["symbol"]]
        v = st.mean((r[2] - r[3]) / r[4] for r in rows[i - 19 : i + 1])
        g[
            "Vola " + ("niedrig" if v < 0.0015 else "mittel" if v < 0.003 else "hoch")
        ].append(b)
    for k in sorted(g):
        show(k, g[k])
print("Kursbewegung nach JEDEM Ausbruch (in Richtung, bp), ohne Stop/Ziel")
for h, n in ((1, "5m"), (12, "1h"), (48, "4h"), (288, "24h")):
    x = []
    for i in range(100, len(T) - 300):
        c = rules.select({s: data[s][i - 20 : i + 1] for s in rules.PAIRS})
        if c:
            s, d = c
            x.append(1e4 * d * (data[s][i + h][4] / data[s][i][4] - 1))
    x = x[:: max(1, h // 2)]
    show(n, x)
