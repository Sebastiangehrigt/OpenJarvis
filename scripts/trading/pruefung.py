"""Protokollschritt 4. Wird fuer 2025 genau einmal ausgefuehrt."""

import json
import sys
from pathlib import Path

from openjarvis.trading import rules
from openjarvis.trading.backtest import SYNTHETIC_INSTRUMENTS as I
from openjarvis.trading.history import load, ms
from openjarvis.trading.research import *

S = Path(sys.argv[1])
tr = TrendRules.from_name("4H/N55/2ATR/trend+technik")
out = {}
d, f = load(S / "hist", rules.PAIRS, "5m", ms(2022), ms(2026, 12))
M = Market(d, rules.STEP)
print("aufgefuellt", f)
alt = ("XRPUSDT", "DOGEUSDT", "BNBUSDT", "LINKUSDT")
d2, f2 = load(S / "hist", alt, "1H", ms(2022), ms(2026, 12))
M2 = Market(d2, 3600000)
print("aufgefuellt", f2)


def show(n, m, a, b):
    t = simulate(m, tr, a, b).trades
    t2 = simulate(m, tr, a, b, cost_factor=2).trades
    rnd = sorted(
        statistics.mean([x["r"] for x in q] or [0])
        for q in (
            simulate(m, tr, a, b, coin=random.Random(i)).trades for i in range(200)
        )
    )
    r = describe(t)
    r["intervall90"] = interval90(t)
    r["doppelte_kosten_r"] = describe(t2).get("mittel_r")
    r["besser_als_zufallsrichtung_pct"] = round(
        100 * sum(x < r.get("mittel_r", 0) for x in rnd) / 200
    )
    r["ausstiege"] = dict(Counter(x["why"] for x in t))
    r["long"] = describe([x for x in t if x["d"] > 0])
    r["short"] = describe([x for x in t if x["d"] < 0])
    ref = d["BTCUSDT"]
    r["phasen"] = phases(t, ref)
    out[n] = r
    print(n, json.dumps(r, ensure_ascii=False), flush=True)


show("2025 (Prüfung)", M, ms(2025), ms(2026))
show("Jan-Nov 2026 (Zusatz)", M, ms(2026), ms(2026, 12))
show("2022-2024 (Auswahl, nicht unabhaengig)", M, ms(2022), ms(2025))
show("XRP DOGE BNB LINK 2022-2026", M2, ms(2022), ms(2026, 12))
for n, a, b in (
    ("Konto50 2025", ms(2025), ms(2026)),
    ("Konto50 2026", ms(2026), ms(2026, 12)),
    ("Konto50 2022-2026", ms(2022), ms(2026, 12)),
):
    o = simulate(M, tr, a, b, capital=50.0, instruments=I)
    out[n] = {
        "ende_eur": round(o.wallet, 2),
        "drawdown_eur": round(o.max_drawdown, 2),
        **describe(o.trades),
        "uebersprungen": dict(o.skipped),
    }
    print(n, json.dumps(out[n], ensure_ascii=False))
for s in rules.PAIRS:
    r = d[s]
    g = lambda t: next(x[4] for x in r if x[0] >= t)
    out["halten " + s] = {
        "2025": round(100 * (g(ms(2026)) / g(ms(2025)) - 1)),
        "2026": round(100 * (r[-1][4] / g(ms(2026)) - 1)),
    }
    print(s, out["halten " + s])
json.dump(out, open(S / "holdout.json", "w"), ensure_ascii=False, indent=1)
