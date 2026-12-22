import { useState } from 'react';
import { theme } from '../theme.js';
import { api } from '../api.js';
import * as fb from '../firebase.js';
import { openExternal } from '../nativeLinks.js';

// Public page, served by the web app (web/public/privacy.html). Opened as an
// external link so the iOS app shows the same page the App Store listing
// links to.
export const PRIVACY_URL = 'https://app.traveldiscoveries.app/privacy.html';

export function PrivacyLink({ style }) {
  return (
    <div
      onClick={() => openExternal(PRIVACY_URL)}
      style={{ fontSize: 13, color: theme.textFaint, cursor: 'pointer', textDecoration: 'underline', ...style }}
    >
      Privacy policy
    </div>
  );
}

// In-app account deletion (App Store guideline 5.1.1(v)). Two taps: the
// first only reveals what will happen and a confirm button. Used both in
// Settings and on the "waiting for approval" screen, since a pending user
// has an account too.
export function DeleteAccount() {
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState('');

  const doDelete = async () => {
    setDeleting(true);
    setError('');
    try {
      await api.deleteAccount();
    } catch {
      setError("Couldn't delete your account. Check your connection and try again.");
      setDeleting(false);
      return;
    }
    // Server-side data is gone; clear this device's copy too, then sign out.
    try {
      localStorage.clear();
    } catch {
      // storage unavailable: nothing to clear
    }
    await fb.signOutUser().catch(() => {});
    window.location.replace('/');
  };

  if (!confirming) {
    return (
      <div onClick={() => setConfirming(true)} style={{ fontSize: 13, color: theme.textFaint, cursor: 'pointer', textDecoration: 'underline' }}>
        Delete my account
      </div>
    );
  }

  return (
    <div style={{ background: theme.card, border: `1px solid ${theme.border}`, borderRadius: 16, padding: '14px 16px', textAlign: 'left' }}>
      <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>Delete your account?</div>
      <div style={{ fontSize: 13.5, color: theme.textMuted, lineHeight: 1.5 }}>
        This permanently removes your account, taste preferences, saved picks, diary, trips and
        share links. It can't be undone, and you'd need to be approved again to come back.
      </div>
      <div style={{ display: 'flex', gap: 16, alignItems: 'center', marginTop: 12 }}>
        <button
          onClick={deleting ? undefined : doDelete}
          disabled={deleting}
          style={{
            border: 'none', borderRadius: 14, padding: '10px 16px', background: '#B3261E', color: '#fff',
            fontSize: 14, fontWeight: 600, cursor: deleting ? 'default' : 'pointer', opacity: deleting ? 0.6 : 1,
          }}
        >
          {deleting ? 'Deleting…' : 'Delete permanently'}
        </button>
        {!deleting && (
          <div onClick={() => setConfirming(false)} style={{ fontSize: 14, color: theme.text, cursor: 'pointer' }}>
            Cancel
          </div>
        )}
      </div>
      {error && <div style={{ fontSize: 13, color: theme.accentFood, marginTop: 8 }}>{error}</div>}
    </div>
  );
}
