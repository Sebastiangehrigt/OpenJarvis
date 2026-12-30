"""Protokollschritt 1-3: liest ausschliesslich 2022-2024."""

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from openjarvis.trading import rules
from openjarvis.trading.history import load, ms
from openjarvis.trading.research import *

S = Path(sys.argv[1])


def init():
    global M
    d, f = load(S / "hist", rules.PAIRS, "5m", ms(2022), ms(2025))
    M = Market(d, rules.STEP)
    print("aufgefuellt", f, flush=True)


def job(tr):
    return [
        describe(simulate(M, tr, a, b).trades)
        for a, b in ((ms(2022), ms(2024)), (ms(2024), ms(2025)))
    ]


if __name__ == "__main__":
    with ProcessPoolExecutor(4, initializer=init) as p:
        res = list(p.map(job, GRID))
    sc = {t: tuple(r) for t, r in zip(GRID, res)}
    for t, (a, b) in sc.items():
        nb = statistics.mean(min(x.get("t", 0) for x in sc[n]) for n in neighbours(t))
        print(
            f"{t.name:28} 22-23 n={a['trades']:4} R={a['mittel_r']:+.3f} t={a['t']:+.2f} | 24 n={b['trades']:4} R={b['mittel_r']:+.3f} t={b['t']:+.2f} | Nachbarn {nb:+.2f}"
        )
    print("GEWÄHLT:", choose(sc))
    json.dump({t.name: r for t, r in sc.items()}, open(S / "select.json", "w"))
