import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class MemoryStorage {
  private store = new Map<string, string>();
  getItem(k: string): string | null {
    return this.store.get(k) ?? null;
  }
  setItem(k: string, v: string): void {
    this.store.set(k, String(v));
  }
}

const replaceState = vi.fn();

function setLocation(hash: string) {
  (globalThis as unknown as { window: unknown }).window = {
    location: { hash, pathname: '/chat', search: '?x=1' },
    history: { replaceState },
  };
}

beforeEach(() => {
  vi.resetModules();
  replaceState.mockReset();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  delete (globalThis as unknown as { window?: unknown }).window;
  delete (globalThis as unknown as { localStorage?: unknown }).localStorage;
});

describe('adoptApiKeyFromUrl', () => {
  it('stores #key= in settings and strips it from the address bar', async () => {
    localStorage.setItem('openjarvis-settings', JSON.stringify({ theme: 'dark' }));
    setLocation('#key=s3cr%2Bet&other=1');

    await import('./apiKeyFromUrl');

    expect(JSON.parse(localStorage.getItem('openjarvis-settings')!)).toEqual({
      theme: 'dark',
      apiKey: 's3cr+et',
    });
    expect(replaceState).toHaveBeenCalledWith(null, '', '/chat?x=1#other=1');
  });

  it('leaves settings and URL alone without a key', async () => {
    setLocation('#section');

    await import('./apiKeyFromUrl');

    expect(localStorage.getItem('openjarvis-settings')).toBeNull();
    expect(replaceState).not.toHaveBeenCalled();
  });
});
