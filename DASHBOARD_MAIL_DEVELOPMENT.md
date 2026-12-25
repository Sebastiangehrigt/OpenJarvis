# JARVIS mail learning phase (disabled by default)

This separate scoped API is a **read-only, header-only** review. No SMTP,
message-body downloads, background jobs, links or attachment loading, writes,
deletions, model calls or raw message data. The browser
receives only a short rule-based category, sender domain and pseudonymous
message reference. User ratings stay on the iPhone. The existing iCloud
ChatGPT connector can perform more contextual reading independently.

## Isolated service only — do not put mail credentials on the general server

The general OpenJarvis service has broader legacy agent tools and is not an
appropriate credential boundary for personal mailbox passwords. Its mail route
is deliberately absent. Instead, the separate `deploy/mail-only/Dockerfile`
uses the root repository build context, copies exactly the two standalone mail
modules and installs only pinned HTTP framework dependencies. No general-agent
runtime, admin API, AI tools, browser automation, backup key, source-control
key, shell endpoint or management credentials are needed. It runs unprivileged.
Health `/health` answers with HTTP 204 and no contents; other routes are absent
unless mail is explicitly enabled. The exact allowed HTTPS origin is
`https://jarvis-pocket-command.coatedcrayon9.chatgpt.site`. No API documentation,
SMTP, redirects to other API endpoints or wildcard CORS is exposed.

This is a deployment candidate, not an automatically provisioned service. A
separate free Render Web Service consumes shared account/workspace quotas as
well as its own resources; simultaneous free instances may exhaust free hours,
bandwidth or build quota. Verify the current free plan limits and remaining quota
first. Do not provision, upgrade, attach a paid disk or start a deploy until the
owner approves and the no-additional-cost condition is established. The iPhone
site must be configured for the **new** isolated service URL, not the existing
all-purpose server.

After that approval, the owner must set only the necessary secrets directly in
the **isolated mail service's** environment settings, never the existing general
service and never shared environment groups. Leave disabled until ready:
- OPENJARVIS_DASHBOARD_MAIL_ENABLED=1
- OPENJARVIS_DASHBOARD_MAIL_ORIGIN=https://jarvis-pocket-command.coatedcrayon9.chatgpt.site
- OPENJARVIS_DASHBOARD_MAIL_TOKEN (device-generated oj_mail_ scoped key)
- OPENJARVIS_MAIL_GMX_USER + OPENJARVIS_MAIL_GMX_APP_PASSWORD
  and/or OPENJARVIS_MAIL_ICLOUD_USER + OPENJARVIS_MAIL_ICLOUD_APP_PASSWORD

For mailbox authentication or the scoped mail key, do not use the account
password, admin/inbox key, Telegram bot token or API key from an AI provider. Never put secrets in Git or a chat. Set up GMX
IMAP via its own account settings and a separate revocable app password.
The server uses only fixed IMAP hosts, port 993, certificate validation and
read-only SELECT/BODY.PEEK. Real availability is not verified. App passwords
may grant wider provider access than the code's read-only policy: revoke if
the app is no longer desired. Disable the feature to stop it. Render free
instances can sleep and have ephemeral storage; no continuously running mail
or Telegram feature is promised. No paid service is provisioned. The container build and live deployment
have not been verified; the tests exercise the standalone source runtime.

## Optional private Telegram digest (disabled by default)

After owner approval and successful mailbox setup,
`OPENJARVIS_MAIL_TELEGRAM_ENABLED=1` enables the authenticated manual
`POST /dashboard-mail/v1/telegram-digest`. Leave disabled at first. If the owner
explicitly enables it, configure the bot token directly in the isolated
service as `TELEGRAM_BOT_TOKEN` and `OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS` with
exactly one positive chat ID. Prefer a narrowly used dedicated bot. Do not
read/copy tokens automatically from the general server; the owner chooses
and configures the authorized bot, never via chat, source code, or logs.
The same independent mail bearer key and exact HTTPS dashboard origin are
required; the request cannot specify recipients, text or any other parameters.
Telegram must explicitly confirm that the allowed ID is a private chat before
anything is sent. Group, channel, multiple or unverified recipients are denied.
Only neutral aggregate counts by mail date over the last 24 hours (up to 20
headers per configured mailbox) and the configured private dashboard origin
are sent; no raw mail information, sender, ID, subject, body, payment details
or attachments. Link previews are disabled. The bot uses Telegram cloud chat,
not end-to-end encryption, so Telegram is an external recipient of the limited
aggregates. No digest is sent if any configured mailbox fails to scan.
Configured capability is not proof of actual mailbox or bot availability.

The digest requires an explicit user action; there are no scheduled tasks,
external model calls or automatic retries. A process-local 24-hour attempt
limit prevents repeated sends, including after unconfirmed delivery. The limit
resets when the free Render process restarts; it is not a durable delivery ledger.
Disable this integration by turning off `OPENJARVIS_MAIL_TELEGRAM_ENABLED`.
Tests use only synthetic fake mailbox and Telegram I/O; no real delivery has
been verified.
