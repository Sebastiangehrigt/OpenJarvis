# Private Bitget positions dashboard (development only)

This is a read-only endpoint for the owner's separately hosted Command Center.
It never submits, cancels, or changes orders, transfers funds, changes leverage,
or grants trading permissions. It does not import the demo trading engine,
register an agent/tool, persist account data, or start a polling worker.
Separate approval is required for any production deployment and credentials setup.

Scope: Bitget Unified Trading Account, USDT futures. Other account types and
product categories are not queried. Positions and P&L are exchange snapshots,
not a tick stream or a guarantee of liquidity. Bitget's mark price and last
public traded price are separate; the exchange estimates liquidation. A null
liquidation value is not proof of safety. Reported pending TP/SL strategies are
matched by symbol, position side, and margin mode; this is not a complete order
history or a guarantee of full protective coverage. The user must verify orders
at Bitget. No account IDs, balance, raw external response, order IDs, or keys are
returned.

## Separate credentials and activation

The route is not mounted unless explicitly enabled, a nonempty existing server
admin key is configured, and the new, distinct dashboard scope checks pass.
Set these on the **existing** Render server only after the owner has approved
activation and the exact reviewed commit has been tested. Do not edit the
Render plan, enable auto-deploy, create services, or change existing keys.

- `OPENJARVIS_BITGET_POSITIONS_ENABLED=1`
- `OPENJARVIS_BITGET_POSITIONS_ORIGIN`: the exact approved HTTPS Command Center
  origin (no trailing slash, path, wildcard, or query).
- `OPENJARVIS_BITGET_POSITIONS_TOKEN`: a newly generated independent secret,
  prefix `oj_positions_` plus 32–128 URL-safe characters. Generate from 32 random
  bytes (Python `secrets.token_urlsafe(32)`) in a private environment, and enter
  it privately in the authorized dashboard session; do not print or transmit
  it in conversations, source code, URLs, storage or logs. Never reuse the admin
  or dashboard inbox token.
- `BITGET_READONLY_API_KEY`, `BITGET_READONLY_API_SECRET`,
  `BITGET_READONLY_API_PASSPHRASE`: the owner's separate Bitget UTA read-only
  credential, stored only on the server in Render's secret environment. Do
  not accept an existing write-enabled or demo-trade key. Create the key at
  Bitget manually, with **UTA Trade read-only** only; no write, withdrawal,
  copy-trading, or management capability. Prefer IP allowlisting where
  the hosting provider's outbound addresses permit it. The server verifies
  explicitly read-only permission metadata with exactly the `uta_trade`
  permission before every position query. Any ambiguous or extra permission
  is refused; do not broaden permissions to make a connection work.

Without Bitget credentials, a properly authenticated dashboard gets
`unconfigured` and no values. Do not create real keys from agent code. To revoke,
disable the integration and revoke only its separate Bitget and dashboard keys
through their respective owner-authorized account interfaces.

### Required runtime isolation check before adding private secrets

Endpoint authentication does not isolate a secret from other tools running
inside the same server process/container. The existing `shell_exec` tool can
pass named environment variables through to shell subprocesses; arbitrary code
or filesystem access may also escape a simple environment filter. Before
adding either dashboard or exchange credentials in production, verify the
actual agent/tool permissions and isolation, including shell, subprocess,
process environment and filesystem access, and confirm those tools cannot read,
forward or log the new secrets or private position data. A text-denylist alone
is not sufficient. If the existing deployment cannot demonstrate that
isolation, leave the feature unconfigured and use the read-only design branch
for non-production tests only. Do not remove unrelated agent capabilities or
create a paid separate service without approval.

## Interface

`GET /dashboard-positions/v1/positions` with the scoped Bearer header and
browser-provided exact Origin. Use direct HTTPS, no cross-site proxy or
credentials in URLs. Use `cache: 'no-store'`, no cookies or credential exposure,
no sensitive local/session storage, telemetry or persistent caching. The
dashboard should retain the entered scope token in memory only, and clear
private values/token on sign-out. Authentication and Origin are checked before
any Bitget call; CORS is not authentication.

Response keys:

- `status`: `ready`, `partial`, `unconfigured`, `unavailable`,
  `permission_denied`, or `retry_later`.
- `source`: `bitget_uta`, `category`: `USDT-FUTURES`.
- `checked_at` (server UTC), `positions_as_of` (exchange UTC or null),
  `orders_as_of` (exchange UTC or null).
- `positions`: records with symbol, side, size, margin_coin, leverage,
  margin_mode, entry_price, mark_price, last_price, last_price_as_of,
  unrealized_pnl, profit_rate (ratio, multiply by 100 for display), liquidation_price,
  protective_orders, protection_status. Numeric values are decimal strings
  or null, never invented zeros. TP/SL records include qty, take_profit,
  stop_loss, tp_trigger_by and sl_trigger_by. `protection_status=reported`
  refers only to the successful TP/SL query, not that adequate protection exists.

Only `ready` and `partial` with a current position timestamp represent actual
data from the exchange. Empty `positions` with `ready` and an exchange timestamp
means no USDT-futures position was returned. `partial` means some values
could not be verified and must remain unknown. All other states, auth errors,
and network errors must clear the data or explicitly mark prior values stale,
not show a fake zero P&L or claim the positions closed. `404` means route
not enabled/deployed. Never infer the account is safe or act on these fields.

Poll only while the private dashboard is visible and unlocked, approximately
every 30 seconds; manual refresh is also possible. Server-side one-in-flight
guard and cooldown refuse bursts. Render free hosting may sleep or restart:
there is no always-on watcher, real-time guarantee, paid dependency, or
background keepalive added.

## Official endpoint reference

- https://www.bitget.com/docs/uta/quick-start (HMAC signature)
- https://www.bitget.com/docs/catalog/account/account-settings (key permissions)
- https://www.bitget.com/legacy-docs/uta/trade/Get-Position (positions)
- https://www.bitget.com/legacy-docs/uta/strategy/Get-Unfilled-Strategy-Orders (TPSL)
- https://www.bitget.com/legacy-docs/uta/public/Tickers (public quotes)

## Testing

Run `PYTHONPATH=src python -m unittest discover -s tests/server -p test_dashboard_positions.py -v`.
All exchange responses in these route tests are synthetic and local.
Run the broader project's server and integration suite before deploying.
Independently verify the deployed private route rejects missing/invalid token
and wrong Origin before configuring any account credentials. Next verify actual
read-only metadata and a single authenticated read, compare to Bitget, then
confirm the correct private dashboard displays the fresh fields and no other
viewer can access them. A real authenticated private account connection has
not been tested in development.
