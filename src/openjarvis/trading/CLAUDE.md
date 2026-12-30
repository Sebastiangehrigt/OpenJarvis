# Trading development rules — demo only

Before working on these modules, read [the prospective learning and evaluation protocol](../../../docs/trading/lern-und-pruefregeln.md) and the existing [results](../../../docs/trading/ergebnisbericht.md). For related tests and research scripts, apply the same protocol.

- Do not claim or guarantee a profitable strategy; historical losses and a few demo wins are not evidence of an edge. Freeze research hypotheses before prospective tests on unseen data; record rejected hypotheses and costs.
- Preserve the independent €50 virtual budget, €30 reserve, one position, isolated leverage at most 2x, and all stricter existing risk controls. Missing or inconsistent conditions block new orders; existing positions must still be reconciled and protected.
- No real-money order path, live API keys, withdrawals, secrets in prompts/logs, production deploys or paid API calls. Only paper simulation and explicitly isolated Bitget demo access; verify before orders. Never switch to live automatically.
- Supervisor independently reviews the reproducible tests, report, and risk controls. No approval based on short-term profit. Keep experimental ledgers separated and report unverified items honestly.
