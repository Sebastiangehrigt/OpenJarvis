# JARVIS supervised local teams (development)

This is a deterministic orchestration mechanism, not a general-purpose AI agent
runtime. It never uses an inference model, shell, external services, scheduler,
email, calendar, contacts, Telegram, account data, or model credentials. It does
not claim a task or external action has been completed merely because a template
was prepared. The existing inbox's submission and template routes retain their
storage-only and explicit-preparation behavior.

One user-confirmed team request operates only on the already submitted task. It
creates one coordinator and one supervisor; the coordinator creates the selected
lead; that lead creates one specialist and one reviewer. The specialist hands
the draft to the reviewer; the supervisor checks each completed work step and
audits the final report. Actual assignments and progress are recorded. The
supervisor reports blocked workers and unfinished or invalid work; it does not
mark failed work complete. A missing description generates a specific user
question and a partial rule-based draft. No facts are invented or verified by
external research.

Limits: 5 fixed-profile agent instances, depth 2, at most 4 executable jobs,
a cooperative 2-second deadline within bounded deterministic work, no retries,
one idempotent stored run per task/workflow, 3 workflow types, existing inbox
limit of 100 tasks. No arbitrary roles, instructions-as-code, models, persistent
autonomous loops, recursive unbounded creation, or external permissions. The
supervisor is a finite workflow audit, NOT a continuously running worker.

New route: GET/POST /dashboard-inbox/v1/tasks/{uuid}/team/{workflow}; POST starts
an explicit run, GET reads a confirmed report. Disabled unless both the existing
scoped inbox and OPENJARVIS_DASHBOARD_TEAM_ENABLED=1 are configured. Existing
token and exact HTTPS Origin rules apply. New capability advertises limits;
clients must explicitly confirm each start. The model flag remains false.
Existing task DELETE also removes its team reports. Reports are stored in the
same protected SQLite file (not application-level encrypted); existing encrypted
backup retention still applies.

Deployment: test first, then obtain explicit production activation approval;
do not change the live Render service, paid plan, model settings, budget or
secrets before approval. Deploy an exact reviewed commit and retain the prior
known-good version for rollback. Existing dashboard version remains compatible.
Never create/merge a PR or execute a workflow that may launch paid external
agents. Test using synthetic data and mocked model engines only.
