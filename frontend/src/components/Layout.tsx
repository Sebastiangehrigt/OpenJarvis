import { useEffect, useState } from 'react';
import { Outlet, useNavigate } from 'react-router';
import { ApprovalBell } from './ApprovalBell';
import { Sidebar } from './Sidebar/Sidebar';
import { SystemPulse } from './SystemPulse';
import { useAppStore } from '../lib/store';
import { apiFetch, checkHealth } from '../lib/api';

export function Layout() {
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);
  // True when the server answers but rejects us with 401 — i.e. it was started
  // with OPENJARVIS_API_KEY (any non-localhost deployment) and this browser
  // has no matching key yet. Typical on a phone opening a hosted instance.
  const [authRequired, setAuthRequired] = useState(false);
  const [keyDraft, setKeyDraft] = useState('');
  const updateSettings = useAppStore((s) => s.updateSettings);

  useEffect(() => {
    if (!apiReachable) return;
    apiFetch('/v1/models')
      .then((r) => setAuthRequired(r.status === 401))
      .catch(() => {});
  }, [apiReachable]);

  const saveKey = () => {
    const key = keyDraft.trim();
    if (!key) return;
    updateSettings({ apiKey: key });
    window.location.reload();
  };

  useEffect(() => {
    const check = () => checkHealth().then(setApiReachable);
    check();
    const interval = setInterval(check, 30000);
    const onFocus = () => check();
    window.addEventListener('focus', onFocus);
    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', onFocus);
    };
  }, []);

  const navigate = useNavigate();

  return (
    <div className="flex flex-col h-full w-full overflow-hidden relative" style={{ paddingTop: '3px' }}>
      <div className="hud-backdrop" aria-hidden="true" />
      <SystemPulse apiReachable={apiReachable} />
      <ApprovalBell />

      {/* Health check banner */}
      {apiReachable === false && (
        <div
          className="flex items-center gap-3 px-4 py-2 text-sm shrink-0"
          style={{
            background: 'color-mix(in srgb, var(--color-error) 8%, transparent)',
            borderBottom: '1px solid color-mix(in srgb, var(--color-error) 15%, transparent)',
            color: 'var(--color-text)',
          }}
        >
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0"
            style={{ background: 'var(--color-error)' }}
          />
          <span>Cannot reach OpenJarvis backend</span>
          <button
            onClick={() => navigate('/settings')}
            className="text-sm underline cursor-pointer ml-auto shrink-0"
            style={{ color: 'var(--color-accent)' }}
          >
            Change URL
          </button>
        </div>
      )}

      {apiReachable && authRequired && (
        <form
          className="flex flex-wrap items-center gap-2 pl-14 pr-4 md:pl-4 py-2 text-sm shrink-0 relative z-50"
          style={{
            background: 'color-mix(in srgb, var(--color-accent) 8%, transparent)',
            borderBottom: '1px solid color-mix(in srgb, var(--color-accent) 20%, transparent)',
            color: 'var(--color-text)',
          }}
          onSubmit={(e) => {
            e.preventDefault();
            saveKey();
          }}
        >
          <span className="shrink-0">This server requires an API key.</span>
          <input
            type="password"
            autoComplete="current-password"
            value={keyDraft}
            onChange={(e) => setKeyDraft(e.target.value)}
            placeholder="OPENJARVIS_API_KEY"
            aria-label="API key"
            className="flex-1 min-w-[10rem] px-2 py-1 rounded-md outline-none"
            style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
          />
          <button
            type="submit"
            className="px-3 py-1 rounded-md cursor-pointer"
            style={{ background: 'var(--color-accent)', color: 'var(--color-text-inverse)' }}
          >
            Save
          </button>
        </form>
      )}

      <div className="flex flex-1 min-h-0 relative z-10">
        <Sidebar />
        {sidebarOpen && (
          <div
            className="fixed inset-0 z-20 bg-black/40 md:hidden"
            onClick={() => useAppStore.getState().setSidebarOpen(false)}
          />
        )}
        <main className="flex-1 flex flex-col min-w-0 h-full relative overflow-hidden" style={{ background: 'transparent' }}>
          <div className="flex-1 flex flex-col min-w-0 min-h-0 relative z-[2]">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
