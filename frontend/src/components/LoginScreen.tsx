import { useState } from 'react';
import { getBase } from '../lib/api';
import { useAppStore } from '../lib/store';

// Full-screen sign-in for servers started with OPENJARVIS_API_KEY (every
// non-localhost deployment). The key acts as the password: it is checked
// against the server before it is stored in this browser's settings.
// A home-screen web app on iOS has its own storage, separate from Safari,
// so this screen is also how the installed app signs in the first time.
export function LoginScreen() {
  const updateSettings = useAppStore((s) => s.updateSettings);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = password.trim();
    if (!key || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${getBase()}/v1/models`, {
        headers: { Authorization: `Bearer ${key}` },
      });
      if (res.ok) {
        updateSettings({ apiKey: key });
        window.location.reload();
        return;
      }
      setError(
        res.status === 429
          ? 'Too many wrong attempts. Please wait 15 minutes and try again.'
          : res.status === 401
            ? 'Wrong password.'
            : `Server error (HTTP ${res.status}). Please try again.`,
      );
    } catch {
      setError('Cannot reach the server. It may be waking up — try again in a minute.');
    }
    setBusy(false);
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center p-6"
      style={{ background: 'var(--color-bg)' }}
    >
      <form
        onSubmit={submit}
        className="w-full max-w-sm flex flex-col gap-4 p-6 rounded-2xl"
        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
        aria-label="Sign in"
      >
        <div className="flex flex-col items-center gap-3 text-center">
          <img src="/apple-touch-icon.png" alt="" width={72} height={72} className="rounded-2xl" />
          <h1 className="text-xl font-semibold" style={{ color: 'var(--color-text)' }}>
            Sign in to OpenJarvis
          </h1>
        </div>
        {/* Lets iCloud Keychain / password managers save the password. */}
        <input
          type="text"
          name="username"
          autoComplete="username"
          value="openjarvis"
          readOnly
          hidden
        />
        <label className="flex flex-col gap-1 text-sm" style={{ color: 'var(--color-text-secondary)' }}>
          Password
          <input
            type="password"
            name="password"
            autoComplete="current-password"
            autoFocus
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            aria-label="Password"
            className="px-3 py-2 rounded-lg outline-none"
            style={{
              background: 'var(--color-bg-secondary)',
              border: '1px solid var(--color-border)',
              color: 'var(--color-text)',
            }}
          />
        </label>
        {error && (
          <p role="alert" className="text-sm" style={{ color: 'var(--color-error)' }}>
            {error}
          </p>
        )}
        <button
          type="submit"
          disabled={busy || !password.trim()}
          className="py-2 rounded-lg font-medium cursor-pointer disabled:opacity-50"
          style={{ background: 'var(--color-accent)', color: 'var(--color-text-inverse)' }}
        >
          {busy ? 'Checking…' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}
