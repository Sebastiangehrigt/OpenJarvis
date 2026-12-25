# JARVIS mail learning phase (disabled by default)

This separate scoped API is a **read-only, header-only** review. No SMTP,
message-body downloads, background jobs, links or attachment loading, writes,
deletions, model calls or raw message data. The browser
receives only a short rule-based category, sender domain and pseudonymous
message reference. User ratings stay on the iPhone. The existing iCloud
ChatGPT connector can perform more contextual reading independently.

To enable only after owner approval, set secrets on the existing Render service:
- OPENJARVIS_DASHBOARD_MAIL_ENABLED=1
- OPENJARVIS_DASHBOARD_MAIL_ORIGIN (exact HTTPS app origin)
- OPENJARVIS_DASHBOARD_MAIL_TOKEN (device-generated oj_mail_ scoped key)
- OPENJARVIS_MAIL_GMX_USER + OPENJARVIS_MAIL_GMX_APP_PASSWORD
  and/or OPENJARVIS_MAIL_ICLOUD_USER + OPENJARVIS_MAIL_ICLOUD_APP_PASSWORD

Do not use the account password, admin key, inbox key, Telegram bot token, or
an API key from an AI provider. Never put secrets in Git or a chat. Set up GMX
IMAP via its own account settings and a separate revocable app password.
The server uses only fixed IMAP hosts, port 993, certificate validation and
read-only SELECT/BODY.PEEK. Real availability is not verified. App passwords
may grant wider provider access than the code's read-only policy: revoke if
the app is no longer desired. Disable the feature to stop it. Render free
instances can sleep and have ephemeral storage; no continuously running mail
or Telegram feature is promised. No new paid service.

## Optional private Telegram digest (disabled by default)

After owner approval and successful mailbox setup,
`OPENJARVIS_MAIL_TELEGRAM_ENABLED=1` enables the authenticated manual
`POST /dashboard-mail/v1/telegram-digest`. Use the existing `TELEGRAM_BOT_TOKEN`
secret and `OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS` containing exactly one positive
chat ID. Do not copy them to any new credential stores, requests or logs.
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
