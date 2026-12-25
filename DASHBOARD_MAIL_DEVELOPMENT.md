# JARVIS mail learning phase (disabled by default)

This separate scoped API is a **read-only, header-only** review. No SMTP,
message-body downloads, background jobs, links or attachment loading, writes,
deletions, model calls, raw message data or Telegram delivery. The browser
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
