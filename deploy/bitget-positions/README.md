# Isolated read-only Bitget positions service (development only)

This folder is the entire standalone service. It is an alternative to adding
credentials inside the existing JARVIS process, whose agent tools can access
named server environment variables. **Never add these credentials to the
existing JARVIS service or a shared secret/environment group.**

The image copies only `app.py` and the previously validated position reader.
It installs only FastAPI, its HTTP dependencies and Uvicorn, not OpenJarvis.
It has no agent, model, tools interface, shell-execution endpoint, scheduler,
Telegram, persistent data store, or order/transfer/funding function. It runs
as a non-root user. There is no administrative API or broad JARVIS key. The
only application routes are generic `GET /health` and the opt-in scoped
`GET /dashboard-positions/v1/positions`. OpenAPI/docs/redoc are disabled.
Health checks do not reveal configuration or contact Bitget. There is no
background worker or keepalive. The Uvicorn entrypoint disables access logs;
the reader suppresses raw external errors and does not return keys, order IDs,
account IDs, balances or raw payloads.

## Deploying later, only after explicit approval

The existing live OpenJarvis server, its deployment settings, agents, plans and
credentials are untouched. Do not select or sync the repository root Blueprint,
which defines the existing JARVIS service.

Create a **separate** Render Web Service connected to this reviewed branch,
only after verifying the workspace can accommodate it under the user's zero-cost
constraint. Set runtime Docker, instance plan Free, Root Directory
`deploy/bitget-positions`, Dockerfile Path `./Dockerfile`, Docker Build Context
`.`, health check path `/health`, PORT 10000 and automatic deploy Off. Use the
Dockerfile's explicit entrypoint, no custom command. No database or disk,
workers, cron, paid plans, or environment groups. A container image build has
not yet been verified in this development environment.

Render's free allowance is shared across the workspace, not 750 hours per
service. Verify remaining free hours, included build/bandwidth limits and
billing controls **before** provisioning. A second free service alongside
JARVIS can exhaust the allowance and interrupt both services. Free instances
idle after 15 minutes without inbound traffic and cold start can take about a
minute. Keep dashboard requests restricted to visible, unlocked sessions
and do not add keepalive or continuous polling in the background. If there is
insufficient free allowance, do not provision or pay for another plan without
the owner's separate approval. See https://render.com/docs/free.

## Activation and private credentials

Configure only on this standalone service, not on JARVIS:

- `OPENJARVIS_BITGET_POSITIONS_ENABLED=1`
- `OPENJARVIS_BITGET_POSITIONS_ORIGIN`: the exact approved Command Center HTTPS
  origin, no trailing slash, path, wildcard or query.
- `OPENJARVIS_BITGET_POSITIONS_TOKEN`: a newly generated separate random 32-byte
  secret, encoded as `oj_positions_` plus exactly 43 canonical unpadded
  base64url characters, as produced by Python `secrets.token_urlsafe(32)`.
  Keep the actual value private. Do not place it in chat, URL, source, Sites
  build assets, persistent browser storage or logs. Enter only into the
  authorized dashboard's in-memory unlock input. It cannot be the Bitget key,
  secret or passphrase. The isolated service deliberately refuses registration
  of the positions route if existing JARVIS admin/inbox secret/config variables
  are supplied; do not attach shared environment groups.
- `BITGET_READONLY_API_KEY`, `BITGET_READONLY_API_SECRET`,
  `BITGET_READONLY_API_PASSPHRASE`: the owner's separate Bitget UTA Trade
  **read-only** credential. Create it inside the official Bitget account,
  with no write, transfer, withdrawal, copy-trading, or management capability.
  Prefer IP binding when the hosting provider's outbound address policy
  permits it. The reader checks actual returned account metadata before
  accessing positions: explicit read-only permission type and exactly
  `uta_trade` only. Unknown or broader permissions fail closed. No demo
  trading credential or order-execution credential is accepted.
  No credential is created by this service.

Render can pass environment variables as Docker build arguments; this Dockerfile
does not declare or use secret build arguments and does not place secrets in
the image. Verify the final service has no shared JARVIS environment group,
no tools route, no exposed service shell/API management capability to agents,
and is not included in JARVIS persisted backups. Verify the corresponding
private Site audience still contains only the owner before adding keys.

First deploy and test without any Bitget credential: health succeeds; positions
must reject absent/incorrect scoped bearer and wrong Origin; a correct scope
returns `unconfigured`, not fake empty positions. Check all documentation and
existing JARVIS admin routes are closed. Verify logs do not contain sensitive
values. Only then add the separately authorized read-only key and perform a
single authenticated read, compare to Bitget, and test the private dashboard.
Do not enable broader rights to work around rejected permission metadata.

## Switch the existing dashboard endpoint only after a healthy deployment

Use the newly assigned, verified HTTPS hostname for this separate service:
`https://<isolated-render-host>/dashboard-positions/v1/positions`.
The original JARVIS hostname remains unchanged and is not the venue for
these secrets. The route and JSON contract match the earlier prepared
dashboard: status, source, category, checked_at, positions_as_of, orders_as_of,
and positions with side, size, leverage, entry/mark/last prices, P&L,
liquidation estimate and reported TP/SL strategies. Numeric values are
decimal strings or null. Use scoped Bearer authorization, browser Origin,
`credentials: 'omit'` and no-store requests. Error, partial, permission and
unconfigured states must remain explicit; empty ready data with a current
timestamp is not the same as an error. Mark and last paid market price are
distinct; pending TP/SL records do not guarantee protective coverage.

## Tests

`cd deploy/bitget-positions && python -m unittest -v test_service`

All external reads in tests use synthetic HTTP mock responses. The local
standalone `uvicorn app:app` entrypoint can be smoke-tested without real
Bitget keys. The full Docker image and actual authenticated external account
connection are separate verification steps before any live data is shown.

Official references:
- https://www.bitget.com/docs/uta/quick-start
- https://www.bitget.com/docs/catalog/account/account-settings
- https://www.bitget.com/legacy-docs/uta/trade/Get-Position
- https://www.bitget.com/legacy-docs/uta/strategy/Get-Unfilled-Strategy-Orders
- https://www.bitget.com/legacy-docs/uta/public/Tickers
- https://render.com/docs/free
- https://render.com/docs/docker
- https://render.com/docs/monorepo-support
