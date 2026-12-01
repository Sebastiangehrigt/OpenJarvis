// Lets a phone open the hosted UI already signed in, e.g.
//   https://my-jarvis.example.com/#key=<OPENJARVIS_API_KEY>
// The key lives in the URL fragment, which browsers never send to the server.
// It is saved to the same settings blob the Settings page edits, then removed
// from the address bar so it does not end up in bookmarks or screenshots.
// Exported for tests; runs once on import in the browser.
export function adoptApiKeyFromUrl(): void {
  try {
    const hash = window.location.hash.replace(/^#/, '');
    if (!hash) return;
    const params = new URLSearchParams(hash);
    const key = params.get('key');
    if (!key) return;
    const raw = localStorage.getItem('openjarvis-settings');
    const settings = raw ? JSON.parse(raw) : {};
    settings.apiKey = key.trim();
    localStorage.setItem('openjarvis-settings', JSON.stringify(settings));
    params.delete('key');
    const rest = params.toString();
    window.history.replaceState(
      null,
      '',
      window.location.pathname + window.location.search + (rest ? `#${rest}` : ''),
    );
  } catch {
    /* best-effort: the key can still be entered on the Settings page */
  }
}

adoptApiKeyFromUrl();
