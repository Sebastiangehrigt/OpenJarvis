"""Originalregeln mit 50 EUR; Handel endet, wenn die Margin die Reserve beruehren wuerde."""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from openjarvis.trading import backtest as bt
from openjarvis.trading import rules
from openjarvis.trading.history import load, ms

S = Path(sys.argv[1])
K = bt.Result


def job(x):
    bt.Result = K
    y, conf = x
    rules.BUDGET_EUR = 50.0
    rules.HALT_EUR = 40.46
    R = bt.Result
    bt.Result = lambda: R(wallet=50.0)
    end = ms(y + 1) if y < 2026 else ms(2026, 12)
    d, _ = load(S / "hist", rules.PAIRS, "5m", ms(y - 1, 12), end)
    T = [r[0] for r in d["BTCUSDT"]]
    a = max(bt.WARMUP, T.index(ms(y)))
    r = bt.run(
        d, a, len(T), confirm=conf, instruments=bt.SYNTHETIC_INSTRUMENTS, fx=1.07
    )
    s = r.summary()
    return (
        y,
        conf,
        round(r.wallet, 2),
        s["trades"],
        s["gross_eur"],
        s["costs_eur"],
        r.halted,
        bt.time.strftime("%F", bt.time.gmtime(r.trades[-1]["exit_bar"] / 1000)),
    )


if __name__ == "__main__":
    with ProcessPoolExecutor(3) as p:
        for r in p.map(
            job, [(y, c) for y in (2023, 2024, 2025, 2026) for c in (False, True)]
        ):
            print(r, flush=True)
