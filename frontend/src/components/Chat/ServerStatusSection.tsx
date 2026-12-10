import { useEffect, useState } from 'react';
import { apiFetch } from '../../lib/api';

interface BudgetStatus {
  enabled?: boolean;
  limits?: Record<string, number | null>;
  usage?: Record<string, number>;
}

interface BackupStatus {
  configured?: boolean;
  enabled?: boolean;
  restore?: string;
  last_backup_at?: number | null;
  last_error?: string | null;
  disabled_reason?: string | null;
}

const ROWS: Array<[string, string, string]> = [
  ['requests_today', 'max_requests_per_day', 'Requests today'],
  ['requests_this_hour', 'max_requests_per_hour', 'Requests this hour'],
  ['tokens_today', 'max_tokens_per_day', 'Tokens today'],
  ['cost_usd_this_month', 'max_cost_usd_per_month', 'Est. USD this month'],
];

function fmt(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 10_000) return `${Math.round(n / 1000)}k`;
  return Number.isInteger(n) ? String(n) : n.toFixed(2);
}

function ago(ts: number): string {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// Budget limits (OPENJARVIS_BUDGET_*) and backup state of a hosted server.
// Renders nothing on servers where neither feature is configured.
export function ServerStatusSection() {
  const [budget, setBudget] = useState<BudgetStatus | null>(null);
  const [backup, setBackup] = useState<BackupStatus | null>(null);

  useEffect(() => {
    const load = () => {
      apiFetch('/v1/budget')
        .then((r) => (r.ok ? r.json() : null))
        .then(setBudget)
        .catch(() => {});
      apiFetch('/v1/system/backup')
        .then((r) => (r.ok ? r.json() : null))
        .then(setBackup)
        .catch(() => {});
    };
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, []);

  const showBudget = !!budget?.enabled;
  const showBackup = !!backup?.configured;
  if (!showBudget && !showBackup) return null;

  const backupText = !showBackup
    ? ''
    : backup?.enabled === false
      ? `Off — ${backup.disabled_reason ?? 'disabled'}`
      : backup?.last_error
        ? `Error — ${backup.last_error}`
        : backup?.last_backup_at
          ? `Last saved ${ago(backup.last_backup_at)}`
          : `Active (${backup?.restore === 'restored' ? 'data restored' : 'no snapshot yet'})`;

  return (
    <section>
      <h4 className="text-[11px] font-medium uppercase tracking-wide mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
        Server
      </h4>
      <div className="flex flex-col gap-1.5">
        {showBudget &&
          ROWS.filter(([, limitKey]) => budget?.limits?.[limitKey] != null).map(([usageKey, limitKey, label]) => {
            const used = budget?.usage?.[usageKey] ?? 0;
            const limit = budget?.limits?.[limitKey] ?? 0;
            const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 100;
            return (
              <div key={usageKey} className="rounded-lg px-3 py-2" style={{ background: 'var(--color-bg-secondary)' }}>
                <div className="flex justify-between text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                  <span>{label}</span>
                  <span style={{ color: 'var(--color-text)' }}>
                    {fmt(used)} / {fmt(limit)}
                  </span>
                </div>
                <div className="h-1 mt-1.5 rounded-full overflow-hidden" style={{ background: 'var(--color-bg-tertiary)' }}>
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${pct}%`,
                      background: pct >= 90 ? 'var(--color-error)' : 'var(--color-accent)',
                    }}
                  />
                </div>
              </div>
            );
          })}
        {showBackup && (
          <div className="rounded-lg px-3 py-2 text-xs" style={{ background: 'var(--color-bg-secondary)', color: 'var(--color-text-secondary)' }}>
            <span>Backup: </span>
            <span style={{ color: backup?.enabled === false || backup?.last_error ? 'var(--color-error)' : 'var(--color-text)' }}>
              {backupText}
            </span>
          </div>
        )}
      </div>
    </section>
  );
}
