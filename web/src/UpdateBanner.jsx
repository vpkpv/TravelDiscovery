import { useEffect, useState } from 'react';
import { theme } from './theme.js';

// Detects "this page is running an older build than what's actually
// deployed" and prompts a reload — added specifically for iOS's "Add to
// Home Screen" standalone mode, which can keep serving a stale cached
// build long after a deploy (confirmed live), well past what nginx.conf's
// Cache-Control headers alone fix for a regular Safari tab. Every
// container instance built from the same image shares one version.json
// (baked in at `docker build` time, not per container start — see
// Dockerfile), so this only fires on an actual new deploy, not routine
// Cloud Run autoscaling/cold starts.
//
// Checks on visibility change (the moment someone reopens a backgrounded
// Home Screen shortcut — the exact scenario this exists for) rather than
// only a timer, plus a slow interval as a backup for a long-foregrounded
// session.
export function UpdateBanner() {
  const [stale, setStale] = useState(false);

  useEffect(() => {
    let initialVersion = null;
    let cancelled = false;

    const fetchVersion = () =>
      fetch('/version.json', { cache: 'no-store' })
        .then((r) => r.json())
        .then((d) => d.version)
        .catch(() => null);

    const check = async () => {
      if (cancelled || stale) return;
      const v = await fetchVersion();
      if (!v || cancelled) return;
      if (initialVersion === null) {
        initialVersion = v;
      } else if (v !== initialVersion) {
        setStale(true);
      }
    };

    check();
    const interval = setInterval(check, 5 * 60 * 1000);
    const onVisible = () => {
      if (document.visibilityState === 'visible') check();
    };
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      cancelled = true;
      clearInterval(interval);
      document.removeEventListener('visibilitychange', onVisible);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!stale) return null;

  return (
    <div
      style={{
        position: 'fixed', left: 0, right: 0, bottom: 0, zIndex: 50,
        background: theme.accentFood, color: '#fff',
        padding: '12px 20px', paddingBottom: 'calc(12px + env(safe-area-inset-bottom))',
        display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12,
        fontSize: 13.5, fontWeight: 600,
      }}
    >
      <span>A new version is available.</span>
      <span
        onClick={() => window.location.reload()}
        style={{ cursor: 'pointer', textDecoration: 'underline', flexShrink: 0 }}
      >
        Refresh
      </span>
    </div>
  );
}
